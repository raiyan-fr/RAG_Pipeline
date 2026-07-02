"""Tests for the Firestore persona overlay (Phase B of the per-deity prompt layer).

Covers:
  - deity_profile_service: per-field overlay, scripture parsing, extract_overrides,
    async overlay_persona (hit / miss / read-failure) + cache, resolve_effective_persona
  - llm._load_deity_persona: overlay applied / silent code fallback
  - admin API: GET/PUT/DELETE /deity-personas
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.services import deity_profile_service as dps
from app.services.prompt_deities import DEFAULT_PERSONA, DEITY_PERSONAS, resolve_persona


# ── pure overlay logic ───────────────────────────────────────────────────────

def test_overlay_per_field_overrides_and_inherits():
    code, _ = resolve_persona("shiva")
    rec = {
        "identity": "DEITY IDENTITY: You are Shiva (edited).",
        "forbidden_scriptures": ["Bhagavad Gita", "Quran"],
    }
    merged, overridden = dps.overlay_from_record(code, rec)
    assert overridden
    assert "edited" in merged.identity
    assert merged.personality == code.personality        # inherited
    assert merged.forbidden_scriptures == ("Bhagavad Gita", "Quran")
    assert merged.allowed_scriptures == code.allowed_scriptures  # inherited


def test_overlay_empty_record_returns_same_persona():
    code, _ = resolve_persona("shiva")
    merged, overridden = dps.overlay_from_record(code, {})
    assert not overridden
    assert merged is code


def test_overlay_parses_scripture_dicts_and_strings():
    code, _ = resolve_persona("krishna")
    rec = {"allowed_scriptures": [
        {"name": "Gita", "addressed_to": "Arjun", "about_deity": False},
        "Bare Text",
        {"name": "  ", "addressed_to": "x"},   # dropped (blank name)
    ]}
    merged, _ = dps.overlay_from_record(code, rec)
    names = [s.name for s in merged.allowed_scriptures]
    assert names == ["Gita", "Bare Text"]
    assert merged.allowed_scriptures[0].addressed_to == "Arjun"
    assert merged.allowed_scriptures[1].addressed_to == ""


def test_overlay_ignores_malformed_values():
    code, _ = resolve_persona("shiva")
    # non-str identity, non-list scriptures → ignored, no override
    merged, overridden = dps.overlay_from_record(code, {"identity": 123, "forbidden_scriptures": "nope"})
    assert not overridden
    assert merged is code


def test_extract_overrides_drops_retrieval_fields():
    ov = dps.extract_overrides({
        "corpus_god": "shiva", "allowed_books": ["b"], "pooja_guide_books": ["p"],
        "identity": "foo", "forbidden_scriptures": ["Bhagavad Gita"],
    })
    assert set(ov) == {"identity", "forbidden_scriptures"}


# ── async overlay + cache ────────────────────────────────────────────────────

def _db_with_record(record: dict | None):
    db = MagicMock()
    doc = MagicMock()
    doc.exists = record is not None
    doc.to_dict = MagicMock(return_value=record or {})
    db.collection.return_value.document.return_value.get = AsyncMock(return_value=doc)
    return db


@pytest.mark.asyncio
async def test_overlay_persona_applies_firestore_record():
    dps.invalidate_cache()
    code, _ = resolve_persona("shiva")
    db = _db_with_record({"personality": "PERSONALITY: terse (edited)."})
    merged, overridden = await dps.overlay_persona(db, "shiva", code)
    assert overridden and "edited" in merged.personality


@pytest.mark.asyncio
async def test_overlay_persona_missing_doc_returns_code():
    dps.invalidate_cache()
    code, _ = resolve_persona("shiva")
    db = _db_with_record(None)
    merged, overridden = await dps.overlay_persona(db, "shiva", code)
    assert not overridden and merged is code


@pytest.mark.asyncio
async def test_overlay_persona_read_failure_falls_back():
    dps.invalidate_cache()
    code, _ = resolve_persona("shiva")
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(side_effect=RuntimeError("boom"))
    merged, overridden = await dps.overlay_persona(db, "shiva", code)
    assert not overridden and merged is code


@pytest.mark.asyncio
async def test_overlay_persona_aliases_god_key():
    dps.invalidate_cache()
    # khatushyam → canonical khatoo_shyam; overlay keyed by canonical
    code, _ = resolve_persona("khatushyam")
    db = _db_with_record({"display_name": "Shyam Baba"})
    merged, overridden = await dps.overlay_persona(db, "khatushyam", code)
    assert overridden and merged.display_name == "Shyam Baba"
    # the doc lookup used the canonical key
    db.collection.return_value.document.assert_called_with("khatoo_shyam")


@pytest.mark.asyncio
async def test_resolve_effective_persona_firestore_only_deity_is_known():
    """A deity unknown to the code but defined in Firestore is not 'unknown'."""
    dps.invalidate_cache()
    db = _db_with_record({"identity": "DEITY IDENTITY: You are a new deity."})
    persona, known = await dps.resolve_effective_persona(db, "brand_new_deity")
    assert known is True
    assert "new deity" in persona.identity


# ── llm._load_deity_persona ──────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_llm_load_deity_persona_falls_back_when_firestore_down():
    from app.services import llm
    with patch("app.dependencies.get_firestore_client", side_effect=RuntimeError("no db")):
        persona, known = await llm._load_deity_persona("shiva")
    assert known is True
    assert persona is DEITY_PERSONAS["shiva"] or persona.id == "shiva"


@pytest.mark.asyncio
async def test_llm_load_deity_persona_applies_overlay():
    from app.services import llm
    dps.invalidate_cache()
    db = _db_with_record({"behavior_overrides": "OVERRIDE: be extra terse."})
    with patch("app.dependencies.get_firestore_client", return_value=db):
        persona, known = await llm._load_deity_persona("shiva")
    assert known is True
    assert "extra terse" in persona.behavior_overrides


# ── admin API endpoints ──────────────────────────────────────────────────────

def _make_app():
    async def _noop():
        pass
    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415
        return app


def _admin_db(records: dict[str, dict] | None = None):
    records = records or {}
    db = MagicMock()

    docs = []
    for k, v in records.items():
        d = MagicMock()
        d.id = k
        d.to_dict = MagicMock(return_value=v)
        docs.append(d)
    col = MagicMock()
    col.get = AsyncMock(return_value=docs)

    doc_ref = MagicMock()
    doc_ref.set = AsyncMock()

    def _get_doc():
        # returns the (post-write) record for whatever key was requested
        m = MagicMock()
        m.exists = True
        m.to_dict = MagicMock(return_value={"identity": "written"})
        return m
    doc_ref.get = AsyncMock(side_effect=lambda: _get_doc())
    col.document = MagicMock(return_value=doc_ref)
    db.collection = MagicMock(return_value=col)
    return db, doc_ref


def test_list_deity_personas_returns_all_builtins():
    app = _make_app()
    db, _ = _admin_db(records={"shiva": {"identity": "edited"}})
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.get("/admin/api/deity-personas")
    assert r.status_code == 200
    body = r.json()
    assert set(DEITY_PERSONAS).issubset(set(body["personas"]))
    assert body["personas"]["shiva"]["overrides"] == {"identity": "edited"}
    assert body["personas"]["krishna"]["builtin"] is True


def test_upsert_deity_persona_writes_only_persona_fields():
    app = _make_app()
    db, doc_ref = _admin_db()
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.put("/admin/api/deity-personas/shiva", json={
                "forbidden_scriptures": ["Bhagavad Gita", " "],
                "allowed_scriptures": [{"name": "Shiv Puran", "addressed_to": "Parvati"}],
            })
    assert r.status_code == 200
    doc_ref.set.assert_awaited()
    patch_arg = doc_ref.set.call_args.args[0]
    assert patch_arg["forbidden_scriptures"] == ["Bhagavad Gita"]      # blank stripped
    assert patch_arg["allowed_scriptures"][0]["about_deity"] is False  # default filled
    assert "corpus_god" not in patch_arg and "allowed_books" not in patch_arg


def test_upsert_deity_persona_canonicalizes_key():
    app = _make_app()
    db, doc_ref = _admin_db()
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.put("/admin/api/deity-personas/khatushyam", json={"display_name": "Shyam"})
    assert r.status_code == 200
    assert r.json()["deity"] == "khatoo_shyam"


def test_revert_deity_persona_clears_fields():
    app = _make_app()
    db, doc_ref = _admin_db()
    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.delete("/admin/api/deity-personas/shiva")
    assert r.status_code == 200
    assert r.json()["reverted"] is True
    patch_arg = doc_ref.set.call_args.args[0]
    # persona fields set to the DELETE_FIELD sentinel, retrieval fields untouched
    assert "identity" in patch_arg and "allowed_scriptures" in patch_arg
    assert "corpus_god" not in patch_arg
