from datetime import datetime
from typing import Optional

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, delete as sql_delete

from ..core.models import (
    ApiKey,
    Chunk,
    ConversationTurn,
    Quota,
    Session,
    Tenant,
    _uuid,
)


class MetadataStore:
    """SQLAlchemy-backed metadata store. All queries are tenant-scoped."""

    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    # ── Tenant ────────────────────────────────────────────────────────────────

    async def create_tenant(self, name: str, email: str, plan: str = "free") -> Tenant:
        tenant = Tenant(tenant_id=_uuid(), name=name, email=email, plan=plan)
        self.db.add(tenant)
        self.db.add(Quota(tenant_id=tenant.tenant_id))
        await self.db.commit()
        await self.db.refresh(tenant)
        return tenant

    async def get_tenant(self, tenant_id: str) -> Optional[Tenant]:
        result = await self.db.execute(
            select(Tenant).where(Tenant.tenant_id == tenant_id)
        )
        return result.scalar_one_or_none()

    # ── API Key ───────────────────────────────────────────────────────────────

    async def create_api_key(
        self, tenant_id: str, key_hash: str, name: str = ""
    ) -> ApiKey:
        api_key = ApiKey(
            key_id=_uuid(),
            tenant_id=tenant_id,
            key_hash=key_hash,
            name=name or None,
            permissions=["read", "write"],
        )
        self.db.add(api_key)
        await self.db.commit()
        await self.db.refresh(api_key)
        return api_key

    async def list_api_keys(self, tenant_id: str) -> list[ApiKey]:
        result = await self.db.execute(
            select(ApiKey).where(
                ApiKey.tenant_id == tenant_id,
                ApiKey.is_active == True,  # noqa: E712
            )
        )
        return list(result.scalars().all())

    async def revoke_api_key(self, key_id: str, tenant_id: str) -> bool:
        result = await self.db.execute(
            select(ApiKey).where(
                ApiKey.key_id == key_id,
                ApiKey.tenant_id == tenant_id,
            )
        )
        api_key = result.scalar_one_or_none()
        if not api_key:
            return False
        api_key.is_active = False
        self.db.add(api_key)
        await self.db.commit()
        return True

    # ── Session ───────────────────────────────────────────────────────────────

    async def get_or_create_session(
        self,
        tenant_id: str,
        end_user_id: str,
        session_id: Optional[str] = None,
    ) -> Session:
        if session_id:
            result = await self.db.execute(
                select(Session).where(
                    Session.session_id == session_id,
                    Session.tenant_id == tenant_id,
                    Session.end_user_id == end_user_id,
                )
            )
            session = result.scalar_one_or_none()
            if session:
                return session

        session = Session(
            session_id=_uuid(),
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            total_turns=0,
        )
        self.db.add(session)
        await self.db.commit()
        await self.db.refresh(session)
        return session

    async def increment_session_turns(self, session_id: str) -> None:
        result = await self.db.execute(
            select(Session).where(Session.session_id == session_id)
        )
        session = result.scalar_one_or_none()
        if session:
            session.total_turns += 1
            session.updated_at = datetime.utcnow()
            self.db.add(session)
            await self.db.commit()

    # ── ConversationTurn ──────────────────────────────────────────────────────

    async def add_turn(
        self,
        session_id: str,
        tenant_id: str,
        end_user_id: str,
        role: str,
        content: str,
        token_count: int,
        turn_index: int,
    ) -> ConversationTurn:
        turn = ConversationTurn(
            turn_id=_uuid(),
            session_id=session_id,
            tenant_id=tenant_id,
            end_user_id=end_user_id,
            role=role,
            content=content,
            token_count=token_count,
            turn_index=turn_index,
            is_compressed=False,
        )
        self.db.add(turn)
        await self.db.commit()
        await self.db.refresh(turn)
        return turn

    async def get_recent_turns(
        self, session_id: str, limit: int = 12
    ) -> list[ConversationTurn]:
        """Return the most recent `limit` uncompressed turns, oldest first."""
        result = await self.db.execute(
            select(ConversationTurn)
            .where(
                ConversationTurn.session_id == session_id,
                ConversationTurn.is_compressed == False,  # noqa: E712
            )
            .order_by(ConversationTurn.turn_index.desc())
            .limit(limit)
        )
        return list(reversed(result.scalars().all()))

    async def get_uncompressed_turns(
        self, session_id: str
    ) -> list[ConversationTurn]:
        """Return ALL uncompressed turns, oldest first."""
        result = await self.db.execute(
            select(ConversationTurn)
            .where(
                ConversationTurn.session_id == session_id,
                ConversationTurn.is_compressed == False,  # noqa: E712
            )
            .order_by(ConversationTurn.turn_index.asc())
        )
        return list(result.scalars().all())

    async def mark_turns_compressed(self, turn_ids: list[str]) -> None:
        for turn_id in turn_ids:
            result = await self.db.execute(
                select(ConversationTurn).where(
                    ConversationTurn.turn_id == turn_id
                )
            )
            turn = result.scalar_one_or_none()
            if turn:
                turn.is_compressed = True
                self.db.add(turn)
        await self.db.commit()

    # ── Chunk ─────────────────────────────────────────────────────────────────

    async def add_chunk(self, chunk: Chunk) -> Chunk:
        self.db.add(chunk)
        await self.db.commit()
        await self.db.refresh(chunk)
        return chunk

    async def get_session_chunks(self, session_id: str, tenant_id: str) -> list[Chunk]:
        result = await self.db.execute(
            select(Chunk)
            .where(
                Chunk.session_id == session_id,
                Chunk.tenant_id == tenant_id,
            )
            .order_by(Chunk.created_at.asc())
        )
        return list(result.scalars().all())

    # ── GDPR Delete ───────────────────────────────────────────────────────────

    async def delete_user_data(self, tenant_id: str, end_user_id: str) -> None:
        await self.db.execute(
            sql_delete(ConversationTurn).where(
                ConversationTurn.tenant_id == tenant_id,
                ConversationTurn.end_user_id == end_user_id,
            )
        )
        await self.db.execute(
            sql_delete(Chunk).where(
                Chunk.tenant_id == tenant_id,
                Chunk.end_user_id == end_user_id,
            )
        )
        await self.db.execute(
            sql_delete(Session).where(
                Session.tenant_id == tenant_id,
                Session.end_user_id == end_user_id,
            )
        )
        await self.db.commit()

    async def delete_session_data(self, session_id: str, tenant_id: str) -> None:
        await self.db.execute(
            sql_delete(ConversationTurn).where(
                ConversationTurn.session_id == session_id,
                ConversationTurn.tenant_id == tenant_id,
            )
        )
        await self.db.execute(
            sql_delete(Chunk).where(
                Chunk.session_id == session_id,
                Chunk.tenant_id == tenant_id,
            )
        )
        await self.db.commit()
