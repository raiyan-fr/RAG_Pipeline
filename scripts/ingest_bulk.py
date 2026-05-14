#!/usr/bin/env python3
"""
Bulk ingest scripture text files into HareHareAI.

File naming convention: {god}_{book}_{language}.txt
  e.g. krishna_gita_english.txt
       hanuman_hanumanchalisa_sanskrit.txt
       khatushaam_temple_hindi.txt

The script scans the given directory (non-recursively by default) for .txt files
matching this pattern. JSON metadata files and nested folders are ignored.

Usage:
    python scripts/ingest_bulk.py --project my-project --dir ./data/translated_corpus
    python scripts/ingest_bulk.py --project my-project --dir ./data/translated_corpus --recursive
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


# Languages we accept as the trailing token in the filename.
# Anything else gets treated as "auto" (and the token is folded back into the book name).
SUPPORTED_LANGUAGES = {
    "english": "en",
    "en": "en",
    "hindi": "hi",
    "hi": "hi",
    "sanskrit": "sa",
    "sa": "sa",
}


def parse_filename(stem: str) -> tuple[str, str, str]:
    """
    Parse `{god}_{book}_{language}` into (god, book, language_code).

    Rules:
      - The trailing token must be a known language; otherwise language='auto'
        and the full stem (minus god) is treated as the book.
      - The first token is the god/deity.
      - Everything in between is the book name. Underscores become spaces.

    Returns: (god, book, language_code)
    """
    parts = stem.split("_")

    if len(parts) < 2:
        # Single token -> treat as title, unknown god/language
        return ("", parts[0].replace("-", " "), "auto")

    last = parts[-1].lower()
    if last in SUPPORTED_LANGUAGES:
        language = SUPPORTED_LANGUAGES[last]
        body = parts[:-1]
    else:
        language = "auto"
        body = parts

    if len(body) == 1:
        return ("", body[0], language)

    god = body[0]
    book = " ".join(body[1:])
    return (god, book, language)


async def ingest_all(
    project: str,
    data_dir: Path,
    region: str,
    database: str,
    recursive: bool,
    dry_run: bool,
) -> None:
    os.environ["GOOGLE_CLOUD_PROJECT"] = project

    # Discover files first so --dry-run works without importing the app.
    pattern = "**/*.txt" if recursive else "*.txt"
    txt_files = sorted(data_dir.glob(pattern))

    if not txt_files:
        print(f"No .txt files found in {data_dir}")
        sys.exit(1)

    print(f"Found {len(txt_files)} file(s) to ingest from {data_dir}\n")

    if dry_run:
        print("DRY RUN — showing parsed metadata only:\n")
        for i, path in enumerate(txt_files, 1):
            god, book, language = parse_filename(path.stem)
            title = f"{god.title()} - {book.title()}" if god else book.title()
            print(f"  [{i:>3}] {path.name}")
            print(f"        god={god or '(none)'}  book='{book}'  lang={language}")
            print(f"        title -> '{title}'")
        return

    # Real run — import the heavy deps now.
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
    svc = IngestionService(
        db, embedding_svc, retrieval_svc, settings.chunk_size, settings.chunk_overlap
    )

    ok = 0
    failed = 0
    for i, path in enumerate(txt_files, 1):
        god, book, language = parse_filename(path.stem)
        title = f"{god.title()} - {book.title()}" if god else book.title()

        print(
            f"[{i}/{len(txt_files)}] Ingesting: {title} ({language}) ... ",
            end="",
            flush=True,
        )

        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            if not text.strip():
                print("⚠️  skipped (empty file)")
                continue

            doc = await svc.ingest_document(
                title=title,
                text=text,
                source=str(path),
                language=language,
                metadata={
                    "filename": path.name,
                    "god": god,
                    "book": book,
                    "scripture": book.lower().replace(" ", "_") if book else None,
                    "language": language,
                },
            )
            status = "✅" if doc.status == "ready" else "❌"
            print(f"{status} {doc.total_chunks} chunks")
            if doc.status == "ready":
                ok += 1
            else:
                failed += 1
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"❌ error: {e}")

    print(f"\n🕉️  Bulk ingestion complete! ok={ok}  failed={failed}  total={len(txt_files)}")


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
    parser.add_argument(
        "--recursive",
        action="store_true",
        help="Recurse into subdirectories when discovering .txt files",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Parse filenames and print what would be ingested, without touching Firestore",
    )
    args = parser.parse_args()

    if not args.dir.is_dir():
        print(f"Directory not found: {args.dir}")
        sys.exit(1)

    asyncio.run(
        ingest_all(
            args.project,
            args.dir,
            args.region,
            args.database,
            args.recursive,
            args.dry_run,
        )
    )


if __name__ == "__main__":
    main()

# #!/usr/bin/env python3
# """
# Bulk ingest scripture text files into HareHareAI.

# File naming convention: Title_language.txt  (e.g. BhagavadGita_sa.txt)
# Underscores in title are replaced with spaces.

# Usage:
#     python scripts/ingest_bulk.py --project my-project --dir ./data/scriptures
# """
# import argparse
# import asyncio
# import os
# import sys
# from pathlib import Path

# PROJECT_ROOT = Path(__file__).resolve().parents[1]
# if str(PROJECT_ROOT) not in sys.path:
#     sys.path.insert(0, str(PROJECT_ROOT))

# try:
#     from dotenv import load_dotenv

#     load_dotenv(PROJECT_ROOT / ".env", override=False)
# except Exception:
#     pass


# async def ingest_all(project: str, data_dir: Path, region: str, database: str) -> None:
#     os.environ["GOOGLE_CLOUD_PROJECT"] = project

#     import vertexai  # noqa: PLC0415
#     from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

#     from app.config import get_settings  # noqa: PLC0415
#     from app.dependencies import get_embedding_service, get_retrieval_service  # noqa: PLC0415
#     from app.services.ingestion import IngestionService  # noqa: PLC0415
#     from app.utils.logging import setup_logging  # noqa: PLC0415

#     setup_logging("INFO")
#     vertexai.init(project=project, location=region)

#     settings = get_settings()
#     db = AsyncClient(project=project, database=database)
#     embedding_svc = get_embedding_service()
#     retrieval_svc = get_retrieval_service()
#     svc = IngestionService(db, embedding_svc, retrieval_svc, settings.chunk_size, settings.chunk_overlap)

#     txt_files = sorted(data_dir.glob("*.txt"))
#     if not txt_files:
#         print(f"No .txt files found in {data_dir}")
#         sys.exit(1)

#     print(f"Found {len(txt_files)} files to ingest\n")

#     for i, path in enumerate(txt_files, 1):
#         stem = path.stem
#         parts = stem.rsplit("_", 1)
#         title = parts[0].replace("_", " ")
#         language = parts[1] if len(parts) == 2 else "auto"

#         print(f"[{i}/{len(txt_files)}] Ingesting: {title} ({language}) ... ", end="", flush=True)
#         text = path.read_text(encoding="utf-8", errors="replace")
#         doc = await svc.ingest_document(
#             title=title,
#             text=text,
#             source=str(path),
#             language=language,
#             metadata={"filename": path.name},
#         )
#         status = "✅" if doc.status == "ready" else "❌"
#         print(f"{status} {doc.total_chunks} chunks")

#     print("\n🕉️  Bulk ingestion complete!")


# def main() -> None:
#     parser = argparse.ArgumentParser(description="Bulk ingest scripture files")
#     parser.add_argument("--project", required=True)
#     parser.add_argument("--dir", required=True, type=Path)
#     parser.add_argument("--region", default="asia-south1")
#     parser.add_argument(
#         "--database",
#         default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai",
#         help="Firestore database (must match FIRESTORE_AI_DATABASE used by the app)",
#     )
#     args = parser.parse_args()

#     if not args.dir.is_dir():
#         print(f"Directory not found: {args.dir}")
#         sys.exit(1)

#     asyncio.run(ingest_all(args.project, args.dir, args.region, args.database))


# if __name__ == "__main__":
#     main()
