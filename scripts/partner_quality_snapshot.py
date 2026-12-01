#!/usr/bin/env python3
"""[RG-H180] Store one chat quality snapshot for the partner API (numbers only).

Same counts as scripts/repeat_report.py (god replies only, test accounts left out),
written to harehare-ai `partner_quality/{until}`; GET /admin/api/partner/quality serves
them. Firestore reads only, no model call.

    venv/bin/python -m scripts.partner_quality_snapshot --since 2026-11-24 --until 2026-12-01
    venv/bin/python -m scripts.partner_quality_snapshot --since 2026-11-24 --until 2026-12-01 --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json

from app.services import partner_data
from scripts.repeat_report import PROJECT, RAG_DB, _day, god_report, load, real_chats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--since", required=True, help="first day, UTC (inclusive)")
    ap.add_argument("--until", required=True, help="last day + 1, UTC (exclusive); also the snapshot id")
    ap.add_argument("--dry-run", action="store_true", help="print it, write nothing")
    a = ap.parse_args(argv)

    chats, accounts = asyncio.run(load(_day(a.since), _day(a.until)))
    real = real_chats(chats, accounts)
    snap = partner_data.quality_snapshot(god_report(real), a.since, a.until,
                                         people=len({c["uid"] for c in real if c["uid"]}))
    if a.dry_run:
        print(json.dumps(snap, ensure_ascii=False, indent=1))
        return 0
    from google.cloud import firestore  # noqa: PLC0415

    firestore.Client(project=PROJECT, database=RAG_DB).collection(
        partner_data.QUALITY_COLLECTION).document(a.until).set(snap)
    print(f"stored partner_quality/{a.until}: {len(snap['gods'])} gods, {snap['people']} people")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
