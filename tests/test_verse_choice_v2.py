"""[R-H21] (with R-H19 folded in) Skip verses this person was already given.

Why: today the same few passages win the search for many problems (Krishna's top 5 =
43% of his verse replies; Ambe Maa's devi gita v2 hubs 4.10 / 1.56 / 7.20), so a person
who comes back hears the same verse again. R-M20 now records the passage each verse
was copied from (quoted_ids); this task stops handing that passage back to the same
person while a fresh one fits about as well.

Contract these tests fix:
- runtime_config/chat_settings gets `verse_choice_v2` per scope, default OFF in both;
  resolve_verse_choice_v2(db, scope) reads it; PUT /admin/api/chat-settings saves it.
- retrieval._skip_given(pool, distances, given, top_k, band=GIVEN_BAND): the model still
  gets top_k passages. Band = best (smallest) distance + band (GIVEN_BAND starts 0.03);
  a passage with no distance is outside it. Nothing given among today's top_k → exactly
  today's top_k. Otherwise each given passage in the top_k is swapped for the next
  not-given passage inside the band (from beyond the top_k); none left → it stays. Order:
  not-given inside the band (search order), then given inside the band (given longest ago
  first), then everything outside the band (search order). So the best fresh passage
  stays first, an all-given band leads with the one given longest ago, and a passage
  outside the band never comes before a given one inside it.
- retrieve(..., given={chunk_id: "YYYY-MM-DD"}) applies it over the whole candidate
  pool, keeps stats["distances"] in the returned order and sets stats["given_skipped"].
  No `given` = today's call.
- devotee_profile: add_given_verse(verses, chunk_id, today) keeps the newest 60;
  given_verses(profile, god, history, today) = profile.given[god].verses plus this
  chat's quoted_ids (dated today); record_given_verse writes only given.<god>.verses.
- /ws/chat: with the LIVE switch on, the search gets given=...; off = today's call (no
  `given`). Every quoted verse is recorded in the profile (switch on or off), in the
  background after the reply, so past quotes already count when the switch goes on.
  The turn log carries given_skipped. The panel preview reads the TEST scope.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.models.document import DocumentChunk
from app.routers import chat
from app.services import chat_settings_service, devotee_profile, retrieval
from app.services.retrieval import RetrievalService
from tests.test_chat_ws import FakeLLMService, _build_rag_app
from tests.test_deity_mappings import _make_firestore_col
from tests.test_early_search import _Recorder
from tests.test_prompt_test_endpoint import _make_app, _mock_llm
from tests.test_verse_retry_switch import _FakeDB, _scopes_asked


@pytest.fixture(autouse=True)
def _fresh_settings_cache():
    chat_settings_service._invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()


def _c(cid: str) -> DocumentChunk:
    return DocumentChunk(chunk_id=cid, doc_id="d", text=f"text of {cid}", language="sa",
                         chunk_index=0, char_start=0, char_end=1)


def _ids(chunks) -> list[str]:
    return [c.chunk_id for c in chunks]


# ── the switch ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_verse_choice_v2_is_off_by_default_in_both_scopes():
    settings = await chat_settings_service.get_settings(_FakeDB())
    assert settings["test"]["verse_choice_v2"] is False
    assert settings["live"]["verse_choice_v2"] is False


@pytest.mark.asyncio
async def test_turning_it_on_in_test_leaves_live_off_and_resolve_reads_its_scope():
    db = _FakeDB()
    out = await chat_settings_service.update_settings(db, "test", verse_choice_v2=True)
    assert out["test"]["verse_choice_v2"] is True and out["live"]["verse_choice_v2"] is False
    assert await chat_settings_service.resolve_verse_choice_v2(db, "test") is True
    assert await chat_settings_service.resolve_verse_choice_v2(db, "live") is False


def test_panel_can_save_the_verse_choice_v2_switch():
    app = _make_app()
    update = AsyncMock(return_value={"test": {}, "live": {}})
    with patch("app.services.chat_settings_service.update_settings", update), \
         patch("app.routers.admin_api_v2._resolve_identity", new_callable=AsyncMock,
               return_value={"kind": "api_key", "name": "test"}):
        with TestClient(app) as client:
            r = client.put("/admin/api/chat-settings", json={"scope": "test", "verse_choice_v2": True})
    assert r.status_code == 200
    assert update.await_args.kwargs.get("verse_choice_v2") is True


# ── the choice ────────────────────────────────────────────────────────────────

# a..e = today's top 5; f, g beyond it. Band = 0.20 + 0.03 = 0.23.
_POOL = [_c(x) for x in "abcdefg"]
_DIST = [0.20, 0.21, 0.30, 0.31, 0.32, 0.22, 0.40]          # f (0.22) is in the band, g is not


def test_band_starts_at_0_03():
    assert retrieval.GIVEN_BAND == 0.03


def test_nothing_given_is_exactly_todays_top_5():
    assert _ids(retrieval._skip_given(_POOL, _DIST, {"g": "2026-11-01"}, 5)) == list("abcde")
    assert _ids(retrieval._skip_given(_POOL, _DIST, {}, 5)) == list("abcde")


def test_a_given_passage_inside_the_band_is_swapped_for_a_fresh_one_inside_it():
    out = _ids(retrieval._skip_given(_POOL, _DIST, {"a": "2026-11-10"}, 5))
    assert "a" not in out and len(out) == 5
    assert out[:2] == ["b", "f"]                      # fresh band passages first, search order
    assert out[2:] == ["c", "d", "e"]


def test_the_best_fresh_passage_stays_first():
    out = _ids(retrieval._skip_given(_POOL, _DIST, {"b": "2026-11-10"}, 5))
    assert out[0] == "a" and "b" not in out


def test_all_given_band_leads_with_the_one_given_longest_ago():
    given = {"a": "2026-11-15", "b": "2026-11-02", "f": "2026-11-09"}
    out = _ids(retrieval._skip_given(_POOL, _DIST, given, 5))
    assert out[:2] == ["b", "a"]                      # no fresh band passage left: oldest given first
    assert out[2:] == ["c", "d", "e"]


def test_outside_band_never_comes_before_a_given_one_inside_it():
    pool, dist = [_c(x) for x in "axyzw"], [0.20, 0.40, 0.41, 0.42, 0.43]
    out = _ids(retrieval._skip_given(pool, dist, {"a": "2026-11-10"}, 5))
    assert out == ["a", "x", "y", "z", "w"]           # nothing fresh fits as well: a stays first


def test_a_given_passage_is_never_swapped_for_one_outside_the_band():
    pool, dist = [_c(x) for x in "abcdeg"], [0.20, 0.21, 0.30, 0.31, 0.32, 0.40]
    out = _ids(retrieval._skip_given(pool, dist, {"a": "2026-11-10"}, 5))
    assert "g" not in out and out[0] == "b" and "a" in out


def test_a_passage_with_no_distance_is_outside_the_band():
    dist = [0.20, None, 0.30, 0.31, 0.32, 0.22, 0.40]
    out = _ids(retrieval._skip_given(_POOL, dist, {"a": "2026-11-10"}, 5))
    assert out[0] == "f" and out.index("b") > out.index("f")


# ── retrieve() applies it over the whole pool ─────────────────────────────────

def _doc(cid: str, cos: float):
    data = {"chunk_id": cid, "doc_id": "d", "text": f"text of {cid}",
            "embedding": [cos, (1 - cos * cos) ** 0.5], "created_at": datetime(2026, 11, 1, tzinfo=timezone.utc)}
    return MagicMock(id=cid, to_dict=MagicMock(return_value=data))


def _search_svc():
    # distance = 1 - cos: a .00, b .01, c .10, d .11, e .12, f .02, g .30
    docs = [_doc(c, 1 - d) for c, d in zip("abcdefg", [0.0, 0.01, 0.10, 0.11, 0.12, 0.02, 0.30])]
    db, _ = _make_firestore_col(docs)
    emb = MagicMock()
    emb.embed_text = AsyncMock(return_value=[1.0, 0.0])
    return RetrievalService(db=db, embedding_svc=emb, max_retrieval_docs=20, rerank_top_k=5)


@pytest.mark.asyncio
async def test_retrieve_without_given_is_todays_top_5():
    stats: dict = {}
    out = await _search_svc().retrieve("q", stats=stats)
    assert _ids(out) == list("abcde")
    assert "given_skipped" not in stats


@pytest.mark.asyncio
async def test_retrieve_with_given_skips_it_and_reports_it():
    stats: dict = {}
    out = await _search_svc().retrieve("q", stats=stats, given={"a": "2026-11-10"})
    assert _ids(out) == ["b", "f", "c", "d", "e"]
    assert stats["given_skipped"] == 1
    assert stats["distances"][:2] == [0.01, 0.02]     # distances follow the returned order


# ── the person's record of given verses ──────────────────────────────────────

def test_add_given_verse_keeps_the_newest_60():
    verses = {f"v{i}": f"2026-10-{i % 28 + 1:02d}" for i in range(60)}
    out = devotee_profile.add_given_verse(verses, "new", "2026-11-19")
    assert len(out) == 60 and out["new"] == "2026-11-19"
    assert min(out.values()) >= min(verses.values())


def test_add_given_verse_re_quoting_moves_it_to_today():
    out = devotee_profile.add_given_verse({"a": "2026-11-01"}, "a", "2026-11-19")
    assert out == {"a": "2026-11-19"}


def test_given_verses_adds_this_chats_quotes():
    profile = {"given": {"krishna": {"verses": {"a": "2026-11-01"}}, "kali": {"verses": {"k": "2026-11-02"}}}}
    history = [{"role": "assistant", "content": "x", "quoted_ids": ["b"]},
               {"role": "user", "content": "y"}]
    assert devotee_profile.given_verses(profile, "krishna", history, "2026-11-19") == {
        "a": "2026-11-01", "b": "2026-11-19"}
    assert devotee_profile.given_verses({}, "krishna", [], "2026-11-19") == {}


@pytest.mark.asyncio
async def test_record_given_verse_writes_only_this_gods_verses():
    ref = MagicMock()
    ref.set = AsyncMock()
    db = MagicMock()
    db.collection.return_value.document.return_value = ref
    profile = {"given": {"krishna": {"verses": {"a": "2026-11-01"}}}}
    await devotee_profile.record_given_verse(db, "u-1", "krishna", "b", "2026-11-19", profile)
    data, kwargs = ref.set.await_args.args[0], ref.set.await_args.kwargs
    assert data == {"given": {"krishna": {"verses": {"a": "2026-11-01", "b": "2026-11-19"}}}}
    assert kwargs.get("merge") == ["given.krishna.verses"]


# ── /ws/chat ──────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@pytest.mark.parametrize("given", [None, {}])
async def test_timed_retrieve_without_given_is_todays_call(given):
    rec = MagicMock()
    rec.retrieve = AsyncMock(return_value=[])
    with patch("app.routers.chat.get_firestore_client", return_value=MagicMock()), \
         patch("app.services.chat_settings_service.resolve_verse_books", AsyncMock(return_value=False)):
        await chat._timed_retrieve(rec, "q", "krishna", {}, given=given)
    assert set(rec.retrieve.await_args.kwargs) == {"god", "stats"}


class _Search:
    def __init__(self):
        self.kwargs: dict = {}

    async def retrieve(self, query, **kwargs):
        self.kwargs = kwargs
        return [_c("gita:2:47")]


class _History:
    async def get_history(self, session_id):
        return [{"role": "user", "content": "pehle"},
                {"role": "assistant", "content": "verse", "quoted_ids": ["gita:6:5"]}]

    async def add_message(self, session_id, role, content, **kwargs):
        pass


class _QuotingLLM(FakeLLMService):
    def __init__(self):
        super().__init__(["Main sun raha hoon."])

    async def plan_v20_turn(self, query, history, **kwargs):
        return {"stage": "verse"}

    def retrieval_skip_reason(self, query, history, plan):
        return None

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        kwargs["stage_result"]["quoted_chunk_id"] = "gita:2:47"
        yield "Main sun raha hoon."


_PROFILE = {"given": {"krishna": {"verses": {"gita:2:48": "2026-11-10"}}}}


def _ws_turn(switch_on: bool):
    search, rec = _Search(), _Recorder()
    resolve = AsyncMock(return_value=switch_on)
    record = AsyncMock()
    patches = [
        patch("app.routers.chat.logger", rec),
        patch("app.routers.chat.get_retrieval_service", return_value=search),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
        patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value=_PROFILE),
        patch("app.routers.chat.devotee_profile.record_given_verse", record, create=True),
        patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
              return_value=("", None, None)),
        patch("app.services.chat_settings_service.resolve_rag_enabled", AsyncMock(return_value=True)),
        patch("app.services.chat_settings_service.resolve_early_search", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_books", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_stream", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_choice_v2", resolve, create=True),
    ]
    with _build_rag_app(llm_svc=_QuotingLLM(), history_svc=_History()) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": "kaam mein mann nahi lagta", "session_id": "s-1",
                                         "uid": "u-1", "god": "krishna"}))
                while json.loads(ws.receive_text())["type"] not in ("done", "error"):
                    pass
        finally:
            for p in reversed(patches):
                p.stop()
    return search.kwargs, record, resolve, rec.events


def test_ws_chat_switch_on_passes_what_this_person_was_given():
    kwargs, _, resolve, events = _ws_turn(True)
    assert set(kwargs["given"]) == {"gita:2:48", "gita:6:5"}       # profile + this chat
    assert _scopes_asked(resolve) == {"live"}
    log = next(e for e in events if e["event"] == "ws_response_complete")
    assert "given_skipped" in log


def test_ws_chat_switch_off_is_todays_search():
    kwargs, _, _, _ = _ws_turn(False)
    assert "given" not in kwargs


@pytest.mark.parametrize("switch_on", [True, False])
def test_ws_chat_records_the_quoted_verse_either_way(switch_on):
    _, record, _, _ = _ws_turn(switch_on)
    args = record.await_args.args
    assert args[1:4] == ("u-1", "krishna", "gita:2:47")


def test_panel_preview_uses_the_test_scope():
    ret = MagicMock()
    ret.retrieve = AsyncMock(return_value=[])
    resolve = AsyncMock(return_value=True)
    with patch("app.dependencies.get_retrieval_service", return_value=ret), \
         patch("app.dependencies.get_llm_service", return_value=_mock_llm(["Namaste"])), \
         patch("app.services.chat_settings_service.resolve_verse_choice_v2", resolve, create=True):
        with TestClient(_make_app()) as client:
            r = client.post("/admin/api/profiles/test", json={
                "query": "akela lagta hai", "language": "en", "god": "krishna",
                "system_prompt_override": "SYS", "augmented_query_template_override": "{query}",
            })
    assert r.status_code == 200
    assert _scopes_asked(resolve) == {"test"}


# ── the return ("welcome back") chat's verse step ─────────────────────────────
# Gap found 23 Nov: the return chat's verse step searched without `given`, so only verses
# given on that one problem (return_flow.pick_verse) were skipped; a verse from the
# person's first chat came back. Now it gets `given` too, and pick_verse still runs after.

class _BandSearch:
    """Stands in for retrieve(): 3.8 tops the search; with 3.8 in `given`, _skip_given puts
    the fresh 2.49 (inside the band) first, as the real retrieve does."""
    def __init__(self):
        self.kwargs: dict = {}

    async def retrieve(self, query, **kwargs):
        self.kwargs = kwargs
        if "gita:3:8" in (kwargs.get("given") or {}):
            return [_c("gita:2:49"), _c("gita:3:8")]
        return [_c("gita:3:8"), _c("gita:2:49")]


class _ReturnLLM(_QuotingLLM):
    async def return_chat_on(self, *args):
        return True

    async def generate_stream(self, query, chunks, history, language, **kwargs):
        self.got = [c.chunk_id for c in chunks]
        async for t in super().generate_stream(query, chunks, history, language, **kwargs):
            yield t


_RET = {"mode": "return", "stage": "c_verse", "issue_id": "i1", "summary": "naukri chali gayi",
        "issue": {"verses": []}}
_FIRST_CHAT = {"given": {"krishna": {"verses": {"gita:3:8": "2026-11-20"}}}}


def _return_verse_turn(switch_on: bool = True):
    search, llm_ = _BandSearch(), _ReturnLLM()
    patches = [
        patch("app.routers.chat.get_retrieval_service", return_value=search),
        patch("app.routers.chat.get_firestore_client", return_value=MagicMock()),
        patch("app.routers.chat.devotee_profile.get_profile", new_callable=AsyncMock, return_value=_FIRST_CHAT),
        patch("app.routers.chat.devotee_profile.record_given_verse", AsyncMock(), create=True),
        patch("app.routers.chat.devotee_memory.get_memory_record", new_callable=AsyncMock,
              return_value=("", None, None)),
        patch("app.routers.chat.return_flow.plan_turn", new_callable=AsyncMock, return_value=_RET),
        patch("app.services.chat_settings_service.resolve_rag_enabled", AsyncMock(return_value=True)),
        patch("app.services.chat_settings_service.resolve_early_search", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_books", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_stream", AsyncMock(return_value=False)),
        patch("app.services.chat_settings_service.resolve_verse_choice_v2", AsyncMock(return_value=switch_on),
              create=True),
    ]
    with _build_rag_app(llm_svc=llm_, history_svc=_History()) as (app, _):
        for p in patches:
            p.start()
        try:
            with TestClient(app).websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "test-key"}))
                ws.send_text(json.dumps({"query": "abhi bhi naukri nahi mili", "session_id": "s-2",
                                         "uid": "u-1", "god": "krishna"}))
                while json.loads(ws.receive_text())["type"] not in ("done", "error"):
                    pass
        finally:
            for p in reversed(patches):
                p.stop()
    return search.kwargs, getattr(llm_, "got", None)


def test_return_verse_step_skips_a_verse_given_in_an_earlier_chat():
    kwargs, got = _return_verse_turn()
    assert set(kwargs.get("given") or {}) == {"gita:3:8", "gita:6:5"}   # first chat + this chat
    assert got == ["gita:2:49"]                                         # pick_verse keeps the top one


def test_return_verse_step_with_the_switch_off_is_todays_search():
    kwargs, got = _return_verse_turn(switch_on=False)
    assert "given" not in kwargs and got == ["gita:3:8"]
