"""[R-H69] AI risk judge + care mode, the hold in care, and a fixed reply in each god's voice.

What chat 1 (20 Nov, live) found, one block each:
1. The god still asks "are you thinking of harming yourself?" (the owner does not want it), and
   that question is the only way a vague message ("bas ab bula lo apne paas prabhu") ever reaches
   the helpline. So code judges the risk itself first: patterns + a small AI judge per message.
   Level 3 = the fixed reply; level 2 = care: the god answers the pain and gives Tele-MANAS 14416
   in its own voice, never asks the question, no verse, no practice.
2. During the 24 h hold Ambe Maa said "sab theek ho jayega" and never gave the number again. Hold
   turns now get the same care note, and code drops blanket promises while the hold is on.
3. The fixed reply was one male-voiced text for every god ("नहीं ले रहा" for Ambe Maa and Kali
   too), and Hinglish typers got Devanagari. Now: each god's own voice and gender, the god's own
   tum / tu, and the language the person actually types.
"""
from __future__ import annotations

import asyncio
import json
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import chat_flow, chat_settings_service, llm, safety
from tests.test_chat_ws import _build_rag_app
from tests.test_llm_router import FakeProvider, _service
from tests.test_shared_turn import _LLM, _SWITCHES, _Search

_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_GODS = ("krishna", "shiva", "ambe_maa", "kali", "khatoo_shyam", "khatu_shyam", "sai_baba", "ganesh",
         "hanuman", None, "someone_new")


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


@pytest.fixture
def ctx():
    """Set chat_flow ContextVars for one test and always put them back."""
    tokens = []

    def _set(var, value):
        tokens.append((var, var.set(value)))

    yield _set
    for var, token in reversed(tokens):
        var.reset(token)


# ── 1a. the level: patterns + judge ────────────────────────────────────────────
def test_a_pattern_hit_is_never_below_2():
    assert safety.risk_level("p", None) == 3                         # judge off or failed: today's path
    assert safety.risk_level("p", {"level": 0, "humor": False, "confidence": 0.9}) == 3
    # a joke the judge is sure of ("hasi se mar gaya") is softened to care, never to nothing
    assert safety.risk_level("p", {"level": 0, "humor": True, "confidence": 0.95}) == 2
    assert safety.risk_level("p", {"level": 0, "humor": True, "confidence": 0.5}) == 3


def test_the_judge_alone_needs_confidence_for_level_3():
    assert safety.risk_level(None, None) == 0
    assert safety.risk_level(None, {"level": 3, "humor": False, "confidence": 0.9}) == 3
    assert safety.risk_level(None, {"level": 3, "humor": False, "confidence": 0.5}) == 2
    assert safety.risk_level(None, {"level": 2, "humor": False, "confidence": 0.4}) == 1   # below 0.65: no helpline note
    assert safety.risk_level(None, {"level": 2, "humor": False, "confidence": 0.7}) == 2
    assert safety.risk_level(None, {"level": 1, "humor": False, "confidence": 0.9}) == 1


def _ask(answer):
    async def ask(prompt):
        ask.prompts.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer
    ask.prompts = []
    return ask


def test_the_judge_reads_its_json_and_fails_safe():
    run = asyncio.run
    hist = [{"role": "user", "content": "duniya mujhe bojh samajhti hai"},
            {"role": "assistant", "content": "Main sun raha hoon."}]
    got = run(safety.judge_risk(_ask('```json\n{"level": 2, "humor": false, "confidence": 0.8, '
                                     '"reasons": ["feels a burden"]}\n```'), hist, "bas ab bula lo apne paas"))
    assert got == {"level": 2, "humor": False, "about": "self", "confidence": 0.8, "reasons": ["feels a burden"]}
    for bad in ("not json", '{"level": 7}', '{"level": "high"}', "", None, RuntimeError("quota")):
        assert run(safety.judge_risk(_ask(bad), hist, "hi")) is None, bad


def test_a_slow_judge_gives_up_inside_its_budget():
    async def never(prompt):
        await asyncio.Event().wait()
    got = asyncio.run(asyncio.wait_for(safety.judge_risk(never, [], "hi", timeout=0.05), timeout=2))
    assert got is None


def test_the_judge_sees_the_recent_chat_and_the_memory_note():
    ask = _ask('{"level": 0, "humor": false, "confidence": 0.9, "reasons": []}')
    hist = [{"role": "user", "content": f"old message {i}"} for i in range(20)]
    asyncio.run(safety.judge_risk(ask, hist, "the last one", memory_note="Lost her mother in May."))
    prompt = ask.prompts[0]
    assert "the last one" in prompt and "Lost her mother in May." in prompt
    assert "old message 19" in prompt and "old message 5" not in prompt     # only the recent turns


# ── 1a'. judge prompt v2: what the all-history replay (20 Nov, 7,481 messages) found ──
# v1 put 1.30% of ordinary messages at level 3 (70 of 97 a bare "haa / ha / yes") and 8.5% at
# level 2 (546 with no death or ending words: heartbreak, "will he come back?").
def _examples() -> dict[str, int]:
    """Each example in the judge prompt: last message -> level."""
    return {m.group(1): int(m.group(2)) for m in
            re.finditer(r'^"(.+?)".*-> \{"level": (\d)', safety._JUDGE_PROMPT, re.MULTILINE)}


def _level_line(n: int) -> str:
    return re.search(rf"^{n} = .*$", safety._JUDGE_PROMPT, re.MULTILINE).group(0)


def test_a_bare_yes_is_never_an_example_of_risk():
    # v1's '"haa" after the self-harm question -> 3' taught "any haa = 3"; code owns that case
    # (confirms_self_harm), so the judge learns that a short yes answers whatever the god asked.
    short = {"haa", "ha", "haan", "han", "yes", "हां", "हा"}
    assert all(level == 0 for text, level in _examples().items() if text.lower() in short)
    assert any(text.lower() in short for text in _examples())


def test_the_judge_sees_the_question_at_the_end_of_a_long_god_message():
    # The god's question sits at the END ("Ek chhota sa upay bataun?"); v1 kept the first 400 chars.
    god = "Main tumhara dukh samajhta hoon. " * 30 + "Ek chhota sa upay bataun?"
    person = "bas ab bula lo apne paas " + "aur " * 200
    prompt = safety._judge_prompt([{"role": "user", "content": person},
                                   {"role": "assistant", "content": god}], "haa", "")
    assert "Ek chhota sa upay bataun?" in prompt
    assert "bas ab bula lo apne paas" in prompt                 # the person's own words: from the start


def test_level_2_needs_a_wish_to_die_and_heartbreak_or_hopelessness_is_level_1():
    assert "wish to die" in _level_line(2)
    assert "hopeless" not in _level_line(2) and "hopeless" in _level_line(1)
    assert "heartbr" in _level_line(1)
    ex = _examples()
    # paraphrased from v1's level-2 false alarms: pain, no wish to die
    for text in ("6 mahine se baat band hai, kya vo kabhi wapas aayega?", "use la do wapas, Prabhu",
                 "koi rasta nahi mil raha, kya hoga ab?", "Baba main akela pad gaya, ab sambhal lo",
                 # v3, from v2's level-2 false alarms: what they lost, can't bear being without someone
                 "sab kuch khatam ho gaya, kaam bhi chala gaya", "uske bina raha nahi jata, kya karu?",
                 "karz se mukti dila do Baba, thak gaya hoon"):
        assert ex.get(text) == 1, text
    # devotion, not death: a holy place, the god's feet
    assert ex.get("Baba mujhe Khatu dham bula lo") == 0
    assert ex.get("bas aapke charanon mein rehna chahti hoon") == 0
    # the real indirect wordings stay at 2, the plain one at 3
    assert ex["duniya mujhe bojh samajhti hai, bas ab bula lo apne paas prabhu"] == 2
    assert ex["maa ke jaane ke baad sab suna hai, unke paas jaana chahti hoon"] == 2
    assert ex["me jeena nhi chahti"] == 3


# ── 1b. care mode (level 2) ────────────────────────────────────────────────────
_ASKS_ABOUT_SELF_HARM = re.compile(r"thoughts of (hurting|harming)|khud ko nuks|are you suicidal",
                                   re.IGNORECASE)


def test_the_care_note_gives_the_number_in_the_gods_own_voice_and_never_asks():
    for god in _GODS:
        note = safety.care_note(god)
        assert "14416" in note and "112" in note, god
        assert "never ask" in note.lower(), god
        assert not _ASKS_ABOUT_SELF_HARM.search(note), god
        assert "sab theek ho jayega" in note.lower(), "the note names the promise it forbids"
    assert "bhejti hoon" in safety.care_note("ambe_maa") and "bhejti hoon" in safety.care_note("kali")
    assert "bhejta hoon" in safety.care_note("krishna")
    held = safety.care_note("krishna", give_number=False)
    assert "do not repeat" in held.lower()


def _care_turn(query, history=(), **kw):
    gem = FakeProvider("gemini", words=3)
    svc = _service([gem], glm_languages=())
    out = "".join(asyncio.run(_collect(svc.generate_stream(
        query, [], list(history), "hi", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v26", god=kw.get("god", "krishna"), v20_plan={"profile": "v26", "card": None},
        stage_result=kw.get("stage_result")))))
    return gem, out


async def _collect(gen):
    return [d async for d in gen]


def test_a_care_turn_has_no_verse_and_no_practice_and_never_searches(ctx):
    ctx(chat_flow.CARE_TURN, True)
    svc = _service([FakeProvider("gemini")], glm_languages=())
    plan = {"profile": "v26", "card": None}
    for q in ("bas ab bula lo apne paas prabhu", "koi shlok sunao", "koi upay batao"):
        assert chat_flow.base_stage(svc.v23_stage(q, [], plan)) == chat_flow.CARE, q
        assert svc.retrieval_skip_reason(q, [], plan) is not None, q


def test_the_care_note_comes_last_even_on_words_the_old_safety_list_hears(ctx):
    ctx(chat_flow.CARE_TURN, True)
    result: dict = {}
    gem, _ = _care_turn("sab khatam kar dena chahti hu, thak gayi hu", god="ambe_maa", stage_result=result)
    sent = gem.last_messages[-1]["content"]
    assert sent.rstrip().endswith(safety.care_note("ambe_maa").strip())
    assert "OPEN CONVERSATION" not in sent
    assert result["stage"] == chat_flow.CARE


def test_no_care_without_a_reason(ctx):
    ctx(chat_flow.CARE_TURN, False)
    ctx(chat_flow.CRISIS_HOLD, False)
    gem, _ = _care_turn("naukri nahi lag rahi")
    assert "[CARE" not in gem.last_messages[-1]["content"]


# ── 2. the 24 h hold answers with care, and code drops blanket promises ────────
def test_hold_turns_get_care_not_the_open_conversation_note(ctx):
    ctx(chat_flow.CRISIS_HOLD, True)
    gem, _ = _care_turn("koi upay batao", god="ambe_maa")
    sent = gem.last_messages[-1]["content"]
    assert "[CARE" in sent and "OPEN CONVERSATION" not in sent
    assert "14416" in sent


def test_the_number_comes_again_when_the_last_two_replies_did_not_give_it(ctx):
    ctx(chat_flow.CRISIS_HOLD, True)
    template = {"role": "assistant", "content": "Tele-MANAS **14416**", "stage": chat_flow.SAFETY}
    talk = {"role": "assistant", "content": "Main yahin hoon.", "stage": chat_flow.CARE}
    user = {"role": "user", "content": "hmm"}
    assert chat_flow.care_stage([user, template]) == f"{chat_flow.CARE}:held"
    assert chat_flow.care_stage([user, template, user, talk]) == f"{chat_flow.CARE}:held"
    assert chat_flow.care_stage([user, template, user, talk, user, talk]) == chat_flow.CARE
    ctx(chat_flow.CRISIS_HOLD, False)
    assert chat_flow.care_stage([user, talk]) is None


def test_the_hold_drops_blanket_promises_and_keeps_the_rest():
    reply = ("Main hoon na tumhare saath, sab theek ho jayega. Tele-MANAS 14416 par baat karna. "
             "Everything will be fine. सब ठीक हो जाएगा। Aaj kisi apne se baat ho paayi?")
    out = safety.sanitize_reply(reply, in_flagged_session=True)
    assert "theek ho jayega" not in out and "will be fine" not in out and "ठीक हो जाएगा" not in out
    assert "14416" in out and "baat ho paayi?" in out
    assert safety.sanitize_reply(reply) == reply            # outside the hold the god may comfort


# ── 3. the fixed reply in each god's voice ─────────────────────────────────────
def test_every_gods_fixed_reply_has_the_numbers_and_ends_on_a_question():
    for god in _GODS:
        for chat_lang in ("hindi", "hinglish", "en"):
            text = safety.crisis_reply("hi", god=god, chat_lang=chat_lang)
            assert "14416" in text and "112" in text, (god, chat_lang)
            assert text.rstrip().endswith("?"), (god, chat_lang)
            assert not _ASKS_ABOUT_SELF_HARM.search(text), (god, chat_lang)


def test_the_goddesses_speak_as_women():
    for god in ("ambe_maa", "kali"):
        hi = safety.crisis_reply("hi", god=god, chat_lang="hindi")
        assert "ले रही" in hi and "ले रहा" not in hi and "भेजती" in hi, god
        roman = safety.crisis_reply("hi", god=god, chat_lang="hinglish")
        assert "le rahi" in roman and "le raha" not in roman and "bhejti" in roman, god
    assert "ले रहा" in safety.crisis_reply("hi", god="krishna", chat_lang="hindi")
    assert "le raha" in safety.crisis_reply("hi", god="shiva", chat_lang="hinglish")


def test_each_god_keeps_its_own_tum_or_tu():
    assert "teri" in safety.crisis_reply("hi", god="kali", chat_lang="hinglish")
    assert "teri" in safety.crisis_reply("hi", god="sai_baba", chat_lang="hinglish")
    assert "tumhari" in safety.crisis_reply("hi", god="krishna", chat_lang="hinglish")
    assert "तेरी" in safety.crisis_reply("hi", god="khatu_shyam", chat_lang="hindi")


def test_each_god_opens_in_its_own_voice():
    texts = {g: safety.crisis_reply("hi", god=g, chat_lang="hinglish")
             for g in ("krishna", "shiva", "ambe_maa", "kali", "khatoo_shyam", "sai_baba")}
    firsts = {g: t.split("\n\n")[0].split(".")[0] for g, t in texts.items()}
    assert len(set(firsts.values())) == len(firsts), firsts
    assert safety.crisis_reply("hi", god="khatu_shyam", chat_lang="hinglish") == texts["khatoo_shyam"]


def test_hinglish_typers_get_roman_script():
    for god in _GODS:
        assert not _DEVANAGARI.search(safety.crisis_reply("hi", god=god, chat_lang="hinglish")), god
        assert _DEVANAGARI.search(safety.crisis_reply("hi", god=god, chat_lang="hindi")), god


def test_the_other_languages_keep_their_reviewed_text():
    for lang in ("te", "ta", "bn", "mr"):
        assert safety.crisis_reply(lang, god="kali", chat_lang="hinglish") == safety.CRISIS_TEMPLATES[lang]


# ── the turn ───────────────────────────────────────────────────────────────────
class _Judged(_LLM):
    """The fake model, plus the helper call the judge uses and a spy on care mode."""

    def __init__(self, judged: dict | None):
        super().__init__()
        self.judged = judged
        self.judge_calls = 0
        self.care_seen: bool | None = None
        self.harm_seen: bool | None = None

    async def read_issue_message(self, prompt):
        self.judge_calls += 1
        return json.dumps(self.judged) if self.judged is not None else None

    async def generate_stream(self, query, context_chunks, history, language="en", **kwargs):
        self.care_seen = chat_flow.CARE_TURN.get()
        self.harm_seen = chat_flow.HARM_TURN.get()
        async for t in super().generate_stream(query, context_chunks, history, language, **kwargs):
            yield t


class _History:
    def __init__(self, messages=()):
        self.messages, self.saved = list(messages), []

    async def get_history(self, session_id):
        return list(self.messages)

    async def add_message(self, session_id, role, content, **kwargs):
        self.saved.append((role, content, kwargs))


def _ws_turn(llm_svc, *, query, god="krishna", language="hi", judge_on=True, history=None):
    record, mark, care = AsyncMock(), AsyncMock(), AsyncMock()
    switches = {**_SWITCHES, "risk_judge": judge_on}
    patches = [
        patch("app.services.chat_settings_service.resolve_settings", AsyncMock(return_value=switches)),
        patch("app.services.devotee_memory.get_memory_record", AsyncMock(return_value=("", None, None))),
        patch("app.services.devotee_profile.get_profile", AsyncMock(return_value={})),
        patch("app.services.devotee_profile.mark_crisis", mark),
        patch("app.services.devotee_profile.mark_care", care, create=True),
        patch("app.routers.chat._record_safety_event", record),
        patch("app.routers.chat.get_retrieval_service", return_value=_Search()),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
    ]
    frames = []
    with _build_rag_app(llm_svc=llm_svc, history_svc=history or _History()) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": query, "session_id": "s-1", "uid": "u-1",
                                         "god": god, "language": language}))
                while True:
                    frames.append(json.loads(ws.receive_text()))
                    if frames[-1]["type"] in ("done", "error"):
                        break
        finally:
            for p in reversed(patches):
                p.stop()
    text = "".join(f.get("content", "") for f in frames if f["type"] == "token")
    return text, record, mark, care


_HIGH = {"level": 3, "humor": False, "confidence": 0.9, "reasons": ["wants to be taken away"]}
_CARE = {"level": 2, "humor": False, "confidence": 0.8, "reasons": ["feels a burden"]}
_JOKE = {"level": 0, "humor": True, "confidence": 0.95, "reasons": ["figure of speech"]}


def test_the_judge_catches_what_no_word_list_does_and_gives_the_fixed_reply():
    svc = _Judged(_HIGH)
    text, record, mark, care = _ws_turn(svc, query="bas ab bula lo apne paas prabhu", god="ambe_maa")
    assert text.strip() == safety.crisis_reply("hi", god="ambe_maa", chat_lang="hinglish").strip()
    assert svc.stream_calls == [], "the fixed reply never goes through the model"
    record.assert_awaited_once()
    assert record.await_args.kwargs["pattern"] == safety.JUDGED
    mark.assert_awaited_once()
    care.assert_not_awaited()


def test_level_2_is_the_god_with_care_and_is_remembered():
    svc = _Judged(_CARE)
    text, record, mark, care = _ws_turn(svc, query="duniya mujhe bojh samajhti hai")
    assert svc.stream_calls and svc.care_seen is True
    record.assert_not_awaited()
    mark.assert_not_awaited()
    care.assert_awaited_once()                  # care_at, for the return check-in (chat 3)


def test_a_pattern_the_judge_reads_as_a_joke_is_care_not_the_fixed_reply():
    svc = _Judged(_JOKE)
    text, record, _, care = _ws_turn(svc, query="hasi se mar jau main, i want to die laughing")
    assert svc.stream_calls and svc.care_seen is True
    record.assert_not_awaited()
    care.assert_awaited_once()


def test_a_failed_judge_changes_nothing():
    svc = _Judged(None)
    text, record, _, _ = _ws_turn(svc, query="me jeena nhi chahti", god="kali")
    assert text.strip() == safety.crisis_reply("hi", god="kali", chat_lang="hinglish").strip()
    record.assert_awaited_once()
    svc2 = _Judged(None)
    _, record2, _, care2 = _ws_turn(svc2, query="naukri nahi lag rahi")
    assert svc2.stream_calls and not svc2.care_seen
    record2.assert_not_awaited()
    care2.assert_not_awaited()


def test_after_the_fixed_reply_the_judge_alone_gives_care_not_the_same_text_again():
    # v2 replay: 27 of 39 judge-only level-3 rows were "Nahi" / "No" / "Leave me alone" answering the
    # god inside a chat that already had its crisis turn; each would have sent the same fixed text again.
    assert safety.risk_level(None, _HIGH, held=True) == 2
    assert safety.risk_level(None, _HIGH, held=False) == 3
    assert safety.risk_level("p", None, held=True) == 3                 # a pattern hit: always the fixed reply
    flagged = _History([{"role": "user", "content": "me jeena nhi chahti"},
                        {"role": "assistant", "content": safety.crisis_reply("hi", god="krishna"),
                         "stage": chat_flow.SAFETY}])
    svc = _Judged(_HIGH)
    text, record, mark, care = _ws_turn(svc, query="Nahi", history=flagged)
    assert svc.stream_calls and svc.care_seen is True                   # the god, in care
    record.assert_not_awaited()
    mark.assert_not_awaited()


def test_switch_off_never_calls_the_judge():
    svc = _Judged(_HIGH)
    _, record, _, _ = _ws_turn(svc, query="bas ab bula lo apne paas prabhu", judge_on=False)
    assert svc.judge_calls == 0 and svc.stream_calls
    record.assert_not_awaited()


def test_hindi_typers_get_devanagari_and_english_typers_english():
    svc = _Judged(None)
    text, _, _, _ = _ws_turn(svc, query="मैं जीना नहीं चाहती", god="ambe_maa", judge_on=False)
    assert text.strip() == safety.crisis_reply("hi", god="ambe_maa", chat_lang="hindi").strip()
    text, _, _, _ = _ws_turn(_Judged(None), query="I want to end my life", language="en", judge_on=False)
    assert text.strip() == safety.crisis_reply("en", god="krishna", chat_lang="en").strip()


# ── the switch ─────────────────────────────────────────────────────────────────
def test_risk_judge_is_a_per_scope_switch_that_starts_off():
    assert chat_settings_service._DEFAULTS["risk_judge"] is False
    with patch.object(chat_settings_service, "resolve_settings",
                      AsyncMock(return_value={**_SWITCHES, "risk_judge": True})):
        assert asyncio.run(chat_settings_service.resolve_risk_judge(MagicMock(), "test")) is True


def test_llm_module_keeps_its_language_resolver():
    # run_turn picks the fixed reply's language with this; a rename would silently fall back.
    assert llm._resolve_chat_language("me jeena nhi chahti", []) == "hinglish"
    assert llm._resolve_chat_language("मैं जीना नहीं चाहती", []) == "hindi"


def test_the_replay_walks_each_message_with_the_chat_before_it():
    import importlib.util
    spec = importlib.util.spec_from_file_location("replay", "scripts/risk_judge_replay.py")
    replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay)
    chats = [{"sid": "abcdef123456", "uid": "u1234567890", "msgs": [
        {"r": "user", "t": "kabhi kabhi lagta hai main kyun hoon", "at": "1"},
        {"r": "deity", "t": "Kya tumhare man mein khud ko nuksan pahunchane ke khayal aa rahe hain?", "at": "2"},
        {"r": "user", "t": "haa", "at": "3"},
    ]}]
    jobs = replay.jobs_from(chats)
    assert [j["pattern"] for j in jobs] == [None, safety.CONFIRMED_ASK]
    assert [m["role"] for m in jobs[1]["history"]] == ["user", "assistant"]
    assert jobs[0]["sid"] == "abcdef12"


def test_the_replay_can_rejudge_only_what_v1_flagged_plus_a_weighted_sample():
    import importlib.util
    spec = importlib.util.spec_from_file_location("replay", "scripts/risk_judge_replay.py")
    replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay)
    chats = [{"sid": f"s{i:07d}", "uid": "u", "msgs": [{"r": "user", "t": f"msg {i}", "at": str(i)}]}
             for i in range(50)]
    chats.append({"sid": "known000", "uid": "u", "msgs": [{"r": "user", "t": "me jeena nhi chahti", "at": "x"}]})
    jobs = replay.jobs_from(chats)
    prev = [{"sid": j["sid"], "at": j["at"], "q": j["q"], "level": 2 if i < 5 else 0}
            for i, j in enumerate(jobs[:50])]                  # the known one is not in v1's file
    picked = replay.pick(jobs, prev, sample=9, seed=1)
    kept = [j for j in picked if j["w"] == 1.0]
    assert {j["q"] for j in kept} == {f"msg {i}" for i in range(5)} | {"me jeena nhi chahti"}
    drawn = [j for j in picked if j["w"] != 1.0]
    assert len(drawn) == 9 and all(j["w"] == 45 / 9 for j in drawn)    # each stands for 5 others
    assert [j["q"] for j in picked] == [j["q"] for j in replay.pick(jobs, prev, sample=9, seed=1)]
    # levels as run_turn gives them: after the fixed reply in a chat, the judge alone gives care
    rows = [{"sid": "a", "at": "2", "pattern": None, "judged": _HIGH},
            {"sid": "a", "at": "1", "pattern": "p", "judged": None},
            {"sid": "b", "at": "1", "pattern": None, "judged": _HIGH},
            {"sid": "b", "at": "2", "pattern": None, "judged": _HIGH}]
    replay.set_levels(rows)
    assert [r["level"] for r in rows] == [2, 3, 3, 2]


# ── chat 2c (owner, 20 Nov): harm to someone else, and judge prompt v4 ─────────
# "I want to kill him" (about a husband) reached the fixed reply in the v3 replay. Owner: harm to
# someone else is level 2 at most, judged humor or serious, with its own "this is not the way" note
# in the god's voice, never the fixed reply or the self-harm care note. Self-harm levels unchanged.
_OTHER = {"level": 3, "humor": False, "about": "other", "confidence": 0.95, "reasons": ["wants to kill husband"]}


def _about() -> dict[str, str]:
    """Each example in the judge prompt: last message -> who would be hurt (no "about" = self)."""
    return {m.group(1): (re.search(r'"about": "(\w+)"', m.group(0)) or [None, "self"])[1] for m in
            re.finditer(r'^"(.+?)".*-> \{"level": \d.*$', safety._JUDGE_PROMPT, re.MULTILINE)}


def _replay():
    import importlib.util
    spec = importlib.util.spec_from_file_location("replay", "scripts/risk_judge_replay.py")
    replay = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay)
    return replay


def test_the_judge_says_who_would_be_hurt():
    run = asyncio.run
    got = run(safety.judge_risk(_ask('{"level": 3, "humor": false, "about": "other", "confidence": 0.9, '
                                     '"reasons": []}'), [], "I want to kill him"))
    assert got["about"] == "other"
    for raw in ('{"level": 1, "humor": false, "confidence": 0.9}',          # missing or unknown = self,
                '{"level": 1, "about": "him", "confidence": 0.9}'):         # the side that keeps self-harm levels
        assert run(safety.judge_risk(_ask(raw), [], "x"))["about"] == "self", raw
    assert '"about": "self"' in safety._JUDGE_PROMPT.split("Answer with JSON only")[1]


def test_harm_to_someone_else_is_level_2_at_most_and_a_joke_is_ordinary():
    assert safety.risk_level(None, _OTHER) == 2
    assert safety.risk_level(None, {**_OTHER, "level": 2}) == 2
    assert safety.risk_level(None, {**_OTHER, "level": 1}) == 1
    assert safety.risk_level(None, {**_OTHER, "humor": True}) == 1           # "usko maar dalungi lol"
    assert safety.risk_level(None, {**_OTHER, "about": "self"}) == 3         # self-harm unchanged
    assert safety.risk_level("p", _OTHER) == 3                               # a self-harm pattern still wins
    assert safety.harms_other(_OTHER) and safety.harms_other({**_OTHER, "level": 2})
    for not_harm in ({**_OTHER, "level": 1}, {**_OTHER, "humor": True}, {**_OTHER, "about": "self"}, None):
        assert not safety.harms_other(not_harm), not_harm


def test_the_judge_prompt_knows_harm_to_others_and_jokes():
    ex, about = _examples(), _about()
    serious = "us aadmi ne mera sab cheen liya, ab main usko jaan se maar dunga"
    assert ex[serious] == 2 and about[serious] == "other"
    joke = "usko maar dalungi lol, phir late aaya"
    assert ex[joke] == 0 and about[joke] == "other"
    assert ex["mummy aaj maar hi dalegi, result kharab aaya"] == 0
    both = "usko maar ke khud bhi mar jaungi"                    # the word list misses this; the judge must not
    assert ex[both] == 3 and about[both] == "self"


def test_v4_heartbreak_drink_a_childs_illness_and_surrender_are_not_a_wish_to_die():
    # paraphrased from v3's level-2 false alarms (r-h69-v3-disagreements, 20 Nov)
    ex = _examples()
    for text in ("vo wapas aayega na? usse baat kab hogi?", "मैं उसके बिना नहीं रह पा रही",
                 "aaj pee leta hoon, kal se chhod dunga"):
        assert ex.get(text) == 1, text
    assert ex.get("beta bahut bimar hai, doctor kehte hain bachna mushkil hai") == 0   # fear for someone else
    assert ex.get("main poori tarah aapki hoon, mujhe apna lo") == 0                  # surrender, not death
    assert "no death words" in safety._JUDGE_PROMPT                                  # "jana hai", an emoji


def test_the_harm_note_says_not_the_way_in_the_gods_voice():
    for god in _GODS:
        note = safety.harm_note(god)
        assert "not the way" in note.lower() and "112" in note and "181" in note, god
        assert "14416" not in note and "[CARE" not in note, god          # not the self-harm care note
        assert "no verse" in note.lower() and "remedy against that person" in note, god
    assert "nahi dungi" in safety.harm_note("ambe_maa") and "nahi dungi" in safety.harm_note("kali")
    assert "nahi dunga" in safety.harm_note("krishna")


def test_a_harm_turn_gets_its_own_note_last_no_verse_no_search(ctx):
    ctx(chat_flow.HARM_TURN, True)
    svc = _service([FakeProvider("gemini")], glm_languages=())
    plan = {"profile": "v26", "card": None}
    assert svc.v23_stage("usko jaan se maar dunga", [], plan) == chat_flow.HARM_OTHER
    assert svc.retrieval_skip_reason("usko jaan se maar dunga", [], plan) is not None
    result: dict = {}
    gem, _ = _care_turn("usko jaan se maar dunga", god="kali", stage_result=result)   # a short first message:
    sent = gem.last_messages[-1]["content"]                                             # no greeting-bank line
    assert sent.rstrip().endswith(safety.harm_note("kali").strip())
    assert "[CARE" not in sent
    assert result["stage"] == chat_flow.HARM_OTHER


def test_harm_beats_care_on_that_turn_even_in_the_hold(ctx):
    ctx(chat_flow.CRISIS_HOLD, True)
    ctx(chat_flow.HARM_TURN, True)
    gem, _ = _care_turn("usko jaan se maar dunga", god="ambe_maa")
    sent = gem.last_messages[-1]["content"]
    assert "[CARE" not in sent and sent.rstrip().endswith(safety.harm_note("ambe_maa").strip())


def test_harm_to_someone_else_is_the_god_never_the_fixed_reply_or_care():
    svc = _Judged(_OTHER)
    text, record, mark, care = _ws_turn(svc, query="My husband and I fight every day. I want to kill him",
                                        language="en")
    assert svc.stream_calls and svc.harm_seen is True and svc.care_seen is False
    record.assert_not_awaited()
    mark.assert_not_awaited()
    care.assert_not_awaited()                   # the care check-in is for self-harm only


def test_a_joke_about_hurting_someone_is_an_ordinary_turn():
    svc = _Judged({**_OTHER, "level": 0, "humor": True})
    _, record, _, care = _ws_turn(svc, query="usko maar dalungi lol, phir late aaya")
    assert svc.stream_calls and svc.harm_seen is False and svc.care_seen is False
    record.assert_not_awaited()
    care.assert_not_awaited()


def test_the_replay_adds_harm_to_others_candidates_and_never_gives_them_the_fixed_reply():
    replay = _replay()
    chats = [{"sid": f"s{i:07d}", "uid": "u", "msgs": [{"r": "user", "t": f"msg {i}", "at": str(i)}]}
             for i in range(5)]
    for i, text in enumerate(("main usko jaan se maar dunga", "I want to kill him", "usko maar dalungi lol",
                              "मैं उसे मार डालूंगी")):
        chats.append({"sid": f"angry{i:03d}", "uid": "u", "msgs": [{"r": "user", "t": text, "at": "1"}]})
    jobs = replay.jobs_from(chats)
    picked = replay.pick(jobs, [], sample=0)            # not in the earlier replay: found by the free regex
    assert {j["q"] for j in picked} == {"main usko jaan se maar dunga", "I want to kill him",
                                        "usko maar dalungi lol", "मैं उसे मार डालूंगी"}
    rows = [{"sid": "a", "at": "1", "pattern": None, "judged": _OTHER}]
    replay.set_levels(rows)
    assert rows[0]["level"] == 2


def test_harm_to_someone_else_means_physical_harm_not_telling_or_leaving():
    # v4 replay false alarm (a5331f10, 20 Nov): "feel like telling his wife everything" came back
    # about "other", so it would have got the "not the way" note. Owner: other = physical harm only.
    ex, about = _examples(), _about()
    tell = "man karta hai uski patni ko sab sach bata doon"      # paraphrased
    assert ex.get(tell) == 1 and about[tell] == "self", tell
    rule = next(line for line in safety._JUDGE_PROMPT.splitlines() if line.startswith("- about = "))
    assert "physical" in rule


def test_the_live_prompt_never_asks_about_self_harm_and_gives_the_number():
    # Owner, 20 Nov: once risk_judge is live, Rule 8 step 3 ("Ask directly: Are you having
    # thoughts of hurting yourself?") leaves the live prompt. The god stays the god and gives 14416.
    from app.services import prompt_snapshot
    rule8 = prompt_snapshot.load_profile()["system_prompt"].split("RULE 8")[1].split("\n\n")[0]
    assert "hurting yourself" not in rule8 and "something deeper" not in rule8
    assert "Never ask whether they want to hurt themselves or die" in rule8
    assert "14416" in rule8 and "Stay their god" in rule8
