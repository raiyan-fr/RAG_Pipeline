#!/usr/bin/env python3
"""
ISOLATED block-aligned ingest for a hand-authored deity Knowledge Base
(Khatu Shyam v3 `BLOCK n` format, Sai Baba v3 `A1./B1.` entry format).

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
  python scripts/ingest_wisdom_kb.py --project harehare-d441a --dry-run
  python scripts/ingest_wisdom_kb.py --project harehare-d441a \
      --god saibaba --book "shri sai satcharitra" --title "Shri Sai Satcharitra" \
      --kb data/sai_baba/Sai_Baba_V3/Sai_Baba_KnowledgeBase_V3.md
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

_SEP_RE = re.compile(r"^[═=]{3,}\s*$")            # ═══ / === separator lines
# A block header is `BLOCK n` / `FALLBACK` (Khatu Shyam) or `A17.` / `B17.`
# (Sai Baba — one entry per teaching per language). The letter prefix is
# REQUIRED: a bare `1.` is a numbered HOW-TO-USE line, not an entry.
_BLOCK_HEADER_RE = re.compile(r"^(BLOCK\s+\S|FALLBACK\b|[A-Z]\d+\.\s)", re.IGNORECASE)
# The retrieval trigger line, whatever the KB calls it.
_MATCH_RE = re.compile(r"^(?:MATCH|FOR WHEN|कब):\s*(.*)$", re.IGNORECASE)
_SOURCE_RE = re.compile(r"^SOURCE:", re.IGNORECASE)
# meta section headers that are neither blocks nor content
_META_LINE_RE = re.compile(
    r"^(SINGLE-VARIANT BLOCKS|APPENDIX|Verses used|NOTE ON \{variant\}|HOW TO USE|SECTION [AB]\b)",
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
            m = re.match(r"^(?:BLOCK\s+)?([A-Z]?[0-9]+[a-z]?|FALLBACK)", cur_title, re.IGNORECASE)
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


def join_ab(blocks: list[KBBlock]) -> list[KBBlock]:
    """[R-M65] One passage per teaching: `a{n}` (English) + `b{n}` (Hindi + ROMAN) → `{n}`.
    Stored apart, one teaching took two passage ids and search could hand the model only
    one language's half. A teaching missing its other half stops the run."""
    by_id = {b.block_id: b for b in blocks}
    nums = sorted({b.block_id[1:] for b in blocks if b.block_id[:1] in "ab"}, key=int)
    missing = [f"{x}{n}" for n in nums for x in "ab" if f"{x}{n}" not in by_id]
    if missing or len(by_id) != 2 * len(nums):
        raise ValueError(f"unpaired KB blocks: missing {missing}, extra "
                         f"{sorted(set(by_id) - {f'{x}{n}' for n in nums for x in 'ab'})}")
    return [
        KBBlock(n, by_id[f"a{n}"].title + "\n" + by_id[f"b{n}"].title,
                by_id[f"a{n}"].match + "\n" + by_id[f"b{n}"].match,
                by_id[f"a{n}"].text + "\n\n" + by_id[f"b{n}"].text)
        for n in nums
    ]


async def run(
    project: str,
    region: str,
    database: str,
    kb_path: Path,
    dry_run: bool,
    god: str,
    book: str,
    source_title: str,
    language: str,
    join: bool = False,
) -> None:
    raw = kb_path.read_text(encoding="utf-8")
    blocks = parse_blocks(raw)
    if join:
        blocks = join_ab(blocks)

    print(f"Parsed {len(blocks)} KB blocks from {kb_path.name}\n")
    for b in blocks:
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
            "title": source_title,
            "source": source,
            "filename": kb_path.name,
            "god": god,
            "book": book,
            "scripture": book,
            "block": b.block_id,
            "language": language,
        }
        chunk = DocumentChunk(
            chunk_id=str(uuid.uuid4()),
            doc_id=doc_id,
            text=b.text,
            embedding=emb,
            language=language,
            god=god,
            scripture=book,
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
        title=source_title,
        source=source,
        language=language,
        total_chunks=len(blocks),
        status="ready",
        metadata={"god": god, "book": book, "scripture": book,
                  "filename": kb_path.name, "language": language},
    )
    doc.updated_at = datetime.utcnow()
    await db.collection("documents").document(doc_id).set(doc.model_dump())

    print(f"\n✅ Ingested {len(blocks)} blocks as god={god!r} book={book!r} doc_id={doc_id}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", required=True)
    ap.add_argument("--region", default=os.getenv("GOOGLE_CLOUD_REGION") or "asia-south1")
    ap.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    ap.add_argument("--kb", type=Path, default=DEFAULT_KB)
    ap.add_argument("--god", default="khatushaam", help="metadata.god / deity_mappings corpus_god")
    # --book is BOTH the retrieval filter key (deity_mappings.allowed_books) AND the
    # user-facing source: the app's ScriptureTicker title-cases it ("skanda puran" →
    # "Skanda Puran"). Keep it lowercase so the retrieval filter (which lowercases
    # allowed_books) matches the stored metadata.book.
    ap.add_argument("--book", default="skanda puran", help="lowercase book id used by retrieval")
    # Human title shown on the per-message source chip (Chat.tsx prefers `title`).
    ap.add_argument("--title", default=None, help="display title (default: title-cased --book)")
    ap.add_argument("--language", default="mul")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--join-ab", action="store_true",
                    help="[R-M65] one passage per teaching: A{n} + B{n} joined")
    args = ap.parse_args()

    if not args.kb.is_file():
        print(f"KB file not found: {args.kb}")
        sys.exit(1)

    asyncio.run(run(
        args.project, args.region, args.database, args.kb, args.dry_run,
        args.god.lower().strip(), args.book.lower().strip(),
        args.title or args.book.title(), args.language, args.join_ab,
    ))


if __name__ == "__main__":
    main()
