"""V21 Khatu Shyam (Aryaman 2026-10-09): Gemini picks the teaching, but only from his
40 teachings; the code checks the quote and writes the credit from its SOURCE label."""
import pytest

from app.services import chat_flow, khatu_teachings, llm
from tests.test_llm_router import ScriptedProvider, _service


def test_all_40_teachings_loaded_with_sources():
    assert len(khatu_teachings.TEACHINGS) == 40
    assert {t["source"] for t in khatu_teachings.TEACHINGS} == {"VERIFIED", "ADAPTED", "KATHA"}
    for t in khatu_teachings.TEACHINGS:                     # every line matches only itself
        for key in ("en", "roman", "hi"):
            assert khatu_teachings.match(t[key])["n"] == t["n"]


@pytest.mark.parametrize("quote,n", [
    ("jeetne walo ke paas bheed hoti hai, haarne wale ke paas main hota hu", 1),   # spelling slip
    ("main Bhima se lada, aur hum dono sahi the.", 13),
    ("A vow is not a trade. I am not selling anything.", 40),
])
def test_real_teachings_match(quote, n):
    assert khatu_teachings.match(quote)["n"] == n


@pytest.mark.parametrize("quote", [
    "Krodh mein bola gaya shabd teer ki tarah wapas nahi aata",
    "Rishton mein jeet nahi hoti, sirf samajh hoti hai",
    "karmanye vadhikaraste ma phaleshu kadachana",
    "The winners have money. The one who has lost has nothing.",
])
def test_invented_lines_do_not_match(quote):
    assert khatu_teachings.match(quote) is None


@pytest.mark.parametrize("quote,lang,credit", [
    ("main Bhima se lada, aur hum dono sahi the.", "hi-en", "Skanda Puran (katha)"),   # ADAPTED
    ("A vow is not a trade. I am not selling anything.", "en", "Skanda Puran"),           # VERIFIED
    ("जीतने वालों के पास भीड़ होती है। हारने वाले के पास मैं होता हूँ।", "hi", "खाटू श्याम कथा"),  # KATHA
])
def test_credit_follows_the_source_label(quote, lang, credit):
    fixed, report = khatu_teachings.fix_reply(f"Maine kaha tha —\n> {quote}\n> — Skanda Puran\nKahani.", lang)
    assert f"> — {credit}" in fixed and report[0].startswith("kept")


def test_invented_quote_and_its_lead_in_are_removed():
    text = "Ghar ki ladai.\nMaine kaha tha —\n> Krodh mein bola gaya shabd teer ki tarah hai.\n> — Skanda Puran\nKahani."
    fixed, report = khatu_teachings.fix_reply(text, "hi-en")
    assert "Krodh" not in fixed and "Maine kaha tha" not in fixed and "Kahani." in fixed
    assert report[0].startswith("removed")


def test_khatu_v21_verse_note_asks_for_a_teaching_not_sanskrit():
    note = llm._v21_khatu_verse_note(llm._V20_VERSE_NOTE)
    assert "ONE of your teachings" in note and "no Sanskrit" in note
    assert "DEVANAGARI script" not in note
    assert "keeping it for them now" in note and "what they want to happen now" in note   # rest kept


async def _verse_turn(reply, profile, god):
    svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        return "".join([d async for d in svc.generate_stream(
            "meri wife se kal raat ladai hui", [], [{"role": "user", "content": "Jai shree shyam"},
                                                    {"role": "assistant", "content": "Bol, kya baat hai?"}],
            "hi", system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id=profile, god=god)])
    finally:
        chat_flow.decide_v20_stage = orig


_REPLY = ("Maine kaha tha —\n> main Bhima se lada, aur hum dono sahi the.\n> — Skanda Puran\n\n"
          "Bhima aur main lade the.\n\nKya tum use manana chahte ho?")


@pytest.mark.asyncio
async def test_v21_khatu_reply_gets_the_right_credit():
    out = await _verse_turn(_REPLY, "v21", "khatoo_shyam")
    assert "> — Skanda Puran (katha)" in out and "main Bhima se lada" in out


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,god", [("v20", "khatoo_shyam"), ("v21", "krishna")])
async def test_v20_and_other_gods_unchanged(profile, god):
    out = await _verse_turn(_REPLY, profile, god)
    assert "(katha)" not in out


# [R-M53] Khatu's verse turn takes khatu_teachings.fix_reply, not verse_check, so it never
# recorded which passage he quoted (`quoted_ids`), and "skip what this person already got"
# (R-H21) could never work for him. The kept teaching's number names the passage: block
# "13" in the one-passage-per-teaching books (R-M65), "a13"/"b13" in today's book.
def _kb_chunks(blocks):
    from app.models.document import DocumentChunk
    return [DocumentChunk(chunk_id=f"c-{b}", doc_id="d", text="t", language="mul", chunk_index=i,
                          char_start=0, char_end=1, metadata={"block": b, "title": "Skanda Puran"})
            for i, b in enumerate(blocks)]


async def _khatu_turn(reply, chunks):
    svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
    sr: dict = {}
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        async for _ in svc.generate_stream(
                "meri wife se kal raat ladai hui", chunks, [{"role": "user", "content": "Jai shree shyam"},
                                                            {"role": "assistant", "content": "Bol, kya baat hai?"}],
                "hi", system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
                greeting_template_override="GREET: {query}", flow_profile_id="v21", god="khatoo_shyam",
                stage_result=sr):
            pass
    finally:
        chat_flow.decide_v20_stage = orig
    return sr


@pytest.mark.asyncio
@pytest.mark.parametrize("blocks,expected", [
    (["7", "13", "2"], "c-13"),           # one passage per teaching
    (["b7", "a13", "b13"], "c-a13"),      # today's book: the first half that holds #13
])
async def test_khatu_records_the_quoted_teaching(blocks, expected):
    sr = await _khatu_turn(_REPLY, _kb_chunks(blocks))
    assert sr["quoted_chunk_id"] == expected


@pytest.mark.asyncio
async def test_khatu_invented_quote_records_nothing():
    invented = "Maine kaha tha —\n> Rishton mein jeet nahi hoti, sirf samajh hoti hai\n> — Skanda Puran\n\nBas."
    sr = await _khatu_turn(invented, _kb_chunks(["13"]))
    assert sr.get("quoted_chunk_id") is None


@pytest.mark.asyncio
async def test_khatu_teaching_not_among_the_passages_records_nothing():
    sr = await _khatu_turn(_REPLY, _kb_chunks(["7", "2"]))
    assert sr.get("quoted_chunk_id") is None
