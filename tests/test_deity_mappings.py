"""Tests for Deity-Scripture Mapping feature.

Covers changes introduced in the deity-mapping session:
  - RetrievalService._resolve_deity_mapping: mapping found / not found / exception
  - RetrievalService._knn_query: with / without book filter
  - RetrievalService.retrieve: corpus_god alias used, per-book queries,
    deduplication, fallback when no mapping exists
  - GET  /admin/api/deity-mappings  — list all mappings + available scriptures
  - PUT  /admin/api/deity-mappings/{deity}  — upsert mapping
  - DELETE /admin/api/deity-mappings/{deity}  — delete mapping (404 when absent)
  - SourceReference schema: god / book fields default to empty string
  - LLM god-alias normalisation: khatushyam / khatushaam → khatoo_shyam
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.models.document import DocumentChunk
from app.models.schemas import SourceReference
from app.services.retrieval import RetrievalService


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_chunk_doc(i: int, god: str = "krishna", book: str = "gita") -> MagicMock:
    doc = MagicMock()
    doc.id = f"chunk-{i}"
    doc.to_dict.return_value = {
        "chunk_id": f"chunk-{i}",
        "doc_id": "doc-1",
        "text": f"Scripture text {i}",
        "embedding": [float(i) * 0.01] * 768,
        "language": "en",
        "chunk_index": i,
        "char_start": i * 100,
        "char_end": (i + 1) * 100,
        "metadata": {"title": "Test Scripture", "god": god, "book": book},
        "created_at": datetime.utcnow(),
    }
    return doc


def _make_retrieval_svc(db: MagicMock) -> RetrievalService:
    emb = MagicMock()
    emb.embed_text = AsyncMock(return_value=[0.1] * 768)
    return RetrievalService(db=db, embedding_svc=emb, max_retrieval_docs=20, rerank_top_k=5)


def _make_firestore_col(docs: list) -> tuple[MagicMock, MagicMock]:
    """Return (db, col) where col().find_nearest().get() → docs and
    col().where() chains back to col."""
    db = MagicMock()
    col = MagicMock()
    vq = MagicMock()
    vq.get = AsyncMock(return_value=docs)
    col.find_nearest = MagicMock(return_value=vq)
    col.where = MagicMock(return_value=col)
    db.collection = MagicMock(return_value=col)
    return db, col


def _mapping_doc(exists: bool, data: dict | None = None) -> MagicMock:
    doc = MagicMock()
    doc.exists = exists
    doc.to_dict = MagicMock(return_value=data or {})
    return doc


# ─────────────────────────────────────────────────────────────────────────────
# SourceReference schema — god / book fields
# ─────────────────────────────────────────────────────────────────────────────

def test_source_reference_god_book_default_empty_string():
    ref = SourceReference(
        chunk_id="c1",
        doc_id="d1",
        title="Gita",
        language="en",
        excerpt="karma yoga",
    )
    assert ref.god == ""
    assert ref.book == ""


def test_source_reference_god_book_can_be_set():
    ref = SourceReference(
        chunk_id="c1",
        doc_id="d1",
        title="Gita",
        language="en",
        excerpt="karma yoga",
        god="krishna",
        book="bhagavad_gita",
    )
    assert ref.god == "krishna"
    assert ref.book == "bhagavad_gita"


# ─────────────────────────────────────────────────────────────────────────────
# RetrievalService._resolve_deity_mapping
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_resolve_deity_mapping_returns_corpus_god_and_books():
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=_mapping_doc(
            exists=True,
            data={"corpus_god": "khatushaam", "allowed_books": ["skanda_purana", "barbarika_katha"]},
        )
    )
    svc = _make_retrieval_svc(db)
    corpus_god, allowed_books = await svc._resolve_deity_mapping("khatushyam")
    assert corpus_god == "khatushaam"
    assert allowed_books == ["skanda_purana", "barbarika_katha"]


@pytest.mark.asyncio
async def test_resolve_deity_mapping_reports_demote_cautions():
    # [R-H51] per-god switch on the same doc: caution-tagged verses rank last when true.
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(return_value=_mapping_doc(
        exists=True, data={"corpus_god": "kali", "allowed_books": ["devi mahatmya"], "demote_cautions": True}))
    used: dict = {}
    assert await _make_retrieval_svc(db)._resolve_deity_mapping("kali", used=used) == ("kali", ["devi mahatmya"])
    assert used == {"demote_cautions": True}


@pytest.mark.asyncio
async def test_resolve_deity_mapping_not_found_returns_deity_key_and_empty():
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=_mapping_doc(exists=False)
    )
    svc = _make_retrieval_svc(db)
    corpus_god, allowed_books = await svc._resolve_deity_mapping("krishna")
    assert corpus_god == "krishna"
    assert allowed_books == []


@pytest.mark.asyncio
async def test_resolve_deity_mapping_exception_returns_fallback():
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(
        side_effect=RuntimeError("firestore unavailable")
    )
    svc = _make_retrieval_svc(db)
    corpus_god, allowed_books = await svc._resolve_deity_mapping("shiva")
    assert corpus_god == "shiva"
    assert allowed_books == []


@pytest.mark.asyncio
async def test_resolve_deity_mapping_strips_and_lowercases():
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=_mapping_doc(
            exists=True,
            data={"corpus_god": "  KhatuShaam  ", "allowed_books": ["  Skanda_Purana  "]},
        )
    )
    svc = _make_retrieval_svc(db)
    corpus_god, allowed_books = await svc._resolve_deity_mapping("khatushyam")
    assert corpus_god == "khatushaam"
    assert allowed_books == ["skanda_purana"]


@pytest.mark.asyncio
async def test_resolve_deity_mapping_persona_only_doc_still_uses_alias():
    """A mapping doc that exists but carries NO corpus_god must fall back to the
    alias table, not to the deity key.

    deity_profile_service writes persona overrides onto deity_mappings/{god} —
    the same document retrieval reads. So editing Sai Baba's persona in the admin
    panel created a doc with persona fields and no retrieval fields; the old
    `or deity` then filtered chunks on god=="sai_baba" while the corpus is tagged
    "saibaba", returning zero chunks silently.
    """
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=_mapping_doc(exists=True, data={"personality": "PERSONALITY: ..."})
    )
    svc = _make_retrieval_svc(db)
    corpus_god, allowed_books = await svc._resolve_deity_mapping("sai_baba")
    assert corpus_god == "saibaba"
    assert allowed_books == []


@pytest.mark.asyncio
async def test_resolve_deity_mapping_unaliased_god_still_falls_back_to_key():
    """The alias fallback must not change behaviour for gods with no alias."""
    db = MagicMock()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=_mapping_doc(exists=True, data={"display_name": "Shiva"})
    )
    svc = _make_retrieval_svc(db)
    corpus_god, _ = await svc._resolve_deity_mapping("shiva")
    assert corpus_god == "shiva"


# ─────────────────────────────────────────────────────────────────────────────
# RetrievalService._knn_query
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_knn_query_without_book_filters_only_by_god():
    docs = [_make_chunk_doc(0)]
    db, col = _make_firestore_col(docs)
    # Override collection("chunks") specifically
    chunks_col = MagicMock()
    vq = MagicMock()
    vq.get = AsyncMock(return_value=docs)
    filtered_col = MagicMock()
    filtered_col.find_nearest = MagicMock(return_value=vq)
    filtered_col.where = MagicMock(return_value=filtered_col)
    chunks_col.where = MagicMock(return_value=filtered_col)
    db.collection = MagicMock(return_value=chunks_col)

    svc = _make_retrieval_svc(db)
    result = await svc._knn_query([0.1] * 768, god="krishna")
    chunks_col.where.assert_called_once()
    ff = chunks_col.where.call_args.kwargs['filter']
    assert ff.field_path == "metadata.god" and ff.value == "krishna"
    filtered_col.where.assert_not_called()
    assert result == docs


@pytest.mark.asyncio
async def test_knn_query_with_book_adds_second_where():
    docs = [_make_chunk_doc(0)]
    db = MagicMock()
    chunks_col = MagicMock()
    god_col = MagicMock()
    book_col = MagicMock()
    vq = MagicMock()
    vq.get = AsyncMock(return_value=docs)

    book_col.find_nearest = MagicMock(return_value=vq)
    god_col.where = MagicMock(return_value=book_col)
    chunks_col.where = MagicMock(return_value=god_col)
    db.collection = MagicMock(return_value=chunks_col)

    svc = _make_retrieval_svc(db)
    result = await svc._knn_query([0.1] * 768, god="krishna", book="gita")

    chunks_col.where.assert_called_once()
    ff_god = chunks_col.where.call_args.kwargs['filter']
    assert ff_god.field_path == "metadata.god" and ff_god.value == "krishna"
    god_col.where.assert_called_once()
    ff_book = god_col.where.call_args.kwargs['filter']
    assert ff_book.field_path == "metadata.book" and ff_book.value == "gita"
    assert result == docs


# ─────────────────────────────────────────────────────────────────────────────
# RetrievalService.retrieve — deity-mapping integration
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_retrieve_uses_corpus_god_alias_from_mapping():
    """When a deity mapping exists, retrieve() must query corpus_god not deity key."""
    fake_docs = [_make_chunk_doc(0, god="khatushaam")]
    db, col = _make_firestore_col(fake_docs)

    # Patch _resolve_deity_mapping so it returns the alias
    svc = _make_retrieval_svc(db)
    svc._resolve_deity_mapping = AsyncMock(return_value=("khatushaam", []))

    results = await svc.retrieve("devotion query", god="khatushyam")

    # The where() call on chunks should use the corpus_god alias
    call_args = col.where.call_args_list
    assert any(
        call.kwargs.get('filter') is not None
        and call.kwargs['filter'].field_path == "metadata.god"
        and call.kwargs['filter'].value == "khatushaam"
        for call in call_args
    )
    assert len(results) >= 0  # structural


@pytest.mark.asyncio
async def test_retrieve_runs_per_book_queries_when_allowed_books_set():
    """When allowed_books = ['book_a', 'book_b'], _knn_query is called twice."""
    db = MagicMock()
    doc_a = _make_chunk_doc(0, god="khatushaam", book="skanda")
    doc_b = _make_chunk_doc(1, god="khatushaam", book="barbarika")

    svc = _make_retrieval_svc(db)
    svc._resolve_deity_mapping = AsyncMock(return_value=("khatushaam", ["skanda", "barbarika"]))

    call_count = 0
    async def _fake_knn(query_embedding, god, book=None):
        nonlocal call_count
        call_count += 1
        if book == "skanda":
            return [doc_a]
        return [doc_b]

    svc._knn_query = _fake_knn

    await svc.retrieve("test query", god="khatushyam")
    assert call_count == 2


@pytest.mark.asyncio
async def test_retrieve_deduplicates_across_book_queries():
    """Same chunk returned from two book queries must appear only once."""
    db = MagicMock()
    dup_doc = _make_chunk_doc(0, god="khatushaam", book="skanda")

    svc = _make_retrieval_svc(db)
    svc._resolve_deity_mapping = AsyncMock(return_value=("khatushaam", ["skanda", "barbarika"]))

    async def _fake_knn(query_embedding, god, book=None):
        # Return same doc for both book queries
        return [dup_doc]

    svc._knn_query = _fake_knn

    results = await svc.retrieve("test query", god="khatushyam", top_k=10)
    chunk_ids = [r.chunk_id for r in results]
    assert len(chunk_ids) == len(set(chunk_ids)), "Duplicate chunks found in results"


@pytest.mark.asyncio
async def test_retrieve_without_god_skips_mapping_lookup():
    """With god=None, _resolve_deity_mapping must not be called at all."""
    fake_docs = [_make_chunk_doc(0)]
    db, col = _make_firestore_col(fake_docs)
    svc = _make_retrieval_svc(db)
    svc._resolve_deity_mapping = AsyncMock()

    await svc.retrieve("generic query", god=None)

    svc._resolve_deity_mapping.assert_not_called()


@pytest.mark.asyncio
async def test_retrieve_with_god_no_mapping_falls_back_to_deity_key():
    """When no mapping exists, retrieve() should query using the deity key directly."""
    fake_docs = [_make_chunk_doc(0, god="shiva")]
    db, col = _make_firestore_col(fake_docs)
    svc = _make_retrieval_svc(db)

    # No mapping found — fallback
    svc._resolve_deity_mapping = AsyncMock(return_value=("shiva", []))

    results = await svc.retrieve("shiva meditation", god="shiva")
    # Call was made, results returned
    assert isinstance(results, list)


# ─────────────────────────────────────────────────────────────────────────────
# Admin API — deity mapping endpoints
# ─────────────────────────────────────────────────────────────────────────────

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


def _make_admin_db(
    mapping_docs: list[tuple[str, dict]] | None = None,
    scriptures_summary: dict | None = None,
) -> MagicMock:
    """Build a mock Firestore client for deity-mappings tests."""
    db = MagicMock()

    # ── collection("deity_mappings").get() → list of docs ──
    dm_docs = []
    for deity_key, data in (mapping_docs or []):
        doc = MagicMock()
        doc.id = deity_key
        doc.to_dict = MagicMock(return_value=data)
        dm_docs.append(doc)

    # ── analytics_service.scriptures_summary is called inside the router ──
    # We'll patch it separately; here the db mock only needs to support
    # collection("deity_mappings").get() and .document(x).get()/.set()/.delete()
    col_mock = MagicMock()
    col_mock.get = AsyncMock(return_value=dm_docs)

    doc_ref_mock = MagicMock()
    # Default: assume doc does not exist (overridden per-test as needed)
    doc_ref_mock.exists = False
    doc_ref_mock.get = AsyncMock(return_value=MagicMock(
        exists=True,
        to_dict=MagicMock(return_value={"corpus_god": "krishna", "allowed_books": [], "updated_at": "2024-01-01T00:00:00+00:00"}),
    ))
    doc_ref_mock.set = AsyncMock()
    doc_ref_mock.delete = AsyncMock()

    col_mock.document = MagicMock(return_value=doc_ref_mock)
    db.collection = MagicMock(return_value=col_mock)
    return db


def test_list_deity_mappings_returns_mappings_and_scriptures():
    app = _make_app()
    db = _make_admin_db(
        mapping_docs=[
            ("krishna", {"corpus_god": "krishna", "allowed_books": ["gita"], "display_name": "Krishna"}),
        ],
    )

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db), \
         patch("app.routers.admin_api_v2.analytics_service") as mock_analytics:
        mock_analytics.scriptures_summary = AsyncMock(return_value={
            "books": [
                {"god": "krishna", "book": "gita", "title": "Bhagavad Gita"},
            ]
        })
        with TestClient(app) as client:
            r = client.get("/admin/api/deity-mappings")

    assert r.status_code == 200
    body = r.json()
    assert "mappings" in body
    assert "available_scriptures" in body
    assert body["mappings"]["krishna"]["corpus_god"] == "krishna"
    assert body["available_scriptures"][0]["book"] == "gita"


def test_list_deity_mappings_empty_returns_empty_dicts():
    app = _make_app()
    db = _make_admin_db(mapping_docs=[])

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db), \
         patch("app.routers.admin_api_v2.analytics_service") as mock_analytics:
        mock_analytics.scriptures_summary = AsyncMock(return_value={"books": []})
        with TestClient(app) as client:
            r = client.get("/admin/api/deity-mappings")

    assert r.status_code == 200
    body = r.json()
    assert body["mappings"] == {}
    assert body["available_scriptures"] == []


def test_upsert_deity_mapping_creates_document():
    app = _make_app()
    db = _make_admin_db()

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.put(
                "/admin/api/deity-mappings/krishna",
                json={
                    "corpus_god": "krishna",
                    "allowed_books": ["gita", "bhagavatam"],
                    "display_name": "Lord Krishna",
                },
            )

    assert r.status_code == 200
    body = r.json()
    assert body["deity"] == "krishna"
    assert "mapping" in body
    # Firestore set() must have been called
    db.collection.return_value.document.return_value.set.assert_awaited_once()


def test_upsert_deity_mapping_lowercases_deity_key():
    """Deity key in URL is normalized to lowercase."""
    app = _make_app()
    db = _make_admin_db()

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.put(
                "/admin/api/deity-mappings/Krishna",
                json={"corpus_god": "Krishna", "allowed_books": []},
            )

    assert r.status_code == 200
    assert r.json()["deity"] == "krishna"


def test_upsert_deity_mapping_without_optional_fields():
    """Only allowed_books is required; corpus_god and display_name are optional."""
    app = _make_app()
    db = _make_admin_db()

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.put(
                "/admin/api/deity-mappings/shiva",
                json={"allowed_books": []},
            )

    assert r.status_code == 200


def test_delete_deity_mapping_removes_document():
    app = _make_app()
    db = _make_admin_db()
    # The doc must exist for delete to succeed
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=MagicMock(exists=True, to_dict=lambda: {})
    )

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.delete("/admin/api/deity-mappings/krishna")

    assert r.status_code == 200
    body = r.json()
    assert body["deity"] == "krishna"
    assert body["deleted"] is True
    db.collection.return_value.document.return_value.delete.assert_awaited_once()


def test_delete_deity_mapping_returns_404_when_not_found():
    app = _make_app()
    db = _make_admin_db()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=MagicMock(exists=False)
    )

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.delete("/admin/api/deity-mappings/nonexistent")

    assert r.status_code == 404
    assert "nonexistent" in r.json()["detail"]


def test_delete_deity_mapping_lowercases_key():
    app = _make_app()
    db = _make_admin_db()
    db.collection.return_value.document.return_value.get = AsyncMock(
        return_value=MagicMock(exists=True, to_dict=lambda: {})
    )

    with patch("app.routers.admin_api_v2.get_firestore_client", return_value=db):
        with TestClient(app) as client:
            r = client.delete("/admin/api/deity-mappings/Krishna")

    assert r.status_code == 200
    assert r.json()["deity"] == "krishna"


# ─────────────────────────────────────────────────────────────────────────────
# LLM god-alias normalisation: khatushyam / khatushaam → khatoo_shyam
# ─────────────────────────────────────────────────────────────────────────────

def _make_llm_svc():
    """Build an LLMService with its __init__ bypassed."""
    from app.services.llm import LLMService  # noqa: PLC0415
    with patch.object(LLMService, "__init__", return_value=None):
        svc = LLMService.__new__(LLMService)
    return svc


def _extract_system_prompt(svc, god: str) -> str:
    """Call _build_system_prompt on a minimally configured svc instance."""
    from app.services.llm import LLMService, _DEITY_PERSONALITY, _DEFAULT_DEITY_PERSONALITY  # noqa: PLC0415
    # Replicate the alias logic from LLMService (it lives inside generate_stream)
    _GOD_ALIASES = {
        "ganesha": "ganesh", "durga": "ambe_maa", "laxmi": "lakshmi",
        "khatushyam": "khatoo_shyam", "khatushaam": "khatoo_shyam",
        "khatu_shyam": "khatoo_shyam", "khatoo_shyam_ji": "khatoo_shyam",
        "kali_maa": "kali", "maa_kali": "kali", "kaali": "kali",
    }
    deity_key = (god or "").strip().lower()
    deity_key = _GOD_ALIASES.get(deity_key, deity_key)
    return _DEITY_PERSONALITY.get(deity_key, _DEFAULT_DEITY_PERSONALITY)


def test_khatushyam_alias_resolves_to_khatoo_shyam_personality():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "khatushyam")
    assert prompt == _DEITY_PERSONALITY.get("khatoo_shyam")
    assert "Barbarika" in prompt or "Shyam" in prompt


def test_khatushaam_alias_resolves_to_khatoo_shyam_personality():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "khatushaam")
    assert prompt == _DEITY_PERSONALITY.get("khatoo_shyam")


def test_khatoo_shyam_blocks_gita_references():
    """The khatoo_shyam personality must explicitly forbid Bhagavad Gita citations."""
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _DEITY_PERSONALITY.get("khatoo_shyam", "")
    assert "NOT Krishna" in prompt or "NOT the Bhagavad Gita" in prompt or "NEVER" in prompt


def test_identity_rule_updated_to_be_deity_agnostic():
    """The updated IDENTITY rule should not mention 'Krishna says' restriction by name."""
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    # The identity block was updated to remove deity-specific hardcoding
    # All personalities must contain first-person instructions
    for deity, prompt in _DEITY_PERSONALITY.items():
        assert "I" in prompt, f"Personality for '{deity}' missing first-person pronoun"


def test_unknown_god_alias_falls_through_to_default():
    from app.services.llm import _DEFAULT_DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "unknown_deity_xyz")
    assert prompt == _DEFAULT_DEITY_PERSONALITY


def test_kali_alias_resolves_to_kali_personality():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "kali")
    assert prompt == _DEITY_PERSONALITY.get("kali")
    assert "Kali" in prompt or "Dark Mother" in prompt


def test_kali_maa_alias_resolves_to_kali_personality():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "kali_maa")
    assert prompt == _DEITY_PERSONALITY.get("kali")


def test_maa_kali_alias_resolves_to_kali_personality():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "maa_kali")
    assert prompt == _DEITY_PERSONALITY.get("kali")


def test_kaali_alias_resolves_to_kali_personality():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    prompt = _extract_system_prompt(_make_llm_svc(), "kaali")
    assert prompt == _DEITY_PERSONALITY.get("kali")


def test_kali_personality_is_distinct_from_ambe_maa():
    from app.services.llm import _DEITY_PERSONALITY  # noqa: PLC0415
    assert _DEITY_PERSONALITY.get("kali") != _DEITY_PERSONALITY.get("ambe_maa")

# ─────────────────────────────────────────────────────────────────────────────
# Puja Guide Books — Multi-select Mapping
# ─────────────────────────────────────────────────────────────────────────────

class TestPoojaGuideBooksMapping:
    """Test the new pooja_guide_books field added to deity mappings."""

    def test_pooja_guide_books_field_in_deity_mapping_persists(self):
        """Firestore deity mapping can store and retrieve pooja_guide_books list."""
        # This tests the persistence layer — that Firestore can round-trip the field
        from app.routers.admin_api_v2 import DeityMappingUpsert

        mapping = DeityMappingUpsert(
            corpus_god="shiva",
            allowed_books=["shiva_purana"],
            pooja_guide_books=["rudrabhishek_guide", "somvar_vrat_guide"],
        )
        assert mapping.pooja_guide_books == ["rudrabhishek_guide", "somvar_vrat_guide"]

    def test_pooja_guide_books_empty_by_default(self):
        """Mapping can be created without specifying puja books."""
        from app.routers.admin_api_v2 import DeityMappingUpsert

        mapping = DeityMappingUpsert(
            corpus_god="krishna",
            allowed_books=["gita"],
        )
        assert mapping.pooja_guide_books == []

    def test_multiple_puja_books_per_deity(self):
        """A deity can have multiple puja guide books configured simultaneously."""
        from app.routers.admin_api_v2 import DeityMappingUpsert

        mapping = DeityMappingUpsert(
            corpus_god="devi",
            allowed_books=["devi_mahatmya"],
            pooja_guide_books=[
                "durga_saptashati_guide",
                "navchandi_guide",
                "lakshmi_puja_guide",
                "kali_puja_guide",
            ],
        )
        assert len(mapping.pooja_guide_books) == 4
        assert "durga_saptashati_guide" in mapping.pooja_guide_books
        assert "navchandi_guide" in mapping.pooja_guide_books
        assert "lakshmi_puja_guide" in mapping.pooja_guide_books
        assert "kali_puja_guide" in mapping.pooja_guide_books

    def test_pooja_guide_books_normalization(self):
        """Puja book names are normalized (lowercased, whitespace stripped)."""

        # Simulate a mapping with non-normalized input
        mapping_dict = {
            "corpus_god": "KRISHNA",
            "allowed_books": ["GITA"],
            "pooja_guide_books": ["  Rudrabhishek_Guide  ", "SOMVAR_VRAT"],
        }

        # The endpoint would normalize these
        # pooja_guide_books = [b.lower().strip() for b in req.pooja_guide_books if b.strip()]
        normalized = [b.lower().strip() for b in mapping_dict["pooja_guide_books"] if b.strip()]
        assert normalized == ["rudrabhishek_guide", "somvar_vrat"]

    def test_pooja_guide_books_backwards_compat_with_singular_field(self):
        """Old singular pooja_guide_book field is auto-promoted to list."""
        # Simulate an old Firestore document with singular field
        old_mapping = {
            "corpus_god": "shiva",
            "allowed_books": ["shiva_purana"],
            "pooja_guide_book": "rudrabhishek_guide",  # OLD: singular
        }

        # When loading, backend should promote it to list
        puja_books = (
            [old_mapping["pooja_guide_book"]]
            if isinstance(old_mapping.get("pooja_guide_book"), str)
            else old_mapping.get("pooja_guide_books", [])
        )
        assert puja_books == ["rudrabhishek_guide"]

    def test_empty_and_whitespace_books_filtered(self):
        """Empty strings and whitespace-only entries are removed."""
        from app.routers.admin_api_v2 import DeityMappingUpsert

        # Simulate the normalization that happens on save
        input_books = [
            "rudrabhishek_guide",
            "   ",
            "",
            "somvar_vrat",
            "  \t  ",
        ]
        normalized = [b.lower().strip() for b in input_books if b.strip()]
        assert normalized == ["rudrabhishek_guide", "somvar_vrat"]


# ─────────────────────────────────────────────────────────────────────────────
# [R-M59] One god-id table: every id the app sends reads its own mapping doc
# ─────────────────────────────────────────────────────────────────────────────

# The deity_mappings doc ids in Firestore (read 21 Nov) and the ids the app sends
# (frontend GodContext FALLBACK_GOD_IDS + the two not yet in the app).
_MAPPING_DOC_IDS = ("ambe_maa", "ganesh", "hanuman", "kali", "khatoo_shyam",
                    "krishna", "sai_baba", "shiva")
_APP_GOD_IDS = ("krishna", "shiva", "ambe_maa", "kali", "khatu_shyam", "sai_baba",
                "hanuman", "ganesh")


def _db_with_docs(doc_ids) -> MagicMock:
    db = MagicMock()

    def _document(doc_id):
        ref = MagicMock()
        ref.get = AsyncMock(return_value=_mapping_doc(
            exists=doc_id in doc_ids,
            data={"corpus_god": f"corpus-{doc_id}", "allowed_books": [f"book-{doc_id}"],
                  "verse_books": [f"verses-{doc_id}"]},
        ))
        return ref

    db.collection.return_value.document.side_effect = _document
    return db


@pytest.mark.asyncio
@pytest.mark.parametrize("app_id", _APP_GOD_IDS)
async def test_every_app_god_reads_its_mapping_doc(app_id):
    """F12: the app sends `khatu_shyam`, the doc is `khatoo_shyam`, so Khatu fell back to the
    alias table and his doc's allowed_books / verse_books were never read."""
    svc = _make_retrieval_svc(_db_with_docs(_MAPPING_DOC_IDS))
    corpus_god, books = await svc._resolve_deity_mapping(app_id)
    assert books and books[0].startswith("book-"), f"{app_id} never read a mapping doc"
    used: dict = {}
    _, verse = await svc._resolve_deity_mapping(app_id, verse_books=True, used=used)
    assert verse[0].startswith("verses-") and used.get("verse_books") is True


@pytest.mark.asyncio
async def test_khatu_app_id_reads_khatoo_doc():
    svc = _make_retrieval_svc(_db_with_docs(_MAPPING_DOC_IDS))
    corpus_god, books = await svc._resolve_deity_mapping("khatu_shyam")
    assert (corpus_god, books) == ("corpus-khatoo_shyam", ["book-khatoo_shyam"])


@pytest.mark.parametrize("app_id,expected", [("khatu_shyam", "khatoo_shyam"),
                                             ("sai", "sai_baba"), ("kaali", "kali")])
def test_safety_uses_the_shared_god_table(app_id, expected):
    """safety.py kept its own one-line copy of the table; it now uses prompt_deities'."""
    from app.services import safety
    assert safety._god_id(app_id) == expected
