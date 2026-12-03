# app/services/devotee_issues.py
#
# V25 Phase A, problem memory: what ONE deity knows about EACH problem ONE devotee
# has brought, kept as a record per problem (Returning User Spec v4, section 4).
#
# SILENT BY DESIGN: nothing here is read by the chat. No prompt, stage, greeting,
# verse choice or reply changes because of these records. They are written in the
# background after the reply and the history write (see chat.py), so a reply can
# never wait on them. Phase B (the return chat) will be the first reader.
#
# WHO DECIDES WHAT (spec section 3): code decides. The helper model only LABELS
# what the person said, into fixed answers (ISSUE_READER_PROMPT). Code validates
# every label (parse_reader), drops anything invalid, and owns every status,
# count, date and limit (merge_reading and the functions below). A failed or
# unparseable read does nothing, and never creates a problem.
#
# WHERE IT LIVES: the rag-engine Firestore database (harehare-ai), collection
# `devotee_issues`, document id f"{uid}__{god}__{issue_id}", the god normalised
# exactly like devotee_memory._doc_id. A second collection, `devotee_issue_labels`,
# is the silent run log: labels only, never a person's words, so the owner can
# compare labels with the chat later. Account deletion clears both
# (devotee_memory.delete_memory).
#
# PRIVACY: a person's words are stored only as the short point texts the reader
# wrote (inside the record, deletable with the account). They are never logged:
# logs carry counts and label values only.
"""Per-(devotee, deity) problem records: reader, validation, merge rules, recorded facts."""
from __future__ import annotations

import json
import re
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from google.api_core import exceptions as gexc
from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1.base_query import FieldFilter

from app.services import astro_text, chat_flow, devotee_memory, safety
from app.utils.logging import get_logger

logger = get_logger(__name__)

ISSUES_COLLECTION = "devotee_issues"
LABELS_COLLECTION = "devotee_issue_labels"

# Status is code-owned. Phase A moves a record only between open, improving and
# paused; it never sets "solved" (a person's claim is stored, not acted on).
STATUS_OPEN = "open"
STATUS_IMPROVING = "improving"
STATUS_SOLVED = "solved"
STATUS_PAUSED = "paused"
_LIVE = (STATUS_OPEN, STATUS_IMPROVING)

KINDS = ("situation", "feeling", "plan", "event", "worry", "person", "change")
TOPICS = (
    "love or partner", "marriage", "job or exams", "family", "money debt or business",
    "health or fertility", "devotion", "grief", "other",
)
SENSITIVITIES = ("normal", "grief")      # grief = a death only; a breakup is normal
ITEM_KINDS = ("same", "new", "resolved_claim")
CLARITIES = ("clear", "unclear", "none")
THINGS = ("better", "same", "worse")
DID_PRACTICE = ("yes", "partly", "no")
CONFIRMS = ("yes", "no", "unknown")

RETURN_GAP = timedelta(hours=6)      # spec section 6 / 14.1: a gap this long is a new visit
MAX_OPEN = 3                         # open or improving per devotee + god (spec section 4)
MAX_POINTS = 10                      # per problem (spec section 14.2)
MAX_ITEMS = 2
MAX_READER_POINTS = 3
_RAW_SCAN = 10                       # entries looked at; the first valid ones up to the cap are kept
_SUMMARY_WORDS = 8
_POINT_WORDS = 12
_FEELING_WORDS = 6
_PRACTICE_CHARS = 200
_QUOTED_CHARS = 300
_LIST_CAP = 50                       # past_steps / verses / progress: bounds the document size
_SESSIONS_CAP = 100
_VERSE_STAGES = (chat_flow.C_VERSE, chat_flow.L_VERSE, chat_flow.WISDOM)


# ─────────────────────────────────────────────────────────────────────────────
# The reader prompt (verbatim from the spec). It contains braces, so the
# placeholders are filled with .replace, never str.format (build_reader_prompt).
# ─────────────────────────────────────────────────────────────────────────────

ISSUE_READER_PROMPT = """\
You read a conversation between a person and their god. You do not answer them. You only write down what the PERSON said, as labels. Read Hindi, Hinglish, English, typos and voice typing the way a person would.

TODAY: {today}

PROBLEMS ALREADY ON RECORD:
{problems}

ACTIVE PRACTICE: {practice}

THE GOD'S LAST MESSAGE:
{god_message}

WHAT THE PERSON JUST SAID:
{person_message}

Use only what the person said. Never record the god's words, blessings or promises. Never guess or infer. Leave out anything about self-harm.

Return ONLY one JSON object with these keys:

"clarity": "clear" if you can tell which problem they mean or that they named one. "unclear" only if you cannot tell whether the message is about an old problem or a new one, and then leave items empty. "none" if they named no problem and gave no update.

"items": a list of at most 2 things, each {"ref": "...", "kind": "..."}.
- ref is the id of a problem on record, or "new".
- kind "same": an update on that problem, a result of the same situation, or a feeling about it.
- kind "new": a different person, event or situation that needs different help. ref must be "new". Also give "summary" (at most 8 plain words, no names), "topic" (one of: love or partner, marriage, job or exams, family, money debt or business, health or fertility, devotion, grief, other) and "sensitivity" ("grief" only if it is about a death, otherwise "normal").
- kind "resolved_claim": they say that problem on record is over: what they wanted has happened, or it no longer troubles them. When the problem is about a death, it is over only when they say they have found peace or can carry on.

"points": a list of at most 3 specific things about their life worth asking about later, each {"ref": "<problem id or new>", "kind": "...", "text": "at most 12 words, close to their own words", "date": "YYYY-MM-DD or null"}. Thanks, greetings, replies to the god and requests to the god are not points.
- situation: what is going on.
- feeling: how they said they feel.
- plan: something they said they will do. A plan stays a plan until they say it happened.
- event: something with a date. Turn relative days into a real date using TODAY: a weekday means the next time that day comes.
- worry: what they fear or carry.
- person: someone involved and who they are to them.
- change: what has changed since last time.

"answered_points": ids of points on record whose outcome this message tells. An event is answered only when they say how it went. Otherwise an empty list.

"things": "better", "same", "worse" if they said how things are going. Otherwise "unknown".

"feeling_now": how they say they feel now, in their own words, at most 6 words, or "".

"did_practice": "yes" only if they said they already did the active practice. "partly" if they said they did some of it. "no" if they said they did not. Otherwise "unknown". Agreeing to do it later is "unknown".

"asks_for_practice": true only if they are asking the god for something new or more to do. Otherwise false.

"confirms_solved": "yes" only if the god's last message asked whether a problem is now fully solved and the person says it is. "no" if they say it is not, or not yet. Otherwise "unknown".
"""


def _defang(text: str) -> str:
    """The person's words may hold braces; a later .replace must not read them as a placeholder."""
    return (text or "").replace("{", "(").replace("}", ")")


def format_problems(issues: list[dict]) -> str:
    """`id | status | summary`, then one line per unanswered point. "none" if no
    open, improving or paused problem."""
    blocks: list[str] = []
    for i in issues:
        if i.get("status") not in (STATUS_OPEN, STATUS_IMPROVING, STATUS_PAUSED):
            continue
        lines = [f"{i['issue_id']} | {i['status']} | {_defang(i.get('summary') or '')}"]
        for p in i.get("points") or []:
            if not p.get("answered"):
                lines.append(f"  {p['id']} | {p['kind']} | {_defang(p.get('text') or '')}")
        blocks.append("\n".join(lines))
    return "\n".join(blocks) if blocks else "none"


def format_practice(issues: list[dict]) -> str:
    """The active practice text with its problem id (the most recently active
    problem that has one), or "none"."""
    having = [i for i in issues if i.get("active_practice")]
    if not having:
        return "none"
    top = max(having, key=lambda i: _aware(i.get("last_activity_at")))
    return f"{_defang(top['active_practice'].get('text') or '')} (problem {top['issue_id']})"


def build_reader_prompt(
    issues: list[dict], god_message: str, person_message: str, today: date,
) -> str:
    return (
        ISSUE_READER_PROMPT
        .replace("{today}", f"{today:%A}, {today.isoformat()}")     # the weekday, so "Friday" lands on the right date
        .replace("{problems}", format_problems(issues))
        .replace("{practice}", format_practice(issues))
        .replace("{god_message}", _defang((god_message or "").strip()[:600]) or "(none)")
        .replace("{person_message}", _defang((person_message or "").strip()[:1200]))
    )


# ─────────────────────────────────────────────────────────────────────────────
# Parser: every field checked against its allowed values; anything invalid is
# dropped, never guessed.
# ─────────────────────────────────────────────────────────────────────────────

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _parse_date(value) -> date | None:
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _cap_words(text, words: int, chars: int) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join(text.split()[:words])[:chars].strip()


def parse_reader(raw, known_issue_ids, known_point_ids) -> dict | None:
    """The validated reading, or None when the output cannot be parsed at all.

    A parsed reading can still be empty: invalid items, points and labels are
    dropped one by one. An invalid clarity becomes "none" (creates nothing)."""
    s = (raw or "").strip() if isinstance(raw, str) else ""
    if not s:
        return None
    s = re.sub(r"```(?:json|JSON)?", "", s)
    m = re.search(r"\{.*\}", s, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    issue_ids = set(known_issue_ids or ())
    point_ids = set(known_point_ids or ())

    clarity = data.get("clarity")
    clarity = clarity.strip().lower() if isinstance(clarity, str) else ""
    if clarity not in CLARITIES:
        clarity = "none"

    items: list[dict] = []
    raw_items = data.get("items")
    for it in (raw_items if isinstance(raw_items, list) else [])[:_RAW_SCAN]:
        if len(items) >= MAX_ITEMS:
            break
        if not isinstance(it, dict):
            continue
        ref, kind = it.get("ref"), it.get("kind")
        if not isinstance(ref, str) or kind not in ITEM_KINDS:
            continue
        ref = ref.strip()
        if kind == "new":
            summary = _cap_words(it.get("summary"), _SUMMARY_WORDS, 80)
            if ref != "new" or not summary:
                continue
            topic = it.get("topic")
            topic = topic.strip().lower() if isinstance(topic, str) else ""
            sensitivity = it.get("sensitivity")
            sensitivity = sensitivity.strip().lower() if isinstance(sensitivity, str) else ""
            items.append({
                "ref": "new", "kind": "new", "summary": summary,
                "topic": topic if topic in TOPICS else "other",
                "sensitivity": sensitivity if sensitivity in SENSITIVITIES else "normal",
            })
        elif ref in issue_ids:
            items.append({"ref": ref, "kind": kind})
    # A named new problem is not "unclear". Real run (2026-11-04): "my father was taken to hospital"
    # came back as a new item with clarity "unclear", and the problem was lost.
    if any(it["kind"] == "new" for it in items):
        clarity = "clear"

    points: list[dict] = []
    raw_points = data.get("points")
    for p in (raw_points if isinstance(raw_points, list) else [])[:_RAW_SCAN]:
        if len(points) >= MAX_READER_POINTS:
            break
        if not isinstance(p, dict):
            continue
        ref, kind = p.get("ref"), p.get("kind")
        text = _cap_words(p.get("text"), _POINT_WORDS, 120)
        if not isinstance(ref, str) or kind not in KINDS or not text:
            continue
        ref = ref.strip()
        if ref != "new" and ref not in issue_ids:
            continue
        when = p.get("date")
        if kind == "event":
            if when in (None, "", "null"):
                when = None
            else:
                d = _parse_date(when)
                if d is None:
                    continue                      # an event date that is not a real date: drop the point
                when = d.isoformat()
        else:
            when = None
        points.append({"ref": ref, "kind": kind, "text": text, "date": when})

    answered: list[str] = []
    raw_answered = data.get("answered_points")
    for pid in raw_answered if isinstance(raw_answered, list) else []:
        if isinstance(pid, str) and pid.strip() in point_ids and pid.strip() not in answered:
            answered.append(pid.strip())

    things = data.get("things")
    things = things.strip().lower() if isinstance(things, str) else ""
    did = data.get("did_practice")
    did = did.strip().lower() if isinstance(did, str) else ""

    return {
        "clarity": clarity,
        "items": items,
        "points": points,
        "answered_points": answered,
        "things": things if things in THINGS else "unknown",
        "feeling_now": _cap_words(data.get("feeling_now"), _FEELING_WORDS, 60),
        "did_practice": did if did in DID_PRACTICE else "unknown",
        "asks_for_practice": data.get("asks_for_practice") is True,
        "confirms_solved": _confirms(data.get("confirms_solved")),
    }


def _confirms(value) -> str:
    v = value.strip().lower() if isinstance(value, str) else ""
    return v if v in CONFIRMS else "unknown"


# ─────────────────────────────────────────────────────────────────────────────
# Records. Pure functions over plain dicts (the Firestore shape), so every merge
# rule is testable with no database.
# ─────────────────────────────────────────────────────────────────────────────

_MIN_DT = datetime.min.replace(tzinfo=timezone.utc)


def _aware(dt) -> datetime:
    """A Firestore datetime as timezone-aware UTC; _MIN_DT if missing."""
    if not isinstance(dt, datetime):
        return _MIN_DT
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _norm_text(text: str) -> str:
    """Lower-case, punctuation to spaces, whitespace squeezed: the de-duplication key."""
    return " ".join(re.sub(r"[^\w\s]", " ", (text or "").lower()).split())


def doc_id(uid: str, god: str, issue_id: str) -> str:
    return f"{devotee_memory._doc_id(uid, god)}__{issue_id}"


def new_issue(uid: str, god: str, summary: str, topic: str, sensitivity: str, now: datetime,
              issue_id: str | None = None) -> dict:
    return {
        "uid": uid,
        "god": (god or "unknown").strip().lower(),
        "issue_id": issue_id or "i" + uuid.uuid4().hex[:7],
        "summary": summary,
        "topic": topic if topic in TOPICS else "other",
        "sensitivity": sensitivity if sensitivity in SENSITIVITIES else "normal",
        "status": STATUS_OPEN,
        "started_at": now,
        "last_activity_at": now,
        "visits": 0,
        "sessions": [],
        "points": [],
        "active_practice": None,
        "past_steps": [],
        "verses": [],
        "progress": [],
        "did_practice_count": 0,
        "resolved_claim_at": None,
        "next_point_id": None,
        # sessions in which a "yes, I did the practice" was already counted (once per session)
        "practice_counted_sessions": [],
        # Win trophies: set once, when the person confirms the problem is solved (mark_solved)
        "solved_at": None,
        "trophy": None,
    }


def _ensure_shape(d: dict) -> dict:
    """A loaded document (maybe a backfilled or older one) with every field present."""
    base = new_issue(d.get("uid", ""), d.get("god", ""), d.get("summary", ""), d.get("topic"),
                     d.get("sensitivity"), _MIN_DT)
    for k, v in base.items():
        d.setdefault(k, v)
    return d


def _touch(issue: dict, session_id: str, now: datetime) -> None:
    """A session touches a record. Visits +1 the first time this session does, or
    after a 6-hour gap; last_activity_at moves; a paused record reopens."""
    last = _aware(issue.get("last_activity_at"))
    new_session = session_id not in issue["sessions"]
    if new_session or (last != _MIN_DT and now - last >= RETURN_GAP):
        issue["visits"] += 1
    if new_session:
        issue["sessions"].append(session_id)
        del issue["sessions"][:-_SESSIONS_CAP]
    issue["last_activity_at"] = now
    if issue["status"] == STATUS_PAUSED:
        issue["status"] = STATUS_OPEN


def add_point(issue: dict, kind: str, text: str, when: str | None, session_id: str,
              now: datetime) -> tuple[bool, int]:
    """(added, dropped). Exact normalised text on the same record is dropped. Up to
    MAX_POINTS: when full the oldest answered point goes; if none is answered the
    new point is dropped instead (and counted, so the caller can log it)."""
    key = _norm_text(text)
    if not key or any(_norm_text(p["text"]) == key for p in issue["points"]):
        return False, 0
    points = issue["points"]
    if len(points) >= MAX_POINTS:
        oldest_answered = next((p for p in points if p.get("answered")), None)
        if oldest_answered is None:
            return False, 1
        points.remove(oldest_answered)
    points.append({
        "id": "p" + uuid.uuid4().hex[:6], "kind": kind, "text": text,
        "date": when if kind == "event" else None, "answered": False,
        "session_id": session_id, "created_at": now,
    })
    return True, 0


def compute_next_point(issue: dict, today: date) -> str | None:
    """The point to ask about next time: an unanswered event whose date has passed,
    is today or is tomorrow (nearest to today); else the newest unanswered plan;
    else the newest unanswered situation or worry; else None."""
    open_points = [p for p in issue.get("points") or [] if not p.get("answered")]
    horizon = today + timedelta(days=1)
    events = []
    for p in open_points:
        d = _parse_date(p.get("date")) if p.get("kind") == "event" else None
        if d is not None and d <= horizon:
            events.append((abs((d - today).days), p))
    if events:
        best = min(e[0] for e in events)
        return [p for dist, p in events if dist == best][-1]["id"]       # newest of the nearest
    for kinds in (("plan",), ("situation", "worry")):
        match = [p for p in open_points if p.get("kind") in kinds]
        if match:
            return match[-1]["id"]
    return None


def _update_status(issue: dict) -> None:
    """improving after progress shows "better" on 2 visits in a row (the last two
    entries that carry a label); back to open after "worse". Never sets solved, and
    leaves solved and paused records alone."""
    labelled = [e["things"] for e in issue["progress"] if e.get("things") in THINGS]
    if issue["status"] == STATUS_OPEN and len(labelled) >= 2 and labelled[-2:] == ["better", "better"]:
        issue["status"] = STATUS_IMPROVING
    elif issue["status"] == STATUS_IMPROVING and labelled and labelled[-1] == "worse":
        issue["status"] = STATUS_OPEN


def _apply_progress(issue: dict, reading: dict, session_id: str, today: date) -> None:
    """One progress entry per session. A later non-unknown label overrides an earlier
    one in the same session. did_practice "yes" counts at most once per session."""
    things, feeling, did = reading["things"], reading["feeling_now"], reading["did_practice"]
    if things == "unknown" and not feeling and did == "unknown":
        return
    entry = next((e for e in issue["progress"] if e.get("session_id") == session_id), None)
    if entry is None:
        entry = {"date": today.isoformat(), "session_id": session_id, "things": "unknown",
                 "feeling_now": "", "did_practice": "unknown"}
        issue["progress"].append(entry)
        del issue["progress"][:-_LIST_CAP]
    if things != "unknown":
        entry["things"] = things
    if feeling:
        entry["feeling_now"] = feeling
    if did != "unknown":
        entry["did_practice"] = did
    if did == "yes" and session_id not in issue["practice_counted_sessions"]:
        issue["did_practice_count"] += 1
        issue["practice_counted_sessions"].append(session_id)
        del issue["practice_counted_sessions"][:-_SESSIONS_CAP]
    _update_status(issue)


def session_issue(issues: list[dict], session_id: str) -> dict | None:
    """The problem this session was last labelled with: the one it touched most recently."""
    mine = [i for i in issues if session_id in i["sessions"]]
    return max(mine, key=lambda i: _aware(i.get("last_activity_at"))) if mine else None


def _enforce_limit(issues: list[dict], touched: set[str], god: str) -> set[str]:
    """No more than MAX_OPEN open or improving per devotee + god: pause the least
    recently active, preferring one this turn did not touch. Never deletes."""
    changed: set[str] = set()
    while True:
        live = [i for i in issues if i["status"] in _LIVE and i["god"] == god]
        if len(live) <= MAX_OPEN:
            return changed
        pool = [i for i in live if i["issue_id"] not in touched] or live
        victim = min(pool, key=lambda i: _aware(i.get("last_activity_at")))
        victim["status"] = STATUS_PAUSED
        changed.add(victim["issue_id"])


def merge_reading(issues: list[dict], reading: dict, uid: str, god: str, session_id: str,
                  now: datetime, today: date) -> dict:
    """Apply one validated reading to the devotee's records (mutated in place, new
    records appended). Returns {"changed": set of issue ids, "created": n,
    "dropped_points": n}. Pure: no database, no clock."""
    god = (god or "unknown").strip().lower()
    by_id = {i["issue_id"]: i for i in issues}
    labelled_before = session_issue(issues, session_id)
    touched: list[dict] = []          # in order of first touch; the first is this turn's problem
    changed: set[str] = set()
    created = 0
    dropped = 0
    new_issue_rec: dict | None = None
    item_ids: list[str | None] = []   # the record each reading item landed on (None = skipped)

    def touch(issue: dict) -> None:
        _touch(issue, session_id, now)
        changed.add(issue["issue_id"])
        if issue not in touched:
            touched.append(issue)

    if reading["clarity"] == "clear":
        for it in reading["items"]:
            if it["kind"] == "new":
                key = _norm_text(it["summary"])
                # V25: the return chat gives a new problem its id BEFORE the reply (so the reply can be
                # tagged with it); a replayed merge (after a save conflict) finds the record by that id.
                same_summary = by_id.get(it.get("issue_id")) or next(
                    (i for i in issues if i["god"] == god and i["status"] != STATUS_SOLVED
                     and _norm_text(i["summary"]) == key), None)
                if same_summary is not None:
                    rec = same_summary                   # the same problem read twice: no duplicate
                else:
                    rec = new_issue(uid, god, it["summary"], it["topic"], it["sensitivity"], now,
                                    issue_id=it.get("issue_id"))
                    issues.append(rec)
                    by_id[rec["issue_id"]] = rec
                    created += 1
                touch(rec)
                new_issue_rec = new_issue_rec or rec
                item_ids.append(rec["issue_id"])
            else:
                rec = by_id.get(it["ref"])
                if rec is None:
                    item_ids.append(None)
                    continue
                item_ids.append(rec["issue_id"])
                touch(rec)
                if it["kind"] == "resolved_claim":
                    rec["resolved_claim_at"] = now       # stored only: Phase A never sets solved

    for p in reading["points"]:
        rec = new_issue_rec if p["ref"] == "new" else by_id.get(p["ref"])
        if rec is None:
            continue
        touch(rec)
        _, d = add_point(rec, p["kind"], p["text"], p["date"], session_id, now)
        dropped += d

    for pid in reading["answered_points"]:
        owner = next((i for i in issues if any(p["id"] == pid for p in i["points"])), None)
        if owner is None:
            continue
        for p in owner["points"]:
            if p["id"] == pid:
                p["answered"] = True
        touch(owner)

    target = touched[0] if touched else labelled_before
    if target is not None and (reading["things"] != "unknown" or reading["feeling_now"]
                               or reading["did_practice"] != "unknown"):
        _apply_progress(target, reading, session_id, today)
        changed.add(target["issue_id"])

    changed |= _enforce_limit(issues, {i["issue_id"] for i in touched}, god)
    for iid in changed:
        rec = by_id.get(iid) or next(i for i in issues if i["issue_id"] == iid)
        rec["next_point_id"] = compute_next_point(rec, today)
    return {"changed": changed, "created": created, "dropped_points": dropped,
            "target": target["issue_id"] if target else None, "item_issue_ids": item_ids}


# ── Facts the code records itself ────────────────────────────────────────────

def _first_quoted_line(text: str) -> str:
    for line in (text or "").split("\n"):
        if line.lstrip().startswith(">"):
            return line.lstrip().lstrip(">").strip()[:_QUOTED_CHARS]
    return ""


def record_practice(issue: dict, session_id: str, reply: str, today: date) -> bool:
    """A practice-stage reply becomes the active practice; the previous one moves to
    past_steps. Idempotent by session + content. True if the record changed."""
    text = (reply or "").strip()[:_PRACTICE_CHARS]
    if not text:
        return False
    seen = ([issue["active_practice"]] if issue["active_practice"] else []) + issue["past_steps"]
    if any(s.get("session_id") == session_id and s.get("text") == text for s in seen):
        return False
    if issue["active_practice"]:
        issue["past_steps"].append(issue["active_practice"])
        del issue["past_steps"][:-_LIST_CAP]
    issue["active_practice"] = {"date": today.isoformat(), "session_id": session_id, "text": text}
    return True


def record_verse(issue: dict, session_id: str, source_ids: list[str], reply: str, today: date) -> bool:
    """A reply that delivered a verse is appended to verses with its source ids and
    the first quoted line. Idempotent by session + content."""
    quoted = _first_quoted_line(reply)
    ids = [s for s in (source_ids or []) if isinstance(s, str)]
    if not quoted:
        return False
    if any(v.get("session_id") == session_id and v.get("quoted") == quoted and v.get("source_ids") == ids
           for v in issue["verses"]):
        return False
    issue["verses"].append({"date": today.isoformat(), "session_id": session_id,
                            "source_ids": ids, "quoted": quoted})
    del issue["verses"][:-_LIST_CAP]
    return True


def apply_facts(issue: dict, session_id: str, replies: list[dict], today: date) -> bool:
    """Record practices and verses from the god's replies (oldest first) on one
    problem. Only the practice STAGE counts as a practice (talk-step suggestions
    such as v_talk:step are not). A verse needs a stage that delivers one AND a
    verse actually in the text."""
    changed = False
    for r in replies:
        base = chat_flow.base_stage(r.get("stage"))
        content = r.get("content") or ""
        if base == chat_flow.PRACTICE:
            changed |= record_practice(issue, session_id, content, today)
        elif base in _VERSE_STAGES and chat_flow._has_verse(content):
            changed |= record_verse(issue, session_id, list(r.get("source_ids") or []), content, today)
    return changed


# ── When to read ─────────────────────────────────────────────────────────────

def detect_return(issues: list[dict], session_id: str, now: datetime) -> tuple[bool, bool]:
    """(is_return, gap_in_session). A return chat: this person already has a record
    with this god from before this visit, i.e. this session is not in the record's
    sessions, or the record's last activity is 6 hours or more ago.

    Read literally, "this session is not in the record's sessions" turns false the
    moment the first message touches the record, which would end the return chat
    after one message. So a record that already held an EARLIER session (its first
    session is not this one) keeps the chat a return chat for the whole visit. A
    chat is a first chat only while every record began in this very session. Backfilled
    records start with the session "backfill" so they count as earlier."""
    if not issues:
        return False, False
    last = max(_aware(i.get("last_activity_at")) for i in issues)
    gap = now - last >= RETURN_GAP
    gap_in_session = gap and any(session_id in i["sessions"] for i in issues)
    began_here = all(i["sessions"] and i["sessions"][0] == session_id for i in issues)
    return gap or not began_here, gap_in_session


def messages_to_read(is_return: bool, first_of_visit: bool, history: list[dict], query: str,
                     stage: str | None, convo: list[dict]) -> list[str]:
    """The person's messages to hand the reader this turn; [] means no read.

    Return chat: every message except a plain acknowledgement, but always the first
    message of the visit (even a bare "yes"). The acknowledgement check only saves cost.
    First chat: only at the existing devotee_memory.should_update moments, with the
    person's messages since the last read (the last two at the 2nd/4th/6th message,
    the one message on a practice turn)."""
    mine = [m.get("content") or "" for m in history if m.get("role") == "user"] + [query]
    if is_return:
        if first_of_visit or not chat_flow.is_acknowledgment(query):
            return [query]
        return []
    if not devotee_memory.should_update(convo, stage):
        return []
    return mine[-2:] if len(mine) % 2 == 0 else mine[-1:]


def session_is_sensitive(history: list[dict], query: str, stage: str | None) -> bool:
    """Any crisis match on a person's message in this session, or a safety-stage reply:
    the reader does not run at all (the same bar as the crisis reply itself)."""
    if safety.detect_crisis(query) or chat_flow.base_stage(stage) == chat_flow.SAFETY:
        return True
    return any(
        (m.get("role") == "user" and safety.detect_crisis(m.get("content") or ""))
        or (m.get("role") == "assistant" and chat_flow.base_stage(m.get("stage")) == chat_flow.SAFETY)
        for m in history
    )


def label_summary(reading: dict) -> dict:
    """The reader's output minus every free-text field: labels, ids and counts only."""
    counts: dict[str, int] = {}
    for p in reading["points"]:
        counts[p["kind"]] = counts.get(p["kind"], 0) + 1
    return {
        "clarity": reading["clarity"],
        "items": [{"ref": it["ref"], "kind": it["kind"]} for it in reading["items"]],
        "things": reading["things"],
        "did_practice": reading["did_practice"],
        "asks_for_practice": reading["asks_for_practice"],
        "confirms_solved": reading.get("confirms_solved", "unknown"),
        "points": len(reading["points"]),
        "points_by_kind": counts,
        "answered_points": len(reading["answered_points"]),
        "has_feeling_now": bool(reading["feeling_now"]),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Firestore
# ─────────────────────────────────────────────────────────────────────────────

class SaveConflict(Exception):
    """A record changed (or appeared) between the load and the save: another turn wrote it first."""


async def load_issues(db: AsyncClient, uid: str, god: str) -> list[dict]:
    """The records for one devotee + god. Each carries `_ut`, the document's update time
    when loaded, which _save uses as a precondition (it is never stored)."""
    god = (god or "unknown").strip().lower()
    query = (
        db.collection(ISSUES_COLLECTION)
        .where(filter=FieldFilter("uid", "==", uid))
        .where(filter=FieldFilter("god", "==", god))
    )
    out: list[dict] = []
    async for doc in query.stream():
        d = doc.to_dict() or {}
        if d.get("issue_id"):
            d = _ensure_shape(d)
            d["_ut"] = getattr(doc, "update_time", None)
            out.append(d)
    return out


async def _save(db: AsyncClient, issue: dict) -> None:
    """Write one record only if nobody wrote it since it was loaded (two turns of one
    person, a second tab, can run at once and would otherwise overwrite each other).
    A loaded record is updated with its update time as a precondition; a new record is
    created, which fails if it already exists. Raises SaveConflict on either failure."""
    ref = db.collection(ISSUES_COLLECTION).document(doc_id(issue["uid"], issue["god"], issue["issue_id"]))
    data = {k: v for k, v in issue.items() if k != "_ut"}
    try:
        if issue.get("_ut") is None:
            await ref.create(data)
        else:
            await ref.update(data, option=db.write_option(last_update_time=issue["_ut"]))
    except (gexc.FailedPrecondition, gexc.AlreadyExists, gexc.Aborted, gexc.NotFound) as exc:
        raise SaveConflict(type(exc).__name__) from exc


async def process_turn(
    db: AsyncClient,
    uid: str,
    god: str,
    session_id: str,
    history: list[dict],
    query: str,
    answer: str,
    stage: str | None,
    source_ids: list[str] | None,
    read_fn,
    *,
    opening: bool = False,
    now: datetime | None = None,
    pre_read: dict | None = None,
    target_id: str | None = None,
    trophy: dict | None = None,
) -> None:
    """The whole pass for one turn, run in the background after the reply and the
    history write. Never raises and never changes anything the person sees.

    read_fn(prompt) -> raw reader text or None (LLMService.read_issue_message). With
    no read_fn nothing is read, though recorded facts still attach.

    V25 return chat: pre_read={"reading": ..., "ms": ...} is the reading already made
    BEFORE the reply (return_flow.plan_turn), so the model is not called a second time;
    target_id is the problem the reply was about, which the recorded facts attach to.

    Two turns at once: every save carries a precondition (see _save). On a conflict the
    records are loaded again and the same reading is applied to them, once; the merge is
    safe to replay (points are de-duplicated, progress and counts are once per session,
    a new record is found again by its id)."""
    if not (uid and god and session_id) or opening:
        return
    try:
        if session_is_sensitive(history, query, stage):
            logger.info("issue_memory_skipped_sensitive", session_id=session_id)
            return
        god = god.strip().lower()
        now = now or datetime.now(timezone.utc)
        today = devotee_memory._today_ist()
        reading, ms, read_done = None, None, False
        if pre_read is not None:
            reading, ms, read_done = pre_read.get("reading"), pre_read.get("ms"), True
        for attempt in (1, 2):
            issues = await load_issues(db, uid, god)
            is_return, gap_in_session = detect_return(issues, session_id, now)
            first_of_visit = gap_in_session or not any(m.get("role") == "user" for m in history)
            reply_for_flow = astro_text.strip_chart_block(answer)
            convo = history + [{"role": "user", "content": query},
                               {"role": "assistant", "content": reply_for_flow}]
            changed: set[str] = set()
            by_id = lambda iid: next(i for i in issues if i["issue_id"] == iid)  # noqa: E731
            if not read_done:
                read_done = True
                messages = messages_to_read(is_return, first_of_visit, history, query, stage, convo)
                if messages and read_fn is not None:
                    god_msg = next((m.get("content") or "" for m in reversed(history)
                                    if m.get("role") == "assistant"), "")
                    prompt = build_reader_prompt(
                        issues, astro_text.strip_chart_block(god_msg),
                        "\n".join(m.strip()[:500] for m in messages), today,
                    )
                    t0 = time.monotonic()
                    raw = await read_fn(prompt)
                    ms = round((time.monotonic() - t0) * 1000)
                    known_points = [p["id"] for i in issues for p in i["points"] if not p.get("answered")]
                    reading = parse_reader(raw, [i["issue_id"] for i in issues], known_points)
                    if reading is None:
                        logger.warning("issue_reader_unparsed", session_id=session_id, ms=ms,
                                       got_text=bool(raw))
            if reading is not None:
                result = merge_reading(issues, reading, uid, god, session_id, now, today)
                changed |= result["changed"]
                if result["dropped_points"]:
                    logger.info("issue_points_dropped_full", session_id=session_id,
                                dropped=result["dropped_points"])

            # Recorded facts: attached to the problem this session is labelled with (or, in the V25
            # return chat, the problem the reply was about). With no labelled problem yet they wait;
            # a later read in this session attaches them.
            target = (next((i for i in issues if i["issue_id"] == target_id), None) if target_id
                      else session_issue(issues, session_id))
            if target is not None:
                replies = [m for m in history if m.get("role") == "assistant"
                           and (not target_id or m.get("issue_id") in (None, target_id))]
                replies.append({"role": "assistant", "content": reply_for_flow, "stage": stage,
                                "source_ids": list(source_ids or [])})
                if apply_facts(target, session_id, replies, today):
                    changed.add(target["issue_id"])
                # Win trophies: the celebrate reply went out, so the problem is solved and keeps its trophy.
                if (trophy and chat_flow.base_stage(stage) == chat_flow.R_WIN
                        and mark_solved(target, trophy, now)):
                    changed.add(target["issue_id"])
                    logger.info("trophy_won", god=god, topic=target.get("topic"), days=trophy.get("days"))

            try:
                for iid in changed:
                    await _save(db, by_id(iid))
            except SaveConflict as exc:
                if attempt == 2:
                    logger.warning("issue_save_conflict_gave_up", session_id=session_id, error=str(exc))
                    return
                logger.info("issue_save_conflict_retry", session_id=session_id, error=str(exc))
                continue
            break
        if reading is not None:
            await db.collection(LABELS_COLLECTION).add({
                "uid": uid, "god": god, "session_id": session_id, "created_at": now,
                "is_return": is_return, "labels": label_summary(reading), "ms": ms,
            })
            logger.info(
                "issue_memory_read", session_id=session_id, god=god, is_return=is_return,
                clarity=reading["clarity"], items=[it["kind"] for it in reading["items"]],
                points=len(reading["points"]), things=reading["things"],
                did_practice=reading["did_practice"], records_changed=len(changed), ms=ms,
            )
    except Exception as exc:  # noqa: BLE001, silent memory must never break a turn
        logger.warning("issue_memory_failed", session_id=session_id, error=type(exc).__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Win trophies (plan v2, 2026-11-23). One trophy per solved problem. Gemini only PICKS
# one of these approved lines (pick_prompt / parse_pick); it never writes its own.
# Code checks the pick and falls back to the first line this person does not have yet.
# Lines other than Nayi shuruaat, Phir se taaqat mili and Dil ko sukoon mila are drafts
# waiting for Aryaman's approval (plan v2, section 4).
# ─────────────────────────────────────────────────────────────────────────────

TROPHY_LANGS = ("hinglish", "english", "hindi")
TROPHY_LINES: dict[str, dict[str, list[str]]] = {
    "job or exams": {
        "hinglish": ["Nayi shuruaat", "Mehnat rang laayi", "Raasta khul gaya"],
        "english": ["A new beginning", "Hard work paid off", "The way opened up"],
        "hindi": ["नई शुरुआत", "मेहनत रंग लाई", "रास्ता खुल गया"],
    },
    "health or fertility": {
        "hinglish": ["Phir se taaqat mili", "Naya josh mila", "Himmat ki jeet"],
        "english": ["Strength returned", "Fresh energy", "Courage won"],
        "hindi": ["फिर से ताक़त मिली", "नया जोश मिला", "हिम्मत की जीत"],
    },
    "grief": {
        "hinglish": ["Dil ko sukoon mila", "Dard se shanti tak", "Yaadon ke saath sukoon"],
        "english": ["Found peace again", "From pain to peace", "At peace with the memories"],
        "hindi": ["दिल को सुकून मिला", "दर्द से शांति तक", "यादों के साथ सुकून"],
    },
    "love or partner": {
        "hinglish": ["Dil ko raahat mili", "Mann halka hua", "Pyaar mein sukoon"],
        "english": ["The heart found ease", "A lighter heart", "Peace in love"],
        "hindi": ["दिल को राहत मिली", "मन हल्का हुआ", "प्यार में सुकून"],
    },
    "marriage": {
        "hinglish": ["Nayi umeed", "Mann ki muraad", "Khushiyon ki shuruaat"],
        "english": ["New hope", "A wish fulfilled", "Joy begins"],
        "hindi": ["नई उम्मीद", "मन की मुराद", "खुशियों की शुरुआत"],
    },
    "family": {
        "hinglish": ["Ghar mein shanti", "Apnon ka saath", "Rishton mein mithaas"],
        "english": ["Peace at home", "Family together", "Warmth in the family"],
        "hindi": ["घर में शांति", "अपनों का साथ", "रिश्तों में मिठास"],
    },
    "money debt or business": {
        "hinglish": ["Bojh utar gaya", "Nayi raahat", "Zameen mazboot hui"],
        "english": ["A weight lifted", "New relief", "Steady ground again"],
        "hindi": ["बोझ उतर गया", "नई राहत", "ज़मीन मज़बूत हुई"],
    },
    "devotion": {
        "hinglish": ["Bhakti gehri hui", "Shraddha ki jeet", "Mann Bhagwan mein laga"],
        "english": ["Deeper devotion", "Faith grew stronger", "Heart in prayer"],
        "hindi": ["भक्ति गहरी हुई", "श्रद्धा की जीत", "मन भगवान में लगा"],
    },
    "other": {
        "hinglish": ["Mann ki jeet", "Raah aasaan hui", "Ek nayi subah"],
        "english": ["A win of the heart", "The path got easier", "A new morning"],
        "hindi": ["मन की जीत", "राह आसान हुई", "एक नई सुबह"],
    },
}
assert set(TROPHY_LINES) == set(TOPICS)

# Chat language code (llm._resolve_chat_language) -> trophy language.
# Chat language as llm._resolve_chat_language names it ("hindi" | "hinglish" | "en"), plus the app codes.
_TROPHY_LANG_OF = {"en": "english", "hinglish": "hinglish", "hindi": "hindi", "hi-en": "hinglish", "hi": "hindi"}
# App languages with no trophy lines of their own yet: English (owner, 2 Dec).
_ENGLISH_APP_LANGS = frozenset({"bn", "mr", "ta", "te"})

PICK_PROMPT = """\
A person's problem has been solved. Pick the trophy line that fits what they said best.

THEIR PROBLEM: {summary}
WHAT THEY SAID: {person_message}

LINES:
{choices}

Return ONLY the number of the line."""


def trophy_lang(chat_lang: str | None, app_lang: str | None = None) -> str:
    """The chat's own language when it is clear; else English for a Bengali, Marathi, Tamil
    or Telugu app; else Hinglish."""
    if chat_lang in _TROPHY_LANG_OF:
        return _TROPHY_LANG_OF[chat_lang]
    return "english" if (app_lang or "").strip().lower() in _ENGLISH_APP_LANGS else "hinglish"


def trophy_choices(topic: str | None, lang: str, owned: list[str] | None = None) -> list[str]:
    """The approved lines for this topic and language, without ones this person already has
    (all of them again when every line is taken)."""
    by_lang = TROPHY_LINES.get(topic or "") or TROPHY_LINES["other"]
    lines = by_lang.get(lang) or by_lang["hinglish"]
    taken = set(owned or [])
    fresh = [line for line in lines if line not in taken]
    return fresh or list(lines)


def pick_prompt(summary: str, person_message: str, choices: list[str]) -> str:
    listed = "\n".join(f"{n}. {c}" for n, c in enumerate(choices, 1))
    return (PICK_PROMPT.replace("{summary}", _defang(summary or "")[:200])
            .replace("{person_message}", _defang(person_message or "")[:300])
            .replace("{choices}", listed))


def parse_pick(raw, choices: list[str]) -> str | None:
    """The chosen line, or None when the answer is not one of the numbers."""
    m = re.search(r"\d+", raw if isinstance(raw, str) else "")
    if not m:
        return None
    n = int(m.group(0))
    return choices[n - 1] if 1 <= n <= len(choices) else None


def make_trophy(issue: dict, god: str, line: str, lang: str, today: date) -> dict:
    """The trophy for a solved problem. Holds no words the person wrote."""
    started_at = issue.get("started_at")
    started = _aware(started_at).date() if isinstance(started_at, datetime) and started_at > _MIN_DT else today
    days = max(1, (today - started).days + 1)
    return {"line": line, "lang": lang, "god": (god or "").strip().lower(),
            "topic": issue.get("topic") or "other", "solved_on": today.isoformat(), "days": days,
            # the server keys its copy on it: one problem = one trophy, and the copies match exactly
            "issue_id": issue.get("issue_id")}


def mark_solved(issue: dict, trophy: dict, now: datetime) -> bool:
    """Status solved with its trophy. Once only: a solved problem is never solved again."""
    if issue.get("status") == STATUS_SOLVED or not trophy or not trophy.get("line"):
        return False
    issue["status"] = STATUS_SOLVED
    issue["solved_at"] = now
    issue["trophy"] = dict(trophy)
    return True


def owned_lines(issues: list[dict]) -> list[str]:
    return [(i.get("trophy") or {}).get("line") for i in issues if (i.get("trophy") or {}).get("line")]
