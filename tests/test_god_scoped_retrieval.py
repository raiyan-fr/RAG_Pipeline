"""Tests for the god-scoped retrieval feature.

Covers:
  - retrieve() passes god filter to Firestore when god is provided
  - retrieve() does NOT filter when god is None
  - DocumentChunk stores and reads god + scripture fields
  - /admin/api/profiles/test passes god through to retrieval
  - WebSocket chat passes god through to retrieval
  - ingest_bulk parse_filename correctly extracts god from filename
  - backfill script updates god/scripture on chunks missing the field
"""
from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from app.models.document import DocumentChunk
from app.services.retrieval import RetrievalService


# ── helpers ───────────────────────────────────────────────────────────────────

def _make_chunk(chunk_id="c1", god=None, scripture=None) -> DocumentChunk:
    return DocumentChunk(
        chunk_id=chunk_id,
        doc_id="doc-1",
        text="Karma yoga teaching",
        embedding=[0.1] * 768,
        language="en",
        god=god,
        scripture=scripture,
        chunk_index=0,
        char_start=0,
        char_end=20,
        metadata={"title": "Bhagavad Gita"},
        created_at=datetime.utcnow(),
    )


def _mock_firestore_with_docs(docs):
    """Build a mock Firestore client whose chunks collection returns `docs`."""
    db = MagicMock()
    col = MagicMock()

    # Support chained .where().find_nearest() and direct .find_nearest()
    vq = MagicMock()
    vq.get = AsyncMock(return_value=docs)

    col.find_nearest = MagicMock(return_value=vq)
    col.where = MagicMock(return_value=col)   # where() returns same col mock

    db.collection = MagicMock(return_value=col)
    return db, col


def _mock_embedding_svc(vector=None):
    svc = MagicMock()
    svc.embed_text = AsyncMock(return_value=vector or [0.1] * 768)
    return svc


def _firestore_doc(chunk: DocumentChunk):
    """Simulate a Firestore document from a DocumentChunk."""
    d = MagicMock()
    data = chunk.model_dump()
    data.pop("embedding")
    data["embedding"] = [0.1] * 768
    d.to_dict = MagicMock(return_value=data)
    return d


# ── model tests ───────────────────────────────────────────────────────────────

def test_document_chunk_god_scripture_fields_default_none():
    chunk = DocumentChunk(
        chunk_id="c1", doc_id="d1", text="text", language="en",
        chunk_index=0, char_start=0, char_end=4,
    )
    assert chunk.god is None
    assert chunk.scripture is None


def test_document_chunk_god_scripture_persist():
    chunk = _make_chunk(god="krishna", scripture="bhagavad_gita")
    dumped = chunk.model_dump()
    assert dumped["god"] == "krishna"
    assert dumped["scripture"] == "bhagavad_gita"


# ── retrieval service tests ───────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_retrieve_without_god_does_not_call_where():
    """When god=None, .where() must NOT be called on the collection."""
    fs_doc = _firestore_doc(_make_chunk(god="krishna"))
    db, col = _mock_firestore_with_docs([fs_doc])
    emb = _mock_embedding_svc()

    svc = RetrievalService(db=db, embedding_svc=emb, max_retrieval_docs=5, rerank_top_k=3)
    result = await svc.retrieve("what is karma?", god=None)

    col.where.assert_not_called()
    assert len(result) == 1


@pytest.mark.asyncio
async def test_retrieve_with_god_calls_where():
    """When god='krishna', .where('metadata.god', '==', 'krishna') must be called."""
    fs_doc = _firestore_doc(_make_chunk(god="krishna"))
    db, col = _mock_firestore_with_docs([fs_doc])
    emb = _mock_embedding_svc()

    svc = RetrievalService(db=db, embedding_svc=emb, max_retrieval_docs=5, rerank_top_k=3)
    await svc.retrieve("what is karma?", god="krishna")

    col.where.assert_called_once()
    ff = col.where.call_args.kwargs['filter']
    assert ff.field_path == "metadata.god" and ff.value == "krishna"


@pytest.mark.asyncio
async def test_retrieve_returns_god_and_scripture_on_chunks():
    """god and scripture fields must be hydrated on returned DocumentChunk."""
    chunk = _make_chunk(god="shiva", scripture="shiva_purana")
    fs_doc = _firestore_doc(chunk)
    db, col = _mock_firestore_with_docs([fs_doc])
    emb = _mock_embedding_svc()

    svc = RetrievalService(db=db, embedding_svc=emb, max_retrieval_docs=5, rerank_top_k=3)
    results = await svc.retrieve("who is shiva?", god="shiva")

    assert results[0].god == "shiva"
    assert results[0].scripture == "shiva_purana"


# ── ingest_bulk filename parsing ──────────────────────────────────────────────

def test_parse_filename_extracts_god():
    from scripts.ingest_bulk import parse_filename

    god, book, lang = parse_filename("krishna_gita_english")
    assert god == "krishna"
    assert "gita" in book.lower()
    assert lang == "en"


def test_parse_filename_no_god_single_token():
    from scripts.ingest_bulk import parse_filename

    god, book, lang = parse_filename("upanishads")
    assert god == ""
    assert book == "upanishads"


def test_parse_filename_multi_word_book():
    from scripts.ingest_bulk import parse_filename

    god, book, lang = parse_filename("vishnu_bhagavata_purana_hindi")
    assert god == "vishnu"
    assert "bhagavata" in book.lower()
    assert lang == "hi"


# ── admin test endpoint passes god ────────────────────────────────────────────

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


async def _token_gen(*tokens):
    for t in tokens:
        yield t


def test_prompt_test_endpoint_passes_god_to_llm():
    """LLM-DIRECT MODE: retrieval is disabled, but the god field must still be
    forwarded to llm_svc.generate_stream() so deity persona is applied."""
    app = _make_app()

    captured = {}

    async def _capture_gen(*args, **kwargs):
        captured["god"] = kwargs.get("god")
        yield "ok"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    from fastapi.testclient import TestClient

    with patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            client.post(
                "/admin/api/profiles/test",
                json={"query": "what is dharma?", "language": "en", "god": "krishna"},
            )

    assert captured.get("god") == "krishna"


def test_prompt_test_endpoint_no_god_passes_none():
    """When god is omitted, llm_svc.generate_stream() receives god=None."""
    app = _make_app()
    captured = {}

    async def _capture_gen(*args, **kwargs):
        captured["god"] = kwargs.get("god")
        yield "ok"

    mock_llm = MagicMock()
    mock_llm.generate_stream = MagicMock(side_effect=_capture_gen)
    mock_llm.generate_suggestions = AsyncMock(return_value=[])

    from fastapi.testclient import TestClient

    with patch("app.dependencies.get_llm_service", return_value=mock_llm):
        with TestClient(app) as client:
            client.post(
                "/admin/api/profiles/test",
                json={"query": "what is dharma?", "language": "en"},
            )

    assert captured.get("god") is None



# ── HyDE (Krishna) ────────────────────────────────────────────────────────────

def _hyde_svc(corpus_god="krishna"):
    db, _ = _mock_firestore_with_docs([_firestore_doc(_make_chunk(god=corpus_god))])
    emb = _mock_embedding_svc()
    svc = RetrievalService(db=db, embedding_svc=emb)
    svc._resolve_deity_mapping = AsyncMock(return_value=(corpus_god, []))
    return svc, emb


@pytest.mark.asyncio
async def test_hyde_passage_is_embedded_instead_of_raw_query():
    svc, emb = _hyde_svc()
    svc._hyde = AsyncMock(return_value="passage")
    await svc.retrieve("wife ke sath banti nahi", god="krishna")
    svc._hyde.assert_awaited_once_with("wife ke sath banti nahi", "Krishna", "the scriptures of Krishna")
    emb.embed_text.assert_awaited_once_with("passage")


@pytest.mark.asyncio
async def test_hyde_failure_falls_back_to_raw_query():
    svc, emb = _hyde_svc()
    svc._hyde = AsyncMock(side_effect=TimeoutError())
    out = await svc.retrieve("raw query", god="krishna")
    emb.embed_text.assert_awaited_once_with("raw query")
    assert len(out) == 1


@pytest.mark.asyncio
async def test_hyde_target_comes_from_god_key_and_books():
    svc, _ = _hyde_svc("shiva")
    svc._resolve_deity_mapping = AsyncMock(return_value=("shiva", ["shiv purana"]))
    svc._hyde = AsyncMock(return_value="passage")
    await svc.retrieve("q", god="shiva")
    svc._hyde.assert_awaited_once_with("q", "Shiva", "Shiv Purana")


@pytest.mark.asyncio
async def test_god_outside_hyde_set_skips_llm():
    svc, emb = _hyde_svc("kali")
    svc._hyde = AsyncMock()
    await svc.retrieve("raw query", god="kali")
    svc._hyde.assert_not_awaited()
    emb.embed_text.assert_awaited_once_with("raw query")



def test_teaching_passages_come_before_battles_and_hymns():
    from app.models.document import DocumentChunk
    from app.services.retrieval import _prefer_teaching

    def ch(i, kind=None):
        return DocumentChunk(chunk_id=str(i), doc_id="d", text=f"t{i}", language="en", chunk_index=i, char_start=0, char_end=1,
                             metadata={"kind": kind} if kind else {})
    ranked = _prefer_teaching([ch(0, "battle"), ch(1, "hymn"), ch(2, "teaching"), ch(3, "lesson_story"), ch(4, "battle")])
    assert [c.chunk_id for c in ranked] == ["2", "3", "1", "0", "4"]
    untagged = [ch(0), ch(1), ch(2)]
    assert _prefer_teaching(untagged) == untagged          # untagged gods unaffected


def _kc(i, kind=None, cautions=None):
    meta = {**({"kind": kind} if kind else {}), **({"cautions": cautions} if cautions else {})}
    return DocumentChunk(chunk_id=str(i), doc_id="d", text=f"t{i}", language="en", chunk_index=i,
                         char_start=0, char_end=1, metadata=meta)


def test_caution_verses_rank_last_only_when_demoted():
    # [R-H51] owner 21 Nov: a verse with a caution (violence, wealth, disease_cure...) stays
    # searchable but ranks after every verse without one, whatever its kind. Off = today's order.
    from app.services.retrieval import _prefer_teaching
    chunks = [_kc(0, "teaching", ["wealth"]), _kc(1, "hymn"), _kc(2, "teaching"),
              _kc(3, "battle", ["violence"]), _kc(4, None, ["enemies"])]
    assert [c.chunk_id for c in _prefer_teaching(chunks)] == ["0", "2", "1", "4", "3"]
    assert [c.chunk_id for c in _prefer_teaching(chunks, demote_cautions=True)] == ["2", "1", "0", "4", "3"]
    no_kinds = [_kc(0, cautions=["death"]), _kc(1)]
    assert [c.chunk_id for c in _prefer_teaching(no_kinds, demote_cautions=True)] == ["1", "0"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mapping,override,first", [
    (True, None, "safe"),      # Kali's deity_mappings switch on
    (False, None, "warned"),   # off (the default): today's order
    (True, False, "warned"),   # an eval arm can force it off ...
    (False, True, "safe"),     # ... or on, without touching the live switch
])
async def test_retrieve_demotes_cautions_per_god_with_an_override(mapping, override, first):
    warned = _make_chunk("warned", god="kali").model_copy(
        update={"text": "wealth and grain", "metadata": {"kind": "teaching", "cautions": ["wealth"]}})
    safe = _make_chunk("safe", god="kali").model_copy(update={"text": "do not fear", "metadata": {"kind": "teaching"}})
    db, _ = _mock_firestore_with_docs([_firestore_doc(warned), _firestore_doc(safe)])
    svc = RetrievalService(db=db, embedding_svc=_mock_embedding_svc(), max_retrieval_docs=5, rerank_top_k=3)

    async def lookup(god, verse_books=False, used=None):
        if used is not None:
            used["demote_cautions"] = mapping
        return "kali", []
    svc._resolve_deity_mapping = lookup
    stats: dict = {}
    results = await svc.retrieve("I need money", god="kali", stats=stats,
                                 **({} if override is None else {"demote_cautions": override}))
    assert [c.chunk_id for c in results] == [first, "safe" if first == "warned" else "warned"]
    assert stats["demote_cautions"] is (first == "safe")     # the turn log shows the arm used



@pytest.mark.asyncio
async def test_hyde_retries_once_before_falling_back():
    from types import SimpleNamespace
    from app.services.retrieval import RetrievalService

    calls = {"n": 0}

    class Models:
        async def generate_content(self, **_kw):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return SimpleNamespace(text="Do your duty without fear.")

    svc = RetrievalService.__new__(RetrievalService)
    svc._genai = SimpleNamespace(aio=SimpleNamespace(models=Models()))
    assert await svc._hyde("naukri gayi", "Krishna", "the Bhagavad Gita") == "Do your duty without fear."
    assert calls["n"] == 2
