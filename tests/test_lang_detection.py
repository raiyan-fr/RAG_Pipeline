"""Sticky reply language: follows the conversation, not one message.

The naturalness of the replies themselves is checked by reading
scripts/lang_eval.py transcripts; this covers the deterministic part.
"""
import pytest

from app.services import llm
from app.services.llm import _classify_message, _resolve_chat_language


def _hist(*user_msgs):
    out = []
    for m in user_msgs:
        out += [{"role": "user", "content": m}, {"role": "assistant", "content": "..."}]
    return out


def _prepend(query, history=None, ui="en", god=None):
    return llm.LLMService._detect_lang_instruction(None, query, ui, "", history=history, god_id=god)[1]


def test_classify():
    assert _classify_message("मेरा मन परेशान है") == "hindi"
    assert _classify_message("mera mann bahut pareshan hai") == "hinglish"
    assert _classify_message("I don't know what to do") == "en"
    for unclear in ("ok", "thank you", "hmm", "hi", "🙏", "ha"):
        assert _classify_message(unclear) is None, unclear


def test_short_ack_keeps_hinglish():
    h = _hist("Mera mann bahut pareshan hai", "job chali gayi, ghar pe sab tension mein hai")
    assert _resolve_chat_language("ok", h) == "hinglish"
    assert _resolve_chat_language("thank you", h) == "hinglish"


def test_one_english_message_does_not_flip_hinglish_chat():
    h = _hist("Mahadev mujhe bahut gussa aata hai", "ghar walon pe chilla deta hoon")
    assert _resolve_chat_language("I don't know what to do", h) == "hinglish"


def test_two_in_a_row_switches():
    h = _hist("I feel lost and I don't know why")
    assert _resolve_chat_language("haan yaar kuch accha nahi lag raha", h) == "en"
    h = _hist("I feel lost and I don't know why", "haan yaar kuch accha nahi lag raha")
    assert _resolve_chat_language("ghar pe bhi koi nahi samajhta mujhe", h) == "hinglish"


def test_alternating_never_switches():
    h = _hist("Mera mann bahut pareshan hai", "I don't know what to do", "kya karu main ab")
    assert _resolve_chat_language("What should I do now?", h) == "hinglish"


def test_script_follows_latest_hindi_family_message():
    h = _hist("mera mann bahut pareshan hai")
    assert _resolve_chat_language("मुझे डर लगता है", h) == "hindi"
    assert _resolve_chat_language("ok", _hist("मुझे डर लगता है")) == "hindi"


def test_nothing_clear_falls_back_to_ui_language_within_roman():
    assert "USER'S OWN LANGUAGE" in _prepend("hi", ui="hi")
    instr = llm.LLMService._detect_lang_instruction(None, "hi", "hi", "")[0]
    assert "reply in Hinglish (Roman script)" in instr
    instr = llm.LLMService._detect_lang_instruction(None, "hi", "en", "")[0]
    assert "reply in English" in instr


def test_regional_script_not_forced_to_hindi_family():
    h = _hist("mera mann bahut pareshan hai", "kya karu main")
    assert "OWN LANGUAGE AND SCRIPT" in _prepend("నాకు భయంగా ఉంది", h)
    assert "OWN LANGUAGE AND SCRIPT" in _prepend("मला भीती वाटते", ui="mr")


def test_deity_address_form_only_outside_english():
    h = _hist("Maa mera mann bahut pareshan hai")
    kali = llm.LLMService._detect_lang_instruction(None, "kya karu main", "en", "", history=h, god_id="kali")[0]
    assert "'tu'" in kali
    en = llm.LLMService._detect_lang_instruction(None, "I don't know what to do", "en", "", god_id="kali")[0]
    assert "'tu'" not in en


@pytest.mark.asyncio
async def test_chips_follow_conversation_not_last_message():
    """After 'ok' in a Hinglish chat the chips must be asked for in Hinglish."""
    from unittest.mock import AsyncMock, MagicMock

    svc = llm.LLMService.__new__(llm.LLMService)
    provider = MagicMock(name="p")
    provider.complete = AsyncMock(return_value='["a?", "b?"]')
    svc._providers = {"openrouter": provider}
    svc._suggestions_provider = "openrouter"
    svc._openrouter_provider = "openrouter"
    svc._vertex_provider = "gemini"
    svc._suggestions_model_slug = "m"
    svc._aux_model_resolver = None

    h = _hist("Mera mann bahut pareshan hai", "job chali gayi, ghar pe sab tension mein hai")
    await svc.generate_suggestions("ok", "answer", "en", history=h)
    prompt = provider.complete.call_args.kwargs["messages"][0]["content"]
    assert "Hinglish" in prompt and "English only" not in prompt


def test_devanagari_must_dominate():
    assert _classify_message("Jai Shri Krishna, mera mann bahut pareshan hai 🙏 राधे") == "hinglish"
    assert _classify_message("boss हर दिन सबके सामने डांटता है") == "hindi"


def test_word_on_both_lists_counts_once():
    # "kya" is in the regex AND the wordlist — one word is not clear Hinglish.
    assert _classify_message("kya?") is None


def test_pronoun_follows_persona():
    for god, form in (("sai_baba", "'tu'"), ("khatoo_shyam", "'tu'"), ("kali", "'tu'"),
                      ("krishna", "'tum'"), ("shiva", "'tum'"), ("ambe_maa", "'tum'")):
        assert form in llm._address_rule(god), god
    assert "'tum'" in llm._address_rule("some_new_god")



def _prep(query, remembered, history=None):
    return llm.LLMService._detect_lang_instruction(
        None, query, "en", "", history=history, remembered_lang=remembered)[1]


def test_returning_devotee_opens_in_remembered_language():
    assert "HINGLISH" in _prep("Radhe Radhe", "hinglish")
    assert "HINGLISH" in _prep("Radhe Radhe", "hindi")      # Roman text never gets Devanagari
    assert "ENGLISH" in _prep("Radhe Radhe", "en")
    assert "USER'S OWN LANGUAGE" in _prep("Radhe Radhe", None)  # no memory: unchanged


def test_clear_message_beats_remembered_language():
    assert "ENGLISH" in _prep("I feel lost and I don't know why", "hinglish")
    assert "DEVANAGARI" in _prep("मुझे डर लगता है", "en")



def test_short_hindi_address_greeting_is_hinglish():
    from app.services.llm import _classify_message
    assert _classify_message("hello bagwan") == "hinglish"
    assert _classify_message("hi bhagwan ji") == "hinglish"
    assert _classify_message("namaste bhagwan") == "hinglish"
    assert _classify_message("Radhe Radhe") != "hinglish"           # unchanged
    assert _classify_message("i am sad bhagwan") != "hinglish"    # English grammar wins



def test_unclear_roman_message_tells_gemini_any_hindi_spelling_is_hinglish():
    from app.services.llm import LLMService
    svc = LLMService.__new__(LLMService)
    rule, _ = svc._detect_lang_instruction("hello bagwaaaan", "en", "English", history=[])
    assert "ANY Hindi word in ANY spelling makes it Hinglish" in rule
