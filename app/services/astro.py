# app/services/astro.py
#
# V24 (Aryaman 2026-10-27): the ONLY module that talks to VedicSpace, plus the rag-engine
# cache of what the user told us about their birth and of the chart facts.
#
# Birth details reach the chat in this order (Astro Build Plan v4, section 2):
#   1. the chat frame (new users, after the app update): birth_date, birth_time,
#      birth_time_known, birth_place, birth_lat, birth_lon
#   2. the `astro_chart/{uid}` cache in rag-engine's own Firestore (old users who answered
#      in an earlier chat)
#   3. nothing: the chat asks once (chat_flow, c_birth:collect)
# This module never reads or writes the app's Firebase project (harehare-d441a).
#
# FAILURE RULE: 5 second timeout, any failure returns None, and None means no chart lines.
# The chat is never delayed beyond that. Logged as `astro_fail` with endpoint and status only,
# never a birth detail.
#
# Cache doc `astro_chart/{uid}` (no name, no raw API responses):
#   birth_date, birth_time, birth_time_known, birth_place, birth_lat, birth_lon,
#   source ("chat" | "frame"), confirmed_at, asked_at,
#   birth_hash, natal{moon_sign, nakshatra, nak_idx}            (kept per birth_hash)
#   maha{maha, antar, fetched_on}                               (refetched after 7 days)
#   saturn{value, for_date}, gochar{good, for_date}, tara{name, quality, for_date}  (once per IST day)
"""VedicSpace API layer + astro_chart cache for the V24 chart lines."""
from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import re

import httpx

from app.services import astro_text
from app.utils.logging import get_logger

logger = get_logger(__name__)

BASE_URL = "https://vedicspace.com"
TIMEOUT_S = 5.0
COLLECTION = "astro_chart"
MAHA_TTL_DAYS = 7
_IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
_GENDER = "Male"        # required by the dasha body; it does not change the result

_geo_cache: dict[str, dict | None] = {}


def today_ist() -> str:
    return _dt.datetime.now(_IST).date().isoformat()


# ── HTTP (tests replace these two functions with recorded responses) ─────────────────────────
async def _http_post(path: str, body: dict) -> dict:
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as c:
        r = await c.post(BASE_URL + path, json=body)
        r.raise_for_status()
        return r.json()


async def _http_get(path: str, params: dict) -> object:
    async with httpx.AsyncClient(timeout=TIMEOUT_S) as c:
        r = await c.get(BASE_URL + path, params=params)
        r.raise_for_status()
        return r.json()


async def _call(endpoint: str, coro):
    """Run one API call: any error becomes None and is logged without any personal value."""
    try:
        out = await asyncio.wait_for(coro, timeout=TIMEOUT_S)
        if isinstance(out, dict) and out.get("success") is False:
            raise ValueError("success=false")
        return out
    except Exception as exc:  # noqa: BLE001
        status = getattr(getattr(exc, "response", None), "status_code", None)
        logger.warning("astro_fail", endpoint=endpoint, status=status, error=type(exc).__name__)
        return None


# ── birth details: frame + cache ─────────────────────────────────────────────────────────────
_TIME_RE = re.compile(r"^\d{1,2}:\d{2}$")


def _num(v) -> float | None:
    try:
        return float(v) if v is not None and v != "" else None
    except (TypeError, ValueError):
        return None


def _truthy(v) -> bool | None:
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.strip().lower() in ("true", "false"):
        return v.strip().lower() == "true"
    return None


def normalize_frame(data: dict | None) -> dict:
    """The birth fields of a chat query frame (missing fields are simply left out)."""
    d = data or {}
    out: dict = {}
    date = (d.get("birth_date") or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        out["date"] = date
    t = (d.get("birth_time") or "").strip()
    if _TIME_RE.match(t):
        h, m = (int(x) for x in t.split(":"))
        if h < 24 and m < 60:
            out["time"] = f"{h:02d}:{m:02d}"
    known = _truthy(d.get("birth_time_known"))
    if known is not None:
        out["time_known"] = known
    elif "time" in out:
        out["time_known"] = True
    place = (d.get("birth_place") or "").strip()
    if place:
        out["place"] = place[:80]
    lat, lon = _num(d.get("birth_lat")), _num(d.get("birth_lon"))
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180:
        out["lat"], out["lon"] = lat, lon
    if out.get("time_known") is False:
        out.pop("time", None)
    return out


def details_from_cache(cache: dict | None) -> dict:
    c = cache or {}
    out: dict = {}
    for src, dst in (("birth_date", "date"), ("birth_time", "time"), ("birth_time_known", "time_known"),
                     ("birth_place", "place"), ("birth_lat", "lat"), ("birth_lon", "lon")):
        if c.get(src) is not None:
            out[dst] = c[src]
    return out


def merge_birth(frame: dict | None, cache: dict | None) -> dict:
    """Frame details override the cache, field by field. Adds `asked_before` and `source`."""
    f = normalize_frame(frame)
    base = details_from_cache(cache)
    base.update(f)
    if f.get("time_known") is False:
        base.pop("time", None)
    if f.get("place") and "lat" not in f:
        base.pop("lat", None)             # a new place from the frame: the cached coordinates are stale
        base.pop("lon", None)
    base["asked_before"] = bool((cache or {}).get("asked_at"))
    base["source"] = "frame" if f else ((cache or {}).get("source") or ("cache" if cache else None))
    return base


def birth_hash(d: dict) -> str:
    key = "|".join(str(d.get(k)) for k in ("date", "time")) + "|%.4f|%.4f" % (d.get("lat") or 0, d.get("lon") or 0)
    return hashlib.sha1(key.encode()).hexdigest()[:16]


def chartable(d: dict | None) -> bool:
    """Enough to ask VedicSpace: date, a known time, and coordinates."""
    d = d or {}
    return bool(d.get("date") and d.get("time") and d.get("time_known") is not False
                and d.get("lat") is not None and d.get("lon") is not None)


# ── cache ────────────────────────────────────────────────────────────────────────────────────
async def load_cache(db, uid: str) -> dict:
    if not db or not uid:
        return {}
    try:
        doc = await db.collection(COLLECTION).document(uid).get()
        return (doc.to_dict() or {}) if doc.exists else {}
    except Exception as exc:  # noqa: BLE001 — best effort, never break a turn
        logger.warning("astro_cache_load_failed", error=type(exc).__name__)
        return {}


async def _merge_write(db, uid: str, fields: dict) -> None:
    if not db or not uid:
        return
    try:
        await db.collection(COLLECTION).document(uid).set(fields, merge=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("astro_cache_write_failed", error=type(exc).__name__)


async def save_birth(db, uid: str, d: dict, source: str) -> None:
    """Save the confirmed details. Place without a time is saved too (time_known False)."""
    fields: dict = {
        "birth_date": d.get("date"), "birth_time": d.get("time"),
        "birth_time_known": bool(d.get("time")) and d.get("time_known") is not False,
        "birth_place": d.get("place"), "birth_lat": d.get("lat"), "birth_lon": d.get("lon"),
        "source": source, "confirmed_at": _dt.datetime.now(_dt.timezone.utc),
    }
    await _merge_write(db, uid, {k: v for k, v in fields.items() if v is not None or k == "birth_time"})


async def mark_asked(db, uid: str) -> None:
    """The chat asked this user for birth details: never ask again in a later chat."""
    await _merge_write(db, uid, {"asked_at": _dt.datetime.now(_dt.timezone.utc)})


# ── place to coordinates ─────────────────────────────────────────────────────────────────────
async def geocode(place: str) -> dict | None:
    """{name, lat, lon} for a place the user typed, or None. Cached per process."""
    key = (place or "").strip().lower()
    if not key:
        return None
    if key in _geo_cache:
        return _geo_cache[key]
    res = None
    data = await _call("geocode", _http_get("/geocode", {"q": place.strip()}))
    items = data if isinstance(data, list) else (data or {}).get("results") if isinstance(data, dict) else None
    for it in items or []:
        lat, lon = _num(it.get("latitude")), _num(it.get("longitude"))
        if lat is not None and lon is not None:
            res = {"name": it.get("name") or place.strip(), "lat": lat, "lon": lon}
            break
    if data is not None:                  # a real answer (even "not found") is cached; a failure is not
        _geo_cache[key] = res
    return res


async def geocode_many(places: list[str]) -> dict[str, dict | None]:
    uniq = list(dict.fromkeys(p.strip() for p in places if p and p.strip()))
    results = await asyncio.gather(*(geocode(p) for p in uniq)) if uniq else []
    return {p.lower(): r for p, r in zip(uniq, results)}


# ── chart facts ──────────────────────────────────────────────────────────────────────────────
def _saturn(sade: dict) -> str:
    s = (sade or {}).get("sadesati") or {}
    if s.get("in_sadesati"):
        return "sade_sati"
    if s.get("in_ashtama"):
        return "ashtama"
    if s.get("in_kantaka"):
        return "kantaka"
    return "none"


def _dasha(resp: dict) -> tuple[str, str | None] | None:
    levels = (resp or {}).get("current_levels") or []
    maha = next((x.get("planet") for x in levels if x.get("level") == "Mahadasha"), None)
    antar = next((x.get("planet") for x in levels if x.get("level") == "Antardasha"), None)
    return (maha, antar) if maha else None


def _good_planets(gochar: dict) -> list[str]:
    planets = ((gochar or {}).get("gochar") or {}).get("planets") or {}
    return [p for p, v in planets.items() if (v or {}).get("quality") == "shubha" and p != "Moon"]


async def get_facts(db, uid: str, d: dict, cache: dict | None = None) -> dict | None:
    """The chart facts for the chart lines, or None on any failure (then no chart lines).

    {moon_sign, nakshatra, nak_idx, maha, antar, saturn, good, tara_name, tara_quality}
    Natal facts are kept per birth hash, the main period for 7 days, Saturn, the transits and the
    tara for the IST day."""
    if not chartable(d):
        return None
    try:
        return await asyncio.wait_for(_facts(db, uid, d, cache), timeout=TIMEOUT_S + 3)
    except Exception as exc:  # noqa: BLE001
        logger.warning("astro_fail", endpoint="facts", status=None, error=type(exc).__name__)
        return None


def chartable_no_time(d: dict | None) -> bool:
    """Date and place but no usable time: they said they do not know it, or never gave it
    (Aryaman 2026-10-27)."""
    d = d or {}
    return bool(d.get("date") and d.get("lat") is not None and d.get("lon") is not None
                and not chartable(d))


async def get_facts_no_time(db, uid: str, d: dict, cache: dict | None = None) -> dict | None:
    """Chart facts without a birth time: only what is the same at 00:00 and 23:59 of the birth day.

    Moon sign (then Saturn and today's good planets), nakshatra (then today's tara), and the dasha
    only when it is the same at both ends of the day. A fact that changes during the day is None.
    None = not even the Moon sign is certain (or a failure): no chart lines."""
    if not chartable_no_time(d):
        return None
    try:
        return await asyncio.wait_for(_facts_no_time(db, uid, d, cache), timeout=TIMEOUT_S + 3)
    except Exception as exc:  # noqa: BLE001
        logger.warning("astro_fail", endpoint="facts_no_time", status=None, error=type(exc).__name__)
        return None


async def _facts_no_time(db, uid: str, d: dict, cache: dict | None) -> dict | None:
    cache = cache if cache is not None else await load_cache(db, uid)
    today = today_ist()
    h = birth_hash({**d, "time": "no-time"})
    same = cache.get("birth_hash") == h

    def full(t: str) -> dict:
        return {"name": "A", "gender": _GENDER, "date": d["date"], "time": t,
                "latitude": d["lat"], "longitude": d["lon"]}

    upd: dict = {}
    natal = cache.get("natal") if same else None
    if not natal:
        k0, k1 = await asyncio.gather(_call("kundli", _http_post("/api/v2/kundli", full("00:00"))),
                                      _call("kundli", _http_post("/api/v2/kundli", full("23:59"))))
        m0, m1 = ((((k or {}).get("chart") or {}).get("planets") or {}).get("Moon") or {} for k in (k0, k1))
        if not (m0.get("sign") and m1.get("sign")):
            return None
        i0, i1 = astro_text.nakshatra_index(m0.get("nakshatra")), astro_text.nakshatra_index(m1.get("nakshatra"))
        idx = i0 if (i0 is not None and i0 == i1) else None
        natal = {"no_time": True, "moon_sign": m0["sign"] if m0["sign"] == m1["sign"] else None,
                 "nakshatra": astro_text.NAKSHATRAS[idx] if idx is not None else None, "nak_idx": idx}
        upd["natal"] = natal
    sign, idx = natal.get("moon_sign"), natal.get("nak_idx")
    if not sign:
        if upd:                                      # remember it, so the two calls are not made again
            await _merge_write(db, uid, {**upd, "birth_hash": h})
        return None
    noon = {"birth_date": d["date"], "birth_time": "12:00", "birth_latitude": d["lat"],
            "birth_longitude": d["lon"]}             # Saturn and transits depend only on the Moon sign
    maha = cache.get("maha") if same else None
    fresh = bool(maha and maha.get("fetched_on") and (
        _dt.date.fromisoformat(today) - _dt.date.fromisoformat(maha["fetched_on"])).days < MAHA_TTL_DAYS)
    saturn = cache.get("saturn") if same and (cache.get("saturn") or {}).get("for_date") == today else None
    gochar = cache.get("gochar") if same and (cache.get("gochar") or {}).get("for_date") == today else None
    tara = cache.get("tara") if same and (cache.get("tara") or {}).get("for_date") == today else None
    jobs: dict = {}
    if idx is not None and not fresh:                # a different nakshatra means a different dasha
        jobs["dasha0"] = _call("dasha", _http_post("/api/dasha/current", full("00:00")))
        jobs["dasha1"] = _call("dasha", _http_post("/api/dasha/current", full("23:59")))
    if not saturn:
        jobs["sade"] = _call("sadesati", _http_post("/api/v2/sadesati", noon))
    if not gochar:
        jobs["gochar"] = _call("gochar", _http_post("/api/v2/gochar", noon))
    if idx is not None and not tara:
        jobs["tara"] = _call("tarabala", _http_post("/api/v2/tarabala", {
            "birth_nakshatra_idx": idx, "latitude": d["lat"], "longitude": d["lon"]}))
    got = dict(zip(jobs, await asyncio.gather(*jobs.values()))) if jobs else {}
    if "dasha0" in got:
        p0, p1 = _dasha(got["dasha0"]), _dasha(got["dasha1"])
        if not (p0 and p1):
            return None
        same_maha = p0[0] == p1[0]
        maha = {"maha": p0[0] if same_maha else None, "antar": p0[1] if same_maha and p0[1] == p1[1] else None,
                "fetched_on": today}
        upd["maha"] = maha
    if "sade" in got:
        if got["sade"] is None:
            return None
        saturn = {"value": _saturn(got["sade"]), "for_date": today}
        upd["saturn"] = saturn
    if "gochar" in got:
        if got["gochar"] is None:
            return None
        gochar = {"good": _good_planets(got["gochar"]), "for_date": today}
        upd["gochar"] = gochar
    if "tara" in got:
        t = got["tara"]
        if t is None:
            return None
        tara = {"name": t.get("tara_name"), "quality": t.get("quality"), "for_date": today}
        upd["tara"] = tara
    if upd:
        upd["birth_hash"] = h
        await _merge_write(db, uid, upd)
    return {"no_time": True, "moon_sign": sign, "nakshatra": natal.get("nakshatra"), "nak_idx": idx,
            "maha": (maha or {}).get("maha"), "antar": (maha or {}).get("antar"),
            "saturn": saturn["value"], "good": gochar["good"],
            "tara_name": (tara or {}).get("name"), "tara_quality": (tara or {}).get("quality")}


async def _facts(db, uid: str, d: dict, cache: dict | None) -> dict | None:
    cache = cache if cache is not None else await load_cache(db, uid)
    today = today_ist()
    h = birth_hash(d)
    same = cache.get("birth_hash") == h
    full = {"name": "A", "gender": _GENDER, "date": d["date"], "time": d["time"],
            "latitude": d["lat"], "longitude": d["lon"]}
    body = {"birth_date": d["date"], "birth_time": d["time"], "birth_latitude": d["lat"],
            "birth_longitude": d["lon"]}
    upd: dict = {}
    natal = cache.get("natal") if same else None
    if not natal:
        k = await _call("kundli", _http_post("/api/v2/kundli", full))
        moon = (((k or {}).get("chart") or {}).get("planets") or {}).get("Moon") or {}
        idx = astro_text.nakshatra_index(moon.get("nakshatra"))
        if not (moon.get("sign") and idx is not None):
            return None
        natal = {"moon_sign": moon["sign"], "nakshatra": astro_text.NAKSHATRAS[idx], "nak_idx": idx}
        upd["natal"] = natal
    maha = cache.get("maha") if same else None
    fresh = bool(maha and maha.get("fetched_on") and (
        _dt.date.fromisoformat(today) - _dt.date.fromisoformat(maha["fetched_on"])).days < MAHA_TTL_DAYS)
    saturn = cache.get("saturn") if same and (cache.get("saturn") or {}).get("for_date") == today else None
    gochar = cache.get("gochar") if same and (cache.get("gochar") or {}).get("for_date") == today else None
    tara = cache.get("tara") if same and (cache.get("tara") or {}).get("for_date") == today else None
    jobs: dict = {}
    if not fresh:
        jobs["dasha"] = _call("dasha", _http_post("/api/dasha/current", full))
    if not saturn:
        jobs["sade"] = _call("sadesati", _http_post("/api/v2/sadesati", body))
    if not gochar:
        jobs["gochar"] = _call("gochar", _http_post("/api/v2/gochar", body))
    if not tara:
        jobs["tara"] = _call("tarabala", _http_post("/api/v2/tarabala", {
            "birth_nakshatra_idx": natal["nak_idx"], "latitude": d["lat"], "longitude": d["lon"]}))
    got = dict(zip(jobs, await asyncio.gather(*jobs.values()))) if jobs else {}
    if "dasha" in got:
        pair = _dasha(got["dasha"])
        if not pair:
            return None
        maha = {"maha": pair[0], "antar": pair[1], "fetched_on": today}
        upd["maha"] = maha
    if "sade" in got:
        if got["sade"] is None:
            return None
        saturn = {"value": _saturn(got["sade"]), "for_date": today}
        upd["saturn"] = saturn
    if "gochar" in got:
        if got["gochar"] is None:
            return None
        gochar = {"good": _good_planets(got["gochar"]), "for_date": today}
        upd["gochar"] = gochar
    if "tara" in got:
        t = got["tara"]
        if t is None:
            return None
        tara = {"name": t.get("tara_name"), "quality": t.get("quality"), "for_date": today}
        upd["tara"] = tara
    if upd:
        upd["birth_hash"] = h
        await _merge_write(db, uid, upd)
    return {**natal, "nakshatra": natal["nakshatra"], "maha": maha["maha"], "antar": maha.get("antar"),
            "saturn": saturn["value"], "good": gochar["good"], "tara_name": tara.get("name"),
            "tara_quality": tara.get("quality")}
