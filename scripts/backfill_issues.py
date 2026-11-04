#!/usr/bin/env python3
"""Backfill `devotee_issues` records from existing devotee_memory notes (V25 phase A).

Reads each note's ONGOING and REMEDIES lines and proposes problem records:
  - one record per ONGOING line (a line marked resolved is skipped);
  - a remedy becomes the active practice ONLY when the note has exactly ONE ongoing
    problem, and only the most recent remedy; the other remedies go to past_steps.
    With several ongoing problems, which remedy belongs to which is a guess, so
    none is attached;
  - at most 3 open per devotee+god: the least recently started are written as paused.
A note where safety.detect_crisis fires on ANY line is skipped whole.

DEFAULT IS --dry-run: it prints counts and writes a local JSON preview, touching
nothing in Firestore. --write exists for later and is NOT to be run as part of the
V25-A PR; the owner reviews the dry run first (spec section 4).

Usage:
    python scripts/backfill_issues.py --project <project> [--database harehare-ai] \\
        [--out backfill_issues_preview.json]
    python scripts/backfill_issues.py --from-json notes.json      # offline: [{"uid","god","memory"}]
    python scripts/backfill_issues.py --project <project> --write  # later, by the owner only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_HEADER_RE = re.compile(r"^(PERSON|ONGOING|REMEDIES|NOTES)\s*:\s*(.*)$", re.IGNORECASE)


def _section_lines(note: str, name: str) -> list[str]:
    """Lines under one heading (the heading line's own text included)."""
    out: list[str] = []
    active = False
    for raw in (note or "").splitlines():
        line = raw.strip()
        m = _HEADER_RE.match(line)
        if m:
            active = m.group(1).upper() == name
            line = m.group(2).strip()
        if active and line:
            out.append(line)
    return out


def _summary_of(line: str) -> str:
    # "2026-10-01 first mentioned: <problem> — <state>" -> "<problem>" (first 8 words)
    body = line.split("first mentioned:", 1)[-1].strip()
    body = re.sub(r"^\d{4}-\d{2}-\d{2}\s*:?\s*", "", body)
    body = re.split(r"\s[—-]\s", body, maxsplit=1)[0]
    return " ".join(body.split()[:8])


def _utc(day: str | None) -> datetime:
    if day:
        try:
            return datetime.fromisoformat(day).replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)


def records_from_note(uid: str, god: str, note: str) -> list[dict] | None:
    """Pure: the records one note would produce. None = note skipped (self-harm signal)."""
    from app.services import devotee_issues, safety  # noqa: PLC0415

    lines = (note or "").splitlines()
    if any(safety.detect_crisis(ln) for ln in lines):
        return None
    ongoing = [ln for ln in _section_lines(note, "ONGOING") if "resolved" not in ln.lower()]
    records: list[dict] = []
    for ln in ongoing:
        summary = _summary_of(ln)
        if not summary:
            continue
        d = _DATE_RE.match(ln)
        started = _utc(d.group(1) if d else None)
        rec = devotee_issues.new_issue(uid, god, summary, "other", "normal", started)
        # The person did chat about this before: one earlier visit, so the first chat
        # that follows is read as a return chat (devotee_issues.detect_return).
        rec["sessions"], rec["visits"] = ["backfill"], 1
        records.append(rec)
    if len(ongoing) == 1 and records:
        steps = []
        for ln in _section_lines(note, "REMEDIES"):
            d = _DATE_RE.match(ln)
            steps.append({"date": d.group(1) if d else None, "session_id": "backfill", "text": ln[:200]})
        if steps:
            # most recent by date (undated sort first); the later line wins a tie
            order = sorted(range(len(steps)), key=lambda i: (steps[i]["date"] or "", i))
            latest = steps[order[-1]]
            records[0]["active_practice"] = latest
            records[0]["past_steps"] = [steps[i] for i in order[:-1]]
    # limit of 3 open per devotee+god: the least recently started are paused
    records.sort(key=lambda r: r["started_at"])
    for r in records[:-devotee_issues.MAX_OPEN]:
        r["status"] = devotee_issues.STATUS_PAUSED
    return records


def _jsonable(rec: dict) -> dict:
    return json.loads(json.dumps(rec, default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o)))


async def run(args) -> None:
    notes = skipped_crisis = empty = created = 0
    preview: list[dict] = []
    db = None

    async def source():
        nonlocal db
        if args.from_json:
            for row in json.loads(Path(args.from_json).read_text(encoding="utf-8")):
                yield row
            return
        from google.cloud.firestore_v1.async_client import AsyncClient  # noqa: PLC0415

        db = AsyncClient(project=args.project, database=args.database)
        async for doc in db.collection("devotee_memory").stream():
            d = doc.to_dict() or {}
            yield {"uid": d.get("uid"), "god": d.get("god"), "memory": d.get("memory") or ""}

    from app.services import devotee_issues  # noqa: PLC0415

    async for row in source():
        uid, god, note = row.get("uid"), row.get("god"), row.get("memory") or ""
        if not uid or not god:
            continue
        notes += 1
        recs = records_from_note(uid, god, note)
        if recs is None:
            skipped_crisis += 1
            continue
        if not recs:
            empty += 1
            continue
        for r in recs:
            created += 1
            preview.append(_jsonable(r))
            if args.write and db is not None:
                await devotee_issues._save(db, r)
    Path(args.out).write_text(json.dumps(preview, indent=2, ensure_ascii=False), encoding="utf-8")
    mode = "WROTE" if args.write else "DRY RUN (nothing written to Firestore)"
    print(f"{mode}: notes={notes} skipped_crisis={skipped_crisis} no_ongoing={empty} "
          f"records={created}; preview file: {args.out}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", help="Firestore project (not needed with --from-json)")
    ap.add_argument("--database", default="harehare-ai")
    ap.add_argument("--from-json", help="offline: read notes from a JSON file instead of Firestore")
    ap.add_argument("--out", default="backfill_issues_preview.json")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="default: count and write a local JSON file")
    mode.add_argument("--write", action="store_true", help="write records to Firestore (owner only, later)")
    args = ap.parse_args()
    if not args.from_json and not args.project:
        ap.error("--project is required unless --from-json is given")
    if args.write and args.from_json:
        ap.error("--write needs Firestore, not --from-json")
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
