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

import re
from datetime import date, datetime, timedelta, timezone

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1.base_query import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)

# Hard ceiling on the stored note. Small on purpose: it is injected into the
# prompt and a weak model uses a short, factual note better than a long one.
MEMORY_MAX_CHARS = 1200

_COLLECTION = "devotee_memory"
# V25 problem records and their silent run log live in the same database. Named
# here (not imported from devotee_issues, which imports this module) so account
# deletion can clear them with the note.
_ISSUE_COLLECTIONS = ("devotee_issues", "devotee_issue_labels")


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


async def set_memory(db: AsyncClient, uid: str, god: str, memory: str, lang: str | None = None) -> None:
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
                # The devotee's language (hindi / hinglish / en), so the next visit
                # opens in it even if their first message shows none ("Radhe Radhe").
                **({"last_lang": lang} if lang else {}),
            },
            merge=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_save_failed", uid=uid, god=god, error=str(exc))


async def delete_memory(db: AsyncClient, uid: str, god: str | None = None) -> None:
    """Account-deletion cleanup. With a god, delete that one note; without,
    delete every deity's note for this devotee. The V25 problem records
    (`devotee_issues`) and their run log (`devotee_issue_labels`) go with it, for
    the same scope. MUST be wired into the account-deletion path, because this DB
    is not the one the server erases."""
    if not uid:
        return
    god_key = (god or "").strip().lower()
    try:
        if god:
            await _ref(db, uid, god).delete()
        else:
            # All deities for this uid. Match on the uid field every note carries
            # (set_memory): Firestore rejects a __name__ range given as plain strings
            # ("400 __key__ filter value must be a Key"), and the except below
            # swallowed that, so account deletion silently removed nothing.
            stream = db.collection(_COLLECTION).where(filter=FieldFilter("uid", "==", uid)).stream()
            async for doc in stream:
                await doc.reference.delete()
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_delete_failed", uid=uid, god=god, error=str(exc))
    # Each collection on its own, so one failure never leaves the others behind.
    for name in _ISSUE_COLLECTIONS:
        try:
            query = db.collection(name).where(filter=FieldFilter("uid", "==", uid))
            if god_key:
                query = query.where(filter=FieldFilter("god", "==", god_key))
            async for doc in query.stream():
                await doc.reference.delete()
        except Exception as exc:  # noqa: BLE001
            logger.warning("devotee_issues_delete_failed", uid=uid, god=god, collection=name, error=str(exc))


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

Write the note in EXACTLY these sections, in this order, leaving out any that are empty:
PERSON: facts about WHO they are — name, people they named and who those people are (e.g. "father"), work. NOT their problems (those go in ONGOING). Leave out if nothing is known.
ONGOING: each problem they are carrying — "YYYY-MM-DD first mentioned: <problem> — <latest state: ongoing / better / resolved>".
REMEDIES: each remedy the deity gave — "YYYY-MM-DD: <which chant/puja, count> — <done / not done / not yet known>". Write "not yet known" unless the devotee SAID whether they did it.
NOTES: small things worth remembering (a fear, a hope, a festival they keep, something they love).

Rules:
- Use TODAY'S DATE (given below) for anything new from the latest conversation; keep older dates as they are.
- Turn relative days into real dates: "kal" / "tomorrow" = today + 1, "parso" = today + 2, "Friday" = the coming Friday — e.g. "interview on 2026-09-30", never "kal interview hai".
- Record facts about the DEVOTEE only — never the deity's own words, blessings or promises.
- Record ONLY what the devotee actually said or what the deity actually gave — never invent or infer.
- Drop ONGOING items marked resolved more than 30 days before today.
- Do NOT record anything about self-harm or a crisis — leave that out of the note entirely.
- REMEDIES status: write "done" ONLY if the devotee said they have ALREADY done it. Agreeing to start is "not yet known, agreed to start YYYY-MM-DD".
- A plan stays a plan: never write that the devotee started or did something unless they said it already happened.
- REMEDIES lists only chants, pujas, practices or verses the deity gave. A wish or a hope goes in NOTES.
- Write each fact once. If a line already says it, do not write it again. Write each section heading once.
- Plain factual lines. No flourish, no advice, no scripture.
- Keep it under 1000 characters; if over, shorten NOTES first, then the oldest items.
- Return ONLY the rewritten note, nothing else.
"""


def _format_transcript(history: list[dict], max_msgs: int = 20) -> str:
    lines: list[str] = []
    for m in history[-max_msgs:]:
        role = "Devotee" if m.get("role") == "user" else "Deity"
        content = (m.get("content") or "").strip()
        if content:
            lines.append(f"{role}: {content}")
    return "\n".join(lines)


# When to refresh the note. The server opens a new websocket per message, so the
# RAG engine can't see a session "end". Refresh after every 2 devotee messages
# (2nd, 4th, 6th…) — a pair gives the summariser enough context, a lone "hi" is
# skipped ([TG-M35]) — and on the turn a remedy is given (so the update-ask can
# name it). Ceiling: an odd last message waits for the next session's first pair.
def should_update(convo: list[dict], stage: str | None) -> bool:
    if stage == "practice":
        return True
    n = sum(1 for m in convo if m.get("role") == "user")
    return n >= 2 and n % 2 == 0


# ── Note clean-up (code, after the model answers) ────────────────────────────
# The summariser sometimes repeats a section heading ("ONGOING:" twice) or writes
# the same NOTES line several times. The prompt rules ask it not to; this makes it so.
_SECTIONS = ("PERSON", "ONGOING", "REMEDIES", "NOTES")
_HEADER_RE = re.compile(r"^\s*(PERSON|ONGOING|REMEDIES|NOTES)\s*:\s*(.*)$", re.IGNORECASE)


def _norm_line(line: str) -> str:
    return " ".join(line.lower().split())


def tidy_note(note: str) -> str:
    """One section per heading, in the fixed order (PERSON, ONGOING, REMEDIES,
    NOTES); duplicate lines dropped (case-insensitive, whitespace-normalised).
    Lines before any heading stay at the top."""
    pre: list[str] = []
    by_section: dict[str, list[str]] = {name: [] for name in _SECTIONS}
    current = pre
    for raw in (note or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _HEADER_RE.match(line)
        if m:
            current = by_section[m.group(1).upper()]
            line = m.group(2).strip()
            if not line:
                continue
        current.append(line)

    seen: set[str] = set()

    def keep(lines: list[str]) -> list[str]:
        out = []
        for ln in lines:
            key = _norm_line(ln)
            if key not in seen:
                seen.add(key)
                out.append(ln)
        return out

    out_lines = keep(pre)
    for name in _SECTIONS:
        lines = keep(by_section[name])
        if lines:
            out_lines.append(f"{name}: {lines[0]}")
            out_lines.extend(lines[1:])
    return "\n".join(out_lines)


async def build_note(existing: str, history: list[dict], summarize_fn, today: date) -> str:
    """Rewrite the note from this session's messages. No database — lang_eval uses
    this directly to test two visits without writing to Firestore."""
    transcript = _format_transcript(history)
    if not transcript:
        return ""
    user_text = (
        f"TODAY'S DATE: {today.isoformat()}\n\n"
        f"EXISTING NOTE (may be empty):\n{existing or '(none yet)'}\n\n"
        f"LATEST CONVERSATION:\n{transcript}\n\n"
        f"Rewrite the note now."
    )
    note = tidy_note(((await summarize_fn(MEMORY_SUMMARY_PROMPT, user_text)) or "").strip())
    if len(note) > MEMORY_MAX_CHARS:
        note = note[:MEMORY_MAX_CHARS].rsplit("\n", 1)[0]
    return note


async def update_memory(
    db: AsyncClient,
    uid: str,
    god: str,
    history: list[dict],
    summarize_fn,
    lang: str | None = None,
) -> None:
    """Summarise the conversation into the running note and save it.

    Runs as a fire-and-forget background task (see chat.py) so it never slows a
    reply. Best-effort: on any failure the existing note is left untouched.
    """
    if not uid or not god or not history:
        return
    try:
        existing = await get_memory(db, uid, god)
        note = await build_note(existing, history, summarize_fn, _today_ist())
        if not note:
            return
        await set_memory(db, uid, god, note, lang)
        logger.info("devotee_memory_updated", uid=uid, god=god, chars=len(note))
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_update_failed", uid=uid, god=god, error=str(exc))


# ── Last seen ────────────────────────────────────────────────────────────────
# "You last spoke 4 days ago" needs the last visit, not the last summary (a short
# session never summarises). Stamped once per session, at its first message.
async def get_memory_record(
    db: AsyncClient, uid: str, god: str
) -> tuple[str, datetime | None, str | None]:
    """(note, last_seen_at, last_lang) for this devotee and deity; ("", None, None) if none."""
    if not uid or not god:
        return "", None, None
    try:
        doc = await _ref(db, uid, god).get()
        d = (doc.to_dict() or {}) if doc.exists else {}
        lang = d.get("last_lang") or await _lang_from_other_gods(db, uid)
        return d.get("memory", "") or "", d.get("last_seen_at"), lang
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_load_failed", uid=uid, god=god, error=str(exc))
        return "", None, None


# ── V20 greeting bank ────────────────────────────────────────────────────────
# Which of this god's 3–4 greetings the devotee saw last, so the next visit gets
# the next one (never the same twice in a row). One small field on the same
# per-(uid, deity) document; delete_memory clears it with the rest.
async def get_last_greeting(db: AsyncClient, uid: str, god: str) -> int | None:
    if not uid or not god:
        return None
    try:
        doc = await _ref(db, uid, god).get()
        v = ((doc.to_dict() or {}) if doc.exists else {}).get("last_greeting")
        return v if isinstance(v, int) else None
    except Exception as exc:  # noqa: BLE001 — a greeting must never fail on memory
        logger.warning("devotee_greeting_load_failed", uid=uid, god=god, error=str(exc))
        return None


async def set_last_greeting(db: AsyncClient, uid: str, god: str, index: int) -> None:
    if not uid or not god:
        return
    try:
        await _ref(db, uid, god).set({"last_greeting": index, "uid": uid, "god": god}, merge=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_greeting_save_failed", uid=uid, god=god, error=str(exc))


async def _lang_from_other_gods(db: AsyncClient, uid: str) -> str | None:
    """Language is about the person, not the god: on a first visit to a new god,
    use the language of their most recent conversation with ANY god. Only the
    language crosses over — each god's note stays its own."""
    best, best_at = None, None
    async for doc in db.collection(_COLLECTION).where(filter=FieldFilter("uid", "==", uid)).stream():
        d = doc.to_dict() or {}
        at = d.get("last_seen_at") or d.get("updated_at")
        if d.get("last_lang") and at and (best_at is None or at > best_at):
            best, best_at = d["last_lang"], at
    return best


async def start_session(db: AsyncClient, uid: str, god: str, session_id: str, summarize_fn) -> None:
    """First message of a session: stamp last_seen_at, remember this session id,
    and summarise the PREVIOUS session (see summarize_session). TTGF spots a new
    session by a 2-minute idle gap and summarises "the last N messages", which
    spans several old sessions ([TG-M35]); HareHare has real session ids, so the
    previous session is exactly one set of messages."""
    if not uid or not god:
        return
    try:
        ref = _ref(db, uid, god)
        doc = await ref.get()
        prev = ((doc.to_dict() or {}) if doc.exists else {}).get("last_session_id")
        await ref.set(
            {"last_seen_at": datetime.now(timezone.utc), "last_session_id": session_id,
             "uid": uid, "god": god},
            merge=True,
        )
        if prev and prev != session_id:
            await summarize_session(db, prev, uid, god, summarize_fn)
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_memory_session_start_failed", uid=uid, god=god, error=str(exc))


# ── Per-session summary rows ─────────────────────────────────────────────────
# One short summary per finished session, on chat_sessions/{id} (the doc whose
# messages subcollection holds the chat). Written ONCE, never rewritten, so detail
# can't blur over time the way a single rolling note does. Groundwork for keyword
# search over old sessions and for training data later.
SESSION_SUMMARY_PROMPT = """\
Summarise this ONE conversation between a devotee and the deity in 2 to 4 plain lines:
- what the devotee brought (the problem, the people involved);
- what the deity gave (the teaching's theme; any remedy by its exact name and count, e.g. "Om Krishnaya Namah, 21 times");
- how the devotee seemed by the end.
Turn relative days into real dates using DATE ("kal" = DATE + 1, "Friday" = the coming Friday).
Only what was actually said. No advice, no scripture text. Leave out anything about self-harm.
Return ONLY the lines.
"""
MIN_SESSION_MESSAGES = 4  # [TG-M35]: a "hi" and a reply are not worth a summary


async def summarize_session(db: AsyncClient, session_id: str, uid: str, god: str, summarize_fn) -> None:
    ref = db.collection("chat_sessions").document(session_id)
    doc = await ref.get()
    if doc.exists and (doc.to_dict() or {}).get("summary"):
        return  # written once, never rewritten
    msgs = [d.to_dict() async for d in ref.collection("messages").order_by("timestamp").stream()]
    if len(msgs) < MIN_SESSION_MESSAGES or any(m.get("stage") == "safety" for m in msgs):
        return
    day = msgs[0].get("timestamp")
    user_text = (
        f"DATE: {day.astimezone(IST).date().isoformat() if day else 'unknown'}\n\n"
        f"CONVERSATION:\n{_format_transcript(msgs, max_msgs=len(msgs))}"
    )
    summary = ((await summarize_fn(SESSION_SUMMARY_PROMPT, user_text)) or "").strip()
    if not summary:
        return
    await ref.set(
        {"summary": summary[:MEMORY_MAX_CHARS], "summarized_at": datetime.now(timezone.utc),
         "uid": uid, "god": god, "message_count": len(msgs)},
        merge=True,
    )
    logger.info("session_summary_written", session_id=session_id, god=god, messages=len(msgs))


IST = timezone(timedelta(hours=5, minutes=30))  # the app's users are in India


def _today_ist() -> date:
    return datetime.now(IST).date()
