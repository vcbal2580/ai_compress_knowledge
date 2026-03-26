# 认证模块（auth）

## 概述

`auth/` 负责所有与身份认证和用量配额相关的逻辑，是 API 层的安全门卫。整个模块围绕"API Key"这一凭证设计，采用**只存哈希、明文仅展示一次**的安全原则。

**文件结构：**

| 文件 | 职责 |
|---|---|
| `auth/api_key.py` | API Key 的生成与哈希 |
| `auth/middleware.py` | FastAPI 依赖：验证请求头的 Bearer Token → 返回 Tenant 对象 |
| `auth/quota.py` | 每日配额检查与用量累加 |

---

## api_key.py — 密钥生成与哈希

### 设计原则

- **明文永不落库**：数据库只存 SHA-256 哈希值，即使数据库泄露也无法反推出原始 Key
- **一次性展示**：API Key 创建时返回明文，之后不再可查
- **前缀识别**：所有 Key 以 `aiw_` 开头，方便在日志/代码中快速识别

### `generate_api_key(tenant_prefix) -> (raw_key, key_hash)`

```python
raw = f"aiw_{tenant_prefix[:8]}_{secrets.token_hex(24)}"
# 示例：aiw_1a2b3c4d_f93a8b7c2e1d...（48位十六进制随机数）
```

- 使用 `secrets.token_hex(24)` 生成 48 个字符的密码学安全随机串
- `tenant_prefix` 取租户 UUID 的前 8 位，便于在 Key 中看出归属关系
- 同时返回 `(raw_key, key_hash)` — raw_key 展示给用户，key_hash 写入数据库

### `hash_api_key(raw_key) -> str`

```python
return hashlib.sha256(raw_key.encode()).hexdigest()
```

每次请求验证时，将请求头中的明文 Key 哈希后与数据库比对，时间复杂度为 O(1)（无需遍历）。

---

## middleware.py — 请求认证依赖

### `get_current_tenant` — FastAPI 依赖函数

```python
async def get_current_tenant(
    credentials: HTTPAuthorizationCredentials = Security(_bearer),
    db: AsyncSession = Depends(get_db),
) -> Tenant:
```

这是一个 FastAPI **依赖注入函数**，所有需要鉴权的路由都声明 `Depends(get_current_tenant)`。

### 认证流程

```
HTTP 请求
  └── Authorization: Bearer aiw_xxxxx
           │
           ▼
  1. 提取 Bearer Token（FastAPI HTTPBearer 自动处理）
           │
           ▼
  2. hash_api_key(token) → key_hash
           │
           ▼
  3. SELECT ApiKey WHERE key_hash = ? AND is_active = true
     ┌── 未找到 → 401 "Invalid or expired API key"
     └── 找到 ↓
           │
           ▼
  4. SELECT Tenant WHERE tenant_id = ? AND is_active = true
     ┌── 未找到 → 401 "Tenant not found or suspended"
     └── 找到 ↓
           │
           ▼
  5. 更新 ApiKey.last_used_at（best-effort，失败不影响主流程）
           │
           ▼
  6. 返回 Tenant 对象（注入到路由函数参数中）
```

### 安全说明

- Bearer Token 通过 HTTPS 传输（生产环境必须配置 TLS）
- 数据库查询通过 `key_hash` 唯一索引，单次查询完成验证
- `last_used_at` 更新在 try-except 中，不因数据库偶发问题阻断正常请求

---

## quota.py — 配额管理

### 设计思路

配额按**日历天**（`YYYY-MM-DD`）统计，每个租户每天最多允许的 API 调用次数和压缩次数分别限制，超限返回 429。

### `_get_or_create_usage(tenant_id, db) -> UsageDaily`

确保当天的用量记录存在：

1. 尝试查询今日记录
2. 不存在则插入新记录
3. 若并发请求同时插入导致 `IntegrityError`（唯一约束冲突），回滚后重新查询（**乐观并发**处理）

### `check_and_increment_api_calls(tenant, db)`

**调用时机：** 每个 API 请求最开始（在所有业务逻辑之前）

**流程：**
1. 查询该租户的 `Quota`（若无配置则使用默认值 1000/天）
2. 查询今日用量
3. 若 `api_calls >= max_api_calls_per_day` → 抛出 `QuotaExceededError`（附带次日 reset_at）
4. 否则 `api_calls += 1`，提交

```python
reset_at = (date.today() + timedelta(days=1)).isoformat()  # 次日 00:00 重置
raise QuotaExceededError("Daily API call limit reached", reset_at=reset_at)
```

### `increment_compression_calls(tenant_id, db)`

**调用时机：** 压缩完成后（异步后台任务中）

仅递增计数，不检查上限（压缩上限超出不中止当前对话，只用于统计监控）。

---

## 认证在整个请求中的位置

```
客户端请求
    │
    ▼
FastAPI 路由
    │── Depends(get_current_tenant)  ← auth/middleware.py
    │       └── 验证 API Key → Tenant
    │── Depends(get_db)
    │       └── 获取数据库会话
    │
    ▼
check_and_increment_api_calls()  ← auth/quota.py
    │       └── 检查并递增配额
    │
    ▼
业务逻辑
```

---

## 安全要点速查

| 要点 | 实现方式 |
|---|---|
| API Key 明文不落库 | 存 SHA-256 哈希 |
| 防暴力破解 | 随机部分 48 字符（`2^192` 可能性） |
| 租户隔离 | 所有查询带 `tenant_id` 条件 |
| 软禁用 | `is_active=False` 而非物理删除 Key |
| 配额超限 | 返回 429 + reset_at，客户端可重试 |
| 并发写入 | `IntegrityError` 乐观锁处理 |
