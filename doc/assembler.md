# 上下文组装模块（assembler）

## 概述

`assembler/context.py` 是一个小而关键的模块，负责将**检索到的历史记忆**和**近期对话轮次**组合成一个 LLM 可以直接使用的 `messages` 列表。

它处于整个数据流的末端，是"记忆"转化为"输入"的最后一道工序。

---

## 文件结构

```
assembler/
└── context.py    （唯一文件，~50 行）
```

---

## 核心函数 `assemble_context()`

```python
def assemble_context(
    retrieved_chunks: list[dict],
    recent_turns: list[ConversationTurn],
    system_prompt: str = "",
) -> list[dict]:
```

### 参数说明

| 参数 | 来源 | 说明 |
|---|---|---|
| `retrieved_chunks` | `RetrievalEngine.retrieve()` | 语义检索出的历史压缩记录（0–5 个 dict） |
| `recent_turns` | `MetadataStore.get_recent_turns()` | 最近若干轮未压缩的原始对话（按时间顺序） |
| `system_prompt` | API 请求参数 `options.system_prompt` | 调用方自定义的系统提示，可覆盖默认值 |

### 返回值

标准 OpenAI `messages` 格式的列表：

```python
[
    {"role": "system", "content": "系统提示 + 历史记忆"},
    {"role": "user",   "content": "..."},       # recent_turns
    {"role": "assistant", "content": "..."},    # recent_turns
    ...
    # 注意：当前用户消息由调用方在函数返回后 append
]
```

---

## 组装逻辑详解

### Step 1：构建 system 消息

```python
base = system_prompt.strip() or "You are a helpful assistant with memory of past conversations."
```

若调用方未提供 `system_prompt`，使用默认值。

### Step 2：注入历史记忆（如有）

若 `retrieved_chunks` 非空，将它们格式化后追加到 system 消息末尾：

```
You are a helpful assistant...（base system prompt）

### Retrieved Historical Context ###
The following is relevant context retrieved from this user's past conversations:

[Past context (session 1a2b3c4d)]: 用户曾在2025年讨论了旅行计划，目的地是东京...

[Past context (session 5e6f7g8h)]: 用户偏好素食餐厅，不喜欢辛辣食物...

### End of Historical Context ###
```

`format_chunk()` 的格式：

```python
def format_chunk(item: dict) -> str:
    doc = item.get("document", "").strip()
    session_id = item.get("metadata", {}).get("session_id", "")
    # 取 session_id 前8位作为简短标识
    return f"[Past context (session {session_id[:8]})]: {doc}"
```

若无历史记忆，system 消息保持原始 base prompt，不注入任何占位符（清洁输出）。

### Step 3：添加近期轮次

```python
for turn in recent_turns:
    messages.append({"role": turn.role, "content": turn.content})
```

`recent_turns` 已经按时间顺序排列（oldest first），直接追加即可形成正确的对话历史。

### Step 4：调用方追加当前用户消息

`assemble_context()` **不包含**当前用户消息，由 `chat.py` 路由在函数返回后追加：

```python
messages = assemble_context(retrieved_chunks, recent_turns, system_prompt)
messages.append({"role": "user", "content": request.message})  # 当前消息
```

这样设计的原因：当前消息在检索时已经使用过（用于生成 query_embedding），此处只是追加到消息列表末尾。

---

## 完整的 messages 结构示意

```
[
  {
    "role": "system",
    "content": """You are a helpful assistant with memory of past conversations.

### Retrieved Historical Context ###
The following is relevant context retrieved from this user's past conversations:

[Past context (session abc12345)]: 用户是一名软件工程师，主要使用 Python 和 FastAPI...
[Past context (session def67890)]: 2025年3月，用户完成了一个 AI 记忆系统的 MVP 开发...

### End of Historical Context ###
"""
  },
  {"role": "user",      "content": "上次我们讨论的项目有没有后续进展？"},
  {"role": "assistant", "content": "是的，上次我们...（近期轮次）"},
  {"role": "user",      "content": "帮我想想下一步怎么优化压缩模块"}  ← 当前消息
]
```

---

## 为什么把历史记忆放在 system 消息而不是 user 消息？

| 方案 | 优点 | 缺点 |
|---|---|---|
| 放 system（当前方案） | LLM 将其视为"背景知识"而非对话内容，不会当作用户说的话 | system 长度有限制 |
| 放独立的 user 消息 | 格式更直观 | LLM 可能将历史误认为当前用户输入 |
| 放最近的 assistant 消息 | 类似摘要回顾 | 打乱对话节奏 |

将历史记忆嵌入 system 消息是业界常见做法（LangChain Memory、MemGPT 均采用类似设计）：它让 LLM 在生成回复时自然地"记得"用户背景，而不打破对话流程。

---

## 模块依赖关系

```
assembler/context.py
    ├── 输入：retrieved_chunks（来自 retrieval/engine.py）
    ├── 输入：recent_turns（ConversationTurn，来自 storage/metadata_store.py）
    └── 输出：messages list（给 api/routes/chat.py 使用）
```

此模块**无外部 IO**（无数据库、无网络），是纯粹的数据变换，易于单元测试。
