# app/services/devotee_memory.py
#
# Cross-session memory — what ONE deity remembers about ONE devotee.
#
# Pattern copied from TTG (server/src/services/store.py get_memory/set_memory +
# llm.py summarize_memory), adapted for HareHare:
#   - keyed per (uid, deity) instead of (uid, character) → each god remembers
#     only its OWN conversations with the devotee. Krishna cannot read what the
#     devotee told Khatu Shyam, because the deity is part of the document id.
#   - the note captures the PROBLEMS the devotee carried, the REMEDIES the deity
#     gave, key life facts, and whether the last issue seemed resolved — so a
#     returning devotee can be greeted with an update-ask ("how has that been?
#     did you keep up the chant?").
#
# WHERE IT LIVES: the rag-engine Firestore database (settings.firestore_ai_database
# = "harehare-ai"), collection `devotee_memory`, document id f"{uid}__{god}".
# This is a DIFFERENT database from the server's users/{uid}, so account deletion
# must be handled here (see delete_memory) — the server's user-delete does not
# reach this DB.
#
# COST: the note is small and capped. It is injected into the prompt only at the
# START of a session (see chat.py), not every turn, so it is a one-read,
# one-inject cost per conversation, not per message.
"""Per-(devotee, deity) cross-session memory: store, retrieve, summarise."""
from __future__ import annotations

from datetime import datetime, timezone

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1.base_query import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)

# Hard ceiling on the stored note. Small on purpose: it is injected into the
# prompt and a weak model uses a short, factual note better than a long one.
MEMORY_MAX_CHARS = 1200

_COLLECTION = "devotee_memory"


def _doc_id(uid: str, god: str) -> str:
    """Structural per-deity scoping: the deity is baked into the key, so a
    query can never accidentally hand Krishna's note to Khatu Shyam."""
    return f"{uid}__{(god or 'unknown').strip().lower()}"


def _ref(db: AsyncClient, uid: str, god: str):
    return db.collection(_COLLECTION).document(_doc_id(uid, god))


async def get_memory(db: AsyncClient, uid: str, god: str) -> str:
    """What THIS deity remembers about THIS devotee. "" if nothing yet."""
    if not uid or not god:
        return ""
    try:
        doc = await _ref(db, uid, god).get()
        return ((doc.to_dict() or {}) if doc.exists else {}).get("memory", "") or ""
    except Exception as exc:  # noqa: BLE001 — memory is best-effort, never break a turn
        logger.warning("devotee_memory_load_failed", uid=uid, god=god, error=str(exc))
        return ""


async def set_memory(db: AsyncClient, uid: str, god: str, memory: str) -> None:
    if not uid or not god:
        return
    try:
        await _ref(db, uid, god).set(
            {
                "memory": (memory or "").strip(),
                "updated_at": datetime.now(timezone.utc),
                # Stored so account deletion can find every deity's note by uid
                # (see delete_memory) — never used for reads.
                "uid": uid,
                "god": god,
            },
            merge=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_save_failed", uid=uid, god=god, error=str(exc))


async def delete_memory(db: AsyncClient, uid: str, god: str | None = None) -> None:
    """Account-deletion cleanup. With a god, delete that one note; without,
    delete every deity's note for this devotee. MUST be wired into the
    account-deletion path, because this DB is not the one the server erases."""
    if not uid:
        return
    try:
        if god:
            await _ref(db, uid, god).delete()
            return
        # All deities for this uid. Match on the uid field every note carries
        # (set_memory): Firestore rejects a __name__ range given as plain strings
        # ("400 __key__ filter value must be a Key"), and the except below
        # swallowed that, so account deletion silently removed nothing.
        stream = db.collection(_COLLECTION).where(filter=FieldFilter("uid", "==", uid)).stream()
        async for doc in stream:
            await doc.reference.delete()
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_delete_failed", uid=uid, god=god, error=str(exc))


# ─────────────────────────────────────────────────────────────────────────────
# Summarisation — rewrite the running note after a turn. Copied in spirit from
# TTG's _MEMORY_PROMPT, but focused on what HareHare's returning-user update-ask
# needs: the problem(s) carried, the remedy given, and whether it was resolved.
# The actual LLM call is passed IN (summarize_fn) so this module does not import
# the LLM service (avoids a circular import); chat.py wires it to the cheap
# suggestions/flash provider.
# ─────────────────────────────────────────────────────────────────────────────

MEMORY_SUMMARY_PROMPT = """\
You keep a short private note about a devotee this deity speaks with, so the \
deity can remember them next time and ask how things have gone. Rewrite the note \
to include anything new worth remembering from the latest conversation.

Keep ONLY what a caring guru would remember:
- The problem(s) the devotee is carrying (job, marriage, grief, health, money, fear, guilt, etc.).
- The remedy the deity gave (which chant/puja), and whether the devotee seemed to act on it.
- Whether the last problem seems ongoing or resolved.
- Concrete life facts they stated: people they named and who they are, their work, their situation.

Rules:
- Write plain factual lines, newest understanding first. No flourish, no advice, no scripture.
- Record ONLY what the devotee actually said or what the deity actually gave — never invent or infer.
- Do NOT record anything about self-harm or a crisis — leave that out of the note entirely.
- Keep it under 1000 characters. If over, drop the oldest lines.
- Return ONLY the rewritten note text, nothing else.
"""


def _format_transcript(history: list[dict], max_msgs: int = 12) -> str:
    lines: list[str] = []
    for m in history[-max_msgs:]:
        role = "Devotee" if m.get("role") == "user" else "Deity"
        content = (m.get("content") or "").strip()
        if content:
            lines.append(f"{role}: {content}")
    return "\n".join(lines)


async def update_memory(
    db: AsyncClient,
    uid: str,
    god: str,
    history: list[dict],
    summarize_fn,
) -> None:
    """Summarise the conversation into the running note and save it.

    Runs as a fire-and-forget background task (see chat.py) so it never slows a
    reply. `summarize_fn(system_prompt, user_text) -> str` is an async callable
    the caller provides (the cheap flash provider). Best-effort: on any failure
    the existing note is left untouched.
    """
    if not uid or not god or not history:
        return
    try:
        existing = await get_memory(db, uid, god)
        transcript = _format_transcript(history)
        if not transcript:
            return
        user_text = (
            f"EXISTING NOTE (may be empty):\n{existing or '(none yet)'}\n\n"
            f"LATEST CONVERSATION:\n{transcript}\n\n"
            f"Rewrite the note now."
        )
        note = await summarize_fn(MEMORY_SUMMARY_PROMPT, user_text)
        note = (note or "").strip()
        if not note:
            return
        if len(note) > MEMORY_MAX_CHARS:
            note = note[:MEMORY_MAX_CHARS].rsplit("\n", 1)[0]
        await set_memory(db, uid, god, note)
        logger.info("devotee_memory_updated", uid=uid, god=god, chars=len(note))
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_update_failed", uid=uid, god=god, error=str(exc))
