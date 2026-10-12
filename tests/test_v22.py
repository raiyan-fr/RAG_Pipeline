"""V22 (Aryaman 2026-10-10): V21 cleaned — no contradicting or old notes, nothing said
twice, the god's first message locked, a verse always from the books, advice inward, no
places in a practice. Plan: Prompts/V22/V22 Change Plan v1 (2026-10-10).docx; decisions:
Prompts/V22/V22 Decisions Log v1 (2026-10-10).md. V20 and V21 must stay exactly as they were."""
import pytest

from app.models.document import DocumentChunk
from app.services import chat_flow, deity_profile_service, greeting_bank, llm, verse_check
from tests.test_llm_router import FakeProvider, ScriptedProvider, _service
from tests.test_v20_verse_promise import _AFTER_VERSE, _PRESENCE_HIST, _v20_turn

_GITA_247 = "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन। मा कर्मफलहेतुर्भूर्मा ते सङ्गोऽस्त्वकर्मणि॥"


def _chunk(text: str) -> DocumentChunk:
    return DocumentChunk(chunk_id="c1", doc_id="d1", text=text, language="sa",
                         chunk_index=0, char_start=0, char_end=len(text),
                         metadata={"title": "Bhagavad Gita", "chapter": "2", "verse": "47"})


def _asks(*slots):
    return [{"role": "assistant", "stage": f"v_ask:{s}", "content": "Kya hua?"} for s in slots]


_OPEN_CARD = {"what": "", "who": "", "when": "", "summary": ""}


# ── the flow: 4 questions, then the verse ("v22-3q" keeps 3) ─────────────────
@pytest.mark.parametrize("profile_cap,asked,expect_verse", [
    (4, ("invite", "what", "who"), False),
    (4, ("invite", "what", "who", "when"), True),
    (3, ("invite", "what", "who"), True),
])
def test_four_questions_before_the_verse(profile_cap, asked, expect_verse):
    stage = chat_flow.decide_v20_stage(_asks(*asked), "pata nahi", _OPEN_CARD,
                                       seed_text="x", v22=True, ask_cap=profile_cap)
    assert (stage == chat_flow.C_VERSE) is expect_verse


def test_v21_still_three_questions():
    stage = chat_flow.decide_v20_stage(_asks("invite", "what", "who"), "pata nahi", _OPEN_CARD,
                                       seed_text="x", v21=True)
    assert stage == chat_flow.C_VERSE


def test_no_tactics_or_counsellor_moves():
    assert "tried" not in chat_flow.V22_TALK_MOVES and "feel" not in chat_flow.V22_STAY_MOVES
    assert "tried" in chat_flow.V20_TALK_MOVES and "feel" in chat_flow.V20_STAY_MOVES   # V20/V21 kept


def test_a_verse_request_goes_through_the_flow():
    hist = _asks("invite")
    assert chat_flow.decide_v20_stage(hist, "koi shlok sunao", _OPEN_CARD, seed_text="x",
                                      v22=True, ask_cap=4, wants_verse=True) == chat_flow.C_VERSE


# ── names: the user's age or younger is asked, elders never ──────────────────
@pytest.mark.parametrize("who,expect", [
    ("my wife", "name"), ("my husband", "name"), ("my son", "name"), ("my cousin", "name"),
    ("my brother", "name"), ("my younger sister", "name"), ("my elder brother", None),
    ("my badi behen", None), ("my didi", None), ("my mother", None), ("my uncle", None),
    ("my saas", None), ("my friend", "name"), ("my boss", "callname"),
])
def test_v22_name_rules(who, expect):
    assert chat_flow.v20_name_question({"who": who}, v22=True) == expect


def test_v21_name_rules_unchanged():
    assert chat_flow.v20_name_question({"who": "my husband"}, v21=True) is None
    assert chat_flow.v20_name_question({"who": "my uncle"}, v21=True) == "callname"


# ── notes: nothing overruled, nothing grey ───────────────────────────────────
def test_verse_note_only_from_the_books_and_always_a_verse():
    note = llm._v20_note(chat_flow.C_VERSE, None, v22=True)
    assert "exact verse you know" not in note and "NEVER from memory" in note
    assert "fits their problem most closely" in note
    assert "only if EVERY passage" not in note
    assert "exact verse you know" in llm._v20_note(chat_flow.C_VERSE, None)          # V20/V21 kept


def test_khatu_quote_swap_still_works_on_the_v22_verse_note():
    swapped = llm._v21_khatu_verse_note(llm._V22_VERSE_NOTE)
    assert "one of your teachings" in swapped.lower() or "ONE of your teachings" in swapped
    assert "Sanskrit shloka in DEVANAGARI" not in swapped


def test_no_with_whom_and_no_self_check():
    hist = [{"role": "user", "content": "gf broke up with me"}]
    for stage in (chat_flow.C_VERSE, "v_talk:step", "v_stay:step", "v_notalk:step"):
        notes = llm._v20_specific_notes(stage, None, hist, "yesterday", v22=True, god_id="krishna")
        assert "with whom" not in notes and "Self-check" not in notes
    old = llm._v20_specific_notes("v_talk:step", None, hist, "yesterday")
    assert "with whom" in old                                                          # V20/V21 kept


def test_sai_keeps_his_so_ja():
    hist = [{"role": "user", "content": "raat bhar ro raha hoon"}]
    assert "NO BODY-CARE" not in llm._v20_specific_notes("v_talk:step", None, hist, "x",
                                                          v22=True, god_id="sai_baba")
    assert "NO BODY-CARE" in llm._v20_specific_notes("v_talk:step", None, hist, "x",
                                                      v22=True, god_id="krishna")


def test_practice_note_comes_back_and_no_place():
    note = llm._v20_note(chat_flow.PRACTICE, None, v22=True)
    assert "come back and tell you how it felt" in note
    assert "Never ask them to come back" not in note
    assert "offer it to me" in note and "fuller form of that same practice" in note


def test_steps_point_inward():
    for text in (llm._V22_TALK["step"], llm._V22_STAY["step"], llm._V22_STAY["other"]):
        assert "to whom" not in text
    assert "another person" in llm._V22_STAY["other"]


# ── a full V22 turn ───────────────────────────────────────────────────────────
@pytest.mark.asyncio
async def test_v22_turn_has_one_language_copy_and_v21_has_more():
    v22 = await _v20_turn("v_talk:step", "kuch nahi kiya abhi tak", _PRESENCE_HIST, "v22")
    v21 = await _v20_turn("v_talk:step", "kuch nahi kiya abhi tak", _PRESENCE_HIST, "v21")
    assert "[RESPOND IN" not in v22.last_messages[-1]["content"]
    assert "[RESPOND IN" in v21.last_messages[-1]["content"]
    assert "LANGUAGE OVERRIDE" in v22.last_system                       # the one kept copy


@pytest.mark.asyncio
async def test_v22_turn_notes():
    g = await _v20_turn(chat_flow.PRACTICE, "haan batao", _AFTER_VERSE, "v22")
    turn = g.last_messages[-1]["content"]
    assert "come back and tell you how it felt" in turn
    assert "langar or bhandara" in turn                                   # D-17
    assert "Never ask them to come back" not in turn
    g = await _v20_turn("v_talk:step", "ab kya karu", _AFTER_VERSE, "v22")
    turn = g.last_messages[-1]["content"]
    assert "ADVICE — HARD RULES" in turn                                  # V21 inward rules stay
    assert "what to do and with whom" not in turn and "Self-check" not in turn
    assert "no poetic lines" not in turn                                  # D-1
    assert "presence, story, and wisdom" not in turn                      # no-scripture note
    assert "question mark (?)" in turn


@pytest.mark.asyncio
async def test_the_back_door_is_closed_for_v22_only():
    stage_v22, stage_v21 = {}, {}
    for profile, out in (("v22", stage_v22), ("v21", stage_v21)):
        svc = _service([FakeProvider("gemini", words=3)], glm_languages=())
        _ = [d async for d in svc.generate_stream(
            "koi mantra ya shlok sunao", [], _PRESENCE_HIST, "hi", system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
            flow_profile_id=profile, stage_result=out)]
    assert stage_v22.get("stage") is not None
    assert stage_v21.get("stage") is None


# ── the god's first message is locked ─────────────────────────────────────────
async def _first(query, profile, god="krishna", memory=""):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    out = "".join([d async for d in svc.generate_stream(
        query, [], [], "en", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id=profile, god=god, memory=memory, devotee_name="Ravi")])
    return out, gemini.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("query", ["hi", "namaste", "hi baba kaise ho", "jai shri krishna prabhu", "__x"])
async def test_first_hello_is_always_a_bank_line(query):
    out, calls = await _first(query, "v22")
    assert calls == 0 and "Ravi" in out


@pytest.mark.asyncio
async def test_v21_still_sends_an_unknown_hello_to_the_model():
    _, calls = await _first("hi baba kaise ho", "v21")
    assert calls == 1


@pytest.mark.asyncio
async def test_first_message_with_a_problem_goes_to_the_flow():
    _, calls = await _first("my job is gone and i am scared", "v22")
    assert calls == 1


@pytest.mark.asyncio
async def test_returning_devotee_is_asked_for_an_update():
    _, calls = await _first("hi", "v22", memory="Last time: exam stress. Remedy: Krishna Gayatri.")
    assert calls == 1                       # the memory-aware welcome back, not a bank line


def test_v22_bank_matches_the_approved_table():
    assert "Tell me everything." in greeting_bank.V22_GREETINGS["krishna"][1]["en"]
    assert all("bachcha" not in line["hi-en"] for line in greeting_bank.V22_GREETINGS["sai_baba"])
    assert all("beta" in line["hi-en"] for line in greeting_bank.V22_GREETINGS["sai_baba"]
               if "{name}" in line["hi-en"] and "bachcha" in
               greeting_bank.GREETINGS["sai_baba"][greeting_bank.V22_GREETINGS["sai_baba"].index(line)]["hi-en"])
    assert greeting_bank.V22_GREETINGS["shiva"] == greeting_bank.V21_GREETINGS["shiva"]
    assert "bachcha" in greeting_bank.GREETINGS["sai_baba"][0]["hi-en"]                  # V20/V21 kept


# ── the verse check ───────────────────────────────────────────────────────────
_REPLY_WITH_VERSE = ("I told Arjun —\n\n> {sanskrit}\n> karmanye vadhikaraste\n> — Bhagavad Gita 2.47\n\n"
                     "\"Your right is to the work alone.\"\n\nThis word is yours now.\n\nWhat do you want to happen?")


def test_verse_found_in_the_passages_is_kept():
    text = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")
    out, report = verse_check.check_reply(text, [_GITA_247])
    assert out == text and report["kept"] == 1


def test_verse_not_in_the_passages_is_removed_with_its_lead_in_and_translation():
    text = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")
    out, report = verse_check.check_reply(text, [_GITA_247])
    assert report["removed"] == 1
    assert ">" not in out and "I told Arjun" not in out and "Your right is" not in out
    assert out.endswith("What do you want to happen?")


def test_translation_only_passages_cannot_disprove_sanskrit():
    text = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")
    out, report = verse_check.check_reply(text, ["You have a right to your work, never to its fruits."])
    assert out == text and report["unverifiable"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("passage,kept", [(_GITA_247, True), ("मम माया दुरत्यया", True)])  # never removed
async def test_v22_verse_reply_is_checked_before_the_user_sees_it(passage, kept):
    reply = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")
    svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        out = "".join([d async for d in svc.generate_stream(
            "main bahut pareshaan hoon", [_chunk(passage)], _PRESENCE_HIST, "en",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v22", god="krishna")])
    finally:
        chat_flow.decide_v20_stage = orig
    assert ("कर्मण्येवाधिकारस्ते" in out) is kept
    assert out.count("?") == 1


# ── the reply guards: every stage, fewer false cuts ───────────────────────────
@pytest.mark.parametrize("line", [
    "My name nourishes your soul.",
    "Rest your heart at my feet.",
    "Let my mantra breathe in you.",
    "So jab bhi dar lage, mujhe yaad karna.",
])
def test_v22_keeps_devotional_lines(line):
    pats = llm._v22_bodycare_patterns("my girlfriend broke up with me")
    assert llm._v20_clean_line(line, pats) == line


@pytest.mark.parametrize("line", [
    "Please drink a glass of water and eat a little food right now.",
    "Take a short walk outside to clear your head.",
    "Take a few deep breaths.",
    "Get some rest tonight.",
    "Thoda aaraam karo aur kuch kha lo.",
])
def test_v22_still_cuts_body_care(line):
    pats = llm._v22_bodycare_patterns("my girlfriend broke up with me")
    assert llm._v20_clean_line(line, pats) == ""


def test_v22_guard_text_keeps_one_question():
    text = "Kaun shamil hain?\n\nAur baat kis cheez ko lekar bigdi?"
    out = llm._v22_guard_text(text, [])
    assert out.count("?") == 1 and out.endswith("bigdi?")


# ── V22's own copy of the god files ───────────────────────────────────────────
def test_versioned_god_files():
    assert deity_profile_service.version_collection("v22") == "deity_personas_v22"
    assert deity_profile_service.version_collection("v21") is None
    assert deity_profile_service.version_collection(None) is None


class _Doc:
    def __init__(self, data):
        self._d = data
        self.exists = data is not None

    def to_dict(self):
        return self._d


class _Coll:
    def __init__(self, store, name):
        self.store, self.name = store, name

    def document(self, key):
        coll = self

        class _Ref:
            async def get(self_inner):
                return _Doc(coll.store.get(coll.name, {}).get(key))
        return _Ref()


class _DB:
    def __init__(self, store):
        self.store = store

    def collection(self, name):
        return _Coll(self.store, name)


@pytest.mark.asyncio
async def test_v22_copy_lies_on_top_and_live_files_are_untouched():
    from app.services.prompt_deities import resolve_persona
    deity_profile_service.invalidate_cache()
    db = _DB({"deity_mappings": {"krishna": {"personality": "LIVE"}},
              "deity_personas_v22": {"krishna": {"personality": "V22 ONLY"}}})
    base, _ = resolve_persona("krishna")
    live, _ = await deity_profile_service.overlay_persona(db, "krishna", base)
    assert live.personality == "LIVE"
    v22, over = await deity_profile_service.overlay_persona(db, "krishna", live, version="v22")
    assert over and v22.personality == "V22 ONLY"
    other, over = await deity_profile_service.overlay_persona(db, "krishna", live, version="v21")
    assert not over and other.personality == "LIVE"
    deity_profile_service.invalidate_cache()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile,sent", [("v22", False), ("v21", True)])
async def test_v22_does_not_read_behaviour_overrides(profile, sent):
    # The old "count your own replies" cycles (Khatu Shyam, Sai Baba) live in this field.
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: "v_talk:step"
    try:
        _ = [d async for d in svc.generate_stream(
            "ab kya karu", [], _AFTER_VERSE, "hi", system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
            flow_profile_id=profile, god="shiva")]
    finally:
        chat_flow.decide_v20_stage = orig
    assert ("DEITY BEHAVIOUR OVERRIDE" in gemini.last_system) is sent


class _TwoTries(FakeProvider):
    """First reply quotes a verse from memory; the retry quotes the passage."""

    def __init__(self, first: str, second: str) -> None:
        super().__init__("gemini")
        self._texts = [first, second]

    async def stream(self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False):
        self.calls += 1
        self.last_messages = messages
        text = self._texts[min(self.calls - 1, 1)]
        for line in text.split("\n"):
            yield line + "\n"


async def _verse_turn_with(provider):
    svc = _service([provider], glm_languages=())
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        return "".join([d async for d in svc.generate_stream(
            "main bahut pareshaan hoon", [_chunk(_GITA_247)], _PRESENCE_HIST, "en",
            system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id="v22", god="krishna")])
    finally:
        chat_flow.decide_v20_stage = orig


@pytest.mark.asyncio
async def test_a_verse_from_memory_is_retried_from_the_passages():
    bad = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")
    good = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")
    p = _TwoTries(bad, good)
    out = await _verse_turn_with(p)
    assert p.calls == 2
    assert "कर्मण्येवाधिकारस्ते" in out and "अहमेव" not in out
    assert "NOT IN THE CONTEXT PASSAGES" in p.last_messages[-1]["content"]


@pytest.mark.asyncio
async def test_verse_step_always_keeps_its_verse_even_when_not_found_in_the_passages():
    # Aryaman 2026-10-12: a verse is ALWAYS given. The wording check never removes it.
    bad = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")
    out = await _verse_turn_with(_TwoTries(bad, bad))
    assert ">" in out and "अहमेव परं ब्रह्म" in out and "word is yours now" in out
    assert out.count("?") == 1


@pytest.mark.asyncio
async def test_advice_rules_after_a_cut_verse_step():
    hist = _PRESENCE_HIST + [{"role": "assistant", "stage": chat_flow.C_VERSE,
                              "content": "I hear you.\n\nWhat do you want to happen now?"},
                             {"role": "user", "content": "i want her back"}]
    g = await _v20_turn("v_talk:step", "Riya", hist, "v22")
    assert "ADVICE — HARD RULES" in g.last_messages[-1]["content"]


# ── V22 people cut: advice never points at another person ─────────────────────
def _people(names=()):
    return [llm._v22_people_pattern(list(names))]


@pytest.mark.parametrize("line,names", [
    ("Pehle papa ke paas jaakar baitho aur sach bata do.", ()),
    ("Ek baar unka haath pakadkar bol do ki tumse nahi sambhala.", ()),
    ("Abhi Ankit ko call ya message mat karo.", ("ankit",)),
    ("Kya tum aaj Ankit ko message nahi karogi?", ("ankit",)),
    ("Have you spoken to her since yesterday? Call her tonight.", ()),
    ("Talk to your father once, calmly.", ()),
    ("उनसे बात करो और माफ़ी माँग लो।", ()),
])
def test_advice_toward_another_person_is_cut(line, names):
    assert llm._v20_clean_line(line, _people(names)) == ""


@pytest.mark.parametrize("line", [
    "I am with your sister in that room.",
    "Tell me what your father said to you.",
    "Sit with me each evening this week and give it to me, once.",
    "Tell your Maa everything.",
    "Is haar ko mere charnon mein rakh. Roz subah mera naam le kar din shuru kar.",
    "His going was never in your hands. Your love for him still is.",
    "I hold you both.",
])
def test_the_gods_own_lines_stay(line):
    assert llm._v20_clean_line(line, _people()) == line


def test_names_come_from_the_name_answer():
    hist = [{"role": "user", "content": "my girlfriend left me"},
            {"role": "assistant", "stage": "v_ask:name", "content": "What is her name?"},
            {"role": "user", "content": "Ankit"}]
    assert "ankit" in llm._v22_people_names(None, hist)


@pytest.mark.asyncio
async def test_people_cut_runs_on_advice_not_on_the_practice():
    reply = ("Pehle papa ke paas jaakar baitho aur sach bata do.\n\n"
             "Is haar ko mere charnon mein rakh.\n\nKarega?")
    for stage, cut in (("v_talk:step", True), (chat_flow.PRACTICE, False)):
        svc = _service([ScriptedProvider("gemini", reply)], glm_languages=())
        orig = chat_flow.decide_v20_stage
        chat_flow.decide_v20_stage = lambda *a, s=stage, **k: s
        try:
            out = "".join([d async for d in svc.generate_stream(
                "ab main kya karu", [], _AFTER_VERSE, "hi", system_prompt_override="SYS",
                augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
                flow_profile_id="v22", god="khatoo_shyam")])
        finally:
            chat_flow.decide_v20_stage = orig
        assert ("papa" not in out) is cut
        assert "charnon" in out
