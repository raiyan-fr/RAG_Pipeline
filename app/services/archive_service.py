"""Chunk archive service — backs up old chunks before a replace,
supports rollback, and purges archives older than the configured retention.

Firestore collections used:
  - chunks_archive: archived chunks, with same schema as `chunks` + archive metadata
    {
      ...all fields from the original chunk...,
      "archive_id":      str,   # f"{doc_id}_{language}_{archived_at_ms}"
      "archived_at":     datetime,
      "archived_by":     str,   # API key name that triggered the archive
      "original_doc_id": str,
      "original_language": str,
    }
  - settings: app-wide settings; document "admin" has { archive_retention_days: int }
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1 import FieldFilter
from google.cloud.firestore_v1.vector import Vector

from app.utils.logging import get_logger

logger = get_logger(__name__)


DEFAULT_RETENTION_DAYS = 90
SETTINGS_DOC_PATH = ("settings", "admin")


async def get_retention_days(db: AsyncClient) -> int:
    """Read archive retention from settings/admin, fall back to 90 days."""
    doc = await db.collection(SETTINGS_DOC_PATH[0]).document(SETTINGS_DOC_PATH[1]).get()
    if not doc.exists:
        return DEFAULT_RETENTION_DAYS
    val = (doc.to_dict() or {}).get("archive_retention_days")
    try:
        return int(val) if val is not None else DEFAULT_RETENTION_DAYS
    except (TypeError, ValueError):
        return DEFAULT_RETENTION_DAYS


async def set_retention_days(db: AsyncClient, days: int) -> None:
    if days < 1 or days > 3650:
        raise ValueError("archive_retention_days must be between 1 and 3650")
    await db.collection(SETTINGS_DOC_PATH[0]).document(SETTINGS_DOC_PATH[1]).set(
        {"archive_retention_days": int(days)}, merge=True,
    )


async def count_existing_chunks(db: AsyncClient, doc_id: str, language: str) -> int:
    """Quick pre-flight check: how many chunks already exist for this book+language?"""
    q = db.collection("chunks").where(filter=FieldFilter("doc_id", "==", doc_id)).where(filter=FieldFilter("language", "==", language))
    docs = await q.get()
    return len(docs)


async def archive_and_delete(
    db: AsyncClient,
    doc_id: str,
    language: str,
    archived_by: str,
) -> dict[str, Any]:
    """Copy all chunks for (doc_id, language) into chunks_archive, then delete from chunks.

    Returns { archived_count, archive_batch_id } where archive_batch_id lets
    a subsequent call to `rollback()` find exactly this batch.
    """
    archived_at = datetime.now(timezone.utc)
    # ms-precision batch id, unique enough for our scale
    batch_id = f"{doc_id}_{language}_{int(archived_at.timestamp() * 1000)}"

    q = db.collection("chunks").where(filter=FieldFilter("doc_id", "==", doc_id)).where(filter=FieldFilter("language", "==", language))
    chunks = await q.get()

    if not chunks:
        return {"archived_count": 0, "archive_batch_id": batch_id}

    archived = 0
    for chunk_doc in chunks:
        data = chunk_doc.to_dict() or {}
        # Preserve the embedding as a Vector (it comes back as Vector already from Firestore)
        archive_record = {
            **data,
            "archive_id": f"{batch_id}_{archived}",
            "archive_batch_id": batch_id,
            "archived_at": archived_at,
            "archived_by": archived_by,
            "original_doc_id": doc_id,
            "original_language": language,
            "original_chunk_id": chunk_doc.id,
        }
        await db.collection("chunks_archive").document(archive_record["archive_id"]).set(archive_record)
        await chunk_doc.reference.delete()
        archived += 1

    logger.info(
        "chunks_archived",
        doc_id=doc_id, language=language,
        archived_count=archived, batch_id=batch_id, archived_by=archived_by,
    )
    return {"archived_count": archived, "archive_batch_id": batch_id}


async def rollback(db: AsyncClient, archive_batch_id: str) -> dict[str, Any]:
    """Restore a previously-archived batch back into the chunks collection.

    Deletes whatever is currently under (doc_id, language) — caller should
    know what they're doing. Returns counts of what was deleted and restored.
    """
    q = db.collection("chunks_archive").where(filter=FieldFilter("archive_batch_id", "==", archive_batch_id))
    archived_docs = await q.get()
    if not archived_docs:
        raise ValueError(f"No archive batch found: {archive_batch_id}")

    # Derive doc_id/language from the first archived doc
    first = archived_docs[0].to_dict() or {}
    doc_id = first.get("original_doc_id")
    language = first.get("original_language")
    if not doc_id or not language:
        raise ValueError(f"Archive batch {archive_batch_id} is missing original_doc_id/language")

    # Delete current live chunks
    live_q = db.collection("chunks").where(filter=FieldFilter("doc_id", "==", doc_id)).where(filter=FieldFilter("language", "==", language))
    live_docs = await live_q.get()
    for d in live_docs:
        await d.reference.delete()

    # Restore archived
    restored = 0
    for a_doc in archived_docs:
        data = a_doc.to_dict() or {}
        # Strip archive-only fields
        original_id = data.pop("original_chunk_id", None) or data.get("chunk_id")
        for k in ("archive_id", "archive_batch_id", "archived_at", "archived_by",
                  "original_doc_id", "original_language"):
            data.pop(k, None)
        # Ensure embedding is a Vector
        emb = data.get("embedding")
        if emb is not None and not isinstance(emb, Vector):
            try:
                # Firestore returns Vectors as Vector objects, but after a dict conversion
                # they may be list-like; coerce if needed
                data["embedding"] = Vector(list(emb))
            except Exception:
                pass
        await db.collection("chunks").document(original_id).set(data)
        restored += 1

    logger.info(
        "archive_rollback_complete",
        batch_id=archive_batch_id, doc_id=doc_id, language=language,
        deleted_live=len(live_docs), restored=restored,
    )
    return {
        "batch_id": archive_batch_id, "doc_id": doc_id, "language": language,
        "deleted_live": len(live_docs), "restored": restored,
    }


async def purge_old_archives(db: AsyncClient, retention_days: int | None = None) -> dict[str, Any]:
    """Delete archive docs older than retention_days. Safe to call repeatedly."""
    if retention_days is None:
        retention_days = await get_retention_days(db)

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
    q = db.collection("chunks_archive").where(filter=FieldFilter("archived_at", "<", cutoff))
    old_docs = await q.get()

    deleted = 0
    for d in old_docs:
        await d.reference.delete()
        deleted += 1

    logger.info("archive_purge_complete", deleted=deleted, retention_days=retention_days)
    return {"deleted": deleted, "retention_days": retention_days, "cutoff": cutoff.isoformat()}


async def list_recent_archives(db: AsyncClient, limit: int = 50) -> list[dict[str, Any]]:
    """For the UI: show recent archive batches so admin can rollback."""
    q = db.collection("chunks_archive").order_by("archived_at", direction="DESCENDING").limit(limit * 20)
    docs = await q.get()

    # Group by archive_batch_id
    batches: dict[str, dict[str, Any]] = {}
    for d in docs:
        data = d.to_dict() or {}
        bid = data.get("archive_batch_id")
        if not bid:
            continue
        if bid not in batches:
            batches[bid] = {
                "archive_batch_id": bid,
                "doc_id": data.get("original_doc_id"),
                "language": data.get("original_language"),
                "archived_at": _iso(data.get("archived_at")),
                "archived_by": data.get("archived_by"),
                "chunk_count": 0,
            }
        batches[bid]["chunk_count"] += 1

    # Return most recent first
    return sorted(batches.values(), key=lambda b: b["archived_at"] or "", reverse=True)[:limit]


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)
