# app/services/return_flow.py
#
# The return chat, on every V23-flow profile, OFF for users until the live switch is turned on
# (chat_settings.return_chat_enabled).
#
# This module plans one turn BEFORE the reply: it loads the person's problem
# records (devotee_issues), runs the small reader on what they just said, picks the
# ACTIVE problem, and says whether this turn is a RETURN turn (an older problem:
# chat_flow.decide_return_stage picks the step) or a FIRST-CHAT turn (a problem that
# began in this very session: the existing V23/V24 flow runs, but on that problem's
# replies only). Everything it returns is plain data; llm.py and chat.py read it.
#
# WHO DECIDES WHAT (Returning User Spec v4, section 3): code decides the step, the
# reader only labels what the person said (a failed or unparseable read changes
# nothing and never creates a problem), and the model chooses how to say it. The
# hidden notes (llm.py) carry only the step and facts from the record. Code writes
# no sentence on the return stages.
#
# THE MODE RULE, with no extra state: a problem whose record began in this session
# (and that has not been idle for 6 hours) runs the first-chat flow; an older
# problem runs the return flow.
#
# PRIVACY: nothing here logs a person's words, only labels and counts.
"""Return-chat planning: active problem, mode, verse choice, facts for the prompt."""
from __future__ import annotations

import copy
import time
import uuid
from datetime import date, datetime, timezone

from app.services import astro_text, chat_flow, devotee_issues as di, devotee_memory
from app.utils.logging import get_logger

logger = get_logger(__name__)

_GIVEN_SHOWN = 5          # practices listed as "already given"
_GIVEN_CHARS = 140


# ── a visit ──────────────────────────────────────────────────────────────────

def _ts(message: dict) -> datetime | None:
    t = message.get("timestamp")
    return di._aware(t) if isinstance(t, datetime) else None


def current_visit(history: list[dict], now: datetime) -> list[dict]:
    """The messages of THIS visit. A visit starts at a return, or when the gap since
    the previous message in the same session is 6 hours or more (message
    timestamps). If the last message is itself 6 hours or more old, this message
    starts a new visit and nothing before it belongs to it."""
    history = history or []
    cut, prev = 0, None
    for i, m in enumerate(history):
        t = _ts(m)
        if t is None:
            continue
        if prev is not None and t - prev >= di.RETURN_GAP:
            cut = i
        prev = t
    if prev is not None and now - prev >= di.RETURN_GAP:
        return []
    return history[cut:]


# ── facts from a record ──────────────────────────────────────────────────────

def point_text(issue: dict, point_id: str | None) -> str:
    for p in issue.get("points") or []:
        if p.get("id") == point_id:
            return p.get("text") or ""
    return ""


def opening_point(issue: dict, today: date) -> str:
    """What the opening asks about: compute_next_point (an event whose date has come
    or passed, then a plan, then the situation or worry), else the problem itself."""
    text = point_text(issue, di.compute_next_point(issue, today))
    return text or (issue.get("summary") or "")


def practice_text(issue: dict) -> str:
    return ((issue.get("active_practice") or {}).get("text") or "").strip()


def practices_given(issue: dict) -> str:
    """The practices already given on this problem, newest first, for the note."""
    rows = ([issue["active_practice"]] if issue.get("active_practice") else []) \
        + list(reversed(issue.get("past_steps") or []))
    seen, out = set(), []
    for r in rows:
        text = " ".join((r.get("text") or "").split())[:_GIVEN_CHARS]
        if text and text not in seen:
            seen.add(text)
            out.append(text)
    return " | ".join(out[:_GIVEN_SHOWN]) or "none"


def memory_facts(issue: dict) -> str:
    """Facts only, for the prompt's memory block: the problem, what they shared that
    has not been answered, the practice, and how it went last time."""
    lines = [f"THE PROBLEM IN HAND: {issue.get('summary') or ''}"]
    open_points = [p for p in issue.get("points") or [] if not p.get("answered")]
    if open_points:
        lines.append("WHAT THEY SHARED THAT YOU HAVE NOT YET FOLLOWED UP:")
        for p in open_points:
            when = f" (date {p['date']})" if p.get("kind") == "event" and p.get("date") else ""
            lines.append(f"- {p.get('kind')}: {p.get('text')}{when}")
    if issue.get("active_practice"):
        lines.append(f"THE PRACTICE YOU GAVE THEM: {practice_text(issue)}")
        if issue.get("did_practice_count"):
            lines.append(f"TIMES THEY SAID THEY DID IT: {issue['did_practice_count']}")
    last = next((e for e in reversed(issue.get("progress") or [])
                 if e.get("things") in di.THINGS or e.get("feeling_now")
                 or e.get("did_practice") in di.DID_PRACTICE), None)
    if last:
        bits = []
        if last.get("things") in di.THINGS:
            bits.append(f"things were {last['things']}")
        if last.get("feeling_now"):
            bits.append(f"they felt {last['feeling_now']}")
        if last.get("did_practice") in di.DID_PRACTICE:
            bits.append(f"practice: {last['did_practice']}")
        lines.append(f"HOW IT WAS LAST TIME ({last.get('date')}): " + "; ".join(bits))
    lines.append(f"VISITS ON THIS PROBLEM SO FAR: {issue.get('visits', 0)}")
    return "\n".join(lines)


# ── the verse ────────────────────────────────────────────────────────────────

def verse_query(summary: str, query: str) -> str:
    """A new session has no context, so the search is the problem plus the latest message."""
    return " ".join(f"{summary or ''} {query or ''}".split())


def verse_ids(issue: dict) -> set[str]:
    return {i for v in issue.get("verses") or [] for i in v.get("source_ids") or []}


def pick_verse(chunks: list, issue: dict) -> tuple[list, bool]:
    """(the one passage to give, reused). Passages already given on this problem are
    removed and the top remaining one is the only context and source. If none
    remain, the retrieved passage given longest ago is used again (reused=True)."""
    if not chunks:
        return [], False
    given = verse_ids(issue)
    fresh = [c for c in chunks if c.chunk_id not in given]
    if fresh:
        return fresh[:1], False
    when: dict[str, str] = {}
    for v in issue.get("verses") or []:
        for i in v.get("source_ids") or []:
            when.setdefault(i, v.get("date") or "")
    return [min(chunks, key=lambda c: when.get(c.chunk_id, ""))], True


# ── planning ─────────────────────────────────────────────────────────────────

def _last_tagged(history: list[dict], known: set[str]) -> str | None:
    for m in reversed(history or []):
        if m.get("role") == "assistant" and m.get("issue_id") in known:
            return m["issue_id"]
    return None


def _tagged_flow(history: list[dict], issue_id: str) -> tuple[list[dict], list[str]]:
    """The replies tagged with one problem (stage + text, the shape the stage machine
    reads) and the person's messages that drew them."""
    replies, users = [], []
    for i, m in enumerate(history or []):
        if m.get("role") != "assistant" or m.get("issue_id") != issue_id:
            continue
        replies.append({"content": m.get("content") or "", "stage": m.get("stage")})
        prior = history[i - 1] if i else None
        if prior and prior.get("role") == "user":
            users.append(prior.get("content") or "")
    return replies, users


def may_open(plan: dict | None, now: datetime | None = None) -> bool:
    """May the god speak first when a chat opens? Only on a return: the return flow has this
    problem at its opening step and the person has been away for a full visit gap. Switch off,
    no record, a sensitive chat or a failure all come here as plan=None: the god stays silent."""
    if not plan or plan.get("mode") != "return" or plan.get("stage") != chat_flow.R_OPEN:
        return False
    last = (plan.get("issue") or {}).get("last_activity_at")
    return (now or datetime.now(timezone.utc)) - di._aware(last) >= di.RETURN_GAP


async def plan_turn(db, uid: str, god: str, session_id: str, history: list[dict], query: str,
                    read_fn, *, opening: bool = False, now: datetime | None = None,
                    trophies: bool = False, chat_lang: str | None = None,
                    app_lang: str | None = None) -> dict | None:
    """The plan for one turn under v25, or None = nothing to change: no records, or
    not a return chat (every record began in this very session), or a sensitive
    session, or any failure. A None plan is exactly today's (v24) chat.

    {"mode": "return"|"first", "issue_id", "stage" (return only), "flow_replies" and
     "flow_user_msgs" (first only), "facts", "point", "practice", "given",
     "pre_read" (hand to devotee_issues.process_turn so it does not read again),
     "issue" (the record as it stood before this message)}"""
    if not (uid and god and session_id):
        return None
    try:
        return await _plan(db, uid, god.strip().lower(), session_id, history or [], query, read_fn,
                           opening, now or datetime.now(timezone.utc), trophies=trophies, chat_lang=chat_lang,
                           app_lang=app_lang)
    except Exception as exc:  # noqa: BLE001, a planning failure must never block a turn
        logger.warning("v25_plan_failed", error=type(exc).__name__)
        return None


async def _plan(db, uid, god, session_id, history, query, read_fn, opening, now, *,
                trophies: bool = False, chat_lang: str | None = None,
                app_lang: str | None = None) -> dict | None:
    if di.session_is_sensitive(history, query, None):
        return None
    issues = await di.load_issues(db, uid, god)
    if not issues:
        return None
    is_return, _gap = di.detect_return(issues, session_id, now)
    if not is_return:
        return None
    today = devotee_memory._today_ist()
    visit = current_visit(history, now)
    first_of_visit = not any(m.get("role") == "user" for m in visit)

    # The reader, before the reply: every message except a plain acknowledgement, always on
    # the first message of a visit. Any failure leaves reading=None: no record changes.
    reading, ms = None, None
    if not opening and read_fn is not None and di.messages_to_read(True, first_of_visit, history, query, None, []):
        god_msg = next((m.get("content") or "" for m in reversed(history) if m.get("role") == "assistant"), "")
        prompt = di.build_reader_prompt(issues, astro_text.strip_chart_block(god_msg), query.strip()[:500], today)
        t0 = time.monotonic()
        try:
            raw = await read_fn(prompt)
        except Exception as exc:  # noqa: BLE001, a failed read changes nothing and never counts as new
            logger.warning("v25_reader_failed", error=type(exc).__name__)
            raw = None
        ms = round((time.monotonic() - t0) * 1000)
        known_points = [p["id"] for i in issues for p in i["points"] if not p.get("answered")]
        reading = di.parse_reader(raw, [i["issue_id"] for i in issues], known_points)
        if reading is None and raw:
            logger.warning("v25_reader_unparsed", session_id=session_id, ms=ms)

    before = {i["issue_id"]: copy.deepcopy(i) for i in issues}
    after = issues
    item_ids: list[str | None] = []
    if reading is not None:
        for it in reading["items"]:
            if it["kind"] == "new":
                it.setdefault("issue_id", "i" + uuid.uuid4().hex[:7])      # the reply is tagged with it
        after = copy.deepcopy(issues)                                       # the real merge runs after the reply
        item_ids = di.merge_reading(after, reading, uid, god, session_id, now, today)["item_issue_ids"]

    # The active problem: the reading; else the last reply's problem; else the most recent live one.
    # "unclear" and "none" are not a reading of a problem, so they stay on the current one.
    known = {i["issue_id"] for i in after}
    active_id = None
    if reading and reading["clarity"] == "clear":
        # A new problem wins over a claim about an old one in the same message ("that is over, but now ...").
        new_ids = [x for it, x in zip(reading["items"], item_ids) if x and it["kind"] == "new"]
        active_id = next(iter(new_ids), None) or next((x for x in item_ids if x), None)
    active_id = active_id or _last_tagged(history, known)
    if not active_id:
        live = [i for i in issues if i["status"] in di._LIVE]
        active_id = max(live, key=lambda i: di._aware(i.get("last_activity_at")))["issue_id"] if live else None
    if not active_id:
        return None
    rec = next(i for i in after if i["issue_id"] == active_id)
    old = before.get(active_id)

    plan = {
        "issue_id": active_id, "pre_read": {"reading": reading, "ms": ms}, "reading_ok": reading is not None,
        "facts": memory_facts(old or rec), "issue": old or rec, "opening": opening,
        "summary": rec.get("summary") or "",
    }
    began_here = old is None or (
        bool(old["sessions"]) and old["sessions"][0] == session_id
        and now - di._aware(old.get("last_activity_at")) < di.RETURN_GAP)
    if began_here:
        replies, users = _tagged_flow(history, active_id)
        plan.update(mode="first", flow_replies=replies, flow_user_msgs=users, stage=None)
        return plan

    # An older problem: the return flow.
    mine = [m for m in visit if m.get("role") == "assistant" and m.get("issue_id") == active_id]
    replies = [{"content": m.get("content") or "", "stage": m.get("stage")} for m in mine]
    mentioned = bool(reading and reading["did_practice"] != "unknown") or any(
        e.get("session_id") == session_id and e.get("did_practice") in di.DID_PRACTICE
        for e in old["progress"])
    stage = chat_flow.decide_return_stage(
        replies, query, reading, has_practice=bool(old.get("active_practice")),
        practice_mentioned=mentioned, seed=active_id)
    # Win trophies (behind trophies_enabled): a win step, when the reader's labels call for one,
    # comes before the normal return step. On the celebrate step the trophy line is picked now,
    # so it rides on this reply.
    if trophies:
        win = chat_flow.decide_win_stage(replies, reading, active_id,
                                         solved=old.get("status") == di.STATUS_SOLVED)
        if win:
            stage = win
            if win == chat_flow.R_WIN:
                plan["trophy"] = await pick_trophy(old, god, query, chat_lang, read_fn,
                                                   di.owned_lines(issues), today, app_lang=app_lang)
            logger.info("trophy_step", stage=win, topic=old.get("topic"))
    plan.update(
        mode="return", stage=stage, point=opening_point(old, today), practice=practice_text(old),
        given=practices_given(old),
    )
    return plan


async def pick_trophy(issue: dict, god: str, query: str, chat_lang: str | None, read_fn,
                      owned: list[str], today: date, app_lang: str | None = None) -> dict:
    """The trophy for a problem being solved now. Gemini picks one approved line; a failed or
    invalid pick falls back to the first approved line this person does not have yet."""
    lang = di.trophy_lang(chat_lang, app_lang)
    choices = di.trophy_choices(issue.get("topic"), lang, owned)
    line = None
    if read_fn is not None and len(choices) > 1:
        try:
            raw = await read_fn(di.pick_prompt(issue.get("summary") or "", (query or "").strip(), choices))
            line = di.parse_pick(raw, choices)
        except Exception as exc:  # noqa: BLE001, a failed pick only means the fallback line
            logger.warning("trophy_pick_failed", error=type(exc).__name__)
    return di.make_trophy(issue, god, line or choices[0], lang, today)
