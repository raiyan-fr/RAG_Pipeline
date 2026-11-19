"""[R-H18 step 1] A switch that stops holding the verse reply when the verse comes from a
verse-level book.

Why: since V22 every verse reply is held whole until the verse check has looked for the
quote in the passages, so the person sees nothing for the model's whole reply (3.1 s p50,
11-17 Nov). For a god whose search runs on a verse-level book (Ambe Maa's `devi gita v2`,
R-H48) the quote is copied from the passage, so holding buys little. Owner, 19 Nov: try
streaming those replies first (check after, log misses), test scope first, judged by the
R-H11 timings and the miss rate; build the verse slot only if this is not enough.

Contract these tests fix:
- runtime_config/chat_settings gets `verse_stream` per scope, default OFF in both;
  resolve_verse_stream(db, scope) reads it; PUT /admin/api/chat-settings saves it.
- retrieve(..., verse_books=True, stats=s) sets s["verse_books"] = True only when the god's
  deity_mappings doc lists verse_books and they were searched (an explicit book= wins).
- generate_stream(verse_stream=True) on the verse step: text leaves before the model has
  finished; one model call (no retry, the text is already out); the check still runs after
  and fills stage_result["verse_check"], with stage_result["verse_streamed"] = True.
  Default (False) = today: the verse reply leaves only after the model has finished.
- /ws/chat passes verse_stream=True only when the LIVE switch is on AND this turn's search
  used verse-level books; the panel preview does the same with the TEST scope.
- The turn log (ws_response_complete) carries verse_streamed.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import chat_flow, chat_settings_service
from tests.test_chat_ws import FakeLLMService, _build_rag_app
from tests.test_early_search import _History, _Recorder
from tests.test_llm_router import FakeProvider, _service
from tests.test_prompt_test_endpoint import _make_app, _mock_llm
from tests.test_v20_verse_promise import _PRESENCE_HIST
from tests.test_v22 import _GITA_247, _REPLY_WITH_VERSE, _chunk
from tests.test_verse_books_switch import MAPPING, _svc
from tests.test_verse_retry_switch import _FakeDB, _scopes_asked


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


# ── the switch ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_verse_stream_is_off_by_default_in_both_scopes():
    settings = await chat_settings_service.get_settings(_FakeDB())
    assert settings["test"]["verse_stream"] is False
    assert settings["live"]["verse_stream"] is False


@pytest.mark.asyncio
async def test_turning_it_on_in_test_leaves_live_off_and_resolve_reads_its_scope():
    db = _FakeDB()
    out = await chat_settings_service.update_settings(db, "test", verse_stream=True)
    assert out["test"]["verse_stream"] is True and out["live"]["verse_stream"] is False
    assert await chat_settings_service.resolve_verse_stream(db, "test") is True
    assert await chat_settings_service.resolve_verse_stream(db, "live") is False


def test_panel_can_save_the_verse_stream_switch():
    app = _make_app()
    update = AsyncMock(return_value={"test": {}, "live": {}})
    with patch("app.services.chat_settings_service.update_settings", update), \
         patch("app.routers.admin_api_v2._resolve_identity", new_callable=AsyncMock,
               return_value={"kind": "api_key", "name": "test"}):
        with TestClient(app) as client:
            r = client.put("/admin/api/chat-settings", json={"scope": "test", "verse_stream": True})
    assert r.status_code == 200
    assert update.await_args.kwargs.get("verse_stream") is True


# ── the search says when it used the verse-level books ───────────────────────

@pytest.mark.asyncio
async def test_search_reports_verse_books_when_it_used_them():
    svc, _, _ = _svc(MAPPING)
    stats: dict = {}
    await svc.retrieve("darr lagta hai", god="ambe_maa", verse_books=True, stats=stats)
    assert stats.get("verse_books") is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mapping, kwargs", [
    (MAPPING, {}),                                                       # switch off
    ({k: v for k, v in MAPPING.items() if k != "verse_books"}, {"verse_books": True}),  # god has none
    (MAPPING, {"verse_books": True, "book": "devi gita katha"}),         # explicit book wins
])
async def test_search_does_not_report_verse_books_otherwise(mapping, kwargs):
    svc, _, _ = _svc(mapping)
    stats: dict = {}
    await svc.retrieve("darr lagta hai", god="ambe_maa", stats=stats, **kwargs)
    assert not stats.get("verse_books")


# ── generate_stream ───────────────────────────────────────────────────────────

_PASSAGE_VERSE = _REPLY_WITH_VERSE.format(sanskrit="कर्मण्येवाधिकारस्ते मा फलेषु कदाचन")
_MEMORY_VERSE = _REPLY_WITH_VERSE.format(sanskrit="अहमेव परं ब्रह्म अहमेव परं तपः")


class _Lines(FakeProvider):
    """Sends the reply one line at a time and counts the lines already sent."""

    def __init__(self, text: str) -> None:
        super().__init__("gemini")
        self.lines = [ln + "\n" for ln in text.split("\n")]
        self.sent = 0

    async def stream(self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False):
        self.calls += 1
        for ln in self.lines:
            self.sent += 1
            yield ln


async def _verse_turn(provider, **kwargs):
    """(text, lines the model had sent when the first text left, stage_result)."""
    svc = _service([provider], glm_languages=())
    sr: dict = {}
    first_at, out = None, []
    orig = chat_flow.decide_v20_stage
    chat_flow.decide_v20_stage = lambda *a, **k: chat_flow.C_VERSE
    try:
        async for d in svc.generate_stream(
                "main bahut pareshaan hoon", [_chunk(_GITA_247)], _PRESENCE_HIST, "en",
                system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
                greeting_template_override="GREET: {query}", flow_profile_id="v22", god="krishna",
                stage_result=sr, **kwargs):
            if d and first_at is None:
                first_at = provider.sent
            out.append(d)
    finally:
        chat_flow.decide_v20_stage = orig
    return "".join(out), first_at, sr


@pytest.mark.asyncio
async def test_default_still_holds_the_verse_reply_until_the_model_is_done():
    p = _Lines(_PASSAGE_VERSE)
    text, first_at, sr = await _verse_turn(p)
    assert first_at == len(p.lines)
    assert "कर्मण्येवाधिकारस्ते" in text
    assert not sr.get("verse_streamed")


@pytest.mark.asyncio
async def test_switch_on_streams_the_verse_reply_and_checks_after():
    p = _Lines(_PASSAGE_VERSE)
    text, first_at, sr = await _verse_turn(p, verse_stream=True)
    assert first_at < len(p.lines)                      # text left while the model was still writing
    assert "कर्मण्येवाधिकारस्ते" in text and "— Bhagavad Gita 2.47" in text
    assert sr["verse_streamed"] is True
    assert sr["verse_check"] == "verified"


@pytest.mark.asyncio
async def test_switch_on_a_missed_verse_is_logged_and_never_retried():
    p = _Lines(_MEMORY_VERSE)
    text, _, sr = await _verse_turn(p, verse_stream=True, verse_retry=True)
    assert p.calls == 1
    assert "अहमेव परं ब्रह्म" in text                    # already shown; the miss is logged
    assert sr["verse_check"] == "failed" and sr["verse_streamed"] is True


@pytest.mark.asyncio
async def test_switch_on_keeps_the_one_question_guard():
    reply = _PASSAGE_VERSE.replace("This word is yours now.", "Kya tum theek ho? This word is yours now.")
    text, _, _ = await _verse_turn(_Lines(reply), verse_stream=True)
    assert text.count("?") == 1 and text.rstrip().endswith("What do you want to happen?")


# ── the routes ────────────────────────────────────────────────────────────────

class _VerseLLM(FakeLLMService):
    def __init__(self):
        super().__init__(["Main sun rahi hoon."])
        self.kwargs: dict = {}

    async def plan_v20_turn(self, query, history, **kwargs):
        return {"stage": "verse"}

    def retrieval_skip_reason(self, query, history, plan):
        return None

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        self.kwargs = kwargs
        if kwargs.get("verse_stream"):
            kwargs["stage_result"]["verse_streamed"] = True
        yield "Main sun rahi hoon."


class _BookSearch:
    """Reports verse_books in stats exactly when asked for them (as retrieve() does for Ambe Maa)."""

    async def retrieve(self, query, **kwargs):
        if kwargs.get("verse_books") and kwargs.get("stats") is not None:
            kwargs["stats"]["verse_books"] = True
        return []


def _ws_turn(stream_on: bool, books_on: bool):
    llm, rec = _VerseLLM(), _Recorder()
    resolve = AsyncMock(return_value=stream_on)
    patches = [
        patch("app.routers.chat.logger", rec),
        patch("app.routers.chat.get_retrieval_service", return_value=_BookSearch()),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
        patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value={}),
        patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
              return_value=("", None, None)),
        patch("app.services.chat_settings_service.resolve_rag_enabled", AsyncMock(return_value=True)),
        patch("app.services.chat_settings_service.resolve_early_search", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_books", AsyncMock(return_value=books_on)),
        patch("app.services.chat_settings_service.resolve_verse_stream", resolve, create=True),
    ]
    with _build_rag_app(llm_svc=llm, history_svc=_History()) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": "akela lagta hai", "session_id": "s-1",
                                         "uid": "u-1", "god": "ambe_maa"}))
                while json.loads(ws.receive_text())["type"] not in ("done", "error"):
                    pass
        finally:
            for p in reversed(patches):
                p.stop()
    return llm, rec.events, resolve


@pytest.mark.parametrize("stream_on, books_on, want", [
    (True, True, True), (True, False, False), (False, True, False), (False, False, False)])
def test_ws_chat_streams_only_when_the_live_switch_is_on_and_verse_books_were_searched(stream_on, books_on, want):
    llm, events, resolve = _ws_turn(stream_on, books_on)
    assert bool(llm.kwargs.get("verse_stream")) is want
    if stream_on and books_on:
        assert _scopes_asked(resolve) == {"live"}
    log = next(e for e in events if e["event"] == "ws_response_complete")
    assert bool(log.get("verse_streamed")) is want


@pytest.mark.parametrize("stream_on, books_on, want", [(True, True, True), (True, False, False), (False, True, False)])
def test_panel_preview_uses_the_test_scope(stream_on, books_on, want):
    ret = MagicMock()
    ret.retrieve = AsyncMock(side_effect=_BookSearch().retrieve)
    mock_llm = _mock_llm(["Namaste"])
    resolve = AsyncMock(return_value=stream_on)
    with patch("app.dependencies.get_retrieval_service", return_value=ret), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm), \
         patch("app.services.chat_settings_service.resolve_verse_books", AsyncMock(return_value=books_on)), \
         patch("app.services.chat_settings_service.resolve_verse_stream", resolve, create=True):
        with TestClient(_make_app()) as client:
            r = client.post("/admin/api/profiles/test", json={
                "query": "akela lagta hai", "language": "en", "god": "ambe_maa",
                "system_prompt_override": "SYS", "augmented_query_template_override": "{query}",
            })
    assert r.status_code == 200
    assert bool(mock_llm.generate_stream.call_args.kwargs.get("verse_stream")) is want
    if stream_on and books_on:
        assert _scopes_asked(resolve) == {"test"}
