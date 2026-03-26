# API 层（api）

## 概述

`api/` 是整个项目对外暴露的 HTTP 接口层，基于 **FastAPI** 构建。所有业务逻辑都在其他模块中实现，API 层只负责：请求解析、鉴权依赖注入、调用业务逻辑、返回响应。

**文件结构：**

```
api/
├── server.py              FastAPI 应用工厂 + 全局配置
└── routes/
    ├── chat.py            POST /v1/chat（核心对话接口）
    ├── memory.py          GET/DELETE /v1/users/.../sessions/...（记忆管理）
    ├── keys.py            GET/POST/DELETE /v1/keys（API Key 管理）
    └── admin.py           /admin/...（运营管理，需要 admin secret）
```

---

## server.py — 应用工厂

### `create_app() -> FastAPI`

工厂函数模式，方便测试时创建独立 app 实例。

#### Lifespan 钩子

```python
@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()    # 启动时建表（不存在才建）
    yield
    ...                # 关闭时清理（当前无需操作）
```

#### 全局异常处理

```python
@app.exception_handler(QuotaExceededError)
async def _quota_handler(request, exc):
    return JSONResponse(status_code=429, content={
        "error": "quota_exceeded",
        "message": str(exc),
        "reset_at": exc.reset_at,   # 告知客户端何时可以重试
    })
```

`QuotaExceededError` 在任意模块抛出时，自动转换为标准 429 响应。

#### 路由挂载

| 路由前缀 | 模块 | 标签 |
|---|---|---|
| `/v1` | chat.py | Chat |
| `/v1` | memory.py | Memory |
| `/v1` | keys.py | API Keys |
| 无前缀 | admin.py | Admin |

#### 健康检查

```
GET /health → {"status": "ok", "version": "0.1.0"}
```

无需鉴权，用于负载均衡和监控系统探活。

---

## routes/chat.py — 核心对话接口

### `POST /v1/chat`

这是整个系统最核心、最复杂的接口，完整串联了所有模块。

**请求体：**

```json
{
  "end_user_id": "user_123",          // 您系统里的用户唯一标识
  "session_id": "xxx-yyy-zzz",        // 可选，不传则新建会话
  "message": "帮我规划一次东京旅行",
  "options": {
    "retrieval_top_n": 5,            // 检索返回的 Chunk 数量
    "token_budget": 2000,            // 检索内容的 token 上限
    "include_debug": false,          // 是否在响应中附带调试信息
    "system_prompt": ""              // 自定义系统提示（可选）
  }
}
```

**响应体：**

```json
{
  "session_id": "xxx-yyy-zzz",
  "reply": "好的，东京旅行推荐...",
  "usage": {
    "prompt_tokens": 1523,
    "completion_tokens": 342,
    "retrieved_chunks_count": 3
  },
  "debug": null    // include_debug=true 时包含检索细节
}
```

**10 步处理流程：**

```
1. 配额检查（check_and_increment_api_calls）
        ↓
2. get_or_create_session（会话管理）
        ↓
3. 快照当前活跃轮次（get_recent_turns，在保存新消息之前）
        ↓
4. 持久化用户消息（add_turn + increment_session_turns）
        ↓
5. 检索相关历史（RetrievalEngine.retrieve）
        ↓
6. 组装 LLM 输入（assemble_context + append 当前消息）
        ↓
7. 调用 LLM（AsyncOpenAI.chat.completions.create）
        ↓
8. 持久化 assistant 回复（add_turn + increment_session_turns）
        ↓
9. 触发后台压缩（background_tasks.add_task）
        ↓
10. 构建并返回 ChatResponse
```

**为什么 Step 3 在 Step 4 之前：**  
先快照再保存，确保"近期轮次"中不包含本次的用户消息（否则 LLM 会收到重复的当前消息）。

**Step 9 后台压缩：**

```python
background_tasks.add_task(
    _compress_background,
    session_id=..., tenant_id=..., end_user_id=...
)
```

FastAPI 的 `BackgroundTasks` 在响应发送后异步执行，不阻塞用户。

---

## routes/memory.py — 记忆管理接口

### `GET /v1/users/{end_user_id}/sessions`

列出某用户的所有会话，按最近更新时间倒序：

```json
[
  {
    "session_id": "...",
    "title": null,
    "total_turns": 42,
    "created_at": "2026-01-01T00:00:00",
    "updated_at": "2026-03-23T10:30:00"
  }
]
```

### `GET /v1/users/{end_user_id}/sessions/{session_id}/memory`

查看某会话的所有已压缩 Chunk，返回压缩比统计：

```json
{
  "session_id": "...",
  "total_turns": 42,
  "compressed_chunks": 4,
  "compression_ratio": 8.5,    // raw_tokens / compressed_tokens
  "chunks": [
    {
      "chunk_id": "...",
      "summary": "用户讨论了...",
      "key_facts": ["用户是工程师", "偏好 Python"],
      "entities": {"people": [], "technology": ["Python", "FastAPI"]},
      "raw_tokens": 1200,
      "compressed_tokens": 145,
      "created_at": "..."
    }
  ]
}
```

### `DELETE /v1/users/{end_user_id}/sessions/{session_id}/memory`

删除单个会话的记忆（Chunk + 原始轮次），**不删除 Session 记录本身**：

1. `VectorStore.delete_by_session()` — 删除 ChromaDB 向量
2. `MetadataStore.delete_session_data()` — 删除 SQLite ConversationTurn + Chunk

### `DELETE /v1/users/{end_user_id}`

GDPR 完全删除某用户的所有数据（所有会话、轮次、Chunk、向量）：

1. `VectorStore.delete_by_user()` — 先删 ChromaDB
2. `MetadataStore.delete_user_data()` — 再删 SQLite

先删向量后删关系数据，避免出现"向量存在但元数据已删"的孤儿数据。

---

## routes/keys.py — API Key 管理接口

所有接口需要租户自己的 Bearer Token 鉴权（只能管理自己的 Key）。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/v1/keys` | 列出所有有效 Key（不返回明文） |
| `POST` | `/v1/keys` | 创建新 Key，**明文仅此一次返回** |
| `DELETE` | `/v1/keys/{key_id}` | 软禁用指定 Key（`is_active=False`） |

`POST /v1/keys` 响应：

```json
{
  "key_id": "...",
  "raw_key": "aiw_1a2b3c4d_f93a8b7c...",    ← 请立即保存，此后不可查
  "name": "production-key",
  "message": "Store this key securely — it will NOT be shown again."
}
```

---

## routes/admin.py — 运营管理接口

**鉴权方式不同**：使用 `X-Admin-Secret` 请求头，值为 `settings.admin_secret`（生产必须修改 `ADMIN_SECRET` 环境变量）。

```python
def _verify_admin(x_admin_secret: str = Header(...)) -> None:
    if x_admin_secret != settings.admin_secret:
        raise HTTPException(status_code=403, detail="Invalid admin secret")
```

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/admin/tenants` | 创建租户 + 自动生成第一个 API Key |
| `GET` | `/admin/tenants` | 列出所有租户（含状态） |
| `PATCH` | `/admin/tenants/{tenant_id}/quota` | 调整租户配额（三个字段均可选） |
| `GET` | `/admin/stats` | 今日全平台用量统计 |

`POST /admin/tenants` 响应：

```json
{
  "tenant_id": "...",
  "name": "Acme Corp",
  "email": "admin@acme.com",
  "plan": "pro",
  "api_key": "aiw_xxxxxxxx_...",    ← 第一个 Key，仅此展示
  "warning": "Store the api_key securely — it will NOT be shown again."
}
```

`GET /admin/stats` 响应（按今日统计）：

```json
{
  "date": "2026-03-23",
  "tenants_active_today": 12,
  "total_api_calls": 3450,
  "total_compression_calls": 287
}
```

---

## 接口安全设计总结

| 接口组 | 鉴权方式 | 权限范围 |
|---|---|---|
| `/v1/chat`, `/v1/users/...`, `/v1/keys` | Bearer Token（API Key） | 仅限本租户数据 |
| `/admin/...` | `X-Admin-Secret` 请求头 | 全平台管理权限 |
| `GET /health` | 无鉴权 | 公开，仅返回状态 |

---

## 接口文档

服务启动后访问：
- `http://localhost:8000/docs` — Swagger UI（可交互测试）
- `http://localhost:8000/redoc` — ReDoc（适合阅读文档）
