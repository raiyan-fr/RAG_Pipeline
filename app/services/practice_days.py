"""[R-H81] The first day of a practice the god just gave, so the god names the right day
("kal Somvaar" was said on a Monday, 23 Nov 2026) and the same Day 1 as the practice push.

KEEP IN SYNC: _DAILY, _WEEKLY, _COUNT, _RELATIVE_*, _SLOT_WORDS, SLOT_AT, FIRST_PUSH_GAP,
parse_practice_plan and _first_slot are copied from server/src/services/checkin_service.py
(P2 practice push). Change both repos together, or the god and the push name different days.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
SLOT_AT = {"morning": (7, 0), "evening": (18, 30), "night": (21, 0), "day": (8, 0)}
FIRST_PUSH_GAP = timedelta(hours=2)  # no "Day 1" while they are still in the chat

_DAILY = {"days?|dinon|din|दिन": "day", "mornings?|subah|सुबह": "morning",
          "evenings?|shaam|शाम": "evening", "nights?|raaton|raat|रात": "night"}
_WEEKLY = [  # Monday = 0, as datetime.weekday()
    "mondays?|som[vw]aa?r|सोमवार", "tuesdays?|mangal[vw]aa?r|मंगलवार", "wednesdays?|budh[vw]aa?r|बुधवार",
    "thursdays?|guru[vw]aa?r|brihaspati[vw]aa?r|गुरुवार|बृहस्पतिवार", "fridays?|shukra[vw]aa?r|शुक्रवार",
    "saturdays?|shani[vw]aa?r|शनिवार", "sundays?|ravi[vw]aa?r|रविवार",
]
_UNITS = [(u, slot, None) for u, slot in _DAILY.items()] + [(u, "day", i) for i, u in enumerate(_WEEKLY)]
# \d also takes Devanagari digits ("२१ दिन"); int() reads them. "108 times" has no unit.
_COUNT = re.compile(
    r"(?<![\d,])(\d{1,3})\s*[-–]?\s*(?:" + "|".join(f"(?P<u{i}>{u})" for i, (u, _, _) in enumerate(_UNITS))
    + r")(?![a-z])", re.I)
_RELATIVE_AFTER = re.compile(r"\s*(?:pehle|baad|ago|later|पहले|बाद)", re.I)  # "2 din pehle", "3 din baad"
_RELATIVE_BEFORE = re.compile(r"\b(?:after|in|within)\s*$", re.I)  # "after 3 days"
_SLOT_WORDS = re.compile(
    r"(?P<morning>\b(?:mornings?|sunrise|subah|suryoday)\b|सुबह|सूर्योदय)"
    r"|(?P<evening>\b(?:evenings?|sunset|shaam)\b|शाम|सूर्यास्त)"
    r"|(?P<night>\b(?:nights?|sleep|raat|sone)\b|रात|सोने)", re.I)


def parse_practice_plan(text: str) -> dict | None:
    """{days, weekday, slot} from a practice reply, or None when it names no day count."""
    for m in _COUNT.finditer(text or ""):
        n = int(m.group(1))
        if not 2 <= n <= 90 or _RELATIVE_AFTER.match(text, m.end()) or _RELATIVE_BEFORE.search(text[:m.start()]):
            continue
        _, slot, weekday = _UNITS[int(m.lastgroup[1:])]
        if slot == "day":  # the nearest time word before the count, else just after it
            before = list(_SLOT_WORDS.finditer(text[max(0, m.start() - 400):m.start()]))
            near = before[-1] if before else _SLOT_WORDS.search(text[m.end():m.end() + 120])
            slot = near.lastgroup if near else "day"
        return {"days": n, "weekday": weekday, "slot": slot}
    return None


def _first_slot(now: datetime, slot: str, weekday: int | None) -> datetime:
    h, m = SLOT_AT[slot]
    t = now.astimezone(IST).replace(hour=h, minute=m, second=0, microsecond=0)
    while t < now + FIRST_PUSH_GAP or (weekday is not None and t.weekday() != weekday):
        t += timedelta(days=1)
    return t.astimezone(timezone.utc)


# ── rag-engine only: what the god is told ─────────────────────────────────────

def start_day_note(practice_reply: str, now: datetime) -> str | None:
    """The step note line naming the practice's first day, or None (no day count = no push)."""
    plan = parse_practice_plan(practice_reply)
    if not plan:
        return None
    first = _first_slot(now, plan["slot"], plan["weekday"]).astimezone(IST)
    today = now.astimezone(IST).date()
    day = f"{first:%A} {first.day} {first:%B}"
    if plan["weekday"] is not None:
        line = f"Their practice is on {first:%A}s. The first one is {day}"
        if first.date() != today and today.weekday() == plan["weekday"]:
            line += f" (today's {first:%A} has gone past)"
    else:
        line = f"Their practice starts {day}"
    if first.date() == today:
        line += ": today (aaj)."
    elif first.date() == today + timedelta(days=1):
        line += ": tomorrow (kal)."
    else:
        line += '. That is not tomorrow, so never say "kal".'
    return ("\n\n[START DAY: " + line + " If you speak of when to start, name this day; "
            'never say "kal" or a weekday unless it matches.]')
