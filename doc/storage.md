# 存储模块（storage）

## 概述

`storage/` 管理两种完全不同性质的数据：

| 存储 | 介质 | 用途 |
|---|---|---|
| `metadata_store.py` | SQLite / PostgreSQL（SQLAlchemy） | 结构化数据：会话、轮次、Chunk 元数据、租户、配额 |
| `vector_store.py` | ChromaDB | 高维向量：Chunk 的语义嵌入，支持相似度搜索 |

两者相互独立，共同维护 Chunk 数据的完整性：SQLite 存结构，ChromaDB 存向量。

---

## metadata_store.py — 关系型元数据层

### 设计原则

- **所有查询租户隔离**：每个方法都有 `tenant_id` 参数，数据不跨租户泄漏
- **纯异步**：所有方法均为 `async def`，基于 `AsyncSession`
- **职责清晰**：一个 `MetadataStore` 实例对应一个请求的数据库会话

```python
class MetadataStore:
    def __init__(self, db: AsyncSession) -> None:
```

### 方法分类

#### 租户管理

| 方法 | 说明 |
|---|---|
| `create_tenant(name, email, plan)` | 创建租户，同时自动插入默认 `Quota` 记录 |
| `get_tenant(tenant_id)` | 按 ID 查询租户，返回 `None` 如果不存在 |

#### API Key 管理

| 方法 | 说明 |
|---|---|
| `create_api_key(tenant_id, key_hash, name)` | 写入哈希后的密钥，权限默认 `["read","write"]` |
| `list_api_keys(tenant_id)` | 列出租户所有有效（`is_active=True`）的密钥 |
| `revoke_api_key(key_id, tenant_id)` | 软禁用（`is_active=False`），返回 bool 是否找到目标 |

#### 会话管理

| 方法 | 说明 |
|---|---|
| `get_or_create_session(tenant_id, end_user_id, session_id?)` | 若提供 `session_id` 则尝试查找，找不到或未提供则新建 |
| `increment_session_turns(session_id)` | 每插入一条轮次后调用，更新 `total_turns` 和 `updated_at` |

**`get_or_create_session` 的幂等性：**

```
有 session_id
  └── 查 DB：匹配 session_id + tenant_id + end_user_id
        ├── 存在 → 返回已有 Session（幂等）
        └── 不存在 → 新建（避免不同租户/用户伪造 session_id访问）
无 session_id → 直接新建
```

#### 对话轮次管理

| 方法 | 说明 |
|---|---|
| `add_turn(session_id, tenant_id, end_user_id, role, content, token_count, turn_index)` | 插入一条 `ConversationTurn`，`is_compressed=False` |
| `get_recent_turns(session_id, limit=12)` | 返回最近 `limit` 条未压缩轮次（**倒序查询后反转**，保证时间顺序） |
| `get_uncompressed_turns(session_id)` | 返回**全部**未压缩轮次（压缩决策用），按 `turn_index` 正序 |
| `mark_turns_compressed(turn_ids: list[str])` | 批量将轮次标记为 `is_compressed=True`（逐条更新后统一提交） |

**两个 get_turns 的区别：**

```
get_recent_turns   → 用于「组装上下文」，只需最近几轮，有数量上限
get_uncompressed_turns → 用于「压缩决策」，需要全量以判断是否超阈值
```

#### Chunk 管理

| 方法 | 说明 |
|---|---|
| `add_chunk(chunk: Chunk)` | 写入 Chunk 对象，刷新后返回（获取数据库生成的字段） |
| `get_session_chunks(session_id, tenant_id)` | 查询会话所有 Chunk，按 `created_at` 正序（用于 L2 合并） |

#### GDPR 删除

| 方法 | 说明 |
|---|---|
| `delete_user_data(tenant_id, end_user_id)` | 删除用户的所有 ConversationTurn、Chunk、Session |
| `delete_session_data(session_id, tenant_id)` | 删除单个会话的 ConversationTurn 和 Chunk |

这两个方法使用 SQLAlchemy `delete()` 语句（批量删除），比逐条 ORM 删除效率更高。

---

## vector_store.py — 向量检索层

### 设计原则

- **多租户 Collection 隔离**：每个租户独享一个 ChromaDB Collection
- **用户级 metadata 过滤**：同一租户内按 `end_user_id` 过滤，防止用户 A 检索到用户 B 的历史
- **单例模式**：全进程共享同一个 `VectorStore` 实例，连接复用

```python
_instance: VectorStore | None = None

def get_vector_store() -> VectorStore:
    global _instance
    if _instance is None:
        _instance = VectorStore()
    return _instance
```

### Collection 命名规则

```python
def _collection_name(self, tenant_id: str) -> str:
    return "tenant_" + tenant_id.replace("-", "_")
    # 示例：tenant_1a2b3c4d_5e6f_...
```

UUID 中的 `-` 替换为 `_`，因为 ChromaDB Collection 名称不允许连字符。

每次访问通过 `get_or_create_collection()` 自动创建，**使用余弦距离**（`hnsw:space: cosine`）：

```python
self._client.get_or_create_collection(
    name=self._collection_name(tenant_id),
    metadata={"hnsw:space": "cosine"},
)
```

### `upsert_chunk()` — 写入/更新向量

```python
def upsert_chunk(self, tenant_id, chunk_id, embedding, document, metadata) -> None:
```

- `ids`: `[chunk_id]` — Chunk UUID，与 SQLite 主键一致，保证双写一致性
- `embeddings`: 1536 维浮点向量
- `documents`: 用于全文检索的文本（summary + key_facts，由 WritebackPipeline 拼接）
- `metadatas`: `{tenant_id, end_user_id, session_id, level, importance_score}`

**"upsert" 语义：** 若 `chunk_id` 已存在则覆盖，适合层级压缩场景（L2 覆盖旧 L1 数据）。

### `search()` — 语义搜索

```python
def search(self, tenant_id, query_embedding, end_user_id, top_k=20) -> list[dict]
```

**防空集合崩溃：** ChromaDB 对空集合执行 `query()` 会抛异常。代码先用 `col.get()` 检查该用户的文档数：

```python
user_docs = col.get(where={"end_user_id": end_user_id})
if not user_docs["ids"]:
    return []
n_results = min(top_k, len(user_docs["ids"]))  # 不超过实际文档数
```

返回结构：
```python
[
    {
        "chunk_id": "...",
        "document": "...",        # 原始文本
        "metadata": {...},        # 存入时的 metadata
        "distance": 0.123,        # 余弦距离（越小越相似）
    },
    ...
]
```

### `delete_by_session()` / `delete_by_user()` — 删除

通过 `col.get(where=...)` 先查出所有匹配的 ID，再 `col.delete(ids=...)`。若集合为空或查询失败，记录 warning 日志不抛异常，保证 GDPR 删除流程不中断。

---

## 两层存储的协作关系

```
写入时（WritebackPipeline）：
  1. metadata_store.add_chunk(chunk)          → SQLite 存结构化字段
  2. embedder.embed(summary + key_facts)      → 生成向量
  3. vector_store.upsert_chunk(...)           → ChromaDB 存向量

读取时（RetrievalEngine）：
  1. embedder.embed(query)                    → 查询向量化
  2. vector_store.search(...)                 → 向量近似搜索，返回 chunk_id list
  （注：检索结果包含 document 文本，无需二次查 SQLite）

删除时（memory 路由 GDPR）：
  1. vector_store.delete_by_session/user()    → ChromaDB 删向量
  2. metadata_store.delete_session/user_data() → SQLite 删元数据
```

> **一致性说明：** 两个存储不在同一事务中，极端情况下可能出现 SQLite 写成功但 ChromaDB 写失败（或反之）。当前 MVP 阶段可接受，生产环境可引入补偿重试或消息队列保障。
