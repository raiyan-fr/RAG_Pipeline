"""The WISDOM turn always ends on a question — enforced in code, not asked for.

The prompt asks for the closing question three times over (WISDOM step 5, Rule 9,
the injected stage directive) and a fast model still ends on the assurance, which
kills the conversation on the wisdom turn. These tests cover the code-level net
and the directive ordering that made the model drop it.
"""
from app.services.llm import (
    _STAGE_DIRECTIVES,
    _needs_wisdom_question,
    _wisdom_question_fallback,
)
from app.services import chat_flow


# The real reply from the reported failure: verse, meaning, assurance — no question.
_DROPPED_QUESTION_REPLY = """You feel that this one failure has closed the door to your career.

In the Shiv Puran, I have shown that life can begin again. I said in the Shiv Puran —

> विद्या न चौर्येण हर्यते, सा गुप्तधनमिव
> — Shiv Puran, Vidyeshvara Samhita

The knowledge you have gained is still yours, and it will light your way."""


def test_net_fires_on_a_wisdom_reply_that_dropped_its_question():
    assert _needs_wisdom_question(_DROPPED_QUESTION_REPLY)


def test_net_stays_quiet_when_the_model_asked_its_question():
    complied = _DROPPED_QUESTION_REPLY + "\n\nWhat weighs on you most in all this?"
    assert not _needs_wisdom_question(complied)


def test_a_question_mark_inside_a_verse_does_not_count_as_the_question():
    # Verse/translation lines are the deity's scripture, not an invitation to the
    # user — a '?' there must not satisfy the requirement.
    verse_only = 'A teaching for you.\n\n> "Who am I, if not the witness?"'
    assert _needs_wisdom_question(verse_only)


def test_fallback_question_is_macro_and_language_matched():
    for language in ("en", "hi", "hi-en"):
        question = _wisdom_question_fallback(language)
        assert question.endswith("?")
        # Macro: points at the situation/ahead, never at dissecting the feeling.
        assert "how does that make you feel" not in question.lower()
    assert _wisdom_question_fallback("hi") != _wisdom_question_fallback("en")
    # An unknown language must still produce a real question, never a KeyError.
    assert _wisdom_question_fallback("ta").endswith("?")


def test_panel_preview_persists_the_stage_like_the_live_chat_path():
    """The panel used to save every reply with stage=None, which silently dropped
    decide_stage() back to verse-detection for preview sessions only (RG-H53) —
    so the panel ran a different conversation engine from the app and could not be
    trusted to preview a prompt or persona change."""
    from unittest.mock import AsyncMock, MagicMock, patch  # noqa: PLC0415

    async def _noop():
        pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415

    async def _stage_gen(*args, **kwargs):
        # generate_stream reports the stage it used through this mutable dict.
        kwargs["stage_result"]["stage"] = chat_flow.WISDOM
        yield "a teaching"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_stage_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])
    mock_llm.return_chat_on = AsyncMock(return_value=False)

    mock_history = MagicMock()
    mock_history.add_message = AsyncMock()
    mock_history.get_history = AsyncMock(return_value=[])

    from fastapi.testclient import TestClient  # noqa: PLC0415

    with patch("app.dependencies.get_llm_service", return_value=mock_llm), \
         patch("app.dependencies.get_chat_history_service", return_value=mock_history):
        with TestClient(app) as client:
            client.post(
                "/admin/api/profiles/test",
                json={
                    "query": "I failed my exam",
                    "language": "en",
                    "god": "shiva",
                    "session_id": "panel-session-1",
                },
            )

    assistant_saves = [
        c for c in mock_history.add_message.await_args_list if c.args[1] == "assistant"
    ]
    assert assistant_saves, "panel must persist the assistant reply"
    assert assistant_saves[0].kwargs.get("stage") == chat_flow.WISDOM


def test_wisdom_directive_demands_the_question_last():
    directive = _STAGE_DIRECTIVES[chat_flow.WISDOM]
    assert "LAST line" in directive
    # The PRACTICE turn is the one stage that must NOT end on a question — it
    # closes on a statement of presence (RG-M65).
    practice = _STAGE_DIRECTIVES[chat_flow.PRACTICE]
    assert "STATEMENT" in practice
    assert "never a question" in practice
    assert "no question" in practice.lower()
