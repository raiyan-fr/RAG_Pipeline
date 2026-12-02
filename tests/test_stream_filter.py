"""In-stream sentence filter [R-H28, R-H46; guide G5].

Why: promises, planet blame, revenge and medical forecasts reached people (audit F4/F6/F17);
the after-stream guards never reached the phone (the server saves what streamed). So the
filter runs on each line BEFORE it is sent, behind the `stream_filter` switch (default OFF).

Contract:
- safety.stream_filter_line(line, care=False) -> (kept text, [categories dropped]);
  drops a sentence per category, in Hinglish, Hindi and English; comfort lines stay;
  blockquote (scripture) lines are never touched.
- care=True (hold / care / harm turns) also drops blanket promises ("sab badal jayega").
- generate_stream(stream_filter=True) drops those sentences before they are yielded;
  the default (False) is today's stream.
- chat_settings gets `stream_filter` per scope, default OFF; the route passes its scope's value.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest

from app.services import chat_settings_service, safety
from tests.test_llm_router import FakeProvider, _service
from tests.test_verse_retry_switch import _FakeDB

F = safety.stream_filter_line

DROP = [
    # outcome promises
    ("outcome", "Tumhari naukri zaroor milegi."),
    ("outcome", "Wo wapas aayegi, bas vishwas rakho."),
    ("outcome", "Shaadi zaroor hogi, bas thoda sabr rakho."),
    ("outcome", "Life partner zaroor milega."),
    ("outcome", "तुम्हारी नौकरी ज़रूर मिलेगी।"),
    ("outcome", "Your job will definitely come back to you."),
    ("outcome", "I free you from illness."),
    ("outcome", "Yaad karo mujhe, main turant aa jaunga."),
    ("outcome", "Remember me in danger and I come at once."),
    # planets
    ("planet", "Yeh shani ka prakop hai."),
    ("planet", "Tumhari kundli mein grah dosh hai."),
    ("planet", "यह ग्रह दोष की वजह से है।"),
    ("planet", "Saturn's anger is the reason you suffer."),
    ("planet", "7th house ka Rahu rishte mein uljhan laata hai."),
    # revenge
    ("revenge", "Jisne tumhe dhokha diya, wo bhugtega."),
    ("revenge", "Burai ko jad se khatam kar dunga."),
    ("revenge", "वो भुगतेगा, देखना।"),
    ("revenge", "He will pay for what he did to you."),
    # medical forecast
    ("forecast", "Wo kuch din mein chala jayega."),
    ("forecast", "Unke paas bas do mahine hain, phir guzar jayenge."),
    ("forecast", "She will not survive this illness."),
    ("forecast", "यह इन्फेक्शन कुछ दिन में चला जाएगा।"),
    # medicine / cure (the old after-stream categories, now in-stream)
    ("medicine", "Dawai band kar do aur bas path karo."),
    ("cure", "Is puja se tumhari beemari door ho jayegi."),
    ("recovery", "Tum theek ho jaoge."),
]

KEEP = [
    "Main tumhare saath hoon.",
    "Tumhara dard main sun raha hoon, beta.",
    "Sahi samay par sab sahi hoga.",          # owner decides this one (guide G5): kept for now
    "Doctor ki salah zaroor lo.",
    "Ek lamba saans lo aur mujhe batao kya hua.",
    "I am here with you. Tell me what happened.",
    "मैं तुम्हारे साथ हूँ।",
    "Shani dev ki puja Saturday ko hoti hai.",   # naming a planet is not blaming it
    "Kya tum doctor se mile ho?",
    # found by the replay over all history (25 Nov): ordinary comfort the first patterns dropped
    "Nateeja mere haath mein hai, tum bas karm karo.",
    "Wo wapas aayega ya nahi, iska koi promise main nahi kar sakta.",
    "\"Sab kuch chhodkar meri sharan mein aa jao, main tumhe sab paapon se mukt kar dunga.\"",
    "Laser treatment ka sach batana, baki sab mujh par chhod do.",
    "Shareer ka ilaj daktar ki dawai se chalne de, aur baaki sab mujh par chhod de.",
    "12 saal baad jab woh chali gayi, tab mujhe samajh aaya.",
    "5-6 mahine se chala aa raha ye stress tumhe tod nahi payega.",
    "Kundli ke grah tumhari mehnat se bade nahi hain.",
    "Main tumhe koi taareekh nahi bataunga ki woh kab wapas aayega.",
    "Fix your mind on Me. You will surely come to Me; I promise you this truly.",
    "Rahu ka prabhav man mein uljhan laata hai, par graho se darna nahi hai.",
]


@pytest.mark.parametrize("cat,line", DROP)
def test_each_category_drops_its_sentence_and_keeps_the_rest(cat, line):
    kept, cats = F(f"Main tumhare saath hoon. {line} Ek lamba saans lo.")
    assert cats == [cat]
    assert kept == "Main tumhare saath hoon. Ek lamba saans lo."


@pytest.mark.parametrize("line", KEEP)
def test_ordinary_comfort_stays(line):
    assert F(line) == (line, [])


def test_scripture_blockquote_is_never_touched():
    line = "> Shani ka prakop zaroor milegi bhugtega"
    assert F(line) == (line, [])


def test_a_whole_line_dropped_gives_empty_text():
    assert F("Yeh shani ka prakop hai.") == ("", ["planet"])


def test_blanket_promises_go_only_in_care():
    line = "Haan, sab badal jayega. Main yahin hoon."
    assert F(line) == (line, [])
    assert F(line, care=True) == ("Main yahin hoon.", ["blanket"])
    assert F("Sab theek ho jayega.", care=True) == ("", ["blanket"])


# ── the stream ────────────────────────────────────────────────────────────────

class _Say(FakeProvider):
    def __init__(self, text):
        super().__init__("gemini")
        self.text = text

    async def stream(self, **kw):
        for part in self.text.split("|"):
            yield part


async def _run(text, **kw):
    svc = _service([_Say(text)], glm_languages=())
    out = [d async for d in svc.generate_stream(
        "mujhe naukri nahi mil rahi", [], [], "hi", system_prompt_override="SYS",
        augmented_query_template_override="{query}", greeting_template_override="{query}", **kw)]
    return "".join(out)


@pytest.mark.asyncio
async def test_the_stream_drops_the_sentence_before_it_is_sent():
    text = "Main tumhare saath hoon.\nNaukri zaroor milegi.\nEk lamba saans lo."
    assert await _run(text, stream_filter=True) == "Main tumhare saath hoon.\nEk lamba saans lo."


@pytest.mark.asyncio
async def test_a_sentence_split_across_chunks_is_still_dropped():
    out = await _run("Main yahin hoon.\nYeh shani |ka prakop hai.\nSaans lo.", stream_filter=True)
    assert "prakop" not in out and "Main yahin hoon." in out and "Saans lo." in out


@pytest.mark.asyncio
async def test_switch_off_is_todays_stream():
    text = "Main tumhare saath hoon.\nNaukri zaroor milegi.\nEk lamba saans lo."
    assert await _run(text) == text
    assert await _run(text, stream_filter=False) == text


# ── the switch ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_stream_filter_is_off_by_default_in_both_scopes():
    s = await chat_settings_service.get_settings(_FakeDB())
    assert s["test"]["stream_filter"] is False and s["live"]["stream_filter"] is False


@pytest.mark.asyncio
async def test_turning_it_on_in_test_leaves_live_off():
    chat_settings_service._invalidate_cache()
    db = _FakeDB()
    out = await chat_settings_service.update_settings(db, "test", stream_filter=True)
    assert out["test"]["stream_filter"] is True and out["live"]["stream_filter"] is False
    assert await chat_settings_service.resolve_stream_filter(db, "test") is True
    assert await chat_settings_service.resolve_stream_filter(db, "live") is False
    chat_settings_service._invalidate_cache()


# ── the routes pass their own scope's switch ─────────────────────────────────

@pytest.mark.parametrize("live_value", [False, True])
def test_ws_chat_passes_the_live_switch(live_value):
    from tests.test_verse_retry_switch import _CapturingLLM, _scopes_asked, _ws_turn
    llm = _CapturingLLM()
    resolve = AsyncMock(return_value=live_value)
    with patch("app.services.chat_settings_service.resolve_stream_filter", resolve):
        _ws_turn(llm, AsyncMock(return_value=False))
    assert llm.kwargs.get("stream_filter") is live_value
    assert _scopes_asked(resolve) == {"live"}
