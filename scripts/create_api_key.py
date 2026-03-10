#!/usr/bin/env python3
"""
Generate and register an API key in Firestore.

Usage:
    python scripts/create_api_key.py --project my-project-id --name "dev-key"
"""
import argparse
import hashlib
import os
import secrets
from datetime import datetime


def main() -> None:
    parser = argparse.ArgumentParser(description="Create a HareHareAI API key")
    parser.add_argument("--project", required=True, help="GCP project ID")
    parser.add_argument("--name", required=True, help="Descriptive name for this key")
    parser.add_argument("--region", default="asia-south1", help="GCP region")
    parser.add_argument("--database", default="(default)", help="Firestore database")
    args = parser.parse_args()

    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)

    from google.cloud import firestore  # noqa: PLC0415

    db = firestore.Client(project=args.project, database=args.database)

    raw_key = secrets.token_hex(32)
    key_hash = hashlib.sha256(raw_key.encode()).hexdigest()

    db.collection("api_keys").document(key_hash).set(
        {
            "name": args.name,
            "active": True,
            "created_at": datetime.utcnow(),
        }
    )

    print("\n✅ API key created successfully!")
    print(f"   Name    : {args.name}")
    print(f"   Key     : {raw_key}")
    print("\n⚠️  Store this key securely — it will NOT be shown again.\n")
    print(f"Use it in requests as the header: X-API-Key: {raw_key}")


if __name__ == "__main__":
    main()
