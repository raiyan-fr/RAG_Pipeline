"""V23 (Aryaman 2026-10-13): V22 plus the verse on god reply 2 once the problem is stated.
People state their problem in their first two messages (50% by message 1, 76% by message 2).
Draft: Prompts/V23/V23 Prompt Draft v1 (2026-10-13).md. V22 and V20/V21 must stay exactly
as they were; V23 is its own profile with its own god-file copies."""
import pytest

from app.services import chat_flow, deity_profile_service, llm, v23_lines
from tests.test_llm_router import FakeProvider, _service

_OPEN_CARD = {"what": "", "who": "", "when": "", "summary": ""}
_VERSE_REPLY = {"role": "assistant", "stage": chat_flow.C_VERSE,
                "content": "Maine Arjun se kaha tha,\n> कर्मण्येवाधिकारस्ते मा फलेषु कदाचन\n> karmanyevadhikaraste\n> Gita 2.47\n\"x\""}


def _stage(replies, query, user_msgs, v23=True):
    return chat_flow.decide_v20_stage(replies, query, _OPEN_CARD, seed_text="x", v22=True,
                                      ask_cap=chat_flow.V22_ASK_CAP, v23=v23, user_msgs=user_msgs)


def _ask(suffix):
    return {"role": "assistant", "stage": f"v_ask:{suffix}", "content": "Kya hua?"}


# ── detection: decided by code, never Gemini ─────────────────────────────────
@pytest.mark.parametrize("text", [
    "Govt job kab tak hogi", "Mera divorce hoga ya nahi..?", "Mujhe pregnancy kab hogi",
    "Mere shadi kab tak hogi", "kb hogi meri shaadi", "meri job kab lagegi", "KAB TAK HOGA",
    "when will I get married", "When can I have a baby", "kitne din mein hoga ye",
    "shaadi hogi ya nhi", "मेरी शादी कब होगी", "naukri milegi ya ni",
])
def test_when_questions_are_found(text):
    assert chat_flow.is_when_question(text)


@pytest.mark.parametrize("text", [
    "meri job chali gayi", "BEd kiya hai, teaching ki taiyari chal rahi h", "kabhi nahi bolta wo",
    "hi", "my father died last week", "kitna paisa lagega", "mera business band ho gaya",
])
def test_not_when_questions(text):
    assert not chat_flow.is_when_question(text)


@pytest.mark.parametrize("text,hello", [
    ("hi", True), ("namaste", True), ("jai shri shyam", True), ("hello baba", True),
    ("Govt job kab tak hogi", False), ("Mere shadi kab tak hogi", False),
    ("Mujhe pregnancy kab hogi", False), ("meri naukri chali gayi", False), ("mann udaas hai", False),
])
def test_hello_is_not_a_problem(text, hello):
    assert chat_flow.v23_is_hello(text) is hello


def test_problem_stated_counts_words_and_ignores_greetings():
    assert not chat_flow.problem_stated(["hi", "namaste"])
    assert not chat_flow.problem_stated(["Govt job kab tak hogi"])                 # 5 words
    assert chat_flow.problem_stated(["Govt job kab tak hogi",
                                     "BEd kiya hai, teaching ki taiyari chal rahi h"])
    assert chat_flow.problem_stated(["meri job chali gayi aaj manager ne sabke saamne nikaal diya"])
    assert not chat_flow.problem_stated(["hi", "hi", "hello"])


def test_goal_stated():
    assert chat_flow.goal_stated(["Govt job kab tak hogi"])
    assert chat_flow.goal_stated(["Mere shadi kab tak hogi"])
    assert chat_flow.goal_stated(["Mujhe pregnancy kab hogi"])
    assert chat_flow.goal_stated(["meri girlfriend wapas aa jaye"])
    assert not chat_flow.goal_stated(["my father died last week and i feel alone"])
    assert not chat_flow.goal_stated(["hi"])


# ── the flow: the verse on god reply 2 ───────────────────────────────────────
def test_real_when_opener_gets_the_nodates_line_then_the_verse():
    first = _stage([], "Govt job kab tak hogi", [])
    assert first == "v_ask:nodates"
    second = _stage([_ask("nodates")], "BEd kiya hai, teaching ki taiyari chal rahi h",
                    ["Govt job kab tak hogi"])
    assert second == chat_flow.C_VERSE                  # god reply 2


def test_stated_problem_gets_first_then_the_verse():
    msg = "meri job chali gayi aaj manager ne sabke saamne nikaal diya"
    assert _stage([], msg, []) == "v_ask:first"
    assert _stage([_ask("first")], "pata nahi", [msg]) == chat_flow.C_VERSE


def test_a_rich_first_message_still_gets_one_understand_reply():
    msg = "mere papa ko heart attack aaya tha pichle hafte aur main kaam par tha, bahut akela hoon"
    assert _stage([], msg, []) == "v_ask:first"


def test_greeting_only_start_gets_up_to_two_questions():
    # the hello itself is answered by the greeting bank and is not a question
    assert _stage([], "mann udaas hai", ["hi"]) == "v_ask:first"
    nxt = _stage([_ask("first")], "kuch nahi bas aise hi", ["hi", "mann udaas hai"])
    assert chat_flow.base_stage(nxt) == chat_flow.V_ASK and nxt != "v_ask:first"
    assert _stage([_ask("first"), _ask("what")], "pata nahi",
                  ["hi", "mann udaas hai", "kuch nahi bas aise hi"]) == chat_flow.C_VERSE


def test_a_second_message_that_adds_nothing_still_stays_inside_two_questions():
    # 5-word opener, then a one-word answer: not stated yet, so one more question, then the verse
    assert _stage([], "Mere shadi kab tak hogi", []) == "v_ask:nodates"
    assert chat_flow.base_stage(_stage([_ask("nodates")], "pata nahi",
                                       ["Mere shadi kab tak hogi"])) == chat_flow.V_ASK
    assert _stage([_ask("nodates"), _ask("what")], "pata nahi",
                  ["Mere shadi kab tak hogi", "pata nahi"]) == chat_flow.C_VERSE


def test_make_it_your_own_is_two_replies_in_a_fixed_order_then_the_offer():
    base = [_ask("nodates"), _VERSE_REPLY]
    s1 = _stage(base, "Maths aur reasoning baaki hai", ["a", "b"])
    assert s1 == "v_talk:step"
    base.append({"role": "assistant", "stage": s1, "content": "x"})
    s2 = _stage(base, "haan karunga", ["a", "b", "c"])
    assert s2 == "v_talk:control"
    base.append({"role": "assistant", "stage": s2, "content": "x"})
    s3 = _stage(base, "maths ki practice", ["a", "b", "c", "d"])
    assert chat_flow.base_stage(s3) == chat_flow.C_TALK_OFFER


@pytest.mark.parametrize("seed", ["a", "b", "Govt job", "hello", "zzz", "12345"])
def test_the_order_does_not_depend_on_the_chat(seed):
    base = [_ask("first"), _VERSE_REPLY]
    s = chat_flow.decide_v20_stage(base, "ok", _OPEN_CARD, seed_text=seed, v22=True, v23=True,
                                   user_msgs=["a", "b"])
    assert s == "v_talk:step"


def test_v22_is_unchanged():
    """The same opener on v22 still runs V22's flow: invite, then what/who/when, 3 questions."""
    assert _stage([], "Govt job kab tak hogi", [], v23=False) == "v_ask:invite"
    asks = [_ask("invite"), _ask("what"), _ask("who")]
    assert _stage(asks, "pata nahi", ["a", "b", "c"], v23=False) == chat_flow.C_VERSE
    assert _stage(asks[:2], "pata nahi", ["a", "b"], v23=False) != chat_flow.C_VERSE


def test_the_cap_constants():
    assert chat_flow.V23_ASK_CAP_STATED == 1 and chat_flow.V23_ASK_CAP_OPEN == 2
    assert chat_flow.V22_ASK_CAP == 3


# ── god files, notes and profile wiring ──────────────────────────────────────
def test_v23_has_its_own_god_file_copies_and_v22_keeps_its_own():
    assert deity_profile_service.version_collection("v23") == "deity_personas_v23"
    assert deity_profile_service.version_collection("v22") == "deity_personas_v22"


def test_v23_profile_sets():
    assert "v23" in llm._V22_PROFILES and "v23" in llm._V21_PROFILES and "v23" in llm._V20_PROFILES
    assert llm._V23_PROFILES == frozenset({"v23", "v25"})
    assert "v23" not in {"v22", "v22-3q"}


def test_every_god_has_a_nodates_line_and_none_gives_a_date():
    for god in ("krishna", "shiva", "kali", "ambe_maa", "khatoo_shyam", "sai_baba"):
        line = v23_lines.nodates_line(god)
        assert line and line != v23_lines.nodates_line("nobody")
    assert "taareekhein batane wali jyotishi nahi" in v23_lines.nodates_line("kali")


def test_notes_first_nodates_and_verse():
    first = llm._v20_note("v_ask:first", _OPEN_CARD, v22=True, v23=True, god_id="krishna")
    assert "you will show them the way" in first and "ONE open question" in first
    nod = llm._v20_note("v_ask:nodates", _OPEN_CARD, v22=True, v23=True, god_id="krishna")
    assert v23_lines.nodates_line("krishna") in nod and "Do NOT give a date" in nod
    known = llm._v20_note(chat_flow.C_VERSE, None, v22=True, v23=True, god_id="krishna", goal_known=True)
    assert "THEY will get there" in known and "Do NOT ask what they want to happen" in known
    unknown = llm._v20_note(chat_flow.C_VERSE, None, v22=True, v23=True, god_id="krishna", goal_known=False)
    assert "asking what they want to happen now" in unknown and "THEY will get there" not in unknown
    v22 = llm._v20_note(chat_flow.C_VERSE, None, v22=True)
    assert v22 == llm._V22_VERSE_NOTE                    # V22 text untouched


def test_make_it_your_own_note_adds_the_assurance_and_stays_inward():
    n = llm._v20_note("v_talk:step", None, v22=True, v23=True)
    assert "will not leave them alone" in n and "No new verse" in n and "inward only" in n
    v22 = llm._v20_note("v_talk:step", None, v22=True)
    assert "will not leave them alone" not in v22


def test_practice_note_uses_the_closest_row_only_in_v23():
    assert "CLOSEST row" in llm._v20_note(chat_flow.PRACTICE, None, v22=True, v23=True)
    assert "CLOSEST row" not in llm._v20_note(chat_flow.PRACTICE, None, v22=True)


def test_verse_fallback_question_is_goal_neutral_when_the_goal_is_known():
    text = "Maine Arjun se kaha tha"
    q = llm._v20_fallback_question(chat_flow.C_VERSE, "hi-en", text, v23_goal_known=True)
    assert q == llm._V23_VERSE_FALLBACK_QUESTION["hi-en"]
    plain = llm._v20_fallback_question(chat_flow.C_VERSE, "hi-en", text, v23_goal_known=False)
    assert plain == llm._V20_FALLBACK_QUESTIONS[chat_flow.C_VERSE]["hi-en"]


# ── end to end: the right profile, god files and stage reach the model ───────
async def _turn(profile, query, history, god="krishna"):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    seen = {}
    orig = llm._load_deity_persona

    async def spy(g, version=None):
        seen["version"] = version
        return await orig(g, version=version)

    llm._load_deity_persona = spy
    try:
        _ = [d async for d in svc.generate_stream(
            query, [], history, "hi", system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}",
            greeting_template_override="GREET: {query}", flow_profile_id=profile, god=god)]
    finally:
        llm._load_deity_persona = orig
    return gemini, seen


@pytest.mark.asyncio
async def test_v23_loads_its_own_god_files_and_v22_loads_v22s():
    _, seen23 = await _turn("v23", "Govt job kab tak hogi", [])
    _, seen22 = await _turn("v22", "Govt job kab tak hogi", [])
    assert seen23["version"] == "v23" and seen22["version"] == "v22"


@pytest.mark.asyncio
async def test_a_when_opener_reaches_the_model_with_the_nodates_note_on_v23():
    g, _ = await _turn("v23", "Mere shadi kab tak hogi", [])
    msg = g.last_messages[-1]["content"]
    assert "THEY ASKED WHEN" in msg and v23_lines.nodates_line("krishna") in msg


@pytest.mark.asyncio
async def test_the_verse_note_reaches_the_model_on_reply_2():
    hist = [{"role": "user", "content": "Govt job kab tak hogi"},
            {"role": "assistant", "content": "Kab, ye din main nahi bataunga.", "stage": "v_ask:nodates"}]
    g, _ = await _turn("v23", "BEd kiya hai, teaching ki taiyari chal rahi h", hist)
    msg = g.last_messages[-1]["content"]
    assert "YOUR WORD" in msg and "THEY will get there" in msg


# ── cost (Aryaman 2026-10-14): verse text only on the verse step, Practice Map only on practice ─
_CANON, _MAP = "YOUR SCRIPTURE CANON", "YOUR PRACTICE / PUJA SOURCE"
_STATED = [{"role": "user", "content": "Govt job kab tak hogi"},
           {"role": "assistant", "content": "Kab, ye din main nahi bataunga.", "stage": "v_ask:nodates"}]


@pytest.mark.asyncio
async def test_an_understand_reply_gets_neither_the_canon_nor_the_practice_map():
    g, _ = await _turn("v23", "Govt job kab tak hogi", [])
    assert _CANON not in g.last_system and _MAP not in g.last_system


@pytest.mark.asyncio
async def test_the_verse_reply_gets_the_canon_only():
    g, _ = await _turn("v23", "BEd kiya hai, teaching ki taiyari chal rahi h", _STATED)
    assert _CANON in g.last_system and _MAP not in g.last_system


@pytest.mark.asyncio
async def test_the_practice_reply_gets_the_practice_map_only():
    hist = _STATED + [{"role": "user", "content": "BEd kiya hai, teaching ki taiyari chal rahi h"},
                      _VERSE_REPLY]
    g, _ = await _turn("v23", "koi mantra batao", hist)
    assert _MAP in g.last_system and _CANON not in g.last_system


@pytest.mark.asyncio
async def test_v22_still_gets_both_on_every_reply():
    g, _ = await _turn("v22", "Govt job kab tak hogi", [])
    assert _CANON in g.last_system and _MAP in g.last_system


def test_chat_router_knows_the_step_before_retrieval():
    svc = _service([FakeProvider("gemini")], glm_languages=())
    plan = {"profile": "v23", "card": None}
    assert chat_flow.base_stage(svc.v23_stage("BEd kiya hai, teaching ki taiyari chal rahi h",
                                              _STATED, plan)) == chat_flow.C_VERSE
    assert chat_flow.base_stage(svc.v23_stage("Govt job kab tak hogi", [], plan)) == chat_flow.V_ASK
    assert svc.v23_stage("Govt job kab tak hogi", [], {"profile": "v22", "card": None}) is None


def test_retrieval_skip_rule_is_shared_by_live_and_preview():
    svc = _service([FakeProvider("gemini")], glm_languages=())
    v23 = {"profile": "v23", "card": None}
    assert svc.retrieval_skip_reason("hi", [], v23) == "greeting_or_safety"   # greeting: no search
    assert svc.retrieval_skip_reason("Govt job kab tak hogi", [], v23)        # ask step: no search
    assert svc.retrieval_skip_reason("BEd kiya hai, teaching ki taiyari chal rahi h",
                                     _STATED, v23) is None                    # verse step: search
    assert svc.retrieval_skip_reason("hi", [], {"profile": "v22", "card": None}) is None
    assert svc.retrieval_skip_reason("hi", [], None) is None                  # non-V23 always retrieves


# ── cost (2026-10-21): engine sections only on the step that reads them ────────
_ENGINE = ("WHO YOU ARE\nbase\n\nRULE 6 — HOW TO WRITE A VERSE\nverse format\n\n"
           "RULE 7 — NEVER SHOW YOUR THINKING\nthinking\n\nAFTER THE PRACTICE\nafter rule\n\n"
           "SPECIAL CASE — SERIOUS ILLNESS\nillness\n\n"
           "THE PRACTICE (only on the turn the code marks as the practice)\npractice rules\n\n"
           "RULE 9 — AT MOST ONE QUESTION\none question")
_VERSE_RULE, _PRACTICE_RULES, _AFTER = "verse format", "practice rules", "after rule"


async def _engine_turn(profile, query, history):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    _ = [d async for d in svc.generate_stream(
        query, [], history, "hi", system_prompt_override=_ENGINE,
        augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}", flow_profile_id=profile, god="krishna")]
    return gemini.last_system


@pytest.mark.asyncio
async def test_an_ask_reply_gets_no_verse_or_practice_rules():
    sys_ = await _engine_turn("v23", "Govt job kab tak hogi", [])
    assert _VERSE_RULE not in sys_ and _PRACTICE_RULES not in sys_ and _AFTER not in sys_
    assert "thinking" in sys_ and "illness" in sys_ and "one question" in sys_   # the rest stays


@pytest.mark.asyncio
async def test_the_verse_reply_gets_the_verse_format_only():
    sys_ = await _engine_turn("v23", "BEd kiya hai, teaching ki taiyari chal rahi h", _STATED)
    assert _VERSE_RULE in sys_ and _PRACTICE_RULES not in sys_


@pytest.mark.asyncio
async def test_the_practice_reply_gets_the_practice_rules_and_after_it_the_after_rule():
    hist = _STATED + [{"role": "user", "content": "BEd kiya hai, teaching ki taiyari chal rahi h"},
                      _VERSE_REPLY]
    sys_ = await _engine_turn("v23", "koi mantra batao", hist)
    assert _PRACTICE_RULES in sys_ and _VERSE_RULE not in sys_ and _AFTER not in sys_
    after = hist + [{"role": "user", "content": "koi mantra batao"},
                    {"role": "assistant", "stage": chat_flow.PRACTICE, "content": "Om..."}]
    assert _AFTER in await _engine_turn("v23", "theek hai", after)


@pytest.mark.asyncio
async def test_v22_engine_is_untouched():
    sys_ = await _engine_turn("v22", "Govt job kab tak hogi", [])
    assert _VERSE_RULE in sys_ and _PRACTICE_RULES in sys_ and _AFTER in sys_


def test_cut_section_leaves_text_alone_when_a_header_is_missing():
    assert llm._cut_section("a RULE 6 — x", "RULE 6 —", "RULE 7 —") == "a RULE 6 — x"
    assert llm._cut_section("a b", "RULE 6 —", "RULE 7 —") == "a b"
    assert llm._cut_section("a RULE 6 — x RULE 7 — y", "RULE 6 —", "RULE 7 —") == "a RULE 7 — y"
