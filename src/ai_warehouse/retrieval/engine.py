import logging

from ..core.config import settings
from ..compression.engine import count_tokens
from ..storage.vector_store import VectorStore
from .embedder import Embedder

logger = logging.getLogger(__name__)


class RetrievalEngine:
    def __init__(self, vector_store: VectorStore, embedder: Embedder) -> None:
        self.vector_store = vector_store
        self.embedder = embedder

    async def retrieve(
        self,
        query: str,
        tenant_id: str,
        end_user_id: str,
        top_n: int | None = None,
        token_budget: int | None = None,
    ) -> list[dict]:
        top_n = top_n or settings.retrieval_top_n
        token_budget = token_budget or settings.retrieval_token_budget

        query_embedding = await self.embedder.embed(query)

        candidates = self.vector_store.search(
            tenant_id=tenant_id,
            query_embedding=query_embedding,
            end_user_id=end_user_id,
            top_k=settings.retrieval_top_k,
        )

        if not candidates:
            return []

        # Filter by similarity: cosine distance <= (1 - min_similarity)
        threshold = 1.0 - settings.min_similarity
        filtered = [c for c in candidates if c["distance"] <= threshold]

        selected = filtered[:top_n]

        # Apply token budget — keep highest-ranked until budget exhausted
        result: list[dict] = []
        used = 0
        for item in selected:
            tokens = count_tokens(item["document"])
            if used + tokens > token_budget:
                break
            result.append(item)
            used += tokens

        logger.debug(
            "Retrieved %d chunks (%d tokens) for query in tenant=%s user=%s",
            len(result),
            used,
            tenant_id,
            end_user_id,
        )
        return result
