#!/usr/bin/env python3
"""
ISOLATED verse-aligned ingest for Ambe Ma's Devi Gita KB.

WHY A SEPARATE SCRIPT (not scripts/ingest_bulk.py):
  The default IngestionService uses a 512-token, whitespace-collapsing,
  sentence-greedy chunker. On this corpus that is wrong in three ways:
    1. It packs ~5-8 verses into one chunk, so a chunk can no longer carry a
       single `Devi Gita <adhyaya>.<verse>` citation — and Ambe Ma's persona
       cites a precise verse number on every WISDOM turn.
    2. It collapses newlines, flattening the "> " shloka lines the persona
       copies verbatim into its blockquote.
    3. It has no notion of WHO speaks a verse. 113 of the 510 verses are Vyasa's
       third-person narration, not Ambe Ma's own words, and ch 1 is addressed to
       the GODS while ch 2-10 teach HIMAVAN. That has to ride on the chunk.
  So: ONE verse = ONE chunk, verbatim, with the citation/speaker/addressee as
  metadata.

ISOLATION GUARANTEE:
  Writes into the SAME `chunks` / `documents` collections using the SAME
  DocumentChunk schema, embedding model and RetrievalService.store_chunk path
  that retrieval already reads — the ONLY difference is verse-vs-sentence
  splitting. It does NOT import, modify, or run IngestionService or
  ScriptureChunker, and it does NOT touch any other deity's data.

WHAT IT PRODUCES:
  metadata.god  = "ambe"        (retrieval's corpus_god for deity key "ambe_maa")
  metadata.book = "devi gita"   (deity_mappings allowed_books=["devi gita"])
  one documents/{doc_id} parent record + one chunk per verse (510).

Usage:
  python scripts/ingest_ambe_devi_gita.py --project harehare-d441a --dry-run
  python scripts/ingest_ambe_devi_gita.py --project harehare-d441a
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=False)
except Exception:
    pass

DEFAULT_KB = PROJECT_ROOT / "data" / "ambe_devi_gita" / "ambe_devi_gita_kb.txt"
GOD = "ambe"
# BOOK is BOTH the retrieval filter key (deity_mappings.allowed_books) AND the
# user-facing source: the app's ScriptureTicker title-cases it ("devi gita" →
# "Devi Gita"). Keep it lowercase so the retrieval filter (which lowercases
# allowed_books) matches the stored metadata.book.
BOOK = "devi gita"
SOURCE_TITLE = "Devi Gita"

# 113 of the 510 verses are NOT Ambe Ma's speech — they are Vyasa narrating the
# frame story (plus Himavan/Janamejaya asking). She must never quote those as
# "I told the gods —", and in practice they actively poison retrieval: they win
# on surface lexical overlap. "my father died" retrieves 1.71 (`asmat-pitṝṇāṃ`,
# "of our ANCESTORS" — a false friend), and "naukri tension" retrieves 1.8
# (`duḥkhodadhau magnā rogagrastā`), both narration.
#
# So they are ingested under a SEPARATE book. deity_mappings/ambe_maa has
# allowed_books=['devi gita'], and retrieval already filters on book — so the
# narration is stored (recoverable, and available for a future "tell me the
# story" use) but never retrieved into a WISDOM turn. No shared-code change and
# no new Firestore index: it reuses the existing book filter. To re-enable it,
# add 'devi gita katha' to allowed_books.
BOOK_NARRATION = "devi gita katha"
SOURCE_TITLE_NARRATION = "Devi Gita (narration)"

# MULTILINE is load-bearing: re.split needs ^/$ to anchor per LINE, not per
# string, or the whole file comes back as a single block.
_SEP_RE = re.compile(r"^={10,}\s*$", re.MULTILINE)
_FIELD_RE = re.compile(r"^([A-Z][A-Z\- ]+):\s*(.*)$")
_VERSE_RE = re.compile(r"^VERSE\s+(\d+)\.(\d+)\s*$")


class VerseBlock:
    def __init__(self, chapter: int, verse: int, text: str, fields: dict[str, str],
                 devanagari: list[str]):
        self.chapter = chapter
        self.verse = verse
        self.text = text                  # the verbatim block, stored as-is
        self.fields = fields
        self.devanagari = devanagari

    @property
    def citation(self) -> str:
        return self.fields.get("CITATION", f"Devi Gita {self.chapter}.{self.verse}")

    @property
    def quotable(self) -> bool:
        return self.fields.get("QUOTABLE-AS-MINE", "").startswith("yes")

    def embed_input(self) -> str:
        """What we embed on. We STORE the full verbatim block; we EMBED on a
        compact, high-signal surface:
          • MEANING — the English gloss, when the source translation was tight
            enough to name this verse. This is what actually matches a user
            writing "my father died" in EN/HI/Hinglish.
          • the Devanagari shloka — always. Sanskrit is lexically close to Hindi,
            so it carries real signal for the multilingual embedder, and it is
            the ONLY signal for the ~79% of verses whose gloss range was too
            broad to attribute (see build_kb.py).
        The citation is NOT embedded: verse numbers are noise in vector space.
        """
        parts: list[str] = []
        meaning = self.fields.get("MEANING", "").strip()
        if meaning:
            parts.append(meaning)
        parts.extend(self.devanagari)
        return "\n".join(parts)


def parse_blocks(raw: str) -> list[VerseBlock]:
    """Split the KB on its ==== separators; keep only VERSE blocks (the file
    header has no VERSE line and is therefore dropped)."""
    blocks: list[VerseBlock] = []
    for chunk in _SEP_RE.split(raw):
        lines = [line for line in chunk.splitlines()]
        head = next((line for line in lines if _VERSE_RE.match(line.strip())), None)
        if not head:
            continue
        m = _VERSE_RE.match(head.strip())
        ch, vs = int(m.group(1)), int(m.group(2))
        fields: dict[str, str] = {}
        dev: list[str] = []
        for line in lines:
            s = line.strip()
            if s.startswith("> "):
                dev.append(s[2:].strip())
                continue
            fm = _FIELD_RE.match(s)
            if fm:
                fields[fm.group(1).strip()] = fm.group(2).strip()
        text = "\n".join(line.rstrip() for line in lines).strip()
        blocks.append(VerseBlock(ch, vs, text, fields, dev))
    return blocks

async def run(project: str, region: str, database: str, kb_path: Path, dry_run: bool) -> None:
    raw = kb_path.read_text(encoding="utf-8")
    blocks = parse_blocks(raw)

    quotable = sum(1 for b in blocks if b.quotable)
    glossed = sum(1 for b in blocks if b.fields.get("MEANING"))
    print(f"Parsed {len(blocks)} verse blocks from {kb_path.name}")
    print(f"  quotable as Ambe Ma's own words : {quotable}")
    print(f"  narration (not quotable)        : {len(blocks) - quotable}")
    print(f"  with an inline MEANING gloss    : {glossed}\n")

    by_ch: dict[int, int] = {}
    for b in blocks:
        by_ch[b.chapter] = by_ch.get(b.chapter, 0) + 1
    for ch in sorted(by_ch):
        print(f"  ch {ch:2d}: {by_ch[ch]:3d} verses")

    if dry_run:
        print("\nDRY RUN — no embedding, no writes.")
        sample = next(b for b in blocks if (b.chapter, b.verse) == (1, 56))
        print("\nSample stored TEXT for Devi Gita 1.56:\n----")
        print(sample.text)
        print("----\nSample EMBED INPUT for the same verse:\n----")
        print(sample.embed_input())
        print("----")
        return

    # Real run — heavy deps now.
    import vertexai  # noqa: PLC0415
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415
    from app.dependencies import get_embedding_service, get_retrieval_service  # noqa: PLC0415
    from app.models.document import Document, DocumentChunk  # noqa: PLC0415
    from app.utils.logging import setup_logging  # noqa: PLC0415

    os.environ["GOOGLE_CLOUD_PROJECT"] = project
    setup_logging("INFO")
    vertexai.init(project=project, location=region)

    db = AsyncClient(project=project, database=database)
    embedding_svc = get_embedding_service()
    retrieval_svc = get_retrieval_service()

    doc_id = str(uuid.uuid4())
    source = str(kb_path)

    # Embed in batches (order preserved within each batch).
    embeddings: list = []
    BATCH = 50
    for i in range(0, len(blocks), BATCH):
        part = blocks[i:i + BATCH]
        embeddings.extend(await embedding_svc.embed_batch([b.embed_input() for b in part]))
        print(f"  embedded {min(i + BATCH, len(blocks))}/{len(blocks)}")
    assert len(embeddings) == len(blocks)

    for idx, (b, emb) in enumerate(zip(blocks, embeddings)):
        book = BOOK if b.quotable else BOOK_NARRATION
        title = SOURCE_TITLE if b.quotable else SOURCE_TITLE_NARRATION
        meta = {
            "title": title,
            "source": source,
            "filename": kb_path.name,
            "god": GOD,
            "book": book,
            "scripture": book,
            "language": "mul",
            # verse-level provenance — lets the model cite exactly and lets a
            # future retrieval filter prefer verses Ambe Ma actually speaks.
            "chapter": b.chapter,
            "verse": b.verse,
            "citation": b.citation,
            "source_ref": b.fields.get("SOURCE-REF", ""),
            "speaker": b.fields.get("SPEAKER", ""),
            "quotable_as_deity": b.quotable,
            "addressed_to": b.fields.get("ADDRESSED-TO", ""),
        }
        chunk = DocumentChunk(
            chunk_id=str(uuid.uuid4()),
            doc_id=doc_id,
            text=b.text,
            embedding=emb,
            language="mul",
            god=GOD,
            scripture=book,
            chunk_index=idx,
            char_start=0,
            char_end=len(b.text),
            metadata=meta,
        )
        await retrieval_svc.store_chunk(chunk)
        if idx % 50 == 0 or idx == len(blocks) - 1:
            print(f"  stored {idx + 1}/{len(blocks)}  (latest: {b.citation})")

    # One parent document per book, so list_scriptures / analytics show both and
    # the narration is visible rather than hidden.
    n_wisdom = sum(1 for b in blocks if b.quotable)
    for bk, ttl, count in (
        (BOOK, SOURCE_TITLE, n_wisdom),
        (BOOK_NARRATION, SOURCE_TITLE_NARRATION, len(blocks) - n_wisdom),
    ):
        if not count:
            continue
        d = Document(
            doc_id=doc_id if bk == BOOK else str(uuid.uuid4()),
            title=ttl,
            source=source,
            language="mul",
            total_chunks=count,
            status="ready",
            metadata={"god": GOD, "book": bk, "scripture": bk,
                      "filename": kb_path.name, "language": "mul"},
        )
        d.updated_at = datetime.utcnow()
        await db.collection("documents").document(d.doc_id).set(d.model_dump())
        print(f"  document record: book={bk!r} chunks={count}")

    print(f"\n✅ Ingested {len(blocks)} verses as god={GOD!r}: "
          f"{n_wisdom} → {BOOK!r}, {len(blocks) - n_wisdom} → {BOOK_NARRATION!r}")
    print("   Next: deity_mappings/ambe_maa → corpus_god='ambe', allowed_books=['devi gita']")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--region", default=os.getenv("GOOGLE_CLOUD_REGION") or "asia-south1")
    ap.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    ap.add_argument("--kb", type=Path, default=DEFAULT_KB)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not args.kb.is_file():
        print(f"KB file not found: {args.kb}")
        sys.exit(1)

    asyncio.run(run(args.project, args.region, args.database, args.kb, args.dry_run))


if __name__ == "__main__":
    main()
