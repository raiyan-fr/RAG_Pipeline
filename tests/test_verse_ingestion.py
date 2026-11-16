"""Verse-level ingestion: one chunk per verse, fixed ID, all languages in one chunk."""
from __future__ import annotations

import pytest

from app.services.ingestion import IngestionService


class FakeEmbedder:
    def __init__(self):
        self.texts: list[str] = []

    async def embed_batch(self, texts):
        self.texts += texts
        return [[0.1] * 768 for _ in texts]


class FakeStore:
    def __init__(self):
        self.chunks = []

    async def store_chunk(self, chunk):
        self.chunks.append(chunk)


class FakeDB:
    """Records Firestore writes as {"collection/doc_id": data}."""

    def __init__(self):
        self.writes: dict[str, dict] = {}

    def collection(self, name):
        db = self

        class _Doc:
            def __init__(self, doc_id):
                self.path = f"{name}/{doc_id}"

            async def set(self, data):
                db.writes[self.path] = data

        class _Col:
            def document(self, doc_id):
                return _Doc(doc_id)

        return _Col()


def make_svc(db=None):
    db = db or FakeDB()
    store, emb = FakeStore(), FakeEmbedder()
    return IngestionService(db=db, embedding_svc=emb, retrieval_svc=store), store, emb


def unit(**over):
    u = {
        "book": "sundarkand_tulsidas", "title": "Sundarkand (Tulsidas)", "god": "hanuman",
        "chapter": 5, "verse": "1",
        "original": "राम काजु कीन्हें बिनु मोहि कहाँ बिश्राम",
        "hi": "राम का काम किए बिना मुझे विश्राम कहाँ",
        "en": "Where is rest for me until Ram's work is done?",
        "speaker": "Hanuman",
    }
    u.update(over)
    return u


@pytest.mark.asyncio
async def test_reingesting_a_verse_reuses_its_chunk_id():
    svc, store, _ = make_svc()
    await svc.ingest_units([unit()])
    await svc.ingest_units([unit()])
    assert [c.chunk_id for c in store.chunks] == ["sundarkand_tulsidas:5:1", "sundarkand_tulsidas:5:1"]


@pytest.mark.asyncio
async def test_verse_chunk_carries_what_search_and_chat_read():
    # search filters metadata.god + metadata.book; the chat labels a passage "<title> Ch.<chapter> v.<verse>"
    svc, store, _ = make_svc()
    await svc.ingest_units([unit()])
    md = store.chunks[0].metadata
    assert (md["god"], md["book"], md["title"], md["chapter"], md["verse"], md["speaker"]) == (
        "hanuman", "sundarkand_tulsidas", "Sundarkand (Tulsidas)", 5, "1", "Hanuman")


@pytest.mark.asyncio
async def test_chat_sees_original_hindi_and_english_of_the_verse():
    svc, store, _ = make_svc()
    await svc.ingest_units([unit()])
    text = store.chunks[0].text
    for part in ("राम काजु कीन्हें बिनु मोहि कहाँ बिश्राम", "राम का काम किए बिना मुझे विश्राम कहाँ",
                 "Where is rest for me until Ram's work is done?"):
        assert part in text


@pytest.mark.asyncio
async def test_search_vector_is_built_from_title_and_meaning_not_the_original():
    svc, _, emb = make_svc()
    await svc.ingest_units([unit()])
    embedded = emb.texts[0]
    assert "Sundarkand (Tulsidas) 5.1" in embedded
    assert "राम का काम किए बिना मुझे विश्राम कहाँ" in embedded
    assert "Where is rest for me until Ram's work is done?" in embedded
    assert "कीन्हें बिनु" not in embedded


@pytest.mark.asyncio
async def test_never_quote_verse_is_not_stored_or_embedded():
    # e.g. the TTD passages where Hanuman thinks of ending his life: must never reach a chat
    svc, store, emb = make_svc()
    ids = await svc.ingest_units([unit(verse="11", never_quote=True), unit(verse="12")])
    assert [c.chunk_id for c in store.chunks] == ["sundarkand_tulsidas:5:12"]
    assert ids == ["sundarkand_tulsidas:5:12"]
    assert len(emb.texts) == 1


@pytest.mark.asyncio
async def test_dry_run_reports_ids_but_writes_and_embeds_nothing():
    svc, store, emb = make_svc()
    ids = await svc.ingest_units([unit(verse="1"), unit(verse="2")], dry_run=True)
    assert ids == ["sundarkand_tulsidas:5:1", "sundarkand_tulsidas:5:2"]
    assert store.chunks == [] and emb.texts == []


@pytest.mark.asyncio
async def test_two_verses_with_the_same_reference_stop_the_ingest():
    # a parser slip (e.g. an OCR-garbled verse number) would otherwise overwrite one verse with another
    svc, store, _ = make_svc()
    with pytest.raises(ValueError, match="sundarkand_tulsidas:5:1"):
        await svc.ingest_units([unit(), unit(hi="दूसरा श्लोक")])
    assert store.chunks == []


@pytest.mark.asyncio
async def test_verse_chunk_uses_the_same_book_fields_as_older_verse_ingests():
    # scripts/ingest_ambe_devi_gita.py writes language "mul" and scripture = book; the panel and source list read them
    svc, store, _ = make_svc()
    await svc.ingest_units([unit()])
    assert (store.chunks[0].language, store.chunks[0].scripture) == ("mul", "sundarkand_tulsidas")


@pytest.mark.asyncio
async def test_each_book_gets_one_document_record_that_reingest_overwrites():
    db = FakeDB()
    svc, _, _ = make_svc(db)
    await svc.ingest_units([unit(verse="1"), unit(verse="2")])
    await svc.ingest_units([unit(verse="1"), unit(verse="2")])
    assert list(db.writes) == ["documents/sundarkand_tulsidas"]
    doc = db.writes["documents/sundarkand_tulsidas"]
    assert (doc["title"], doc["status"], doc["total_chunks"]) == ("Sundarkand (Tulsidas)", "ready", 2)
    assert (doc["metadata"]["god"], doc["metadata"]["book"]) == ("hanuman", "sundarkand_tulsidas")
