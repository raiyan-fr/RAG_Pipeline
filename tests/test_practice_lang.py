"""Practices in the chat's language: each god's practice map also in Hindi and Hinglish.

Why: real chats 1 Oct-19 Nov 2026: 29 of 223 practice replies in Hinglish chats (13%) and
1 of 28 in Hindi chats carried a plain-English sentence, pasted from the English practice
map (rows end in English promise lines such as "I will tend what is torn in you."). The
map's own "say the row in the user's language" rule and the practice turn's end note
(Aryaman, 10 Oct) both lose to the English row. Owner, 19 Nov: translate the maps, and code
hands the model only the map in the chat's language.

Contract these tests fix:
- runtime_config/chat_settings gets `practice_lang` per scope, default OFF in both;
  resolve_practice_lang(db, scope) reads it; PUT /admin/api/chat-settings saves it.
- A god's record may carry practice_source_hi / practice_source_hinglish: deity_mappings
  overlays them, the panel saves and shows them, a revert clears them.
- render_identity_block(p, practice=True, lang=...) gives the map for that language:
  "hindi" -> practice_source_hi, "hinglish" -> practice_source_hinglish; anything else, or
  an empty translation, -> the English map.
- generate_stream(practice_lang=True) on the practice step gives the model the map in the
  chat's language; the default (False) is today: the English map.
- /ws/chat passes the LIVE switch; the panel preview passes the TEST switch.
"""
from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import chat_flow, chat_settings_service, deity_profile_service
from app.services.prompt_deities import DEFAULT_PERSONA, persona_to_dict, render_identity_block
from tests.test_deity_persona_overlay import _make_app as _persona_app
from tests.test_llm_router import FakeProvider, _service
from tests.test_production_profile import _FakeDB as _StoreDB
from tests.test_prompt_test_endpoint import _make_app, _mock_llm, _mock_retrieval
from tests.test_verse_retry_switch import _CapturingLLM, _FakeDB, _scopes_asked, _ws_turn

EN, HI, HL = "EN MAP: Offer a red chunri.", "HI MAP: लाल चुनरी चढ़ाओ।", "HL MAP: Laal chunri chadhao."


@pytest.fixture(autouse=True)
def _fresh_caches():
    chat_settings_service._invalidate_cache()
    deity_profile_service.invalidate_cache()
    yield
    chat_settings_service._invalidate_cache()
    deity_profile_service.invalidate_cache()


# ── the switch ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_practice_lang_is_off_by_default_in_both_scopes():
    settings = await chat_settings_service.get_settings(_FakeDB())
    assert settings["test"]["practice_lang"] is False
    assert settings["live"]["practice_lang"] is False


@pytest.mark.asyncio
async def test_turning_it_on_in_test_leaves_live_off_and_resolve_reads_its_scope():
    db = _FakeDB()
    out = await chat_settings_service.update_settings(db, "test", practice_lang=True)
    assert out["test"]["practice_lang"] is True and out["live"]["practice_lang"] is False
    assert await chat_settings_service.resolve_practice_lang(db, "test") is True
    assert await chat_settings_service.resolve_practice_lang(db, "live") is False


def test_panel_can_save_the_practice_lang_switch():
    update = AsyncMock(return_value={"test": {}, "live": {}})
    with patch("app.services.chat_settings_service.update_settings", update), \
         patch("app.routers.admin_api_v2._resolve_identity", new_callable=AsyncMock,
               return_value={"kind": "api_key", "name": "test"}):
        with TestClient(_make_app()) as client:
            r = client.put("/admin/api/chat-settings", json={"scope": "test", "practice_lang": True})
    assert r.status_code == 200
    assert update.await_args.kwargs.get("practice_lang") is True


# ── the maps on the god's record ──────────────────────────────────────────────

_RECORD = {"practice_source": EN, "practice_source_hi": HI, "practice_source_hinglish": HL}


def test_firestore_record_carries_the_translated_maps():
    p, over = deity_profile_service.overlay_from_record(DEFAULT_PERSONA, _RECORD)
    assert over
    assert (p.practice_source, p.practice_source_hi, p.practice_source_hinglish) == (EN, HI, HL)
    shown = persona_to_dict(p)
    assert shown["practice_source_hi"] == HI and shown["practice_source_hinglish"] == HL
    kept = deity_profile_service.extract_overrides(_RECORD)   # what prompt_history keeps
    assert kept["practice_source_hi"] == HI and kept["practice_source_hinglish"] == HL


def test_panel_saves_and_reverts_the_translated_maps():
    store = {"deity_mappings": {"ambe_maa": {"corpus_god": "ambe_maa", "practice_source": EN}}}
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=_StoreDB(store)):
        with TestClient(_persona_app()) as client:
            r = client.put("/admin/api/deity-personas/ambe_maa",
                           json={"practice_source_hi": HI, "practice_source_hinglish": HL})
            assert r.status_code == 200
            saved = dict(store["deity_mappings"]["ambe_maa"])
            assert r.json()["effective"]["practice_source_hinglish"] == HL
            client.delete("/admin/api/deity-personas/ambe_maa")
    assert saved["practice_source_hi"] == HI and saved["practice_source_hinglish"] == HL
    reverted = store["deity_mappings"]["ambe_maa"]
    from google.cloud.firestore_v1 import DELETE_FIELD   # the fake store keeps Firestore's delete marker
    for f in ("practice_source_hi", "practice_source_hinglish"):
        assert f not in reverted or reverted[f] is DELETE_FIELD, f
    assert reverted["corpus_god"] == "ambe_maa"


# ── which map the prompt gets ─────────────────────────────────────────────────

def _persona(**kw):
    return replace(DEFAULT_PERSONA, **{"practice_source": EN, "practice_source_hi": HI,
                                       "practice_source_hinglish": HL, **kw})


@pytest.mark.parametrize("lang,want", [("hindi", HI), ("hinglish", HL), ("en", EN), (None, EN)])
def test_identity_block_gives_the_map_in_the_chats_language(lang, want):
    block = render_identity_block(_persona(), verse=False, practice=True, lang=lang)
    assert want in block
    assert [m for m in (EN, HI, HL) if m in block] == [want]


def test_missing_translation_falls_back_to_the_english_map():
    p = _persona(practice_source_hinglish="  ")
    assert EN in render_identity_block(p, verse=False, practice=True, lang="hinglish")


def test_default_is_the_english_map():
    assert EN in render_identity_block(_persona(), verse=False, practice=True)


_HINGLISH = [{"role": "user", "content": "Maa ghar mein roz ladai hoti hai"},
             {"role": "assistant", "content": "Kab se chal raha hai ye?", "stage": "v_ask:what"},
             {"role": "user", "content": "do saal se, main beech mein phas jaati hoon"}]
_HINDI = [{"role": "user", "content": "माँ घर में रोज़ लड़ाई होती है"},
          {"role": "assistant", "content": "यह कब से चल रहा है?", "stage": "v_ask:what"},
          {"role": "user", "content": "दो साल से, मैं बीच में फँस जाती हूँ"}]


async def _practice_turn(history, query, practice_lang=None):
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    svc.v23_stage = lambda *a, **k: chat_flow.PRACTICE
    kw = {} if practice_lang is None else {"practice_lang": practice_lang}
    store = {"deity_mappings": {"ambe_maa": dict(_RECORD)}}
    with patch("app.dependencies.get_firestore_client", return_value=_StoreDB(store)):
        _ = [d async for d in svc.generate_stream(
            query, [], history, "hi", system_prompt_override="SYS",
            augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
            flow_profile_id="v26", god="ambe_maa", **kw)]
    return gemini.last_system


@pytest.mark.asyncio
@pytest.mark.parametrize("history,query,want", [(_HINGLISH, "haan batao upay", HL), (_HINDI, "हाँ बताओ उपाय", HI)])
async def test_practice_turn_gets_the_map_in_the_chats_language(history, query, want):
    system = await _practice_turn(history, query, practice_lang=True)
    assert want in system and EN not in system


@pytest.mark.asyncio
async def test_switch_off_keeps_the_english_map():
    assert EN in await _practice_turn(_HINGLISH, "haan batao upay")
    assert HL not in await _practice_turn(_HINGLISH, "haan batao upay", practice_lang=False)


# ── the routes pass their own scope's switch ─────────────────────────────────

@pytest.mark.parametrize("live_value", [False, True])
def test_ws_chat_passes_the_live_switch(live_value):
    llm = _CapturingLLM()
    resolve = AsyncMock(return_value=live_value)
    with patch("app.services.chat_settings_service.resolve_practice_lang", resolve):
        _ws_turn(llm, AsyncMock(return_value=False))
    assert llm.kwargs.get("practice_lang") is live_value
    assert _scopes_asked(resolve) == {"live"}


@pytest.mark.parametrize("test_value", [False, True])
def test_panel_preview_passes_the_test_switch(test_value):
    mock_llm = _mock_llm(["Namaste"])
    resolve = AsyncMock(return_value=test_value)
    with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval([])), \
         patch("app.dependencies.get_llm_service", return_value=mock_llm), \
         patch("app.routers.admin_api_v2.get_firestore_client", return_value=MagicMock()), \
         patch("app.services.chat_settings_service.resolve_practice_lang", resolve):
        with TestClient(_make_app()) as client:
            r = client.post("/admin/api/profiles/test", json={
                "query": "I am stressed", "language": "en",
                "system_prompt_override": "SYS", "augmented_query_template_override": "{query}",
            })
    assert r.status_code == 200
    assert mock_llm.generate_stream.call_args.kwargs.get("practice_lang") is test_value
    assert _scopes_asked(resolve) == {"test"}
