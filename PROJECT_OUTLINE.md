# AI 历史上下文仓库系统（AI Warehouse）

## 项目概述

本项目旨在解决大语言模型（LLM）上下文窗口有限的核心痛点，通过**结构化压缩**与**自适应检索**两大机制，实现海量历史对话上下文的高效存储与精准召回，使 AI 能够在超长会话中保持连贯的记忆与知识积累。

系统以**多用户 SaaS 服务**形态对外提供 API，每个接入用户（租户）拥有完全隔离的历史上下文仓库。第三方应用（聊天机器人、AI 助手、业务系统等）通过 API Key 接入，即可为其终端用户提供具备超长记忆能力的对话体验，无需自行维护存储与检索基础设施。

---

## 核心目标

1. **大幅提升有效上下文长度**：通过结构化压缩，将历史对话从原始 token 量压缩至 1/10 乃至 1/50，使有限的上下文窗口能承载更长的对话历史。
2. **自适应历史知识召回**：根据当前输入语义，自动从历史知识库中检索最相关的片段，动态注入当前上下文。
3. **知识持久化与增量更新**：历史知识库可跨会话持久存储，并随每次新对话增量更新，形成累积的长期记忆。
4. **多用户隔离服务**：支持多个租户（Tenant）并发接入，每个租户下可管理多个终端用户（End User），数据严格隔离，互不干扰。
5. **配额与计量管理**：按租户/用户维度统计存储量、检索次数、压缩调用次数，支持差异化套餐与用量限制。

---

## 系统架构

### 整体分层架构

```
┌──────────────────────────────────────────────────────────────────┐
│                      外部接入层（客户端）                          │
│   第三方 App / Bot / 业务系统  通过 HTTPS + API Key 接入            │
└────────────────────────────┬─────────────────────────────────────┘
                             │
                             ▼
┌──────────────────────────────────────────────────────────────────┐
│                    API 网关 / 认证鉴权层                           │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐   │
│  │  API Key 验证 │  │  JWT 会话令牌 │  │  限流 / 配额熔断器   │   │
│  └──────────────┘  └──────────────┘  └──────────────────────┘   │
└────────────────────────────┬─────────────────────────────────────┘
                             │  tenant_id + end_user_id 注入
                             ▼
┌──────────────────────────────────────────────────────────────────┐
│                       核心业务服务层                               │
│                                                                  │
│  ┌────────────────────┐        ┌────────────────────────────┐   │
│  │   用户输入接收器     │        │     自适应检索引擎          │   │
│  │  (Chat Receiver)   │───────►│  (Adaptive Retrieval)      │   │
│  └────────────────────┘        │  ·语义编码 ·ANN检索         │   │
│            │                   │  ·元数据过滤 ·重排序         │   │
│            │                   └──────────┬─────────────────┘   │
│            │                              │ 召回片段               │
│            ▼                              ▼                      │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │                上下文组装器 (Context Assembler)           │    │
│  │  [系统提示] + [召回历史] + [当前会话窗口] + [用户输入]    │    │
│  └──────────────────────────┬──────────────────────────────┘    │
│                             │                                    │
│                             ▼                                    │
│                      ┌─────────────┐                            │
│                      │   LLM API   │                            │
│                      └──────┬──────┘                            │
│                             │                                    │
│                             ▼                                    │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │             压缩写回管道 (Write-back Pipeline)            │    │
│  │        异步结构化压缩 → 向量化 → 写入历史知识仓库          │    │
│  └─────────────────────────────────────────────────────────┘    │
└──────────────────────────────────────────────────────────────────┘
                             │
                             ▼
┌──────────────────────────────────────────────────────────────────┐
│                    多租户存储层（数据严格隔离）                     │
│                                                                  │
│  ┌─────────────────────┐    ┌──────────────────────────────┐    │
│  │  向量数据库           │    │  关系型元数据库               │    │
│  │  (Qdrant/ChromaDB)  │    │  (PostgreSQL/SQLite)         │    │
│  │  · 按 tenant_id     │    │  · users / tenants 表        │    │
│  │    命名空间隔离       │    │  · sessions / chunks 表      │    │
│  │  · 按 user_id 过滤  │    │  · 行级租户隔离（RLS）         │    │
│  └─────────────────────┘    └──────────────────────────────┘    │
│                                                                  │
│  ┌─────────────────────┐    ┌──────────────────────────────┐    │
│  │  原文归档存储         │    │  计量 / 配额存储              │    │
│  │  (本地FS / S3)       │    │  (Redis / TimescaleDB)       │    │
│  │  · 按 tenant/user   │    │  · 实时用量计数               │    │
│  │    目录结构隔离       │    │  · 套餐限额校验               │    │
│  └─────────────────────┘    └──────────────────────────────┘    │
└──────────────────────────────────────────────────────────────────┘
```

### 多租户数据模型

```
Tenant（租户/接入方）
  └── End User（终端用户，由租户业务系统管理）
        └── Session（会话，一个用户可有多个会话）
              └── Chunk（压缩片段，挂载在会话下）
```

- **Tenant**：调用本服务 API 的接入方（如某公司/产品），持有 API Key，有独立配额。
- **End User**：租户系统中的具体用户，用租户内唯一的 `end_user_id` 标识，无需在本服务注册账号。
- **Session**：一次对话会话，属于某个 End User。
- **Chunk**：压缩后的历史片段，属于某个 Session。

---

## 模块详细设计

### 模块零：用户与租户管理（Multi-tenant & Auth）

**目标**：提供安全的多租户接入机制，支持 API Key 管理、终端用户隔离、配额控制。

#### 0.1 身份体系

| 角色 | 标识 | 说明 |
|------|------|------|
| 系统管理员 | 后台账号 | 管理所有租户，查看全局用量 |
| 租户（Tenant） | `tenant_id` + `api_key` | 第三方接入方，调用 API，有独立配额 |
| 终端用户（End User） | `end_user_id`（由租户传入） | 租户业务系统的真实用户，无需在本服务注册 |

#### 0.2 API Key 机制

- 每个租户可创建多个 API Key（支持轮换）
- API Key 格式：`aiw_<tenant_prefix>_<random_32bytes_hex>`
- Key 存储：SHA-256 哈希后存库，明文仅创建时返回一次
- Key 支持设置：过期时间、IP 白名单、权限范围（read / write / admin）

#### 0.3 请求鉴权流程

```
请求到达
   │
   ├─► 提取 Header: Authorization: Bearer aiw_xxx...
   │
   ├─► SHA-256(api_key) → 查询数据库匹配 tenant
   │
   ├─► 校验：Key是否有效 / 是否过期 / IP是否在白名单
   │
   ├─► 校验配额：当前月用量是否超限
   │
   └─► 注入 tenant_id + end_user_id 到请求上下文，放行
```

#### 0.4 配额与套餐设计

| 配额维度 | 说明 |
|----------|------|
| `max_end_users` | 租户最多管理的终端用户数 |
| `max_sessions_per_user` | 每个终端用户最多会话数 |
| `max_chunks_stored` | 租户总存储 chunk 数上限 |
| `max_api_calls_per_day` | 每日 API 调用次数上限 |
| `max_compression_calls_per_day` | 每日压缩 LLM 调用次数（成本敏感） |
| `max_retrieval_tokens_per_call` | 单次检索最大返回 token 数 |

#### 0.5 数据库 Schema（租户与用户）

```sql
CREATE TABLE tenants (
    tenant_id       TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    email           TEXT UNIQUE NOT NULL,
    plan            TEXT DEFAULT 'free',     -- free / pro / enterprise
    created_at      DATETIME,
    is_active       BOOLEAN DEFAULT TRUE
);

CREATE TABLE api_keys (
    key_id          TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(tenant_id),
    key_hash        TEXT NOT NULL UNIQUE,    -- SHA-256 of raw key
    name            TEXT,                   -- 备注名，如 "production-key"
    permissions     JSON,                   -- ["read", "write"]
    ip_whitelist    JSON,                   -- [] 表示不限
    expires_at      DATETIME,               -- NULL 表示永不过期
    created_at      DATETIME,
    last_used_at    DATETIME,
    is_active       BOOLEAN DEFAULT TRUE
);

CREATE TABLE quotas (
    tenant_id               TEXT PRIMARY KEY REFERENCES tenants(tenant_id),
    max_end_users           INTEGER DEFAULT 100,
    max_sessions_per_user   INTEGER DEFAULT 50,
    max_chunks_stored       INTEGER DEFAULT 100000,
    max_api_calls_per_day   INTEGER DEFAULT 1000,
    max_compression_per_day INTEGER DEFAULT 500
);

CREATE TABLE usage_stats (
    stat_id         TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    end_user_id     TEXT,
    stat_date       DATE NOT NULL,
    api_calls       INTEGER DEFAULT 0,
    compression_calls INTEGER DEFAULT 0,
    retrieval_calls INTEGER DEFAULT 0,
    tokens_processed INTEGER DEFAULT 0
);
```

---

### 模块一：结构化压缩引擎（Compression Engine）

**目标**：将原始对话历史压缩为结构化的紧凑表示，最大化信息密度。

#### 1.1 压缩策略层级

| 层级 | 名称 | 输入 | 输出 | 压缩比 |
|------|------|------|------|--------|
| L0 | 原始片段 | 原始对话轮次 | 原文存储 | 1:1 |
| L1 | 摘要块 | 3~10 轮对话 | 结构化摘要 | ~1:5 |
| L2 | 主题摘要 | N 个 L1 摘要 | 主题级摘要 | ~1:10 |
| L3 | 会话摘要 | 整段会话 | 单段核心摘要 | ~1:50 |

#### 1.2 结构化压缩输出格式

```json
{
  "chunk_id": "uuid",
  "tenant_id": "string",
  "end_user_id": "string",
  "session_id": "string",
  "timestamp": "ISO8601",
  "level": 1,
  "summary": "本段对话讨论了用户关于 Python 异步编程的问题，重点涉及 asyncio 的事件循环机制",
  "key_facts": [
    "用户项目使用 Python 3.11",
    "目标场景：高并发 IO 密集型任务",
    "已确认采用 asyncio + aiohttp 方案"
  ],
  "entities": {
    "technology": ["Python", "asyncio", "aiohttp"],
    "concepts": ["事件循环", "协程", "并发"],
    "decisions": ["采用异步方案"]
  },
  "raw_token_count": 2400,
  "compressed_token_count": 180,
  "embedding": [0.12, -0.34, ...],
  "parent_chunk_id": null,
  "child_chunk_ids": ["uuid-1", "uuid-2"]
}
```

#### 1.3 压缩流程

```
原始对话
    │
    ├─► 滑动窗口分块（按轮次/token 数）
    │
    ├─► LLM 提取结构化摘要（key_facts + entities + summary）
    │
    ├─► Embedding 向量化（sentence-transformers / OpenAI text-embedding）
    │
    └─► 写入向量数据库 + 元数据库
```

---

### 模块二：历史知识仓库（AI Warehouse / Storage Layer）

**目标**：持久化存储压缩后的历史片段，支持语义检索与元数据过滤。

#### 2.1 存储组件

| 组件 | 技术选型 | 用途 |
|------|----------|------|
| 向量数据库 | ChromaDB / Qdrant / Milvus | 存储 embedding，支持 ANN 检索 |
| 元数据存储 | SQLite / PostgreSQL | 存储结构化字段，支持过滤查询 |
| 原文归档 | 本地文件 / S3 / MongoDB | 存储原始对话原文（可选按需加载） |
| 层级索引 | 树形结构（SQLite 自引用） | 维护 chunk 的层级压缩关系 |

#### 2.2 数据库 Schema（元数据）

```sql
CREATE TABLE sessions (
    session_id      TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(tenant_id),
    end_user_id     TEXT NOT NULL,       -- 租户侧的终端用户 ID
    title           TEXT,
    created_at      DATETIME,
    updated_at      DATETIME,
    total_turns     INTEGER DEFAULT 0,
    metadata        JSON
);
-- 复合索引，确保查询时强制租户隔离
CREATE INDEX idx_sessions_tenant_user ON sessions(tenant_id, end_user_id);

CREATE TABLE chunks (
    chunk_id        TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL REFERENCES tenants(tenant_id),
    end_user_id     TEXT NOT NULL,
    session_id      TEXT NOT NULL REFERENCES sessions(session_id),
    level           INTEGER NOT NULL,  -- 0=原文 1=块摘要 2=主题 3=会话
    summary         TEXT,
    key_facts       JSON,
    entities        JSON,
    raw_tokens      INTEGER,
    compressed_tokens INTEGER,
    created_at      DATETIME,
    parent_id       TEXT REFERENCES chunks(chunk_id),
    importance_score REAL DEFAULT 1.0
);
CREATE INDEX idx_chunks_tenant_user ON chunks(tenant_id, end_user_id);
CREATE INDEX idx_chunks_session ON chunks(session_id);
```

> **隔离策略**：所有查询必须携带 `tenant_id` 作为强制过滤条件。向量数据库中每个租户使用独立的 **Collection/Namespace**（如 Qdrant 的 Collection 命名为 `tenant_{tenant_id}`），杜绝跨租户数据泄漏。

---

### 模块三：自适应检索引擎（Adaptive Retrieval Engine）

**目标**：根据当前输入，从历史知识库中精准召回最相关的上下文片段。

#### 3.1 检索流程

```
当前用户输入 + tenant_id + end_user_id
      │
      ▼
  [查询向量化]  →  生成查询 embedding
      │
      ▼
  [候选召回]    →  ANN 检索 tenant 专属 Collection，召回 Top-K（K=20~50）
      │            强制 filter: tenant_id=xxx AND end_user_id=yyy
      ▼
  [元数据过滤]  →  按 session_id / 时间范围 / 重要性分数 过滤
      │
      ▼
  [交叉编码重排] →  Cross-Encoder 对查询+候选片段精排，Top-N（N=5~10）
      │
      ▼
  [层级扩展]    →  对高分片段，可选择性加载其父级摘要或子级原文
      │
      ▼
  [Token 预算控制] → 按优先级裁剪，保证召回内容不超过分配 token 预算
      │
      ▼
  输出：结构化召回上下文列表
```

#### 3.2 检索参数配置

```yaml
retrieval:
  top_k_candidates: 30        # 初始向量召回数量
  top_n_final: 8              # 重排后最终使用数量
  token_budget: 2000          # 分配给历史上下文的 token 预算
  min_similarity: 0.65        # 最低相似度阈值
  recency_weight: 0.2         # 时间新近度权重（0~1）
  importance_weight: 0.3      # 重要性分数权重
  semantic_weight: 0.5        # 语义相似度权重
  expand_to_parent: true      # 是否扩展到父级摘要
  level_preference: [1, 2, 3] # 优先使用的压缩层级（1=块摘要）
```

---

### 模块四：上下文组装器（Context Assembler）

**目标**：将召回的历史上下文与当前对话窗口按最优方式拼装，送入 LLM。

#### 4.1 上下文窗口分配策略

```
总上下文窗口 = 128K tokens（示例）
┌─────────────────────────────────────────┐
│ 系统提示 System Prompt       (2K固定)    │
├─────────────────────────────────────────┤
│ 召回历史摘要 Retrieved History  (4K动态) │
├─────────────────────────────────────────┤
│ 当前会话窗口 Live Context      (8K固定)  │
├─────────────────────────────────────────┤
│ 用户当前输入 User Input        (2K)     │
├─────────────────────────────────────────┤
│ 预留输出空间 Output Reserve    (4K)     │
└─────────────────────────────────────────┘
```

#### 4.2 组装模板

```
### 历史知识库摘要（自动检索）###
[RETRIEVED_HISTORY_START]
{recalled_chunk_1}: {summary} | 关键事实: {key_facts}
{recalled_chunk_2}: {summary} | 关键事实: {key_facts}
...
[RETRIEVED_HISTORY_END]

### 当前对话上下文 ###
{live_context_turns}

### 用户当前输入 ###
{user_input}
```

---

### 模块五：压缩写回管道（Write-back Pipeline）

**目标**：对每轮新对话异步处理，增量更新历史知识库。

#### 5.1 写回触发策略

| 触发条件 | 动作 |
|----------|------|
| 当前窗口对话满 N 轮（默认 5 轮）| 异步压缩最旧的 N 轮，写入 L1 仓库 |
| 会话结束 | 生成 L2/L3 会话级摘要，更新索引 |
| 重要信息检测（实体/决策/事实）| 立即提取，实时写入 key_facts 索引 |
| 定时任务 | 合并碎片化 L1 为 L2，维护层级结构 |

#### 5.2 写回流程

```
新对话轮次 → 缓冲区
      │
      ├─(满足触发条件)─► LLM 压缩调用（异步）
      │                        │
      │                        ▼
      │                   结构化压缩结果
      │                        │
      │            ┌───────────┴────────────┐
      │            ▼                        ▼
      │      向量化 embedding          写入元数据库
      │            │                        │
      │            ▼                        ▼
      │      写入向量数据库            更新层级索引
      │
      └─(会话结束)─► 触发 L2/L3 全局摘要生成
```

---

## 技术栈

### 核心依赖

| 模块 | 推荐技术 | 备选 |
|------|----------|------|
| 语言 | Python 3.11+ | - |
| LLM 调用 | LiteLLM（统一接口） | OpenAI SDK, Anthropic SDK |
| 向量数据库 | Qdrant（原生多集合，适合多租户） | ChromaDB（单机轻量）, Milvus |
| Embedding 模型 | `bge-m3`（中英文） | `text-embedding-3-small`, `nomic-embed` |
| 重排模型 | `bge-reranker-v2-m3` | `cross-encoder/ms-marco` |
| 元数据存储 | PostgreSQL + SQLAlchemy | SQLite（开发/单机） |
| 认证鉴权 | FastAPI + 自定义 API Key 中间件 | - |
| 限流熔断 | slowapi（Redis 后端） | - |
| 缓存 | Redis | - |
| 异步框架 | asyncio + aiohttp | - |
| 配置管理 | Pydantic Settings + YAML | - |
| API 服务 | FastAPI | Flask |
| 任务队列 | asyncio Queue（轻量）| Celery + Redis（高并发） |
| 计量存储 | Redis（实时计数）+ PostgreSQL（持久化）| TimescaleDB |

---

## 项目目录结构

```
ai_warehouse/
├── README.md
├── PROJECT_OUTLINE.md
├── pyproject.toml
├── .env.example                      # 环境变量模板
├── docker-compose.yml                # 本地开发环境（PG + Redis + Qdrant）
├── config/
│   ├── default.yaml                  # 默认配置
│   ├── retrieval.yaml                # 检索参数配置
│   └── quota_plans.yaml              # 套餐配额配置（free/pro/enterprise）
├── src/
│   └── ai_warehouse/
│       ├── __init__.py
│       ├── core/
│       │   ├── __init__.py
│       │   ├── models.py             # Pydantic 数据模型（Tenant, User, Chunk, Session）
│       │   ├── config.py             # 配置加载（Pydantic Settings）
│       │   └── exceptions.py         # 自定义异常（QuotaExceeded, Unauthorized 等）
│       ├── auth/
│       │   ├── __init__.py
│       │   ├── api_key.py            # API Key 生成、哈希、验证
│       │   ├── middleware.py         # FastAPI 鉴权中间件
│       │   └── quota.py              # 配额检查与用量计数
│       ├── tenant/
│       │   ├── __init__.py
│       │   ├── service.py            # 租户注册、管理、套餐变更
│       │   └── repository.py         # 租户数据访问层
│       ├── compression/
│       │   ├── __init__.py
│       │   ├── engine.py             # 结构化压缩引擎主逻辑
│       │   ├── chunker.py            # 滑动窗口分块
│       │   ├── prompts.py            # 压缩用 LLM 提示词模板
│       │   └── hierarchy.py          # 层级摘要生成（L1→L2→L3）
│       ├── storage/
│       │   ├── __init__.py
│       │   ├── vector_store.py       # 向量数据库适配器（多租户 Collection 管理）
│       │   ├── metadata_store.py     # PostgreSQL 元数据存储
│       │   └── archive.py            # 原文归档存储（本地 FS / S3）
│       ├── retrieval/
│       │   ├── __init__.py
│       │   ├── engine.py             # 自适应检索引擎（强制租户过滤）
│       │   ├── embedder.py           # 查询向量化
│       │   ├── reranker.py           # 交叉编码重排
│       │   └── budget.py             # Token 预算控制
│       ├── assembler/
│       │   ├── __init__.py
│       │   └── context.py            # 上下文组装器
│       ├── pipeline/
│       │   ├── __init__.py
│       │   ├── writeback.py          # 异步写回管道
│       │   └── scheduler.py          # 触发策略调度器
│       └── api/
│           ├── __init__.py
│           ├── server.py             # FastAPI 服务入口 + 中间件注册
│           ├── dependencies.py       # 公共依赖注入（当前租户、用量检查）
│           └── routes/
│               ├── chat.py           # 对话接口（需鉴权）
│               ├── memory.py         # 终端用户记忆管理接口（需鉴权）
│               ├── search.py         # 历史检索接口（需鉴权）
│               ├── keys.py           # API Key 管理接口（需鉴权）
│               ├── usage.py          # 用量查询接口（需鉴权）
│               └── admin/
│                   ├── tenants.py    # 管理员：租户管理
│                   ├── quota.py      # 管理员：配额调整
│                   └── stats.py      # 管理员：全局统计
├── migrations/                       # Alembic 数据库迁移脚本
├── tests/
│   ├── test_auth.py
│   ├── test_compression.py
│   ├── test_retrieval.py
│   ├── test_assembler.py
│   ├── test_pipeline.py
│   └── test_multi_tenant_isolation.py  # 重点：跨租户数据隔离测试
└── scripts/
    ├── benchmark.py                  # 压缩率/检索精度基准测试
    ├── seed_dev_data.py              # 开发环境测试数据初始化
    └── demo.py                       # 快速演示脚本
```

---

## 核心 API 接口设计

所有接口均需携带请求头 `Authorization: Bearer <api_key>`，服务端自动提取 `tenant_id`。

### 对话接口

```http
POST /v1/chat
Authorization: Bearer aiw_xxx...

{
  "end_user_id": "user_123",         // 租户侧的终端用户唯一标识
  "session_id": "string | null",     // null 时自动创建新会话
  "message": "用户输入内容",
  "options": {
    "retrieval_top_n": 5,
    "token_budget": 2000,
    "include_debug": false           // true 时返回召回片段详情
  }
}

Response 200:
{
  "session_id": "string",
  "reply": "AI 回复",
  "usage": {
    "prompt_tokens": 3200,
    "completion_tokens": 450,
    "retrieved_chunks_count": 5
  },
  "debug": {                         // 仅 include_debug=true 时返回
    "retrieved_chunks": [...]
  }
}

Response 429:  // 配额超限
{
  "error": "quota_exceeded",
  "message": "Daily API call limit reached",
  "reset_at": "2026-03-24T00:00:00Z"
}
```

### 终端用户记忆管理

```http
# 获取某终端用户的所有会话列表
GET  /v1/users/{end_user_id}/sessions

# 获取某会话的记忆概览（压缩片段摘要）
GET  /v1/users/{end_user_id}/sessions/{session_id}/memory

# 跨会话语义搜索（该用户的全部历史）
GET  /v1/users/{end_user_id}/memory/search?q=关键词&top_n=5

# 手动触发会话压缩整理
POST /v1/users/{end_user_id}/sessions/{session_id}/compact

# 删除某会话的全部记忆（不可逆，需二次确认 token）
DELETE /v1/users/{end_user_id}/sessions/{session_id}/memory

# 删除该用户的所有数据（GDPR 合规需求）
DELETE /v1/users/{end_user_id}
```

### API Key 管理（租户自助）

```http
# 查看所有 Key（仅返回 key_id + 名称 + 末四位，不返回明文）
GET    /v1/keys

# 创建新 Key（仅此时返回完整明文）
POST   /v1/keys
{ "name": "production", "permissions": ["read", "write"], "expires_at": null }

# 撤销 Key
DELETE /v1/keys/{key_id}
```

### 用量查询

```http
# 查询本租户用量概览（当日/当月）
GET /v1/usage?period=month

# 按终端用户查询用量明细
GET /v1/usage/users?period=day&date=2026-03-23
```

### 管理员接口（仅系统内网可访问）

```http
GET    /admin/tenants                      # 列出所有租户
POST   /admin/tenants                      # 创建租户
PATCH  /admin/tenants/{tenant_id}/quota    # 调整配额
GET    /admin/stats/overview               # 全局用量统计
POST   /admin/tenants/{tenant_id}/suspend  # 暂停租户
```

---

## 开发阶段规划

### Phase 1：多租户基础 + 核心存储（MVP）
- [ ] 数据模型定义（Tenant, ApiKey, EndUser, Session, Chunk）
- [ ] PostgreSQL 元数据存储 + Alembic 迁移脚本
- [ ] Qdrant 向量存储适配器（多租户 Collection 管理）
- [ ] API Key 生成、哈希存储、鉴权中间件
- [ ] 租户注册与管理 CRUD
- [ ] L1 压缩引擎（滑动窗口 + LLM 摘要）
- [ ] 基础写回管道

### Phase 2：自适应检索（强制租户隔离）
- [ ] Embedding 模块（bge-m3）
- [ ] ANN 向量检索（携带 tenant_id + end_user_id 过滤）
- [ ] 元数据过滤查询
- [ ] 重排模块（Cross-Encoder）
- [ ] Token 预算控制器

### Phase 3：完整对话 API
- [ ] 上下文组装器
- [ ] FastAPI 服务 + 依赖注入
- [ ] 对话 API（/v1/chat）
- [ ] 终端用户记忆管理 API
- [ ] 异步写回调度器

### Phase 4：配额计量与管控
- [ ] Redis 实时用量计数器
- [ ] 配额校验中间件（超限返回 429）
- [ ] slowapi 限流（每 IP / 每 Key 频率限制）
- [ ] 用量查询 API（/v1/usage）
- [ ] API Key 管理 API（/v1/keys）
- [ ] 管理员后台接口

### Phase 5：层级压缩与优化
- [ ] L2/L3 层级摘要生成
- [ ] 重要性评分机制
- [ ] 压缩率与召回质量基准测试
- [ ] 多租户隔离压力测试
- [ ] 配置调优

### Phase 6：生产化
- [ ] Docker Compose 一键本地部署
- [ ] 多 LLM 后端支持（LiteLLM 统一接口）
- [ ] GDPR 合规：用户数据删除接口
- [ ] 数据备份与恢复策略
- [ ] 结构化日志（JSON）+ Prometheus 指标
- [ ] API 文档（OpenAPI）自动生成

---

## 关键技术挑战与应对策略

| 挑战 | 应对策略 |
|------|----------|
| **跨租户数据隔离** | 向量库按 tenant_id 独立 Collection；SQL 查询强制 WHERE tenant_id=?；定期审计隔离测试 |
| **API Key 安全** | 仅存 SHA-256 哈希，明文一次性返回；支持 IP 白名单和过期时间；Key 泄露可立即撤销 |
| **配额恶意绕过** | Redis 原子计数（INCR + EXPIRE），防并发竞态；IP 级别限流 + Key 级别限流双层保护 |
| 压缩时信息丢失 | 分层存储（原文 + 摘要），按需加载原文；key_facts 强制保留关键信息 |
| 检索召回不准确 | 向量检索 + 关键词检索混合；Cross-Encoder 重排；元数据辅助过滤 |
| 压缩 LLM 调用成本 | 异步批量压缩；使用小模型（如 GPT-4o-mini）执行压缩任务；本地小模型可选 |
| 实时性要求 | 写回异步化，不阻塞主对话流程 |
| 中文语义理解 | 优先使用 bge-m3（中英文双语 embedding 质量最优） |
| 跨会话知识一致性 | 实体规范化（同一实体不同说法统一归并）；全局实体索引 |
| **GDPR 合规** | 提供用户数据完全删除接口，同步清理向量库、元数据库、原文归档 |
| **多租户并发性能** | 向量库 Collection 级别并发；数据库连接池；异步写回不阻塞检索 |

---

## 预期效果

- **上下文利用率提升**：原始 128K 窗口实际可承载等效 **500K~2M token** 的历史信息
- **相关历史召回精度**：Top-5 召回准确率目标 **>85%**
- **单次对话延迟增量**：检索+组装附加延迟 **<200ms**（本地向量库）
- **压缩成本**：每 1000 轮对话压缩调用成本 **<$0.10**（使用 GPT-4o-mini）
