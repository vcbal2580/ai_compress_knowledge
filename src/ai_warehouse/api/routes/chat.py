import logging
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import AsyncSession

from ...core.config import settings
from ...core.database import get_db
from ...core.models import Tenant
from ...core.exceptions import QuotaExceededError
from ...auth.middleware import get_current_tenant
from ...auth.quota import check_and_increment_api_calls
from ...storage.metadata_store import MetadataStore
from ...storage.vector_store import get_vector_store
from ...retrieval.embedder import get_embedder
from ...retrieval.engine import RetrievalEngine
from ...assembler.context import assemble_context
from ...compression.engine import count_tokens, get_compression_engine
from ...pipeline.writeback import WritebackPipeline

logger = logging.getLogger(__name__)
router = APIRouter()


# ── Request / Response schemas ────────────────────────────────────────────────

class ChatOptions(BaseModel):
    retrieval_top_n: int = Field(default=5, ge=1, le=20)
    token_budget: int = Field(default=2000, ge=100, le=8000)
    include_debug: bool = Field(default=False)
    system_prompt: str = Field(default="")


class ChatRequest(BaseModel):
    end_user_id: str = Field(..., description="Your system's unique ID for this user")
    session_id: Optional[str] = Field(default=None, description="Existing session; omit to start a new one")
    message: str = Field(..., min_length=1, max_length=32_000)
    options: ChatOptions = Field(default_factory=ChatOptions)


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    usage: dict
    debug: Optional[dict] = None


# ── Endpoint ──────────────────────────────────────────────────────────────────

@router.post("/chat", response_model=ChatResponse, summary="Send a message and receive an AI reply")
async def chat(
    request: ChatRequest,
    background_tasks: BackgroundTasks,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    # 1. Quota gate
    try:
        await check_and_increment_api_calls(tenant, db)
    except QuotaExceededError as exc:
        raise HTTPException(
            status_code=429,
            detail={"error": "quota_exceeded", "message": str(exc), "reset_at": exc.reset_at},
        )

    store = MetadataStore(db)

    # 2. Get or create session
    session = await store.get_or_create_session(
        tenant_id=tenant.tenant_id,
        end_user_id=request.end_user_id,
        session_id=request.session_id,
    )

    # 3. Snapshot live context BEFORE saving the new user turn
    recent_turns = await store.get_recent_turns(
        session.session_id,
        limit=settings.live_context_turns,
    )
    turn_index = session.total_turns

    # 4. Persist user turn
    user_tokens = count_tokens(request.message)
    await store.add_turn(
        session_id=session.session_id,
        tenant_id=tenant.tenant_id,
        end_user_id=request.end_user_id,
        role="user",
        content=request.message,
        token_count=user_tokens,
        turn_index=turn_index,
    )
    await store.increment_session_turns(session.session_id)

    # 5. Retrieve relevant compressed history
    retrieval_engine = RetrievalEngine(
        vector_store=get_vector_store(),
        embedder=get_embedder(),
    )
    retrieved = await retrieval_engine.retrieve(
        query=request.message,
        tenant_id=tenant.tenant_id,
        end_user_id=request.end_user_id,
        top_n=request.options.retrieval_top_n,
        token_budget=request.options.token_budget,
    )

    # 6. Assemble context → messages list (system + recent history)
    messages = assemble_context(
        retrieved_chunks=retrieved,
        recent_turns=recent_turns,
        system_prompt=request.options.system_prompt,
    )
    # Append current user message at the end
    messages.append({"role": "user", "content": request.message})

    # 7. Call LLM
    client = AsyncOpenAI(
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url,
    )
    llm_response = await client.chat.completions.create(
        model=settings.llm_model,
        messages=messages,
    )

    reply: str = llm_response.choices[0].message.content or ""
    prompt_tokens: int = llm_response.usage.prompt_tokens
    completion_tokens: int = llm_response.usage.completion_tokens

    # 8. Persist assistant turn
    assistant_tokens = count_tokens(reply)
    await store.add_turn(
        session_id=session.session_id,
        tenant_id=tenant.tenant_id,
        end_user_id=request.end_user_id,
        role="assistant",
        content=reply,
        token_count=assistant_tokens,
        turn_index=turn_index + 1,
    )
    await store.increment_session_turns(session.session_id)

    # 9. Background compression (non-blocking)
    background_tasks.add_task(
        _compress_background,
        session_id=session.session_id,
        tenant_id=tenant.tenant_id,
        end_user_id=request.end_user_id,
    )

    # 10. Build response
    response = ChatResponse(
        session_id=session.session_id,
        reply=reply,
        usage={
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "retrieved_chunks_count": len(retrieved),
        },
    )
    if request.options.include_debug:
        response.debug = {
            "retrieved_chunks": [
                {
                    "chunk_id": r["chunk_id"],
                    "document_preview": r["document"][:200],
                    "distance": round(r["distance"], 4),
                }
                for r in retrieved
            ]
        }

    return response


# ── Background task ───────────────────────────────────────────────────────────

async def _compress_background(
    session_id: str,
    tenant_id: str,
    end_user_id: str,
) -> None:
    from ...core.database import async_session_factory

    async with async_session_factory() as db:
        pipeline = WritebackPipeline(
            metadata=MetadataStore(db),
            vector=get_vector_store(),
            compressor=get_compression_engine(),
            embedder=get_embedder(),
        )
        await pipeline.maybe_compress(session_id, tenant_id, end_user_id)
