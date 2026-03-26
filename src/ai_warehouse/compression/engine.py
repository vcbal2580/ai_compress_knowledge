"""
Compression engine with pluggable strategy support.

Strategy selection is controlled by settings.compression_strategy:
  standard     - Single LLM call, fastest & cheapest.
  rolling      - Accumulative snapshot; each chunk absorbs all prior state.
  importance   - Two LLM calls: score then compress with tiered fidelity.
  hierarchical - Same as standard for L1, plus automatic L1->L2 merging
                 when enough chunks accumulate (handled in WritebackPipeline).

All strategies return a Chunk object with the same schema.
"""
import json
import logging
from abc import ABC, abstractmethod
from typing import Optional

import tiktoken
from openai import AsyncOpenAI

from ..core.config import settings
from ..core.models import Chunk, ConversationTurn, _uuid
from .prompts import (
    STANDARD_SYSTEM_PROMPT,
    STANDARD_USER_TEMPLATE,
    ROLLING_SYSTEM_PROMPT,
    ROLLING_USER_TEMPLATE,
    IMPORTANCE_SCORING_SYSTEM_PROMPT,
    IMPORTANCE_SCORING_USER_TEMPLATE,
    IMPORTANCE_COMPRESSION_SYSTEM_PROMPT,
    IMPORTANCE_COMPRESSION_USER_TEMPLATE,
    HIERARCHICAL_MERGE_SYSTEM_PROMPT,
    HIERARCHICAL_MERGE_USER_TEMPLATE,
)

logger = logging.getLogger(__name__)

_encoder = tiktoken.get_encoding("cl100k_base")


# ── Utilities ─────────────────────────────────────────────────────────────────

def count_tokens(text: str) -> int:
    return len(_encoder.encode(text))


def format_turns(turns: list[ConversationTurn]) -> str:
    """Format a list of turns into a plain text block for LLM input."""
    lines: list[str] = []
    for turn in turns:
        label = "User" if turn.role == "user" else "Assistant"
        lines.append(f"{label}: {turn.content}")
    return "\n\n".join(lines)


def format_turn_pairs(turns: list[ConversationTurn]) -> list[str]:
    """
    Group turns into user-assistant pairs for importance scoring.
    Handles edge cases where pairs may be incomplete.
    """
    pairs: list[str] = []
    i = 0
    while i < len(turns):
        user_part = ""
        asst_part = ""
        if turns[i].role == "user":
            user_part = f"User: {turns[i].content}"
            if i + 1 < len(turns) and turns[i + 1].role == "assistant":
                asst_part = f"Assistant: {turns[i + 1].content}"
                i += 2
            else:
                i += 1
        else:
            asst_part = f"Assistant: {turns[i].content}"
            i += 1
        pairs.append(("\n".join(filter(None, [user_part, asst_part]))).strip())
    return pairs


def _parse_json_response(raw: str, fallback_summary: str) -> dict:
    """Parse JSON from LLM response with a safe fallback."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Compression returned invalid JSON; using fallback summary.")
        return {"summary": fallback_summary[:500], "key_facts": [], "entities": {}}


def _build_chunk(
    data: dict,
    tenant_id: str,
    end_user_id: str,
    session_id: str,
    raw_tokens: int,
    level: int = 1,
    importance_score: float = 1.0,
) -> Chunk:
    summary = data.get("summary", "")
    key_facts = data.get("key_facts", [])
    entities = data.get("entities", {})
    compressed_text = summary + " " + " ".join(key_facts)

    return Chunk(
        chunk_id=_uuid(),
        tenant_id=tenant_id,
        end_user_id=end_user_id,
        session_id=session_id,
        level=level,
        summary=summary,
        key_facts=key_facts,
        entities=entities,
        raw_tokens=raw_tokens,
        compressed_tokens=count_tokens(compressed_text),
        importance_score=importance_score,
    )


# ── Abstract base ─────────────────────────────────────────────────────────────

class _BaseStrategy(ABC):
    def __init__(self, client: AsyncOpenAI, model: str) -> None:
        self._client = client
        self._model = model

    async def _call(self, system: str, user: str) -> str:
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=0.1,
            response_format={"type": "json_object"},
        )
        return response.choices[0].message.content or "{}"

    @abstractmethod
    async def compress(
        self,
        turns: list[ConversationTurn],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
        previous_chunk: Optional[Chunk] = None,
    ) -> Chunk:
        ...


# ── Strategy 1: Standard ──────────────────────────────────────────────────────

class StandardStrategy(_BaseStrategy):
    """
    Single LLM call: summarise a batch of turns into summary + key_facts + entities.
    Fastest and cheapest. Good for general use.

    Compression ratio: typically 5x-15x.
    """

    async def compress(
        self,
        turns: list[ConversationTurn],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
        previous_chunk: Optional[Chunk] = None,
    ) -> Chunk:
        conversation_text = format_turns(turns)
        raw_tokens = sum(t.token_count for t in turns)

        raw = await self._call(
            system=STANDARD_SYSTEM_PROMPT,
            user=STANDARD_USER_TEMPLATE.format(conversation_text=conversation_text),
        )
        data = _parse_json_response(raw, conversation_text[:300])
        return _build_chunk(data, tenant_id, end_user_id, session_id, raw_tokens, level=1)


# ── Strategy 2: Rolling (accumulative snapshot) ───────────────────────────────

class RollingStrategy(_BaseStrategy):
    """
    Accumulative rolling summary.

    Each chunk is a COMPLETE, standalone knowledge snapshot: it incorporates all
    information from the previous chunk plus the new turns. This means the latest
    chunk alone can answer "what is known about this user" without chaining.

    Trade-off: Slightly more tokens per chunk vs Standard, but retrieval is far
    more accurate for holistic queries (no partial context).

    Compression ratio: chunk size grows slowly over a session, but retrieval
    needs only ONE chunk (the latest) for full-session knowledge.
    """

    async def compress(
        self,
        turns: list[ConversationTurn],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
        previous_chunk: Optional[Chunk] = None,
    ) -> Chunk:
        conversation_text = format_turns(turns)
        raw_tokens = sum(t.token_count for t in turns)

        # Build previous snapshot text
        if previous_chunk:
            prev_parts = [previous_chunk.summary]
            if previous_chunk.key_facts:
                prev_parts.append("Key facts: " + "; ".join(previous_chunk.key_facts))
            previous_summary = "\n".join(prev_parts)
        else:
            previous_summary = "(No previous knowledge — this is the first summary.)"

        raw = await self._call(
            system=ROLLING_SYSTEM_PROMPT,
            user=ROLLING_USER_TEMPLATE.format(
                previous_summary=previous_summary,
                conversation_text=conversation_text,
            ),
        )
        data = _parse_json_response(raw, conversation_text[:300])

        # Rolling chunks include raw tokens from the PREVIOUS chunk too (for
        # importance_score calculation purposes we track only new raw tokens)
        return _build_chunk(
            data, tenant_id, end_user_id, session_id, raw_tokens, level=1,
            importance_score=1.5,  # Higher score: retrieval prefers latest rolling chunk
        )


# ── Strategy 3: Importance-ranked (two-phase) ─────────────────────────────────

class ImportanceStrategy(_BaseStrategy):
    """
    Two-phase compression for maximum information preservation quality.

    Phase 1: Score each turn-pair 1-10 for importance.
    Phase 2: Compress with tiered fidelity:
      - HIGH (>=7): verbatim key_facts, maximum detail in summary
      - MEDIUM (4-6): clear summary, specific details kept
      - LOW (<=3): brief mention only, no key_fact generated

    Best for: conversations with a mix of critical decisions and filler exchanges.
    Cost: 2x LLM calls vs Standard.
    Compression ratio: 10x-40x on filler-heavy conversations.
    """

    async def compress(
        self,
        turns: list[ConversationTurn],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
        previous_chunk: Optional[Chunk] = None,
    ) -> Chunk:
        conversation_text = format_turns(turns)
        raw_tokens = sum(t.token_count for t in turns)
        pairs = format_turn_pairs(turns)

        # ── Phase 1: score each pair ──────────────────────────────────────────
        pairs_text = "\n\n".join(
            f"[Pair {i}]\n{pair}" for i, pair in enumerate(pairs)
        )
        scores_raw = await self._call(
            system=IMPORTANCE_SCORING_SYSTEM_PROMPT,
            user=IMPORTANCE_SCORING_USER_TEMPLATE.format(
                conversation_text=pairs_text
            ),
        )

        scores: list[dict] = []
        try:
            parsed = json.loads(scores_raw)
            # LLM may return {"scores": [...]} or a bare array
            if isinstance(parsed, list):
                scores = parsed
            elif isinstance(parsed, dict):
                scores = parsed.get("scores", parsed.get("pairs", []))
        except json.JSONDecodeError:
            logger.warning("Importance scoring returned invalid JSON; using uniform scores.")
            scores = [{"pair_index": i, "score": 5} for i in range(len(pairs))]

        score_map: dict[int, int] = {
            int(s.get("pair_index", i)): int(s.get("score", 5))
            for i, s in enumerate(scores)
        }

        # ── Phase 2: annotated compression ───────────────────────────────────
        annotated_lines: list[str] = []
        for i, pair in enumerate(pairs):
            score = score_map.get(i, 5)
            tier = "HIGH" if score >= 7 else ("MEDIUM" if score >= 4 else "LOW")
            annotated_lines.append(f"[Pair {i} | Importance: {score}/10 | Tier: {tier}]\n{pair}")

        annotated_text = "\n\n".join(annotated_lines)

        raw = await self._call(
            system=IMPORTANCE_COMPRESSION_SYSTEM_PROMPT,
            user=IMPORTANCE_COMPRESSION_USER_TEMPLATE.format(
                annotated_text=annotated_text
            ),
        )
        data = _parse_json_response(raw, conversation_text[:300])

        # Calculate average score as importance_score for retrieval ranking
        avg_score = (
            sum(score_map.values()) / len(score_map)
            if score_map else 5.0
        )
        importance = round(avg_score / 5.0, 2)  # normalise to ~0.2-2.0

        return _build_chunk(
            data, tenant_id, end_user_id, session_id, raw_tokens, level=1,
            importance_score=importance,
        )


# ── Strategy 4: Hierarchical (L1 -> L2 merge) ─────────────────────────────────

class HierarchicalStrategy(_BaseStrategy):
    """
    Two-level compression.

    L1 compression: same as StandardStrategy (compress raw turns).
    L2 compression: merge multiple L1 chunks into a single session summary.
                    Triggered automatically by WritebackPipeline when
                    len(L1 chunks) >= settings.l2_trigger_chunks.

    L2 chunks have:
      - level = 2
      - importance_score = 2.0  (preferred by retrieval engine)
    """

    async def compress(
        self,
        turns: list[ConversationTurn],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
        previous_chunk: Optional[Chunk] = None,
    ) -> Chunk:
        # L1 pass uses standard strategy
        std = StandardStrategy(self._client, self._model)
        return await std.compress(turns, tenant_id, end_user_id, session_id, previous_chunk)

    async def merge_to_l2(
        self,
        l1_chunks: list[Chunk],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
    ) -> Chunk:
        """
        Merge a list of L1 chunks into one L2 session-level summary chunk.
        """
        chunk_sections: list[str] = []
        for i, chunk in enumerate(l1_chunks, 1):
            parts = [f"[L1 Chunk {i}]", f"Summary: {chunk.summary}"]
            if chunk.key_facts:
                parts.append("Key facts: " + "; ".join(chunk.key_facts))
            chunk_sections.append("\n".join(parts))

        chunks_text = "\n\n---\n\n".join(chunk_sections)
        raw_tokens = sum(c.raw_tokens for c in l1_chunks)

        raw = await self._call(
            system=HIERARCHICAL_MERGE_SYSTEM_PROMPT,
            user=HIERARCHICAL_MERGE_USER_TEMPLATE.format(chunks_text=chunks_text),
        )
        data = _parse_json_response(raw, chunks_text[:300])

        return _build_chunk(
            data, tenant_id, end_user_id, session_id, raw_tokens,
            level=2,
            importance_score=2.0,
        )


# ── Engine (orchestrator) ─────────────────────────────────────────────────────

_STRATEGY_MAP: dict[str, type[_BaseStrategy]] = {
    "standard":     StandardStrategy,
    "rolling":      RollingStrategy,
    "importance":   ImportanceStrategy,
    "hierarchical": HierarchicalStrategy,
}


class CompressionEngine:
    """
    Orchestrates compression across all four strategies.
    Strategy is selected via settings.compression_strategy.
    """

    def __init__(self) -> None:
        self._client = AsyncOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url,
        )
        self._model = settings.llm_model

        strategy_cls = _STRATEGY_MAP.get(
            settings.compression_strategy, StandardStrategy
        )
        self._strategy: _BaseStrategy = strategy_cls(self._client, self._model)
        logger.info("CompressionEngine using strategy: %s", settings.compression_strategy)

    async def compress_turns(
        self,
        turns: list[ConversationTurn],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
        previous_chunk: Optional[Chunk] = None,
    ) -> Chunk:
        """
        Compress a batch of conversation turns into a Chunk.

        Args:
            turns:          Ordered list of ConversationTurn objects to compress.
            tenant_id:      Owning tenant.
            end_user_id:    End-user within the tenant.
            session_id:     Conversation session.
            previous_chunk: Latest existing Chunk for this session (used by
                            rolling strategy to build cumulative snapshots).
        """
        return await self._strategy.compress(
            turns, tenant_id, end_user_id, session_id, previous_chunk
        )

    async def merge_l1_to_l2(
        self,
        l1_chunks: list[Chunk],
        tenant_id: str,
        end_user_id: str,
        session_id: str,
    ) -> Optional[Chunk]:
        """
        Merge L1 chunks into an L2 chunk (only for hierarchical strategy).
        Returns None if the current strategy does not support L2 merging.
        """
        if not isinstance(self._strategy, HierarchicalStrategy):
            return None
        if len(l1_chunks) < 2:
            return None
        return await self._strategy.merge_to_l2(
            l1_chunks, tenant_id, end_user_id, session_id
        )


# ── Singleton ─────────────────────────────────────────────────────────────────

_engine: CompressionEngine | None = None


def get_compression_engine() -> CompressionEngine:
    global _engine
    if _engine is None:
        _engine = CompressionEngine()
    return _engine

