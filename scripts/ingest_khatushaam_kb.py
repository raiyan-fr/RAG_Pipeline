#!/usr/bin/env python3
"""
ISOLATED block-aligned ingest for the Khatu Shyam Knowledge Base v3.

WHY A SEPARATE SCRIPT (not scripts/ingest_bulk.py):
  The KB is not scripture prose — it is a set of pre-composed WISDOM blocks, one
  per problem, each carrying 3 variants x 3 languages and (some) a "> " verse the
  persona tells the model to "copy EXACTLY". The default IngestionService uses a
  512-token, whitespace-collapsing, sentence-greedy chunker that would (a) flatten
  the verse blockquotes and (b) fragment each block across several chunks — so
  retrieval would return partial blocks. This script instead stores ONE block =
  ONE chunk, VERBATIM (newlines + verses preserved), embedded on its MATCH
  triggers so it retrieves precisely.

ISOLATION GUARANTEE:
  This writes into the SAME `chunks` / `documents` collections using the SAME
  DocumentChunk schema, embedding model and RetrievalService.store_chunk path
  that retrieval already reads — the ONLY difference is block-vs-sentence
  splitting. It does NOT import, modify, or run IngestionService or
  ScriptureChunker, and it does NOT touch any other deity's data. Every other
  corpus and every future normal ingest keeps using the default 512-token
  pipeline unchanged. Retrieval reads these (larger) block-chunks identically —
  find_nearest is agnostic to chunk size.

WHAT IT PRODUCES:
  metadata.god  = "khatushaam"   (so retrieval's corpus_god filter matches)
  metadata.book = "wisdomkb"     (so deity_mappings allowed_books=["wisdomkb"] matches)
  one documents/{doc_id} parent record + one chunk per KB block.

Usage:
  python scripts/ingest_khatushaam_kb.py --project harehare-d441a --dry-run
  python scripts/ingest_khatushaam_kb.py --project harehare-d441a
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

DEFAULT_KB = PROJECT_ROOT / "data" / "khatushaam_kb_v3" / "khatushaam_wisdomkb.txt"
GOD = "khatushaam"
# BOOK is BOTH the retrieval filter key (deity_mappings.allowed_books) AND the
# user-facing source: the app's ScriptureTicker reads allowed_books and title-
# cases it ("skanda puran" → "Skanda Puran"). Keep it lowercase so the retrieval
# filter (which lowercases allowed_books) matches the stored metadata.book.
BOOK = "skanda puran"
# Human title shown on the per-message source chip (Chat.tsx prefers `title`).
SOURCE_TITLE = "Skanda Puran"

_SEP_RE = re.compile(r"^[═=]{3,}\s*$")            # ═══ / === separator lines
_BLOCK_HEADER_RE = re.compile(r"^(BLOCK\s+\S|FALLBACK\b)", re.IGNORECASE)
_MATCH_RE = re.compile(r"^MATCH:\s*(.*)$", re.IGNORECASE)
_SOURCE_RE = re.compile(r"^SOURCE:", re.IGNORECASE)
# meta section headers that are neither blocks nor content
_META_LINE_RE = re.compile(
    r"^(SINGLE-VARIANT BLOCKS|APPENDIX|Verses used|NOTE ON \{variant\}|HOW TO USE)",
    re.IGNORECASE,
)


class KBBlock:
    def __init__(self, block_id: str, title: str, match: str, text: str):
        self.block_id = block_id
        self.title = title
        self.match = match
        self.text = text

    def embed_input(self) -> str:
        """What we embed on: the block title + its MATCH triggers (multilingual
        keywords → precise cosine match against a user's problem in EN/HI/Hinglish)
        + the first natural sentence for a little prose signal. We STORE the full
        verbatim block; we only EMBED on this compact, high-signal surface."""
        first_en = ""
        for line in self.text.splitlines():
            if line.strip().startswith("(EN)"):
                first_en = re.sub(r"^\(EN\)\s*", "", line.strip())
                first_en = re.split(r"(?<=[.?!])\s", first_en)[0]
                break
        parts = [self.title]
        if self.match:
            parts.append(self.match)
        if first_en:
            parts.append(first_en)
        return "\n".join(parts)


def parse_blocks(raw: str) -> list[KBBlock]:
    """Split the KB into blocks on BLOCK/FALLBACK headers (robust to the
    single-variant section not being ═══-separated). Strips separators, the
    SINGLE-VARIANT/APPENDIX/HOW-TO meta lines, and per-block SOURCE: lines. Cuts
    everything from APPENDIX onward."""
    lines = raw.splitlines()

    # Cut the trailing APPENDIX (author reference, must never be retrieved).
    for i, ln in enumerate(lines):
        if ln.strip().upper().startswith("APPENDIX"):
            lines = lines[:i]
            break

    blocks: list[KBBlock] = []
    cur: list[str] | None = None      # current block's kept content lines
    cur_title = ""
    cur_match = ""

    def flush() -> None:
        nonlocal cur, cur_title, cur_match
        if cur is None:
            return
        text = "\n".join(cur).strip()
        if text and cur_title:
            m = re.match(r"^(?:BLOCK\s+)?([0-9]+[a-z]?|FALLBACK)", cur_title, re.IGNORECASE)
            bid = (m.group(1) if m else cur_title).lower()
            blocks.append(KBBlock(bid, cur_title, cur_match, text))
        cur, cur_title, cur_match = None, "", ""

    for ln in lines:
        s = ln.strip()
        if _SEP_RE.match(s):
            continue
        if _BLOCK_HEADER_RE.match(s):
            flush()
            cur = [ln.rstrip()]
            cur_title = s
            cur_match = ""
            continue
        if cur is None:
            # preamble before the first block (HOW TO USE / NOTE) → discard
            continue
        if _META_LINE_RE.match(s):
            continue
        if _SOURCE_RE.match(s):
            continue
        mm = _MATCH_RE.match(s)
        if mm:
            cur_match = mm.group(1).strip()
        cur.append(ln.rstrip())

    flush()
    return blocks


async def run(project: str, region: str, database: str, kb_path: Path, dry_run: bool) -> None:
    raw = kb_path.read_text(encoding="utf-8")
    blocks = parse_blocks(raw)

    print(f"Parsed {len(blocks)} KB blocks from {kb_path.name}\n")
    for b in blocks:
        has_verse = "> " in b.text or ">" in b.text and "—" in b.text
        print(f"  block {b.block_id:>8s}  chars={len(b.text):5d}  verse={'Y' if ('> ' in b.text) else 'n'}  {b.title[:60]}")
    if dry_run:
        print("\nDRY RUN — no embedding, no writes. Sample embed-input for first block:\n")
        if blocks:
            print("----\n" + blocks[0].embed_input() + "\n----")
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

    # Embed all blocks in one batched call (order preserved).
    embeddings = await embedding_svc.embed_batch([b.embed_input() for b in blocks])
    assert len(embeddings) == len(blocks)

    for idx, (b, emb) in enumerate(zip(blocks, embeddings)):
        meta = {
            "title": SOURCE_TITLE,
            "source": source,
            "filename": kb_path.name,
            "god": GOD,
            "book": BOOK,
            "scripture": BOOK,
            "block": b.block_id,
            "language": "mul",
        }
        chunk = DocumentChunk(
            chunk_id=str(uuid.uuid4()),
            doc_id=doc_id,
            text=b.text,
            embedding=emb,
            language="mul",
            god=GOD,
            scripture=BOOK,
            chunk_index=idx,
            char_start=0,
            char_end=len(b.text),
            metadata=meta,
        )
        await retrieval_svc.store_chunk(chunk)
        print(f"  stored block {b.block_id:>8s}  chunk_index={idx}")

    # Parent document record (so list_scriptures / analytics show the book).
    doc = Document(
        doc_id=doc_id,
        title=SOURCE_TITLE,
        source=source,
        language="mul",
        total_chunks=len(blocks),
        status="ready",
        metadata={"god": GOD, "book": BOOK, "scripture": BOOK,
                  "filename": kb_path.name, "language": "mul"},
    )
    doc.updated_at = datetime.utcnow()
    await db.collection("documents").document(doc_id).set(doc.model_dump())

    print(f"\n✅ Ingested {len(blocks)} blocks as god={GOD!r} book={BOOK!r} doc_id={doc_id}")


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
