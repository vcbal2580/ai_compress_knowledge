import logging

import chromadb
from chromadb.config import Settings as ChromaSettings

from ..core.config import settings

logger = logging.getLogger(__name__)


class VectorStore:
    """
    ChromaDB adapter with per-tenant Collection isolation.
    Each tenant owns an independent Collection named `tenant_<tenant_id>`.
    Queries are further filtered by `end_user_id` metadata field.
    """

    def __init__(self) -> None:
        self._client = chromadb.PersistentClient(
            path=settings.chroma_persist_dir,
            settings=ChromaSettings(anonymized_telemetry=False),
        )

    def _collection_name(self, tenant_id: str) -> str:
        return "tenant_" + tenant_id.replace("-", "_")

    def _collection(self, tenant_id: str):
        return self._client.get_or_create_collection(
            name=self._collection_name(tenant_id),
            metadata={"hnsw:space": "cosine"},
        )

    # ── Write ─────────────────────────────────────────────────────────────────

    def upsert_chunk(
        self,
        tenant_id: str,
        chunk_id: str,
        embedding: list[float],
        document: str,
        metadata: dict,
    ) -> None:
        col = self._collection(tenant_id)
        col.upsert(
            ids=[chunk_id],
            embeddings=[embedding],
            documents=[document],
            metadatas=[metadata],
        )
        logger.debug("Upserted chunk %s into collection %s", chunk_id, self._collection_name(tenant_id))

    # ── Read ──────────────────────────────────────────────────────────────────

    def search(
        self,
        tenant_id: str,
        query_embedding: list[float],
        end_user_id: str,
        top_k: int = 20,
    ) -> list[dict]:
        col = self._collection(tenant_id)
        try:
            # Count docs that belong to this user first to avoid ChromaDB error
            user_docs = col.get(where={"end_user_id": end_user_id})
            if not user_docs["ids"]:
                return []
            n_results = min(top_k, len(user_docs["ids"]))

            results = col.query(
                query_embeddings=[query_embedding],
                n_results=n_results,
                where={"end_user_id": end_user_id},
                include=["documents", "metadatas", "distances"],
            )
        except Exception as exc:
            logger.warning("ChromaDB search failed: %s", exc)
            return []

        output: list[dict] = []
        if not results["ids"] or not results["ids"][0]:
            return output

        for i, chunk_id in enumerate(results["ids"][0]):
            output.append(
                {
                    "chunk_id": chunk_id,
                    "document": results["documents"][0][i],
                    "metadata": results["metadatas"][0][i],
                    "distance": results["distances"][0][i],
                }
            )
        return output

    # ── Delete ────────────────────────────────────────────────────────────────

    def delete_by_session(self, tenant_id: str, session_id: str) -> None:
        col = self._collection(tenant_id)
        try:
            docs = col.get(where={"session_id": session_id})
            if docs["ids"]:
                col.delete(ids=docs["ids"])
        except Exception as exc:
            logger.warning("delete_by_session failed: %s", exc)

    def delete_by_user(self, tenant_id: str, end_user_id: str) -> None:
        col = self._collection(tenant_id)
        try:
            docs = col.get(where={"end_user_id": end_user_id})
            if docs["ids"]:
                col.delete(ids=docs["ids"])
        except Exception as exc:
            logger.warning("delete_by_user failed: %s", exc)


# ── Singleton ─────────────────────────────────────────────────────────────────

_instance: VectorStore | None = None


def get_vector_store() -> VectorStore:
    global _instance
    if _instance is None:
        _instance = VectorStore()
    return _instance
