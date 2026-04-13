#!/usr/bin/env python3
"""
Bulk ingest scripture text files into HareHareAI.

File naming convention: Title_language.txt  (e.g. BhagavadGita_sa.txt)
Underscores in title are replaced with spaces.

Usage:
    python scripts/ingest_bulk.py --project my-project --dir ./data/scriptures
"""
import argparse
import asyncio
import os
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


async def ingest_all(project: str, data_dir: Path, region: str, database: str) -> None:
    os.environ["GOOGLE_CLOUD_PROJECT"] = project

    import vertexai  # noqa: PLC0415
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    from app.config import get_settings  # noqa: PLC0415
    from app.dependencies import get_embedding_service, get_retrieval_service  # noqa: PLC0415
    from app.services.ingestion import IngestionService  # noqa: PLC0415
    from app.utils.logging import setup_logging  # noqa: PLC0415

    setup_logging("INFO")
    vertexai.init(project=project, location=region)

    settings = get_settings()
    db = AsyncClient(project=project, database=database)
    embedding_svc = get_embedding_service()
    retrieval_svc = get_retrieval_service()
    svc = IngestionService(db, embedding_svc, retrieval_svc, settings.chunk_size, settings.chunk_overlap)

    txt_files = sorted(data_dir.glob("*.txt"))
    if not txt_files:
        print(f"No .txt files found in {data_dir}")
        sys.exit(1)

    print(f"Found {len(txt_files)} files to ingest\n")

    for i, path in enumerate(txt_files, 1):
        stem = path.stem
        parts = stem.rsplit("_", 1)
        title = parts[0].replace("_", " ")
        language = parts[1] if len(parts) == 2 else "auto"

        print(f"[{i}/{len(txt_files)}] Ingesting: {title} ({language}) ... ", end="", flush=True)
        text = path.read_text(encoding="utf-8", errors="replace")
        doc = await svc.ingest_document(
            title=title,
            text=text,
            source=str(path),
            language=language,
            metadata={"filename": path.name},
        )
        status = "✅" if doc.status == "ready" else "❌"
        print(f"{status} {doc.total_chunks} chunks")

    print("\n🕉️  Bulk ingestion complete!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Bulk ingest scripture files")
    parser.add_argument("--project", required=True)
    parser.add_argument("--dir", required=True, type=Path)
    parser.add_argument("--region", default="asia-south1")
    parser.add_argument(
        "--database",
        default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai",
        help="Firestore database (must match FIRESTORE_AI_DATABASE used by the app)",
    )
    args = parser.parse_args()

    if not args.dir.is_dir():
        print(f"Directory not found: {args.dir}")
        sys.exit(1)

    asyncio.run(ingest_all(args.project, args.dir, args.region, args.database))


if __name__ == "__main__":
    main()
