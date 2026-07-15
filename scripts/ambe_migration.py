#!/usr/bin/env python3
"""
Ambe Ma migration — corpus backup/delete/restore + the maata_rani → ambe_maa
god-key rename.

Actions, safe by construction:

  backup        READ-ONLY. Exports every chunk + document with metadata.god=="ambe"
                (embeddings serialized to plain float lists) to a local JSON file
                on disk, fully outside Firestore. Prints counts.

  delete        Deletes those chunks + documents from the live `chunks`/`documents`
                collections. REFUSES unless a backup JSON exists (newest
                scripts/backups/ambe_backup_*.json) AND --confirm is passed.

  restore       Re-creates chunks (embedding → Vector) + documents from a backup.

  migrate-keys  Copies god-keyed docs from the OLD canonical id `maata_rani` to
                the NEW one `ambe_maa`, across voice_profiles / deity_mappings /
                deity_profiles. COPY, never move: the old doc is left in place so
                a rollback is just "use the old key again". Skips a target that
                already exists unless --overwrite. Needs --confirm to write.

  set-mapping   Writes deity_mappings/ambe_maa = {corpus_god: "ambe",
                allowed_books: ["devi gita"]} so retrieval finds the new corpus.
                Needs --confirm.

Usage:
  python scripts/ambe_migration.py backup       --project harehare-d441a
  python scripts/ambe_migration.py delete       --project harehare-d441a             # dry run
  python scripts/ambe_migration.py delete       --project harehare-d441a --confirm
  python scripts/ambe_migration.py migrate-keys --project harehare-d441a             # dry run
  python scripts/ambe_migration.py migrate-keys --project harehare-d441a --confirm
  python scripts/ambe_migration.py set-mapping  --project harehare-d441a --confirm
  python scripts/ambe_migration.py restore      --project harehare-d441a --file scripts/backups/ambe_backup_XXXX.json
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

GOD = "ambe"                 # value of metadata.god on the chunks
OLD_KEY = "maata_rani"       # old canonical deity key
NEW_KEY = "ambe_maa"         # new canonical deity key
KEYED_COLLECTIONS = ("voice_profiles", "deity_mappings", "deity_profiles")
BACKUP_DIR = PROJECT_ROOT / "scripts" / "backups"


def _client(project: str, database: str) -> AsyncClient:
    return AsyncClient(project=project, database=database)


def _jsonable(value):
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

    # Also snapshot the god-keyed config docs, both old and new key, so this file
    # is a complete rollback point for the rename too.
    keyed: dict[str, dict] = {}
    for coll in KEYED_COLLECTIONS:
        for key in (OLD_KEY, NEW_KEY):
            snap = await db.collection(coll).document(key).get()
            if snap.exists:
                keyed[f"{coll}/{key}"] = _jsonable(snap.to_dict() or {})
                print(f"  captured {coll}/{key}")

    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "project": project, "database": database, "god": GOD,
        "chunks": [{"_id": c["_id"], "data": _jsonable(c["data"])} for c in chunks],
        "documents": [{"_id": d["_id"], "data": _jsonable(d["data"])} for d in docs],
        "keyed_docs": keyed,
    }
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = BACKUP_DIR / f"ambe_backup_{stamp}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"backup written → {path}  ({path.stat().st_size / 1e6:.1f} MB)")
    return path


def _newest_backup() -> Path | None:
    files = sorted(glob.glob(str(BACKUP_DIR / "ambe_backup_*.json")))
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
    for path, data in (payload.get("keyed_docs") or {}).items():
        coll, key = path.split("/", 1)
        await db.collection(coll).document(key).set(_unjson(data))
        print(f"  restored {path}")
    print(f"✅ restored chunks={len(chunks)}  documents={len(docs)}")


async def do_migrate_keys(project: str, database: str, confirm: bool, overwrite: bool) -> None:
    """COPY maata_rani → ambe_maa for every god-keyed config collection.

    Copy, not move: leaving the old doc in place means a rollback needs no data,
    and any straggler still reading the old key keeps working (the code aliases
    maata_rani → ambe_maa anyway, so both resolve to the same persona).
    """
    db = _client(project, database)
    plan: list[tuple[str, bool, bool]] = []
    for coll in KEYED_COLLECTIONS:
        src = await db.collection(coll).document(OLD_KEY).get()
        dst = await db.collection(coll).document(NEW_KEY).get()
        plan.append((coll, src.exists, dst.exists))

    print(f"migrate-keys: {OLD_KEY!r} → {NEW_KEY!r}\n")
    todo = []
    for coll, has_src, has_dst in plan:
        if not has_src:
            print(f"  {coll:16s} no {OLD_KEY} doc — nothing to copy")
            continue
        if has_dst and not overwrite:
            print(f"  {coll:16s} {NEW_KEY} ALREADY EXISTS — skipping (pass --overwrite to replace)")
            continue
        action = "OVERWRITE" if has_dst else "create"
        print(f"  {coll:16s} {action} {NEW_KEY} from {OLD_KEY}")
        todo.append(coll)

    if not todo:
        print("\nnothing to do.")
        return
    if not confirm:
        print("\nDRY RUN — pass --confirm to actually write.")
        return

    for coll in todo:
        snap = await db.collection(coll).document(OLD_KEY).get()
        data = snap.to_dict() or {}
        # Any self-identifying id field must point at the new key.
        for field in ("id", "god", "deity", "deity_key"):
            if data.get(field) == OLD_KEY:
                data[field] = NEW_KEY
        await db.collection(coll).document(NEW_KEY).set(data)
        print(f"  ✅ {coll}/{NEW_KEY} written")
    print(f"\n✅ copied {len(todo)} doc(s). Old {OLD_KEY} docs left in place for rollback.")


async def do_set_mapping(project: str, database: str, confirm: bool) -> None:
    db = _client(project, database)
    payload = {"corpus_god": GOD, "allowed_books": ["devi gita"]}
    cur = await db.collection("deity_mappings").document(NEW_KEY).get()
    print(f"deity_mappings/{NEW_KEY}")
    print(f"  current : {cur.to_dict() if cur.exists else '<missing>'}")
    print(f"  target  : {payload}")
    if not confirm:
        print("\nDRY RUN — pass --confirm to actually write.")
        return
    await db.collection("deity_mappings").document(NEW_KEY).set(payload, merge=True)
    print(f"\n✅ deity_mappings/{NEW_KEY} set")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["backup", "delete", "restore", "migrate-keys", "set-mapping"])
    ap.add_argument("--project", required=True)
    ap.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    ap.add_argument("--confirm", action="store_true", help="required to actually write/delete")
    ap.add_argument("--overwrite", action="store_true", help="migrate-keys: replace an existing target doc")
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
    elif args.action == "migrate-keys":
        asyncio.run(do_migrate_keys(args.project, args.database, args.confirm, args.overwrite))
    elif args.action == "set-mapping":
        asyncio.run(do_set_mapping(args.project, args.database, args.confirm))


if __name__ == "__main__":
    main()
