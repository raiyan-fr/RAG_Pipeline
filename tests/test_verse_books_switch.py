"""[R-H48] A switch per scope that points a god's search at its verse-level books.

Why: Ambe Maa's new Devi Gita (one verse per passage, our own Hindi + English) sits beside
the old passages as book "devi gita v2". deity_mappings has no test scope, and editing its
allowed_books changes live at once, so which books a god searches becomes a chat_settings
switch (owner, 18 Nov; the same switch serves R-H22's Gita and Devi Mahatmya later).

Contract these tests fix:
- runtime_config/chat_settings gets `verse_books` per scope, default OFF in both.
- deity_mappings/{god}.verse_books lists the god's verse-level books. With the switch on and
  that list present, the search uses it instead of allowed_books; with no list, allowed_books
  as today. An explicit book= still wins. Off = the same mapping read and the same searches
  as today (one read, no new argument).
- Every live search goes through chat._timed_retrieve, which passes verse_books=True only
  when the LIVE switch is on (off: the call is exactly today's). The panel preview passes
  the TEST switch the same way.
- PUT /admin/api/chat-settings saves it (tests/test_early_search.py checks every key).
"""
from __future__ import annotations

import inspect
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.routers import chat
from app.services import chat_settings_service
from tests.test_deity_mappings import _make_retrieval_svc
from tests.test_prompt_test_endpoint import _make_app, _mock_llm, _mock_retrieval
from tests.test_verse_retry_switch import _FakeDB, _scopes_asked


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


# ── the flag ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_verse_books_is_off_by_default_in_both_scopes():
    settings = await chat_settings_service.get_settings(_FakeDB())
    assert settings["test"]["verse_books"] is False
    assert settings["live"]["verse_books"] is False


@pytest.mark.asyncio
async def test_turning_verse_books_on_in_test_leaves_live_off():
    db = _FakeDB()
    out = await chat_settings_service.update_settings(db, "test", verse_books=True)
    assert out["test"]["verse_books"] is True
    assert out["live"]["verse_books"] is False
    assert await chat_settings_service.resolve_verse_books(db, "test") is True
    assert await chat_settings_service.resolve_verse_books(db, "live") is False


# ── the search ────────────────────────────────────────────────────────────────

MAPPING = {"corpus_god": "ambe", "allowed_books": ["devi gita"], "verse_books": ["devi gita v2"]}


def _svc(mapping: dict):
    snap = MagicMock(exists=True)
    snap.to_dict.return_value = dict(mapping)
    doc = MagicMock()
    doc.get = AsyncMock(return_value=snap)
    db = MagicMock()
    db.collection.return_value.document.return_value = doc
    svc = _make_retrieval_svc(db)
    books: list = []

    async def _knn(q, god, book=None):
        books.append((god, book))
        return []

    svc._knn_query = _knn
    return svc, books, doc


@pytest.mark.asyncio
async def test_switch_off_searches_allowed_books_with_one_mapping_read():
    svc, books, doc = _svc(MAPPING)
    await svc.retrieve("darr lagta hai", god="ambe_maa")
    assert books == [("ambe", "devi gita")]
    assert doc.get.await_count == 1


@pytest.mark.asyncio
async def test_switch_on_searches_the_verse_books():
    svc, books, doc = _svc(MAPPING)
    await svc.retrieve("darr lagta hai", god="ambe_maa", verse_books=True)
    assert books == [("ambe", "devi gita v2")]
    assert doc.get.await_count == 1


@pytest.mark.asyncio
async def test_switch_on_without_verse_books_keeps_allowed_books():
    svc, books, _ = _svc({k: v for k, v in MAPPING.items() if k != "verse_books"})
    await svc.retrieve("darr lagta hai", god="ambe_maa", verse_books=True)
    assert books == [("ambe", "devi gita")]


@pytest.mark.asyncio
async def test_an_explicit_book_still_wins():
    svc, books, _ = _svc(MAPPING)
    await svc.retrieve("darr lagta hai", god="ambe_maa", book="devi gita katha", verse_books=True)
    assert books == [("ambe", "devi gita katha")]


# ── the live chat ─────────────────────────────────────────────────────────────

class _Recorder:
    def __init__(self):
        self.calls: list = []

    async def retrieve(self, query, **kwargs):
        self.calls.append(kwargs)
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize("live_value", [False, True])
async def test_live_search_passes_the_live_switch_and_off_is_todays_call(live_value):
    rec, resolve = _Recorder(), AsyncMock(return_value=live_value)
    with patch("app.routers.chat.get_firestore_client", return_value=MagicMock()), \
         patch("app.services.chat_settings_service.resolve_verse_books", resolve):
        await chat._timed_retrieve(rec, "q", "ambe_maa", {})
    assert rec.calls[0].get("verse_books") is (True if live_value else None)
    assert set(rec.calls[0]) == ({"god", "stats", "verse_books"} if live_value else {"god", "stats"})
    assert _scopes_asked(resolve) == {"live"}


def test_every_live_search_goes_through_the_switch_helper():
    src = inspect.getsource(chat)
    assert src.count(".retrieve(") == 1
    assert ".retrieve(" in inspect.getsource(chat._timed_retrieve)


# ── the panel preview ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("test_value", [False, True])
def test_panel_preview_passes_the_test_switch(test_value):
    app = _make_app()
    ret = _mock_retrieval([])
    resolve = AsyncMock(return_value=test_value)
    with patch("app.dependencies.get_retrieval_service", return_value=ret), \
         patch("app.dependencies.get_llm_service", return_value=_mock_llm(["Namaste"])), \
         patch("app.services.chat_settings_service.resolve_verse_books", resolve):
        with TestClient(app) as client:
            r = client.post("/admin/api/profiles/test", json={
                "query": "I am stressed", "language": "en", "god": "ambe_maa",
                "system_prompt_override": "SYS", "augmented_query_template_override": "{query}",
            })
    assert r.status_code == 200
    assert ret.retrieve.await_count >= 1
    assert ret.retrieve.await_args.kwargs.get("verse_books") is (True if test_value else None)
    assert _scopes_asked(resolve) == {"test"}
