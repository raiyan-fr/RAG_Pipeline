#!/usr/bin/env python3
"""
Backup / delete / restore the OLD Khatu Shyam corpus (god == "khatushaam").

Three actions, safe by construction:

  backup   READ-ONLY. Exports every chunk + document with metadata.god=="khatushaam"
           (embeddings serialized to plain float lists) to a local JSON file on
           disk — fully outside Firestore, so it can never interfere with
           retrieval or the new KB. Prints counts.

  delete   Deletes those chunks + documents from the live `chunks`/`documents`
           collections. REFUSES to run unless a backup JSON exists (default:
           the newest scripts/backups/khatushaam_backup_*.json) AND --confirm is
           passed. Prints the dry-run count first.

  restore  Re-creates chunks (embedding → Vector) + documents from a backup JSON.
           Full rollback of a delete.

The backup file is the safety net for the destructive delete. Nothing here
touches any other deity's data.

Usage:
  python scripts/khatushaam_migration.py backup  --project harehare-d441a
  python scripts/khatushaam_migration.py delete  --project harehare-d441a            # dry run (count only)
  python scripts/khatushaam_migration.py delete  --project harehare-d441a --confirm  # actually delete
  python scripts/khatushaam_migration.py restore --project harehare-d441a --file scripts/backups/khatushaam_backup_XXXX.json
"""
from __future__ import annotations

import argparse
import asyncio
import glob
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / ".env", override=False)
except Exception:
    pass

from google.cloud.firestore_v1 import AsyncClient, FieldFilter  # noqa: E402
from google.cloud.firestore_v1.vector import Vector  # noqa: E402

GOD = "khatushaam"
BACKUP_DIR = PROJECT_ROOT / "scripts" / "backups"


def _client(project: str, database: str) -> AsyncClient:
    return AsyncClient(project=project, database=database)


def _jsonable(value):
    """Make a Firestore value JSON-serializable. Vector → list[float];
    datetimes → ISO string; dict/list recurse."""
    if isinstance(value, Vector):
        return {"__vector__": list(value)}
    if isinstance(value, datetime):
        return {"__dt__": value.isoformat()}
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    return value


def _unjson(value):
    """Inverse of _jsonable — restore Vector / datetime."""
    if isinstance(value, dict):
        if "__vector__" in value and len(value) == 1:
            return Vector(value["__vector__"])
        if "__dt__" in value and len(value) == 1:
            return datetime.fromisoformat(value["__dt__"])
        return {k: _unjson(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unjson(v) for v in value]
    return value


async def _fetch_all(db, collection: str) -> list[dict]:
    q = db.collection(collection).where(filter=FieldFilter("metadata.god", "==", GOD))
    out = []
    async for doc in q.stream():
        out.append({"_id": doc.id, "data": doc.to_dict() or {}})
    return out


async def do_backup(project: str, database: str) -> Path:
    db = _client(project, database)
    chunks = await _fetch_all(db, "chunks")
    docs = await _fetch_all(db, "documents")
    print(f"backup: chunks={len(chunks)}  documents={len(docs)}  (god={GOD!r})")

    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "project": project, "database": database, "god": GOD,
        "chunks": [{"_id": c["_id"], "data": _jsonable(c["data"])} for c in chunks],
        "documents": [{"_id": d["_id"], "data": _jsonable(d["data"])} for d in docs],
    }
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = BACKUP_DIR / f"khatushaam_backup_{stamp}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    size_mb = path.stat().st_size / 1e6
    print(f"backup written → {path}  ({size_mb:.1f} MB)")
    return path


def _newest_backup() -> Path | None:
    files = sorted(glob.glob(str(BACKUP_DIR / "khatushaam_backup_*.json")))
    return Path(files[-1]) if files else None


async def do_delete(project: str, database: str, confirm: bool) -> None:
    db = _client(project, database)
    chunks = await _fetch_all(db, "chunks")
    docs = await _fetch_all(db, "documents")
    print(f"delete: would remove chunks={len(chunks)}  documents={len(docs)}  (god={GOD!r})")

    backup = _newest_backup()
    if backup is None:
        print("REFUSING: no backup file found in scripts/backups/. Run `backup` first.")
        sys.exit(2)
    # Sanity: backup must contain at least as many chunks as live, else it is stale.
    bk = json.loads(backup.read_text(encoding="utf-8"))
    if len(bk.get("chunks", [])) < len(chunks):
        print(f"REFUSING: newest backup {backup.name} has {len(bk.get('chunks', []))} chunks "
              f"but live has {len(chunks)} — backup looks stale. Re-run `backup`.")
        sys.exit(2)
    print(f"backup verified: {backup.name} (chunks={len(bk.get('chunks', []))})")

    if not confirm:
        print("\nDRY RUN — pass --confirm to actually delete.")
        return

    n = 0
    for c in chunks:
        await db.collection("chunks").document(c["_id"]).delete()
        n += 1
    m = 0
    for d in docs:
        await db.collection("documents").document(d["_id"]).delete()
        m += 1
    print(f"\n✅ deleted chunks={n}  documents={m}")


async def do_restore(project: str, database: str, file: Path) -> None:
    db = _client(project, database)
    payload = json.loads(file.read_text(encoding="utf-8"))
    chunks = payload.get("chunks", [])
    docs = payload.get("documents", [])
    print(f"restore from {file.name}: chunks={len(chunks)}  documents={len(docs)}")
    for c in chunks:
        await db.collection("chunks").document(c["_id"]).set(_unjson(c["data"]))
    for d in docs:
        await db.collection("documents").document(d["_id"]).set(_unjson(d["data"]))
    print(f"✅ restored chunks={len(chunks)}  documents={len(docs)}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["backup", "delete", "restore"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    ap.add_argument("--confirm", action="store_true", help="required to actually delete")
    ap.add_argument("--file", type=Path, help="backup JSON to restore from")
    args = ap.parse_args()

    if args.action == "backup":
        asyncio.run(do_backup(args.project, args.database))
    elif args.action == "delete":
        asyncio.run(do_delete(args.project, args.database, args.confirm))
    elif args.action == "restore":
        f = args.file or _newest_backup()
        if not f or not Path(f).is_file():
            print("restore: provide --file <backup.json> (none found in scripts/backups/)")
            sys.exit(1)
        asyncio.run(do_restore(args.project, args.database, Path(f)))


if __name__ == "__main__":
    main()
