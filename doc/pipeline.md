# 写回管道（pipeline）

## 概述

`pipeline/writeback.py` 是异步压缩任务的调度中心。每次对话完成后，它在**后台非阻塞地**检查是否需要压缩，并协调 `CompressionEngine`、`MetadataStore`、`VectorStore` 三者完成端到端的压缩存储流程。

之所以叫"写回（writeback）"，是因为它将 LLM 处理后的压缩结果"写回"持久化存储，类似 CPU 缓存的写回策略。

---

## 为什么需要异步后台任务

```
用户发消息 → LLM 回复 → 立即返回给用户
                  └── (后台) WritebackPipeline.maybe_compress()
```

压缩需要调用 LLM（几秒钟），若放在请求主流程中会严重增加响应延迟。通过 FastAPI 的 `BackgroundTasks` 在响应发出后异步执行，用户感知不到压缩的存在。

---

## 类结构

```python
class WritebackPipeline:
    def __init__(self, metadata, vector, compressor, embedder)

    # 主入口：检查是否需要压缩，执行 L1
    async def maybe_compress(session_id, tenant_id, end_user_id)

    # 检查是否需要 L2 合并（hierarchical 专用）
    async def maybe_merge_l2(session_id, tenant_id, end_user_id)

    # 辅助：获取最新的特定层级 Chunk
    async def _get_latest_chunk(session_id, tenant_id, level=1) -> Chunk | None

    # 辅助：写 Chunk 到 SQLite + ChromaDB
    async def _persist_chunk(chunk, tenant_id, end_user_id, session_id)
```

依赖注入：所有依赖（`MetadataStore`、`VectorStore`、`CompressionEngine`、`Embedder`）都通过构造函数传入，方便测试时 mock。

---

## `maybe_compress()` 详细流程

### 阶段 1：触发判断

```python
uncompressed = await self.metadata.get_uncompressed_turns(session_id)
total_tokens = sum(t.token_count for t in uncompressed)

should_compress = (
    len(uncompressed) >= settings.compression_trigger_turns  # 默认 8 轮
    or total_tokens >= settings.compression_trigger_tokens    # 默认 3000 token
)
```

**两个条件取 OR**：任意一个满足即触发。这样既能按轮次控制（短消息场景），也能按 token 控制（长消息场景）。

### 阶段 2：分离活跃窗口

```python
keep = settings.live_context_turns  # 默认 6
to_compress = uncompressed[: max(0, len(uncompressed) - keep)]
```

最近 `live_context_turns` 轮保留不压缩（活跃上下文），更早的轮次才是压缩对象。

```
所有未压缩轮次：[t1, t2, t3, t4, t5, t6, t7, t8, t9, t10]
                 ├── 压缩：[t1, t2, t3, t4]
                 └── 保留：[t5, t6, t7, t8, t9, t10]（最近 6 轮）
```

若 `to_compress` 少于 2 条，无法形成有意义的摘要，直接返回。

### 阶段 3：获取前置 Chunk（rolling 策略专用）

```python
previous_chunk = await self._get_latest_chunk(session_id, tenant_id, level=1)
```

通过 `get_session_chunks()` 获取所有 L1 Chunk，取最后一个（按创建时间）。对于 rolling 策略，这是"旧快照"；对于其他策略，此参数被忽略。

### 阶段 4：执行压缩

```python
chunk = await self.compressor.compress_turns(
    turns=to_compress,
    tenant_id=tenant_id,
    end_user_id=end_user_id,
    session_id=session_id,
    previous_chunk=previous_chunk,
)
```

根据当前配置的策略（`settings.compression_strategy`）自动分发。

### 阶段 5：持久化

```python
await self._persist_chunk(chunk, tenant_id, end_user_id, session_id)
```

见 `_persist_chunk()` 说明。

### 阶段 6：标记原始轮次为已压缩

```python
await self.metadata.mark_turns_compressed([t.turn_id for t in to_compress])
```

将被压缩的轮次标记为 `is_compressed=True`，使其退出"活跃窗口"，不再参与下次压缩决策。

### 阶段 7：尝试 L2 合并

```python
await self.maybe_merge_l2(session_id, tenant_id, end_user_id)
```

每次 L1 压缩完成后都尝试触发 L2 合并，内部自动 guard（非 hierarchical 策略直接返回）。

### 错误处理

```python
except Exception:
    logger.exception("Compression failed for session=%s; will retry next turn.", session_id)
```

压缩失败只记录日志，不抛异常，不影响用户对话。下一次对话触发新的 `maybe_compress()` 时会自然重试（因为轮次未被标记为已压缩）。

---

## `maybe_merge_l2()` 详细流程

```python
if settings.compression_strategy != "hierarchical":
    return  # 非 hierarchical 策略，直接不执行
```

```python
all_chunks = await self.metadata.get_session_chunks(session_id, tenant_id)
l1_only = [c for c in all_chunks if c.level == 1]

if len(l1_only) < settings.l2_trigger_chunks:  # 默认 5
    return
```

当 L1 Chunk 数量达到阈值后：

1. 调用 `compressor.merge_l1_to_l2(l1_chunks=l1_only, ...)` 生成 L2 Chunk
2. `_persist_chunk()` 写入 SQLite + ChromaDB（L2 Chunk 的 `level=2`, `importance_score=2.0`）

> **注意：** L2 合并后，L1 Chunk 并不删除。L2 作为全局摘要补充存在，检索时因 `importance_score=2.0` 优先返回，L1 仍可用于细粒度查询。

---

## `_persist_chunk()` — 双写逻辑

```python
async def _persist_chunk(self, chunk, tenant_id, end_user_id, session_id):
    # 1. 写 SQLite
    await self.metadata.add_chunk(chunk)

    # 2. 构建嵌入文本（summary + key_facts 拼接）
    embed_text = chunk.summary
    if chunk.key_facts:
        embed_text += " " + ". ".join(chunk.key_facts)

    # 3. 向量化
    embedding = await self.embedder.embed(embed_text)

    # 4. 写 ChromaDB（包含 level 和 importance_score 为 metadata）
    self.vector.upsert_chunk(
        tenant_id=tenant_id,
        chunk_id=chunk.chunk_id,
        embedding=embedding,
        document=embed_text,
        metadata={
            "tenant_id": tenant_id,
            "end_user_id": end_user_id,
            "session_id": session_id,
            "level": chunk.level,
            "importance_score": chunk.importance_score,
        },
    )
```

L1 和 L2 的写入路径完全相同，差异只在 Chunk 对象的 `level` 和 `importance_score` 字段。

---

## 各策略下 writeback 的行为对比

| 策略 | previous_chunk 有效 | L2 合并 | 特殊说明 |
|---|---|---|---|
| `standard` | 否（忽略） | 否 | 每批独立压缩 |
| `rolling` | **是** | 否 | 取最新 L1 Chunk 作为旧快照传入引擎 |
| `importance` | 否（忽略） | 否 | 两阶段压缩，结果与 standard 写法相同 |
| `hierarchical` | 否（忽略） | **是** | L1 同 standard；阈值后触发 L2 合并 |

---

## 在 FastAPI 中的调用方式

```python
# api/routes/chat.py 中
background_tasks.add_task(
    _compress_background,
    session_id=session.session_id,
    tenant_id=tenant.tenant_id,
    end_user_id=request.end_user_id,
)
```

```python
async def _compress_background(session_id, tenant_id, end_user_id):
    # 重新建立一个独立的 DB 会话（后台任务不能复用请求的会话）
    async with async_session_factory() as db:
        pipeline = WritebackPipeline(
            metadata=MetadataStore(db),
            vector=get_vector_store(),
            compressor=get_compression_engine(),
            embedder=get_embedder(),
        )
        await pipeline.maybe_compress(session_id, tenant_id, end_user_id)
```

后台任务必须新建一个独立的数据库会话，不能复用请求期间的会话（请求结束后会话已关闭）。
