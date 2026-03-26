# AI Warehouse

Multi-tenant AI conversation history compression and retrieval service (MVP).

## Quick Start

### 1. Install dependencies

```bash
cd f:/AI/ai_warehouse
pip install -e .
```

### 2. Configure

```bash
cp .env.example .env
# Edit .env — set OPENAI_API_KEY at minimum
```

### 3. Run the server

```bash
uvicorn src.ai_warehouse.api.server:app --reload --port 8000
```

### 4. Create your first tenant (one-time setup)

```bash
curl -X POST http://localhost:8000/admin/tenants \
  -H "Content-Type: application/json" \
  -H "x-admin-secret: changeme-admin-secret" \
  -d '{"name": "My Company", "email": "admin@mycompany.com"}'
```

Save the `api_key` from the response — it's shown only once.

### 5. Send a chat message

```bash
curl -X POST http://localhost:8000/v1/chat \
  -H "Authorization: Bearer aiw_<your_key>" \
  -H "Content-Type: application/json" \
  -d '{
    "end_user_id": "user_001",
    "message": "Hi! I am working on a Python FastAPI project."
  }'
```

### 6. Run the demo script

```bash
python scripts/demo.py
```

---

## API Endpoints

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `POST` | `/v1/chat` | API Key | Send a message, get AI reply with long-term memory |
| `GET` | `/v1/users/{uid}/sessions` | API Key | List all sessions for an end user |
| `GET` | `/v1/users/{uid}/sessions/{sid}/memory` | API Key | View compressed memory for a session |
| `DELETE` | `/v1/users/{uid}/sessions/{sid}/memory` | API Key | Clear session memory |
| `DELETE` | `/v1/users/{uid}` | API Key | Delete all user data (GDPR) |
| `GET` | `/v1/keys` | API Key | List API keys |
| `POST` | `/v1/keys` | API Key | Create a new API key |
| `DELETE` | `/v1/keys/{kid}` | API Key | Revoke an API key |
| `POST` | `/admin/tenants` | Admin Secret | Create tenant |
| `GET` | `/admin/tenants` | Admin Secret | List tenants |
| `PATCH` | `/admin/tenants/{tid}/quota` | Admin Secret | Update tenant quota |
| `GET` | `/admin/stats` | Admin Secret | Global usage stats |
| `GET` | `/health` | — | Health check |

Interactive docs: http://localhost:8000/docs

---

## Architecture

```
User Message
    │
    ▼
Retrieval Engine  ──────────────────►  ChromaDB (per-tenant Collection)
    │ (top-N relevant past chunks)
    ▼
Context Assembler
    [System + Retrieved History + Recent Turns + User Message]
    │
    ▼
LLM API  (gpt-4o-mini or any OpenAI-compatible)
    │
    ▼
Response  +  Background Compression Task
                  │
                  ▼
            CompressionEngine (LLM summarizes N turns → structured Chunk)
                  │
               SQLite (chunks metadata)  +  ChromaDB (chunk embedding)
```

## Key Concepts

- **Tenant**: Your application/product. Has its own API keys and data quota.
- **End User**: A user inside your system. No registration needed here — just pass `end_user_id`.
- **Session**: One conversation thread. A user can have many sessions.
- **Chunk**: A compressed representation of 6-10 past turns. Stored as a vector for retrieval.
- **Live Context**: The most recent N turns kept verbatim in the prompt.
- **Compression Trigger**: When uncompressed turns ≥ `COMPRESSION_TRIGGER_TURNS`, oldest turns are compressed asynchronously.

## Configuration

Key `.env` settings:

| Variable | Default | Description |
|----------|---------|-------------|
| `OPENAI_API_KEY` | _(required)_ | OpenAI or compatible API key |
| `OPENAI_BASE_URL` | `https://api.openai.com/v1` | API base URL (for local models) |
| `LLM_MODEL` | `gpt-4o-mini` | Model for chat and compression |
| `COMPRESSION_TRIGGER_TURNS` | `8` | Trigger compression after N uncompressed turns |
| `LIVE_CONTEXT_TURNS` | `6` | Turns always kept verbatim |
| `RETRIEVAL_TOP_N` | `5` | Max compressed chunks injected per request |
| `RETRIEVAL_TOKEN_BUDGET` | `2000` | Max tokens for retrieved history |
| `ADMIN_SECRET` | `changeme-admin-secret` | **Change this in production!** |
