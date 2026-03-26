from ..core.models import ConversationTurn

_HISTORY_HEADER = """\
### Retrieved Historical Context ###
The following is relevant context retrieved from this user's past conversations:

"""

_HISTORY_FOOTER = "\n### End of Historical Context ###\n"


def format_chunk(item: dict) -> str:
    doc = item.get("document", "").strip()
    meta = item.get("metadata", {})
    session_id = meta.get("session_id", "")
    return f"[Past context{f' (session {session_id[:8]})' if session_id else ''}]: {doc}"


def assemble_context(
    retrieved_chunks: list[dict],
    recent_turns: list[ConversationTurn],
    system_prompt: str = "",
) -> list[dict]:
    """
    Build the messages list to send to the LLM:
      [system(base + retrieved history)] + [recent turns]

    The caller is responsible for appending the current user message.
    """
    # ── System message ────────────────────────────────────────────────────────
    base = system_prompt.strip() or "You are a helpful assistant with memory of past conversations."

    if retrieved_chunks:
        history_text = _HISTORY_HEADER
        history_text += "\n\n".join(format_chunk(c) for c in retrieved_chunks)
        history_text += _HISTORY_FOOTER
        full_system = f"{base}\n\n{history_text}"
    else:
        full_system = base

    messages: list[dict] = [{"role": "system", "content": full_system}]

    # ── Recent turns (live context window) ────────────────────────────────────
    for turn in recent_turns:
        messages.append({"role": turn.role, "content": turn.content})

    return messages
