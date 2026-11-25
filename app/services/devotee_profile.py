# app/services/devotee_profile.py
#
# Who the devotee IS, per user (not per deity): the name to call them by, plus
# short facts they have told any god — people (mother: Sunita), places, work
# (interview at Infosys), dreams (dream job: pilot). 1–3 words each.
#
# WHERE: rag-engine Firestore (harehare-ai), collection `devotee_profile`, doc id
# = uid. Separate from devotee_memory (the per-deity running note) because:
#   - the name is about the person, like language (see devotee_memory
#     _lang_from_other_gods) — a new god should know what to call them;
#   - facts are a structured dataset (kind + value), queryable later, instead of
#     prose that blurs on every rewrite.
# Each fact carries the god it was told to, but EVERY god sees all of them (see
# facts_for_god): the gods know the person's life. Only the running note
# (devotee_memory — problems, remedies) stays per deity.
#
# NAME: registered_name comes from the server (users/{uid}.name, sent on a
# session's first message). preferred_name wins when the devotee asks to be
# called something else ("call me Raju", "mera naam Raju hai").
"""Per-devotee name + short-facts store, and the extraction prompt that fills it."""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

from google.cloud import firestore
from google.cloud.firestore_v1 import AsyncClient

from app.utils.logging import get_logger

logger = get_logger(__name__)

_COLLECTION = "devotee_profile"
MAX_FACTS = 60
# Kinds that hold ONE value (a newer one replaces the old); the rest accumulate.
_SINGLE_KINDS = frozenset({
    "mother", "father", "spouse", "employer", "dream_job", "dream_place", "city",
    "hometown", "college", "course",
})
KINDS = sorted(_SINGLE_KINDS | {
    "child", "sibling", "friend", "partner", "boss", "person", "interview_company",
    "exam", "goal", "pet", "other",
})

# The server's placeholders when no name was given at registration
# ("User 4321", "New User", "User", or an email prefix) — never call anyone that.
_PLACEHOLDER = re.compile(r"^(new\s+)?user(\s*\d+)?$|^devotee$|^guest$", re.IGNORECASE)


def clean_name(raw: str | None) -> str:
    """The name to address them by: the first word of a real name, else ""."""
    name = (raw or "").strip()
    if not name or _PLACEHOLDER.match(name) or re.search(r"[\d@_.]", name):
        return ""
    return name.split()[0][:30]


# "call me X" / "my name is X" / "mera naam X hai" / "mujhe X bulao" — the
# devotee telling us what to call them. Checked on every message so the god
# never contradicts it in the same session, and so extraction runs right away.
NAME_INTRO = re.compile(
    r"(?:\b(?:call me|my name is|my name's|i am called|naam\s+\S+\s+hai|mera naam|mujhe\s+\S+\s+(?:bulao|bolo|kaho))\b|मेरा नाम|मुझे\s+\S+\s+(?:बुलाओ|कहो))",
    re.IGNORECASE,
)


def _ref(db: AsyncClient, uid: str):
    return db.collection(_COLLECTION).document(uid)


async def get_profile(db: AsyncClient, uid: str) -> dict:
    if not uid:
        return {}
    try:
        doc = await _ref(db, uid).get()
        return (doc.to_dict() or {}) if doc.exists else {}
    except Exception as exc:  # noqa: BLE001 — best-effort, never break a turn
        logger.warning("devotee_profile_load_failed", uid=uid, error=str(exc))
        return {}


def display_name(profile: dict, registered: str | None = None) -> str:
    """preferred_name > registered name (fresh from the server, else stored)."""
    return (
        clean_name(profile.get("preferred_name"))
        or clean_name(registered)
        or clean_name(profile.get("registered_name"))
    )


async def save_registered_name(db: AsyncClient, uid: str, name: str) -> None:
    try:
        await _ref(db, uid).set(
            {"uid": uid, "registered_name": name, "updated_at": datetime.now(timezone.utc)},
            merge=True,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_profile_save_failed", uid=uid, error=str(exc))


def facts_for_god(profile: dict, god: str | None = None) -> list[dict]:
    """Every fact the devotee told ANY god, so each god knows their life. Same
    (kind, value) told to two gods shows once; a single-valued kind keeps the newest."""
    out: list[dict] = []
    for f in profile.get("facts") or []:  # stored oldest -> newest
        kind, value = f.get("kind"), (f.get("value") or "").lower()
        out = [o for o in out if not (o.get("kind") == kind and (
            kind in _SINGLE_KINDS or (o.get("value") or "").lower() == value))]
        out.append(f)
    return out


def merge_facts(old: list[dict], new: list[dict], god: str, today: str) -> list[dict]:
    """Add new facts: same (kind, value) = no-op; a single-valued kind is replaced
    (for THIS god's copy); newest last, capped at MAX_FACTS."""
    out = list(old)
    for f in new:
        kind, value = f["kind"], f["value"]
        if any(o.get("kind") == kind and o.get("value", "").lower() == value.lower()
               and o.get("god") == god for o in out):
            continue
        if kind in _SINGLE_KINDS:
            out = [o for o in out if not (o.get("kind") == kind and o.get("god") == god)]
        out.append({"kind": kind, "value": value, "god": god, "at": today})
    return out[-MAX_FACTS:]


FACTS_PROMPT = f"""\
Read what the DEVOTEE said in this conversation and pull out short facts about them.
Return ONLY JSON: {{"preferred_name": "<name or empty>", "facts": [{{"kind": "<kind>", "value": "<1 to 3 words>"}}]}}

preferred_name: ONLY if the devotee asked to be called by a name or told their own name \
("call me Raju", "my name is Priya", "mera naam Raju hai"). Otherwise "".
facts: names of people they mentioned and who they are, companies, places, exams, dreams.
kind is one of: {", ".join(KINDS)}.
Examples: "my mom Sunita is sick" -> {{"kind": "mother", "value": "Sunita"}}; \
"interview at Infosys kal" -> {{"kind": "interview_company", "value": "Infosys"}}; \
"I want to be a pilot" -> {{"kind": "dream_job", "value": "pilot"}}; \
"I dream of seeing Kedarnath" -> {{"kind": "dream_place", "value": "Kedarnath"}}.

Rules: only what the DEVOTEE said, never the deity. Never guess. value is 1 to 3 words, \
no sentences. Nothing about self-harm. If there is nothing, return {{"preferred_name": "", "facts": []}}.
"""


def parse_facts(raw: str) -> tuple[str, list[dict]]:
    """Model JSON -> (preferred_name, [{kind, value}]), dropping anything malformed."""
    raw = re.sub(r"^```[^\n]*\n?|```$", "", (raw or "").strip()).strip()
    try:
        data = json.loads(raw)
    except ValueError:
        return "", []
    if not isinstance(data, dict):
        return "", []
    facts = []
    for f in data.get("facts") or []:
        if not isinstance(f, dict):
            continue
        kind = str(f.get("kind") or "").strip().lower()
        value = " ".join(str(f.get("value") or "").split())
        if kind in KINDS and value and len(value.split()) <= 3 and len(value) <= 40:
            facts.append({"kind": kind, "value": value})
    return clean_name(str(data.get("preferred_name") or "")), facts


async def update_facts(db: AsyncClient, uid: str, god: str, convo: list[dict], summarize_fn,
                       today: str) -> None:
    """Background: extract name + facts from the devotee's messages and merge them in."""
    said = "\n".join(
        f"Devotee: {(m.get('content') or '').strip()}" for m in convo[-12:] if m.get("role") == "user"
    )
    if not uid or not god or not said:
        return
    try:
        preferred, facts = parse_facts(await summarize_fn(FACTS_PROMPT, said))
        if not preferred and not facts:
            return
        profile = await get_profile(db, uid)
        update: dict = {"uid": uid, "updated_at": datetime.now(timezone.utc)}
        if preferred:
            update["preferred_name"] = preferred
        if facts:
            update["facts"] = merge_facts(profile.get("facts") or [], facts, god, today)
        await _ref(db, uid).set(update, merge=True)
        logger.info("devotee_facts_updated", uid=uid, god=god, new=len(facts),
                    preferred_name=bool(preferred))
    except Exception as exc:  # noqa: BLE001
        logger.warning("devotee_facts_update_failed", uid=uid, god=god, error=str(exc))


# [R-H21] given.<god>.verses = {chunk_id: "YYYY-MM-DD"}: passages this person was
# quoted, per god. The newest GIVEN_KEEP are kept.
GIVEN_KEEP = 60


def add_given_verse(verses: dict, chunk_id: str, today: str, keep: int = GIVEN_KEEP) -> dict:
    """The verses map with chunk_id given today, trimmed to the newest `keep`."""
    out = {k: v for k, v in (verses or {}).items() if k != chunk_id}
    out[chunk_id] = today
    return dict(sorted(out.items(), key=lambda kv: kv[1], reverse=True)[:keep])


def given_verses(profile: dict, god: str, history: list[dict], today: str) -> dict:
    """Passages this person was quoted with this god: earlier chats (profile) plus this
    chat's quoted_ids (the profile write runs after the reply, so a quote can be newer)."""
    out = dict(((profile.get("given") or {}).get(god) or {}).get("verses") or {})
    for m in history:
        if m.get("role") == "assistant":
            for cid in m.get("quoted_ids") or []:
                out[cid] = today
    return out


# [RG-C171] After a crisis, every god's chat stays out of the teaching arc (no verse, no
# practice offer, no paid ritual) for this long. Stored on this profile because every
# turn already reads it: the hold costs no extra read.
# ponytail: one fixed window for everyone; tune it once the check-in data shows how
# people return after a crisis.
CRISIS_HOLD_HOURS = 24


async def mark_crisis(db: AsyncClient, uid: str) -> None:
    """The crisis path fired for this person: start the hold (crisis_at = now)."""
    if not uid:
        return
    try:
        await _ref(db, uid).set({"crisis_at": datetime.now(timezone.utc)}, merge=True)
    except Exception as exc:  # noqa: BLE001 — never break the crisis reply
        logger.warning("crisis_hold_save_failed", uid=uid, error=str(exc))


async def mark_care(db: AsyncClient, uid: str) -> None:
    """[R-H69] A level-2 turn (the god answered with care and gave the number): care_at = now.
    No hold; the return check-in (chat 3) reads it."""
    if not uid:
        return
    try:
        await _ref(db, uid).set({"care_at": datetime.now(timezone.utc)}, merge=True)
    except Exception as exc:  # noqa: BLE001 — never break the reply
        logger.warning("care_mark_save_failed", uid=uid, error=str(exc))


def _when(profile: dict | None, key: str) -> datetime | None:
    """A stored time on the profile as an aware datetime, or None (missing or unreadable)."""
    at = (profile or {}).get(key)
    if isinstance(at, str):
        try:
            at = datetime.fromisoformat(at)
        except ValueError:
            return None
    if not isinstance(at, datetime):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def crisis_hold_on(profile: dict, now: datetime | None = None) -> bool:
    """True while the last crisis is younger than CRISIS_HOLD_HOURS."""
    at = _when(profile, "crisis_at")
    return at is not None and (now or datetime.now(timezone.utc)) - at < timedelta(hours=CRISIS_HOLD_HOURS)


# [R-H75] The check-in when they come back (guide G16): within this many days of the event.
CARE_RETURN_DAYS = 14


def care_return_kind(profile: dict | None, now: datetime | None = None) -> str | None:
    """"crisis" (the fixed reply went out: the full check-in), "care" (a level-2 care note,
    about half of them the judge's false alarms: only "how is your heart today?") or None.
    Once per event: an event older than the last check-in (care_checkin_at) is done."""
    now = now or datetime.now(timezone.utc)
    done = _when(profile, "care_checkin_at")
    for kind, key in (("crisis", "crisis_at"), ("care", "care_at")):
        at = _when(profile, key)
        if at and now - at < timedelta(days=CARE_RETURN_DAYS) and (done is None or at > done):
            return kind
    return None


async def mark_care_checkin(db: AsyncClient, uid: str) -> None:
    """[R-H75] The check-in went out: care_checkin_at = now, so this event never gets another."""
    if not uid:
        return
    try:
        await _ref(db, uid).set({"care_checkin_at": datetime.now(timezone.utc)}, merge=True)
    except Exception as exc:  # noqa: BLE001 — never break the reply
        logger.warning("care_checkin_save_failed", uid=uid, error=str(exc))


async def record_given_verse(db: AsyncClient, uid: str, god: str, chunk_id: str, today: str,
                             profile: dict) -> None:
    """Background, after the reply: add the quoted passage to given.<god>.verses. Only that
    field is written; any failure is logged and costs nothing but the record."""
    try:
        verses = add_given_verse(((profile.get("given") or {}).get(god) or {}).get("verses") or {},
                                 chunk_id, today)
        await _ref(db, uid).set({"given": {god: {"verses": verses}}}, merge=[f"given.{god}.verses"])
    except Exception as exc:  # noqa: BLE001
        logger.warning("given_verse_record_failed", uid=uid, god=god, error=str(exc))


async def forget_identity(db: AsyncClient, uid: str) -> None:
    """Account deletion: drop the person's OWN name and mark the record deleted.
    The facts stay — with the chats, memory notes and session summaries they are
    training / evaluation data (did the model pick the facts up?) and feed reuse
    of past answers. The uid is dead after deletion (a re-login mints a new one),
    so none of it is ever served back to anyone."""
    if not uid:
        return
    await _ref(db, uid).set(
        {"registered_name": firestore.DELETE_FIELD, "preferred_name": firestore.DELETE_FIELD,
         "account_deleted_at": datetime.now(timezone.utc)},
        merge=True,
    )
