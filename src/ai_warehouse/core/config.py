from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # ── LLM ──────────────────────────────────────────────────────────────────
    openai_api_key: str = Field(default="")
    openai_base_url: str = Field(default="https://api.openai.com/v1")
    llm_model: str = Field(default="gpt-4o-mini")
    embedding_model: str = Field(default="text-embedding-3-small")
    embedding_dimensions: int = Field(default=1536)

    # ── Storage ───────────────────────────────────────────────────────────────
    db_url: str = Field(default="sqlite+aiosqlite:///./ai_warehouse.db")
    chroma_persist_dir: str = Field(default="./chroma_data")

    # ── Compression ───────────────────────────────────────────────────────────
    compression_trigger_turns: int = Field(default=8)
    compression_trigger_tokens: int = Field(default=3000)
    live_context_turns: int = Field(default=6)
    # Strategy: standard | rolling | importance | hierarchical
    compression_strategy: str = Field(default="standard")
    # How many L1 chunks accumulate before triggering an L2 merge
    l2_trigger_chunks: int = Field(default=5)

    # ── Retrieval ─────────────────────────────────────────────────────────────
    retrieval_top_k: int = Field(default=20)
    retrieval_top_n: int = Field(default=5)
    retrieval_token_budget: int = Field(default=2000)
    min_similarity: float = Field(default=0.30)

    # ── API ───────────────────────────────────────────────────────────────────
    api_host: str = Field(default="0.0.0.0")
    api_port: int = Field(default=8000)
    admin_secret: str = Field(default="changeme-admin-secret")


settings = Settings()
