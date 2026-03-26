from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select

from ...core.database import get_db
from ...core.models import Session, Chunk, Tenant
from ...auth.middleware import get_current_tenant
from ...storage.metadata_store import MetadataStore
from ...storage.vector_store import get_vector_store

router = APIRouter()


@router.get(
    "/users/{end_user_id}/sessions",
    summary="List all sessions for an end user",
)
async def list_sessions(
    end_user_id: str,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Session)
        .where(
            Session.tenant_id == tenant.tenant_id,
            Session.end_user_id == end_user_id,
        )
        .order_by(Session.updated_at.desc())
    )
    sessions = result.scalars().all()
    return [
        {
            "session_id": s.session_id,
            "title": s.title,
            "total_turns": s.total_turns,
            "created_at": s.created_at.isoformat(),
            "updated_at": s.updated_at.isoformat(),
        }
        for s in sessions
    ]


@router.get(
    "/users/{end_user_id}/sessions/{session_id}/memory",
    summary="Get compressed memory for a session",
)
async def get_session_memory(
    end_user_id: str,
    session_id: str,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Session).where(
            Session.session_id == session_id,
            Session.tenant_id == tenant.tenant_id,
            Session.end_user_id == end_user_id,
        )
    )
    session = result.scalar_one_or_none()
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    result = await db.execute(
        select(Chunk)
        .where(
            Chunk.session_id == session_id,
            Chunk.tenant_id == tenant.tenant_id,
        )
        .order_by(Chunk.created_at.asc())
    )
    chunks = result.scalars().all()

    return {
        "session_id": session_id,
        "total_turns": session.total_turns,
        "compressed_chunks": len(chunks),
        "compression_ratio": (
            round(
                sum(c.raw_tokens for c in chunks)
                / max(sum(c.compressed_tokens for c in chunks), 1),
                2,
            )
            if chunks
            else None
        ),
        "chunks": [
            {
                "chunk_id": c.chunk_id,
                "summary": c.summary,
                "key_facts": c.key_facts,
                "entities": c.entities,
                "raw_tokens": c.raw_tokens,
                "compressed_tokens": c.compressed_tokens,
                "created_at": c.created_at.isoformat(),
            }
            for c in chunks
        ],
    }


@router.delete(
    "/users/{end_user_id}/sessions/{session_id}/memory",
    summary="Delete compressed memory for a session",
)
async def delete_session_memory(
    end_user_id: str,
    session_id: str,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Session).where(
            Session.session_id == session_id,
            Session.tenant_id == tenant.tenant_id,
            Session.end_user_id == end_user_id,
        )
    )
    if not result.scalar_one_or_none():
        raise HTTPException(status_code=404, detail="Session not found")

    # Remove from vector store
    get_vector_store().delete_by_session(
        tenant_id=tenant.tenant_id,
        session_id=session_id,
    )

    # Remove from metadata store
    store = MetadataStore(db)
    await store.delete_session_data(session_id=session_id, tenant_id=tenant.tenant_id)

    return {"message": "Session memory deleted"}


@router.delete(
    "/users/{end_user_id}",
    summary="Delete ALL data for an end user (GDPR)",
)
async def delete_user(
    end_user_id: str,
    tenant: Tenant = Depends(get_current_tenant),
    db: AsyncSession = Depends(get_db),
):
    # Remove from vector store first
    get_vector_store().delete_by_user(
        tenant_id=tenant.tenant_id,
        end_user_id=end_user_id,
    )

    # Remove all metadata
    store = MetadataStore(db)
    await store.delete_user_data(
        tenant_id=tenant.tenant_id,
        end_user_id=end_user_id,
    )

    return {"message": f"All data for end_user_id={end_user_id!r} has been deleted"}
