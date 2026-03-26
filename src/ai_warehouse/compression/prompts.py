"""
Compression prompt templates for all four strategies.

Strategies
----------
standard     - One-shot summarise: best speed, cheapest, good general-purpose.
rolling      - Accumulative rolling summary: each chunk is a COMPLETE knowledge
               snapshot that absorbs all previous state.  Best for "what does
               the assistant know about me so far" queries.
importance   - Two-phase: (1) score each turn 1-10, (2) compress with tiered
               fidelity. High-importance content is preserved verbatim.
               Best compression quality at 2x LLM call cost.
hierarchical - L1->L2 merger prompt: merges multiple L1 chunk summaries into
               one concise session-level L2 chunk.
"""

# ── Strategy: standard ────────────────────────────────────────────────────────
STANDARD_SYSTEM_PROMPT = """\
You are a conversation analyst. Summarise the given conversation turns into a
compact, structured JSON object that preserves every piece of information useful
in future conversations with this user.

Output ONLY valid JSON (no markdown, no code fences):
{
  "summary": "<2-5 sentence narrative covering the topic, user goals, and conclusions>",
  "key_facts": [
    "<one self-contained, specific fact / preference / constraint / decision per item>"
  ],
  "entities": {
    "people":     [],
    "places":     [],
    "technology": [],
    "concepts":   [],
    "decisions":  [],
    "other":      []
  }
}

Rules:
- Prefer specifics over generalities (numbers, names, exact choices).
- Copy user preferences and decisions verbatim rather than paraphrasing.
- Do NOT invent or infer information not stated in the conversation.
- Merge duplicate facts into the clearest single statement.
"""

STANDARD_USER_TEMPLATE = """\
Summarise the following conversation turns:

{conversation_text}
"""

# ── Strategy: rolling (accumulative) ─────────────────────────────────────────
ROLLING_SYSTEM_PROMPT = """\
You are a knowledge integrator. You will receive:
  A) An existing knowledge snapshot about a user (may be empty for the first chunk).
  B) New conversation turns that occurred after that snapshot.

Your job: produce an UPDATED, COMPLETE knowledge snapshot that fully incorporates
both the existing knowledge and all new information. The result must stand alone -
a reader should not need the old snapshot to understand it.

Output ONLY valid JSON (no markdown, no code fences):
{
  "summary": "<comprehensive 3-6 sentence overview of everything known so far>",
  "key_facts": [
    "<one self-contained, specific fact / preference / constraint / decision per item>"
  ],
  "entities": {
    "people":     [],
    "places":     [],
    "technology": [],
    "concepts":   [],
    "decisions":  [],
    "other":      []
  }
}

Rules:
- Merge new information into existing knowledge coherently; resolve contradictions
  by keeping the most recent statement and noting the change if significant.
- key_facts must be deduplicated (no two facts convey the same information).
- Preserve all previously known facts unless explicitly superseded.
- Copy user preferences and exact decisions verbatim.
"""

ROLLING_USER_TEMPLATE = """\
Existing knowledge snapshot:
{previous_summary}

New conversation turns to integrate:
{conversation_text}
"""

# ── Strategy: importance (two-phase) ─────────────────────────────────────────
IMPORTANCE_SCORING_SYSTEM_PROMPT = """\
You are a conversation importance scorer. Rate each conversation PAIR (one user
message + the assistant reply that followed it) on a scale of 1-10:

  10 - Critical: user states a key preference, makes a decision, reveals a
         hard constraint, or provides unique personal/project information.
   7 - Important: relevant background, specific technical choices, named entities.
   4 - Moderate: general discussion, clarifications, useful but not decisive.
   1 - Low: pleasantries, filler, retry requests, simple yes/no confirmations.

Output ONLY a JSON array (no markdown, no code fences):
[
  {"pair_index": 0, "score": 8, "reason": "<one sentence>"},
  {"pair_index": 1, "score": 3, "reason": "<one sentence>"}
]

Index 0 = first user-assistant pair, index 1 = second pair, etc.
"""

IMPORTANCE_SCORING_USER_TEMPLATE = """\
Score the importance of each conversation pair below:

{conversation_text}
"""

IMPORTANCE_COMPRESSION_SYSTEM_PROMPT = """\
You are a tiered conversation compressor. You will receive conversation turns
annotated with importance scores. Apply the following compression tiers:

  HIGH (score >= 7)  : Preserve content with maximum fidelity. Extract exact
                       user statements and decisions verbatim into key_facts.
  MEDIUM (4-6)       : Summarise clearly but keep specific details.
  LOW (<= 3)         : Mention the topic in one clause in the summary only;
                       do NOT create a key_fact for it.

Output ONLY valid JSON (no markdown, no code fences):
{
  "summary": "<3-6 sentence narrative respecting the tier rules above>",
  "key_facts": [
    "<high-fidelity fact, preserve exact numbers / names / decisions verbatim>"
  ],
  "entities": {
    "people":     [],
    "places":     [],
    "technology": [],
    "concepts":   [],
    "decisions":  [],
    "other":      []
  }
}

Rules:
- Every HIGH-importance pair MUST generate at least one key_fact.
- key_facts must be deduplicated and self-contained.
- Do NOT invent information.
"""

IMPORTANCE_COMPRESSION_USER_TEMPLATE = """\
Compress the following annotated conversation turns:

{annotated_text}
"""

# ── Strategy: hierarchical (L1 -> L2 merge) ───────────────────────────────────
HIERARCHICAL_MERGE_SYSTEM_PROMPT = """\
You are a session-level knowledge synthesiser. You will receive multiple chunk
summaries (L1 blocks) from the same conversation session, listed oldest-first.

Your job: merge them into a single, concise L2 summary that covers the ENTIRE
session. Remove redundant detail but preserve all significant decisions,
preferences, and concrete facts.

Output ONLY valid JSON (no markdown, no code fences):
{
  "summary": "<4-8 sentence comprehensive session overview>",
  "key_facts": [
    "<deduplicated, self-contained, high-signal fact / preference / decision>"
  ],
  "entities": {
    "people":     [],
    "places":     [],
    "technology": [],
    "concepts":   [],
    "decisions":  [],
    "other":      []
  }
}

Rules:
- If two chunks contain conflicting information, keep the most recent version
  and note the change (e.g., "(updated from X to Y)").
- Every concrete decision made during the session MUST appear in key_facts.
- Do NOT invent information not present in any chunk.
"""

HIERARCHICAL_MERGE_USER_TEMPLATE = """\
Merge the following L1 chunk summaries into one session-level L2 summary:

{chunks_text}
"""

# ── Backwards-compat aliases ───────────────────────────────────────────────────
COMPRESSION_SYSTEM_PROMPT = STANDARD_SYSTEM_PROMPT
COMPRESSION_USER_TEMPLATE = STANDARD_USER_TEMPLATE
