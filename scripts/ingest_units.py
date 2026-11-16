#!/usr/bin/env python3
"""Ingest a verse-units JSONL file (one verse per line) through IngestionService.ingest_units.

Each line: {"book", "title", "god", "chapter", "verse", "hi", "en"} + optional "original",
"speaker", "never_quote", "review_status", ... (everything but the texts lands in chunk metadata).

  python scripts/ingest_units.py --units FILE.jsonl --dry-run          # no credentials, no writes, no cost
  python scripts/ingest_units.py --units FILE.jsonl --project harehare-d441a
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.services.ingestion import IngestionService  # noqa: E402


async def run(a: argparse.Namespace) -> None:
    units = [json.loads(s) for s in a.units.read_text(encoding="utf-8").splitlines() if s.strip()]
    skipped = sum(bool(u.get("never_quote")) for u in units)
    print(f"{len(units)} units, {skipped} never_quote (not stored); per book: {dict(Counter(u['book'] for u in units))}")

    if a.dry_run:
        ids = await IngestionService(None, None, None).ingest_units(units, dry_run=True)
        print(f"DRY RUN: would write {len(ids)} chunks, e.g. {ids[:3]} ... {ids[-1:]}")
        return

    import vertexai  # noqa: PLC0415
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    from app.dependencies import get_embedding_service  # noqa: PLC0415
    from app.services.retrieval import RetrievalService  # noqa: PLC0415

    os.environ["GOOGLE_CLOUD_PROJECT"] = a.project
    vertexai.init(project=a.project, location=a.region)
    db = AsyncClient(project=a.project, database=a.database)
    emb = get_embedding_service()
    ids = await IngestionService(db, emb, RetrievalService(db, emb)).ingest_units(units)
    print(f"wrote {len(ids)} chunks to {a.database}/chunks")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--units", type=Path, required=True)
    ap.add_argument("--project")
    ap.add_argument("--region", default=os.getenv("GOOGLE_CLOUD_REGION") or "asia-south1")
    ap.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    if not a.dry_run and not a.project:
        ap.error("--project is required for a real run")
    asyncio.run(run(a))


if __name__ == "__main__":
    main()
