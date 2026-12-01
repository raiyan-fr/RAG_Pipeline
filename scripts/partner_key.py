#!/usr/bin/env python3
"""[RG-H180] Mint the outside team's read-only partner key. The raw key prints ONCE.

The key reads only what auth.partner_may allows (passages, prompts, personas, practice
maps, switches, quality numbers), never writes and never chats. It shows in the panel's
API key list, where it can be revoked like any key.

    venv/bin/python -m scripts.partner_key --name vapronix-partner --days 90
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timedelta, timezone

from app.services import api_key_service

PROJECT = "harehare-d441a"
RAG_DB = "harehare-ai"


async def run(name: str, days: int | None) -> dict:
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    expires = datetime.now(timezone.utc) + timedelta(days=days) if days else None
    return await api_key_service.create_api_key(
        AsyncClient(project=PROJECT, database=RAG_DB), name,
        created_by="cli:partner_key", expires_at=expires, role="partner")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--name", required=True, help="who holds it, e.g. vapronix-partner")
    ap.add_argument("--days", type=int, default=None, help="expires after N days (default: never)")
    a = ap.parse_args(argv)
    out = asyncio.run(run(a.name, a.days))
    print(f"partner key for {out['name']} (expires {out['expires_at'] or 'never'}), shown once:\n{out['raw_key']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
