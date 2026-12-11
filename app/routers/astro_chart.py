# app/routers/astro_chart.py
#
# [RG-H186] The Astro screen's chart (Aryaman's "Astro Full Handover for Vansh v2", 2026-12-02;
# owner 2026-12-03: a separate chart screen, opened by the app button "Timing ke liye Astro dekho"
# under the god's reply. The god chat itself stays astro-free.)
#
#   POST /admin/api/astro/chart
#     Body: { uid, name?, language?, god?, message?,
#             birth_date?, birth_time?, birth_time_known?, birth_place? }
#     The server reads the birth details from users/{uid} and forwards them with its X-API-Key
#     (same boundary as /admin/api/feedback). The app never calls this directly.
#     The outside team's partner key may call it too, with birth details it types in: its uid is
#     replaced by PARTNER_UID and the cache is not read (owner 11 Dec).
#   Answers:
#     { status: "ok", lang, ask, lines }      ask = the code-written birth check ("" when the time
#                                              is unknown), lines = the chart lines block
#     { status: "needs_details", missing }    date / time / place still needed (place = not found)
#     { status: "unavailable", lang, ask: "", lines: "" }   VedicSpace failed: show nothing, no error
#
# Everything is code-written (astro_text). No model sees or writes a chart fact. Reuses the v24
# VedicSpace layer (astro.py): 5 s timeout, astro_chart/{uid} facts cache, never logs birth data.
"""Astro chart for the app's Astro screen."""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.dependencies import get_firestore_client
from app.routers.admin_api_v2 import _resolve_identity
from app.services import astro, astro_text
from app.services.llm import _DEITY_PRONOUN, _resolve_chat_language
from app.services.prompt_deities import normalize_god_key

router = APIRouter(prefix="/admin/api", tags=["astro"])

_CHAT_LANG = {"hindi": "hi", "hinglish": "hi-en", "en": "en"}
# Owner 11 Dec: the outside team's partner key may call this with birth details it types in. Its
# uid is ignored and the cache is not read, so it never sees a real user's birth details or chart.
PARTNER_UID = "partner-test"


class AstroChartIn(BaseModel):
    uid: str = Field(..., min_length=1)
    name: Optional[str] = Field(None, max_length=80)
    language: Optional[str] = Field(None, max_length=12)   # app language
    god: Optional[str] = Field(None, max_length=40)
    message: Optional[str] = Field(None, max_length=1000)  # the user's "kab" message
    birth_date: Optional[str] = None
    birth_time: Optional[str] = None
    birth_time_known: Optional[bool] = None
    birth_place: Optional[str] = Field(None, max_length=80)


def _lang(message: str, app_language: str) -> str:
    """Same rule as the chat (llm.py chat_lang): the message's language, else Hinglish for a
    Hindi app, else the app language. Only en / hi-en / hi have chart texts; others get English."""
    found = _CHAT_LANG.get(_resolve_chat_language(message, None) or "")
    app = (app_language or "").lower()
    lang = found or ("hi-en" if app in ("hi", "hinglish") else app)
    return lang if lang in astro_text.LANGS else "en"


@router.post("/astro/chart")
async def astro_chart(req: Request, body: AstroChartIn) -> dict[str, Any]:
    partner = (await _resolve_identity(req)).get("role") == "partner"
    uid = PARTNER_UID if partner else body.uid
    db = get_firestore_client()
    cache = {} if partner else await astro.load_cache(db, uid)
    d = astro.merge_birth(body.model_dump(), cache)

    if d.get("place") and d.get("lat") is None:
        geo = await astro.geocode(d["place"])
        if geo:
            d.update(place=geo["name"], lat=geo["lat"], lon=geo["lon"])
        elif d["place"].strip().lower() not in astro._geo_cache:
            # geocode() caches real answers only: not cached = VedicSpace failed, not "not found"
            return {"status": "unavailable", "lang": "en", "ask": "", "lines": ""}

    missing = astro_text.birth_missing(d)
    if missing:
        return {"status": "needs_details", "missing": missing}

    message = (body.message or "").strip()
    lang = _lang(message, body.language or "")
    tu = _DEITY_PRONOUN.get(normalize_god_key(body.god), "tum") == "tu"
    name = ((body.name or "").split() or [""])[0]
    facts = (await astro.get_facts(db, uid, d, cache) if astro.chartable(d)
             else await astro.get_facts_no_time(db, uid, d, cache))
    if not facts:
        return {"status": "unavailable", "lang": lang, "ask": "", "lines": ""}
    category = astro_text.problem_category([message]) if message else "none"
    return {
        "status": "ok",
        "lang": lang,
        "ask": astro_text.birth_text("ask", lang, name, d) if astro.chartable(d) else "",
        "lines": astro_text.chart_lines(facts, lang, tu=tu, name=name, category=category, screen=True),
    }
