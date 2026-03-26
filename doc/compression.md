# 压缩模块（compression）

## 概述

压缩模块是 AI Warehouse 的核心能力之一，负责将超长对话历史浓缩成结构化的 Chunk，从而突破 LLM 上下文窗口的限制。

**文件结构：**

| 文件 | 职责 |
|---|---|
| `compression/prompts.py` | 四种策略各自的 LLM 提示词模板 |
| `compression/engine.py` | 策略实现 + `CompressionEngine` 调度器 |

---

## 整体数据流

```
对话轮次 (ConversationTurn 列表)
        │
        ▼
  CompressionEngine.compress_turns()
        │  按 settings.compression_strategy 分发
        ├─── standard ──────► StandardStrategy.compress()
        ├─── rolling  ──────► RollingStrategy.compress()
        ├─── importance ────► ImportanceStrategy.compress()
        └─── hierarchical ──► HierarchicalStrategy.compress()  ──► L1 Chunk
                                       │
                              (积累 L2_TRIGGER_CHUNKS 个 L1 后，
                               由 WritebackPipeline 触发)
                                       ▼
                         HierarchicalStrategy.merge_to_l2()  ──► L2 Chunk
```

每次压缩输出一个 `Chunk` 对象，由 WritebackPipeline 负责写入 SQLite 和 ChromaDB。

---

## 工具函数（engine.py）

### `count_tokens(text: str) -> int`

使用 tiktoken `cl100k_base` 编码器计算文本的 token 数量。全模块统一使用此函数，保证与 GPT 系列模型的计算口径一致。

### `format_turns(turns) -> str`

将 `ConversationTurn` 列表转成如下纯文本格式，用于喂给 LLM：

```
User: 你好，帮我规划一次旅行
Assistant: 好的，请问你想去哪里？
```

### `format_turn_pairs(turns) -> list[str]`

将轮次两两配对成 `[User: ...\nAssistant: ...]` 字符串列表，供 `ImportanceStrategy` 第一阶段打分使用。能正确处理单条 user/assistant 不成对的边界情况。

### `_parse_json_response(raw, fallback_summary) -> dict`

解析 LLM 返回的 JSON。如果 LLM 返回了无效 JSON（偶发），降级为 `{"summary": fallback_summary[:500], "key_facts": [], "entities": {}}` 避免整个压缩流程崩溃。

### `_build_chunk(data, ..., level, importance_score) -> Chunk`

把 LLM 输出的 JSON 数据组装成 `Chunk` ORM 对象，计算压缩后 token 数，设置 `level` 和 `importance_score`。

---

## 抽象基类 `_BaseStrategy`

所有策略继承自此类，获得：

- `__init__(client: AsyncOpenAI, model: str)` — 持有 OpenAI 客户端和模型名
- `_call(system, user) -> str` — 统一的单次 LLM 调用，使用 `temperature=0.1` 和 `response_format={"type": "json_object"}` 强制 JSON 输出
- 抽象方法 `compress(turns, tenant_id, end_user_id, session_id, previous_chunk) -> Chunk`

---

## 四种压缩策略

### 1. Standard — 标准摘要（默认）

| 属性 | 值 |
|---|---|
| LLM 调用次数 | 1 次 |
| 压缩倍率 | 5–15× |
| `importance_score` | 1.0 |
| 适用场景 | 通用，速度快、成本低 |

**原理：** 将所有轮次格式化为纯文本，一次性让 LLM 输出包含 `summary`、`key_facts`、`entities` 的 JSON。

`previous_chunk` 参数在此策略中不使用（每批独立压缩）。

---

### 2. Rolling — 滚动快照

| 属性 | 值 |
|---|---|
| LLM 调用次数 | 1 次 |
| `importance_score` | 1.5（检索时优先返回） |
| 适用场景 | "这个用户到目前为止聊了什么" 类整体性查询 |

**原理：**

每个 Chunk 是**完整、自洽**的知识快照，不是孤立片段：

```
新快照 = 旧快照（previous_chunk）+ 新对话轮次 → 合并更新
```

- 若存在 `previous_chunk`，将其 `summary + key_facts` 作为"已知背景"传入 prompt
- 若是首次压缩（无 `previous_chunk`），从空白开始

**好处：** 检索时只需取最新的一个 Rolling Chunk，就能还原完整的用户历史，无需拼接多个碎片。

---

### 3. Importance — 重要性分级压缩

| 属性 | 值 |
|---|---|
| LLM 调用次数 | 2 次 |
| 压缩倍率 | 10–40×（闲聊多时效果最佳） |
| `importance_score` | 平均分 ÷ 5（归一化到 0.2–2.0） |
| 适用场景 | 包含关键决策与日常闲聊混杂的对话 |

**两阶段原理：**

**阶段一（评分）**  
将对话按 user-assistant 逐对拆分，让 LLM 为每对打 1–10 分：
```json
[{"pair_index": 0, "score": 9}, {"pair_index": 1, "score": 2}, ...]
```

**阶段二（分级压缩）**  
按评分给每对打标签后再压缩：

| 分值 | 标签 | 处理方式 |
|---|---|---|
| ≥ 7 | HIGH | 几乎逐字保留，进入 `key_facts` |
| 4–6 | MEDIUM | 保留关键细节，简洁句子描述 |
| ≤ 3 | LOW | 仅粗略提及，不生成 key_fact |

**边界处理：** LLM 返回的 JSON 可能是裸数组或 `{"scores": [...]}` 包裹形式，代码均能正确解析。

---

### 4. Hierarchical — 两级层级压缩

| 属性 | 值 |
|---|---|
| L1 压缩 | 与 Standard 完全相同 |
| L2 `importance_score` | 2.0（检索最高优先级） |
| L1→L2 触发条件 | L1 Chunk 数量 ≥ `L2_TRIGGER_CHUNKS`（默认 5） |
| 适用场景 | 超长会话，需要跨越多个压缩批次的全局摘要 |

**原理：**

- **L1（局部）**：每批对话轮次 → 标准压缩，积累多个 L1 Chunk
- **L2（全局）**：当 L1 Chunk 达到阈值，`WritebackPipeline` 调用 `merge_to_l2()`，把所有 L1 的 summary + key_facts 合并成**会话级全局摘要**

L2 Chunk 在 SQLite 中 `level=2`，在 ChromaDB 中 `importance_score=2.0`，检索引擎优先返回它。

---

## CompressionEngine（调度器）

```python
class CompressionEngine:
    def __init__(self)          # 根据 settings.compression_strategy 实例化对应策略
    async def compress_turns(turns, tenant_id, end_user_id, session_id, previous_chunk=None) -> Chunk
    async def merge_l1_to_l2(l1_chunks, tenant_id, end_user_id, session_id) -> Chunk | None
```

### `compress_turns()`

核心入口。根据 `_STRATEGY_MAP` 将调用分发到对应策略：

```python
_STRATEGY_MAP = {
    "standard":     StandardStrategy,
    "rolling":      RollingStrategy,
    "importance":   ImportanceStrategy,
    "hierarchical": HierarchicalStrategy,
}
```

`previous_chunk` 参数仅在 `rolling` 策略中被使用（其他策略忽略）。

### `merge_l1_to_l2()`

仅 `hierarchical` 策略支持。非 hierarchical 策略时返回 `None`（由 WritebackPipeline 检查 `settings.compression_strategy` 提前 guard，不会实际调用）。

---

## 配置参数（.env）

```env
# 策略选择
COMPRESSION_STRATEGY=standard   # standard | rolling | importance | hierarchical

# hierarchical 专用：L1 Chunk 积累几个后触发 L2 合并
L2_TRIGGER_CHUNKS=5

# 多少轮触发首次压缩
COMPRESSION_TRIGGER_TURNS=8

# 超过多少 token 触发压缩（先到先得）
COMPRESSION_TRIGGER_TOKENS=3000

# 压缩时保留最近几轮不压缩（活跃上下文窗口）
LIVE_CONTEXT_TURNS=6
```

---

## 策略选型建议

| 需求 | 推荐策略 |
|---|---|
| 成本优先、够用就行 | `standard` |
| 需要"了解用户全貌"的整体性查询 | `rolling` |
| 对话质量参差，需精准保留关键信息 | `importance` |
| 会话极长（数百轮），需要多层浓缩 | `hierarchical` |
