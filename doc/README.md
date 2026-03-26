# AI Warehouse — 项目文档总览

本目录包含各模块的中文说明文档，帮助你快速吃透项目的每个部分。

---

## 项目是什么

AI Warehouse 是一个**多租户对话历史存储与检索服务**。它解决 LLM 应用最核心的痛点：

> LLM 的上下文窗口有限，无法记住超出窗口的历史对话。

通过两个核心机制突破这一限制：

1. **结构化压缩**：将历史对话批量压缩为摘要 + 关键事实，压缩比可达 5–40×
2. **语义检索**：每次对话前，用当前问题检索最相关的历史片段，注入 LLM 上下文

---

## 整体架构

```
                          ┌─────────────────────┐
客户端                    │      FastAPI          │
  └── POST /v1/chat ────► │   api/server.py      │
                          │   api/routes/*.py    │
                          └──────────┬───────────┘
                                     │
                    ┌────────────────┼────────────────────┐
                    │                │                    │
              鉴权 & 配额        业务主流程            后台压缩
            auth/middleware    (同步，毫秒级)       (异步，秒级)
            auth/quota              │                    │
                                    │                    │
                         ┌──────────┼──────────┐         │
                         │          │          │         │
                     retrieval  assembler   storage  pipeline
                     检索历史   组装上下文   读写存储  writeback
                         │          │          │         │
                         └──────────┼──────────┘         │
                                    │                    │
                              调用 LLM                compression
                         openai.chat.completions    压缩 → Chunk
                                    │
                              返回给客户端
```

---

## 一次完整对话的数据流（时序）

```
1. 客户端 POST /v1/chat {end_user_id, session_id?, message}
2. Bearer Token 验证 → 获取 Tenant 对象
3. 配额检查 + 计数
4. get_or_create_session（复用或新建会话）
5. 快照当前活跃轮次（get_recent_turns，用于上下文组装）
6. 写入用户消息到 SQLite（ConversationTurn）
7. embed(message) → 向量化当前消息
8. ChromaDB 搜索 → 过滤 → token 预算截断 → retrieved_chunks
9. assemble_context(retrieved_chunks, recent_turns) → messages
10. messages.append(当前用户消息)
11. OpenAI LLM API → reply
12. 写入 assistant 回复到 SQLite
13. 返回 {session_id, reply, usage} 给客户端
14. [后台] WritebackPipeline.maybe_compress()：
        → 检查阈值 → 压缩最旧的轮次 → 写回 SQLite + ChromaDB
        → [若 hierarchical] 检查 L2 阈值 → 合并 L1 → 写回
```

---

## 模块文档索引

| 模块目录 | 文档 | 核心职责 |
|---|---|---|
| `core/` | [core.md](core.md) | 配置、数据库、ORM 模型、异常定义 |
| `auth/` | [auth.md](auth.md) | API Key 鉴权、配额检查 |
| `storage/` | [storage.md](storage.md) | SQLite 元数据 + ChromaDB 向量存储 |
| `compression/` | [compression.md](compression.md) | 4 种压缩策略（standard/rolling/importance/hierarchical） |
| `retrieval/` | [retrieval.md](retrieval.md) | 文本向量化 + 语义检索引擎 |
| `assembler/` | [assembler.md](assembler.md) | 组装 LLM messages（历史记忆 + 近期轮次） |
| `pipeline/` | [pipeline.md](pipeline.md) | 异步写回管道（触发压缩、持久化 Chunk） |
| `api/` | [api.md](api.md) | HTTP 接口层（chat、memory、keys、admin） |

---

## 核心数据模型关系

```
Tenant
  ├── ApiKey (N)         鉴权凭证（只存哈希）
  ├── Quota (1)          配额配置
  ├── UsageDaily (N)     每日用量记录
  └── Session (N)        用户会话
        ├── ConversationTurn (N)   原始对话轮次（is_compressed 标志）
        └── Chunk (N)              压缩块（level=1/2, importance_score）
```

**Chunk 的对应向量在 ChromaDB 中**，通过 `chunk_id`（UUID）与 SQLite 关联。

---

## 关键设计决策

### 1. 两套存储并行

SQLite 存结构化元数据（方便查询/删除），ChromaDB 存向量（方便语义搜索）。通过 `chunk_id` 保持一致性。

### 2. 压缩不阻塞对话

所有压缩在 FastAPI BackgroundTasks 中异步执行，对话响应延迟不受影响。

### 3. 活跃窗口保护

最近 `LIVE_CONTEXT_TURNS`（默认 6）轮永远不压缩，保证 LLM 始终看到最新的完整上下文。

### 4. 多级压缩（hierarchical）

```
原始轮次 → L1 Chunk（局部摘要）× N → L2 Chunk（全局摘要）
```

L2 Chunk 因 `importance_score=2.0` 在检索中优先返回，代表整个会话的核心记忆。

### 5. 租户完全隔离

ChromaDB 层：每租户独立 Collection（`tenant_{id}`），查询再按 `end_user_id` 过滤。  
SQLite 层：所有查询都带 `tenant_id` 条件，ORM 层面无租户混用可能。

---

## 快速阅读路线

**如果你想了解系统如何处理一次对话：**  
→ [api.md](api.md) 的 `POST /v1/chat` 10 步流程

**如果你想了解压缩是如何工作的：**  
→ [compression.md](compression.md) 四种策略 + [pipeline.md](pipeline.md) 触发逻辑

**如果你想了解历史记忆是如何被检索并注入 LLM 的：**  
→ [retrieval.md](retrieval.md) + [assembler.md](assembler.md)

**如果你想了解数据如何存储和隔离：**  
→ [storage.md](storage.md) + [core.md](core.md) models 部分

**如果你想了解鉴权和多租户安全机制：**  
→ [auth.md](auth.md)

---

## 配置速查

所有配置通过 `.env` 文件设置，参考 `.env.example`。完整说明见 [core.md](core.md) 的配置项表格。

最关键的几个：

```env
OPENAI_API_KEY=sk-...
COMPRESSION_STRATEGY=standard     # 压缩算法选择
LIVE_CONTEXT_TURNS=6              # 活跃窗口大小
ADMIN_SECRET=your-secret-here     # 生产必须修改！
```
