# 检索模块（retrieval）

## 概述

`retrieval/` 负责在用户发起新对话时，从历史压缩记录中找出**最相关**的内容，以提供精准的长期记忆支持。

**文件结构：**

| 文件 | 职责 |
|---|---|
| `retrieval/embedder.py` | 文本向量化（调用 OpenAI Embeddings API） |
| `retrieval/engine.py` | 检索逻辑：向量搜索 → 相似度过滤 → token 预算控制 |

---

## embedder.py — 文本向量化

### `Embedder` 类

```python
class Embedder:
    async def embed(self, text: str) -> list[float]
    async def embed_batch(self, texts: list[str]) -> list[list[float]]
```

- 使用 `AsyncOpenAI` 客户端，调用 `settings.embedding_model`（默认 `text-embedding-3-small`）
- `embed()` 单文本向量化，返回 1536 维浮点列表
- `embed_batch()` 批量向量化，一次 API 调用处理多条文本（减少网络往返）

### 单例模式

```python
_instance: Embedder | None = None

def get_embedder() -> Embedder:
    global _instance
    if _instance is None:
        _instance = Embedder()
    return _instance
```

全进程只实例化一个 `Embedder`，复用 `AsyncOpenAI` 的 HTTP 连接池。在路由层通过 `get_embedder()` 获取，避免重复创建。

### 向量化的内容

写入时（写入 ChromaDB）：
```python
embed_text = chunk.summary + " " + ". ".join(chunk.key_facts)
```

检索时（查询向量）：
```python
query_embedding = await embedder.embed(用户的当前消息)
```

两侧均使用同一个嵌入模型，保证语义空间一致。

---

## engine.py — 检索引擎

### `RetrievalEngine` 类

```python
class RetrievalEngine:
    def __init__(self, vector_store: VectorStore, embedder: Embedder)
    async def retrieve(self, query, tenant_id, end_user_id, top_n?, token_budget?) -> list[dict]
```

### `retrieve()` 三阶段流程

#### 阶段 1：向量搜索（粗筛）

```python
query_embedding = await self.embedder.embed(query)
candidates = self.vector_store.search(
    tenant_id=tenant_id,
    query_embedding=query_embedding,
    end_user_id=end_user_id,
    top_k=settings.retrieval_top_k,  # 默认 20
)
```

- 将用户当前消息向量化
- 在该用户的历史 Chunks 中做 ANN（近似最近邻）搜索，取最多 `top_k=20` 个候选

#### 阶段 2：相似度过滤（精筛）

```python
threshold = 1.0 - settings.min_similarity  # 默认 0.70（余弦距离上限）
filtered = [c for c in candidates if c["distance"] <= threshold]
selected = filtered[:top_n]  # 默认取前 5
```

- ChromaDB 返回的是**余弦距离**（越小越相似，0 = 完全相同）
- `min_similarity=0.30` 对应 `threshold=0.70`，过滤掉相关度低于 30% 的候选
- 再从过滤结果中取前 `top_n`（默认 5）个

#### 阶段 3：Token 预算控制

```python
result: list[dict] = []
used = 0
for item in selected:
    tokens = count_tokens(item["document"])
    if used + tokens > token_budget:  # 默认 2000 token
        break
    result.append(item)
    used += tokens
```

- 从最相关的 Chunk 开始累加 token 数
- 超出 `token_budget` 时截止，确保检索结果不超过 LLM 上下文限制
- **先相关、后截断**：最重要的内容先进，容量不够时自然丢弃低优先级片段

### 返回值

```python
[
    {
        "chunk_id": "...",
        "document":  "summary文本 + key_facts文本",
        "metadata":  {"tenant_id":..., "end_user_id":..., "session_id":...,
                      "level":1, "importance_score":1.5},
        "distance":  0.243,   # 余弦距离，越小越相关
    },
    ...
]
```

### importance_score 在检索中的作用

> **当前实现：** `importance_score` 存储在 ChromaDB metadata 中，但检索排序由向量相似度（distance）决定，`importance_score` 目前作为参考信息传递给 Assembler，尚未用于重排序。
>
> **扩展方向：** 可在 Phase 3 中实现 `score = (1 - distance) * importance_score` 的综合排序（L2 Chunk 因 `importance_score=2.0` 会被大幅提升）。

---

## 参数配置（.env）

```env
RETRIEVAL_TOP_K=20        # 向量搜索候选数（粗筛）
RETRIEVAL_TOP_N=5         # 相似度过滤后最终取的数量（精筛）
RETRIEVAL_TOKEN_BUDGET=2000   # 最终结果允许的最大 token 总量
MIN_SIMILARITY=0.30       # 余弦相似度最低门槛
```

调整建议：
- 增大 `TOP_K` + 降低 `MIN_SIMILARITY`：召回更多候选，适合会话历史丰富但问题泛化的场景
- 减小 `TOKEN_BUDGET`：为 LLM 留出更多空间给当前对话，适合模型上下文窗口较小的情况
- `TOP_N` 不建议超过 10，避免注入过多无关历史干扰 LLM

---

## 检索在整个请求中的时序

```
收到用户消息
    │
    ▼
embed(用户消息) → query_embedding
    │
    ▼
vector_store.search()  →  20个候选 Chunk
    │
    ▼
相似度过滤（distance <= 0.7）
    │
    ▼
取前5  →  token_budget 截断
    │
    ▼
retrieved_chunks  →  传给 assembler.assemble_context()
```
