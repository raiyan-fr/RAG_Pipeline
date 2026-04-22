#!/usr/bin/env python3
"""
Generate and register an API key in Firestore.

This CLI is for BOOTSTRAP ONLY — use the admin panel (POST /admin/api/api-keys)
for day-to-day key management once you have one key to log in with.

Usage:
    python scripts/create_api_key.py --project my-project-id --name "dev-key"
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        project_root = Path(__file__).resolve().parents[1]
        load_dotenv(project_root / ".env", override=False)
    except Exception:
        return


async def _run(project: str, name: str, database: str) -> None:
    # Import late so --help works without any google-cloud deps installed
    from google.cloud.firestore_v1 import AsyncClient

    # Make sure the app's logger + imports resolve
    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from app.services.api_key_service import create_api_key  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)
    result = await create_api_key(db=db, name=name, created_by="cli")

    print("\n✅ API key created successfully!")
    print(f"   Name    : {result['name']}")
    print(f"   Key     : {result['raw_key']}")
    print(f"   Created : {result['created_at']}")
    print("\n⚠️  Store this key securely — it will NOT be shown again.\n")
    print(f"Use it in requests as the header: X-API-Key: {result['raw_key']}\n")


def main() -> None:
    _load_env()
    parser = argparse.ArgumentParser(description="Create a HareHareAI API key")
    parser.add_argument("--project", required=True, help="GCP project ID")
    parser.add_argument("--name", required=True, help="Descriptive name for this key")
    parser.add_argument(
        "--database",
        default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai",
        help="Firestore database (must match FIRESTORE_AI_DATABASE used by the app)",
    )
    args = parser.parse_args()

    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)
    asyncio.run(_run(args.project, args.name, args.database))


if __name__ == "__main__":
    main()

# #!/usr/bin/env python3
# """
# Generate and register an API key in Firestore.

# Usage:
#     python scripts/create_api_key.py --project my-project-id --name "dev-key"
# """
# import argparse
# import hashlib
# import os
# import secrets
# from datetime import datetime


# def _load_env() -> None:
#     try:
#         from pathlib import Path

#         from dotenv import load_dotenv

#         project_root = Path(__file__).resolve().parents[1]
#         load_dotenv(project_root / ".env", override=False)
#     except Exception:
#         return


# def main() -> None:
#     _load_env()
#     parser = argparse.ArgumentParser(description="Create a HareHareAI API key")
#     parser.add_argument("--project", required=True, help="GCP project ID")
#     parser.add_argument("--name", required=True, help="Descriptive name for this key")
#     parser.add_argument("--region", default="asia-south1", help="GCP region")
#     parser.add_argument(
#         "--database",
#         default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai",
#         help="Firestore database (must match FIRESTORE_AI_DATABASE used by the app)",
#     )
#     args = parser.parse_args()

#     os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)

#     from google.cloud import firestore

#     db = firestore.Client(project=args.project, database=args.database)

#     raw_key = secrets.token_hex(32)
#     key_hash = hashlib.sha256(raw_key.encode()).hexdigest()

#     db.collection("api_keys").document(key_hash).set(
#         {
#             "name": args.name,
#             "active": True,
#             "created_at": datetime.utcnow(),
#         }
#     )

#     print("\n✅ API key created successfully!")
#     print(f"   Name    : {args.name}")
#     print(f"   Key     : {raw_key}")
#     print("\n⚠️  Store this key securely — it will NOT be shown again.\n")
#     print(f"Use it in requests as the header: X-API-Key: {raw_key}")


# if __name__ == "__main__":
#     main()
