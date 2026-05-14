#!/usr/bin/env python3
"""One-time script to backfill `god` and `scripture` fields on existing Firestore chunks.

Chunks ingested before the multi-scripture-per-god feature was added have no
`god` field. This script reads the `title` stored in each chunk's metadata and
maps it to a god using a caller-supplied JSON mapping.

Usage:
    python scripts/backfill_god.py \\
        --project harehare-d441a \\
        --title-to-god '{
            "Bhagavad Gita":  "krishna",
            "Mahabharata":    "krishna",
            "Ramayana":       "rama",
            "Shiva Purana":   "shiva",
            "Vishnu Purana":  "vishnu",
            "Devi Mahatmya":  "devi"
        }'

Options:
    --dry-run   Print what would be updated without writing to Firestore.
    --database  Firestore database name (default: harehare-ai).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=False)
except Exception:
    pass


async def backfill(
    project: str,
    database: str,
    title_map: dict[str, str],
    dry_run: bool,
) -> None:
    from google.cloud.firestore_v1.async_client import AsyncClient  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)
    col = db.collection("chunks")

    updated = 0
    skipped = 0
    unknown = 0

    print(f"Scanning chunks collection (project={project}, db={database}) ...")
    if dry_run:
        print("DRY RUN — no writes will be made.\n")

    async for doc in col.stream():
        data = doc.to_dict() or {}
        title = (data.get("metadata") or {}).get("title", "")
        god = title_map.get(title)

        if god is None:
            unknown += 1
            continue

        scripture = title.lower().replace(" ", "_")

        # Skip if already set correctly
        if data.get("god") == god and data.get("scripture") == scripture:
            skipped += 1
            continue

        if dry_run:
            print(f"  WOULD UPDATE chunk={doc.id[:12]}… title={title!r} → god={god}, scripture={scripture}")
        else:
            await doc.reference.update({"god": god, "scripture": scripture})

        updated += 1

    print(
        f"\nDone. updated={updated}  skipped_already_set={skipped}  "
        f"unknown_title={unknown}"
    )
    if unknown:
        print(
            "Tip: titles with no mapping were left unchanged. "
            "Add them to --title-to-god to tag them."
        )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill god/scripture fields on existing Firestore chunks."
    )
    parser.add_argument("--project", required=True, help="GCP project ID")
    parser.add_argument(
        "--title-to-god",
        required=True,
        help='JSON object mapping chunk title → god, e.g. \'{"Bhagavad Gita":"krishna"}\'',
    )
    parser.add_argument(
        "--database",
        default="harehare-ai",
        help="Firestore database name (default: harehare-ai)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would change without writing to Firestore",
    )
    args = parser.parse_args()

    try:
        title_map: dict[str, str] = json.loads(args.title_to_god)
    except json.JSONDecodeError as exc:
        print(f"Invalid JSON for --title-to-god: {exc}")
        sys.exit(1)

    asyncio.run(backfill(args.project, args.database, title_map, args.dry_run))


if __name__ == "__main__":
    main()
