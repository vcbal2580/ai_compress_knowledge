import logging

from sqlalchemy import select

from ..core.config import settings
from ..core.models import Chunk
from ..storage.metadata_store import MetadataStore
from ..storage.vector_store import VectorStore
from ..compression.engine import CompressionEngine
from ..retrieval.embedder import Embedder

logger = logging.getLogger(__name__)


class WritebackPipeline:
    """
    Asynchronous write-back pipeline.
    Called in a background task after each chat turn.

    Responsibilities
    ----------------
    1. maybe_compress   : Check thresholds; compress oldest turns -> L1 Chunk.
    2. maybe_merge_l2   : If hierarchical strategy and enough L1 chunks exist,
                          merge them into an L2 Chunk.
    """

    def __init__(
        self,
        metadata: MetadataStore,
        vector: VectorStore,
        compressor: CompressionEngine,
        embedder: Embedder,
    ) -> None:
        self.metadata = metadata
        self.vector = vector
        self.compressor = compressor
        self.embedder = embedder

    # ── Public entry point ────────────────────────────────────────────────────

    async def maybe_compress(
        self, session_id: str, tenant_id: str, end_user_id: str
    ) -> None:
        """
        Check whether the session exceeds compression thresholds.
        If so, compress the oldest turns and write the resulting L1 chunk to
        both the metadata store and the vector store.

        For rolling strategy, the most recent existing chunk is passed to the
        compression engine so it can build a cumulative snapshot.

        After L1 compression, optionally triggers L2 merge (hierarchical only).
        """
        uncompressed = await self.metadata.get_uncompressed_turns(session_id)
        total_tokens = sum(t.token_count for t in uncompressed)

        should_compress = (
            len(uncompressed) >= settings.compression_trigger_turns
            or total_tokens >= settings.compression_trigger_tokens
        )
        if not should_compress:
            return

        # Keep the most recent `live_context_turns` turns verbatim; compress the rest
        keep = settings.live_context_turns
        to_compress = uncompressed[: max(0, len(uncompressed) - keep)]

        if len(to_compress) < 2:
            return

        logger.info(
            "Compressing %d turns for session=%s tenant=%s strategy=%s",
            len(to_compress),
            session_id,
            tenant_id,
            settings.compression_strategy,
        )

        try:
            # For rolling strategy: retrieve the latest existing L1 chunk
            previous_chunk = await self._get_latest_chunk(
                session_id=session_id, tenant_id=tenant_id, level=1
            )

            chunk = await self.compressor.compress_turns(
                turns=to_compress,
                tenant_id=tenant_id,
                end_user_id=end_user_id,
                session_id=session_id,
                previous_chunk=previous_chunk,
            )

            await self._persist_chunk(
                chunk=chunk,
                tenant_id=tenant_id,
                end_user_id=end_user_id,
                session_id=session_id,
            )

            await self.metadata.mark_turns_compressed(
                [t.turn_id for t in to_compress]
            )

            logger.info(
                "L1 compression complete: chunk=%s raw=%d -> compressed=%d tokens",
                chunk.chunk_id,
                chunk.raw_tokens,
                chunk.compressed_tokens,
            )

            # Attempt L2 merge (no-op unless strategy == hierarchical)
            await self.maybe_merge_l2(session_id, tenant_id, end_user_id)

        except Exception:
            logger.exception(
                "Compression failed for session=%s; will retry next turn.", session_id
            )

    async def maybe_merge_l2(
        self, session_id: str, tenant_id: str, end_user_id: str
    ) -> None:
        """
        Merge L1 chunks into an L2 chunk when enough L1 chunks accumulate.
        Only active when compression_strategy == "hierarchical".
        """
        if settings.compression_strategy != "hierarchical":
            return

        all_chunks = await self.metadata.get_session_chunks(
            session_id=session_id, tenant_id=tenant_id
        )
        l1_only = [c for c in all_chunks if c.level == 1]

        if len(l1_only) < settings.l2_trigger_chunks:
            return

        logger.info(
            "Triggering L2 merge: %d L1 chunks -> 1 L2 chunk for session=%s",
            len(l1_only),
            session_id,
        )

        try:
            l2 = await self.compressor.merge_l1_to_l2(
                l1_chunks=l1_only,
                tenant_id=tenant_id,
                end_user_id=end_user_id,
                session_id=session_id,
            )
            if l2 is None:
                return

            await self._persist_chunk(
                chunk=l2,
                tenant_id=tenant_id,
                end_user_id=end_user_id,
                session_id=session_id,
            )

            logger.info(
                "L2 merge complete: chunk=%s covers %d raw tokens",
                l2.chunk_id,
                l2.raw_tokens,
            )

        except Exception:
            logger.exception("L2 merge failed for session=%s.", session_id)

    # ── Helpers ───────────────────────────────────────────────────────────────

    async def _get_latest_chunk(
        self, session_id: str, tenant_id: str, level: int = 1
    ) -> Chunk | None:
        """Return the most recently created chunk at `level` for a session."""
        chunks = await self.metadata.get_session_chunks(
            session_id=session_id, tenant_id=tenant_id
        )
        level_chunks = [c for c in chunks if c.level == level]
        return level_chunks[-1] if level_chunks else None

    async def _persist_chunk(
        self,
        chunk: Chunk,
        tenant_id: str,
        end_user_id: str,
        session_id: str,
    ) -> None:
        """Write a Chunk to both the metadata store and the vector store."""
        await self.metadata.add_chunk(chunk)

        embed_text = chunk.summary
        if chunk.key_facts:
            embed_text += " " + ". ".join(chunk.key_facts)

        embedding = await self.embedder.embed(embed_text)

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
