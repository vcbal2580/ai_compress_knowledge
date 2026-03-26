# 核心模块（core）

## 概述

`core/` 是整个项目的地基，被所有其他模块依赖。它不依赖任何业务模块，只提供最基础的能力：配置、数据库连接、数据模型和异常类型。

**文件结构：**

| 文件 | 职责 |
|---|---|
| `core/config.py` | 全局配置项，从 `.env` 文件加载 |
| `core/database.py` | SQLAlchemy 异步引擎 + 会话工厂 + 初始化 |
| `core/models.py` | 所有 SQLAlchemy ORM 数据模型 |
| `core/exceptions.py` | 业务异常类型定义 |

---

## config.py — 全局配置

使用 `pydantic-settings` 的 `BaseSettings`，自动从 `.env` 文件读取环境变量。

```python
settings = Settings()  # 模块底部的单例，全项目 import 此对象
```

### 所有配置项

#### LLM 相关

| 变量 | 默认值 | 说明 |
|---|---|---|
| `OPENAI_API_KEY` | `""` | OpenAI API Key（必填） |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | 支持自定义兼容 API（如 Azure、本地模型） |
| `LLM_MODEL` | `gpt-4o-mini` | 用于对话和压缩的模型 |
| `EMBEDDING_MODEL` | `text-embedding-3-small` | 向量化模型 |
| `EMBEDDING_DIMENSIONS` | `1536` | 向量维度，需与模型匹配 |

#### 存储相关

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DB_URL` | `sqlite+aiosqlite:///./ai_warehouse.db` | SQLAlchemy 连接字符串，可换成 PostgreSQL |
| `CHROMA_PERSIST_DIR` | `./chroma_data` | ChromaDB 数据持久化目录 |

#### 压缩相关

| 变量 | 默认值 | 说明 |
|---|---|---|
| `COMPRESSION_STRATEGY` | `standard` | 压缩策略选择 |
| `COMPRESSION_TRIGGER_TURNS` | `8` | 未压缩轮次达到此数触发压缩 |
| `COMPRESSION_TRIGGER_TOKENS` | `3000` | 未压缩 token 总量达到此数触发压缩 |
| `LIVE_CONTEXT_TURNS` | `6` | 保留不压缩的最近轮次数（活跃窗口） |
| `L2_TRIGGER_CHUNKS` | `5` | hierarchical 策略专用，L1 Chunk 积累多少个触发 L2 合并 |

#### 检索相关

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RETRIEVAL_TOP_K` | `20` | 向量搜索初始候选数 |
| `RETRIEVAL_TOP_N` | `5` | 经过相似度过滤后最终返回的 Chunk 数 |
| `RETRIEVAL_TOKEN_BUDGET` | `2000` | 检索结果总 token 上限 |
| `MIN_SIMILARITY` | `0.30` | 余弦相似度最低门槛（低于此阈值的结果丢弃） |

#### API 相关

| 变量 | 默认值 | 说明 |
|---|---|---|
| `API_HOST` | `0.0.0.0` | FastAPI 监听地址 |
| `API_PORT` | `8000` | FastAPI 监听端口 |
| `ADMIN_SECRET` | `changeme-admin-secret` | Admin 接口的鉴权密钥（生产必须修改） |

---

## database.py — 数据库连接

### 关键组件

```python
engine = create_async_engine(
    settings.db_url,
    echo=False,
    connect_args={"check_same_thread": False} if "sqlite" in settings.db_url else {},
)
```

- 使用 SQLAlchemy 异步引擎，`echo=False` 不打印 SQL（调试时可改为 `True`）
- SQLite 需要 `check_same_thread=False` 以支持多协程访问
- 切换到 PostgreSQL 只需修改 `DB_URL`，无需改代码

```python
async_session_factory = async_sessionmaker(
    engine,
    expire_on_commit=False,   # 提交后对象属性不过期，避免重新查询
    class_=AsyncSession,
)
```

### `get_db()` — FastAPI 依赖注入

```python
async def get_db():
    async with async_session_factory() as session:
        yield session
```

所有路由通过 `Depends(get_db)` 获取数据库会话，每次请求独立一个会话，请求结束自动关闭。

### `init_db()` — 启动时建表

```python
async def init_db() -> None:
    from . import models  # 确保所有模型已注册到 Base.metadata
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
```

在 FastAPI 的 `lifespan` 启动钩子里调用，首次运行自动建表，已存在的表不重建。

---

## models.py — 数据模型

所有模型继承自 `database.Base`（SQLAlchemy `DeclarativeBase`）。

### `_uuid()` 工具函数

```python
def _uuid() -> str:
    return str(uuid.uuid4())
```

全项目所有主键（`*_id` 字段）均使用 UUID4 字符串，避免整数自增 ID 在分布式/多租户场景暴露信息。

---

### 数据模型一览

#### `Tenant` — 租户

| 字段 | 类型 | 说明 |
|---|---|---|
| `tenant_id` | str(UUID) | 主键 |
| `name` | str | 租户名称 |
| `email` | str(唯一) | 联系邮箱 |
| `plan` | str | 套餐类型（`free` / `pro` 等） |
| `is_active` | bool | 是否有效（软删除标志） |
| `created_at` | datetime | 创建时间 |

#### `ApiKey` — API 密钥

| 字段 | 类型 | 说明 |
|---|---|---|
| `key_id` | str(UUID) | 主键 |
| `tenant_id` | str(FK → tenants) | 所属租户 |
| `key_hash` | str(SHA-256, 唯一) | 哈希后的密钥，**明文永不存储** |
| `name` | str | 可选备注名 |
| `permissions` | JSON | 权限列表（默认 `["read","write"]`） |
| `is_active` | bool | 是否有效 |
| `last_used_at` | datetime | 最后使用时间 |

#### `Quota` — 配额

| 字段 | 类型 | 说明 |
|---|---|---|
| `tenant_id` | str(FK, 主键) | 与 Tenant 1:1 |
| `max_sessions_per_user` | int | 每用户最大会话数（默认 50） |
| `max_chunks_stored` | int | 最大存储 Chunk 数（默认 100,000） |
| `max_api_calls_per_day` | int | 每日 API 调用上限（默认 1,000） |
| `max_compression_per_day` | int | 每日压缩次数上限（默认 500） |

#### `Session` — 会话

| 字段 | 类型 | 说明 |
|---|---|---|
| `session_id` | str(UUID) | 主键 |
| `tenant_id` | str(FK → tenants) | 所属租户 |
| `end_user_id` | str | 您系统里的用户 ID（租户自定义） |
| `title` | str? | 可选标题 |
| `total_turns` | int | 累计对话轮次数 |
| `created_at` / `updated_at` | datetime | 时间戳 |

#### `ConversationTurn` — 对话轮次

| 字段 | 类型 | 说明 |
|---|---|---|
| `turn_id` | str(UUID) | 主键 |
| `session_id` | str(FK → sessions) | 所属会话 |
| `tenant_id` | str | 冗余存储（查询优化） |
| `end_user_id` | str | 冗余存储（查询优化） |
| `role` | str | `"user"` 或 `"assistant"` |
| `content` | Text | 消息内容 |
| `token_count` | int | 预先计算的 token 数 |
| `turn_index` | int | 会话内的顺序编号 |
| `is_compressed` | bool | 是否已被压缩（压缩后退出活跃窗口） |

#### `Chunk` — 压缩块

| 字段 | 类型 | 说明 |
|---|---|---|
| `chunk_id` | str(UUID) | 主键（同时作为 ChromaDB 的文档 ID） |
| `tenant_id` / `end_user_id` / `session_id` | str | 多租户隔离用 |
| `level` | int | 1 = L1局部摘要，2 = L2全局摘要 |
| `summary` | Text | 摘要正文 |
| `key_facts` | JSON(list) | 关键事实列表 |
| `entities` | JSON(dict) | 实体字典（人物/地点/技术/概念等） |
| `raw_tokens` | int | 压缩前原始 token 数 |
| `compressed_tokens` | int | 压缩后 token 数 |
| `importance_score` | float | 重要性分数（检索排序用，越高越优先） |

#### `UsageDaily` — 每日用量记录

| 字段 | 类型 | 说明 |
|---|---|---|
| `tenant_id` + `stat_date` | 联合唯一约束 | 每租户每天一条记录 |
| `api_calls` | int | 当日 API 调用次数 |
| `compression_calls` | int | 当日压缩次数 |

---

## exceptions.py — 业务异常

```python
AIWarehouseError          # 所有异常的基类
├── UnauthorizedError     # API Key 无效或缺失 → HTTP 401
├── QuotaExceededError    # 配额超限 → HTTP 429（附带 reset_at 时间）
├── NotFoundError         # 资源不存在 → HTTP 404
└── CompressionError      # 压缩流程出错 → HTTP 500
```

`QuotaExceededError` 额外携带 `reset_at: str`（ISO 日期字符串），在 HTTP 429 响应中告知客户端何时配额重置。

---

## 数据库关系图

```
Tenant (1)
  ├── ApiKey (N)         每个租户可有多个 API Key
  ├── Quota (1)          每个租户一份配额设置
  ├── Session (N)        租户下的所有会话
  │     ├── ConversationTurn (N)   每条消息
  │     └── Chunk (N)              每个压缩块
  └── UsageDaily (N)     每天一条用量记录
```
