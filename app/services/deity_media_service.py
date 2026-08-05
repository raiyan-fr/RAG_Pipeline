# app/services/deity_media_service.py
#
# Deity media persistence — GCS upload + Firestore URL storage.
#
# Flow:
#   1. Caller provides raw bytes + content-type.
#   2. File is uploaded to GCS bucket (env: GCS_DEITY_MEDIA_BUCKET) and made public.
#   3. The public URL is written to Firestore `deity_media/{deity}` (merge=True).
#   4. Android app reads the URL via GET /admin/api/deity-media or
#      GET /admin/api/deity-media/{deity}.
#
# GCS object naming:
#   deity_media/{deity}.webp          ← background image (always WebP)
#   deity_media/{deity}_music.{ext}   ← background music (mp3/ogg/wav/aac/m4a)
#
# Firestore document shape  (collection: deity_media, doc-id: deity key):
#   {
#     "image_url":      "https://storage.googleapis.com/bucket/deity_media/krishna.webp",
#     "image_size_kb":  142.3,
#     "music_url":      "https://storage.googleapis.com/bucket/deity_media/krishna_music.mp3",
#     "music_size_kb":  4096.0,
#     "updated_at":     <Firestore Timestamp>,
#   }

"""Deity media service — GCS uploads + Firestore URL persistence."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from app.utils.logging import get_logger

logger = get_logger(__name__)

_COLLECTION = "deity_media"


# ── GCS helpers ───────────────────────────────────────────────────────────────

def _gcs_client(project: str):
    from google.cloud import storage  # noqa: PLC0415
    return storage.Client(project=project)


def _upload_sync(project: str, bucket_name: str, object_name: str, data: bytes, content_type: str) -> str:
    """Blocking GCS upload. Returns the public URL.

    Uses uniform bucket-level access — no per-object ACL calls.
    The bucket must have allUsers: roles/storage.objectViewer set at the
    bucket level (uniform access). We construct the public URL directly.
    """
    client = _gcs_client(project)
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(object_name)
    blob.upload_from_string(data, content_type=content_type)
    # Construct the public URL without calling make_public() — that API
    # requires storage.objects.getIamPolicy which is blocked on buckets
    # with uniform bucket-level access enabled.
    #
    # ?v= is a cache-buster, not a GCS parameter (the object serves fine with
    # it, and GCS ignores it). Object names are FIXED per deity — re-uploading
    # overwrites the same path — and GCS serves public objects with
    # `cache-control: public, max-age=3600`, so without this stamp a replaced
    # image kept serving the old bytes for an hour, longer inside the Android
    # WebView's own cache. The stamp changes on every upload, so the new URL
    # is a cache miss everywhere and the new artwork appears immediately.
    version = int(datetime.now(timezone.utc).timestamp())
    return f"https://storage.googleapis.com/{bucket_name}/{object_name}?v={version}"


def _delete_sync(project: str, bucket_name: str, object_name: str) -> bool:
    """Blocking GCS delete. Returns True if the blob existed."""
    from google.cloud.exceptions import NotFound  # noqa: PLC0415
    client = _gcs_client(project)
    bucket = client.bucket(bucket_name)
    blob = bucket.blob(object_name)
    try:
        blob.delete()
        return True
    except NotFound:
        return False


async def upload_file(project: str, bucket_name: str, object_name: str, data: bytes, content_type: str) -> str:
    """Async GCS upload. Returns the public URL."""
    loop = asyncio.get_running_loop()
    url: str = await loop.run_in_executor(
        None, _upload_sync, project, bucket_name, object_name, data, content_type
    )
    logger.info("gcs_upload_ok", bucket=bucket_name, object=object_name, bytes=len(data))
    return url


async def delete_file(project: str, bucket_name: str, object_name: str) -> bool:
    """Async GCS delete. Returns True if the blob existed."""
    loop = asyncio.get_running_loop()
    existed: bool = await loop.run_in_executor(None, _delete_sync, project, bucket_name, object_name)
    if existed:
        logger.info("gcs_delete_ok", bucket=bucket_name, object=object_name)
    else:
        logger.info("gcs_delete_noop", bucket=bucket_name, object=object_name)
    return existed


# ── Firestore helpers ─────────────────────────────────────────────────────────

async def save_media_url(db: Any, deity: str, field: str, url: str, size_kb: float) -> None:
    """Upsert `deity_media/{deity}` with the given URL field (merge=True)."""
    doc_ref = db.collection(_COLLECTION).document(deity)
    await doc_ref.set(
        {
            field: url,
            f"{field.removesuffix('_url')}_size_kb": size_kb,
            "updated_at": datetime.now(timezone.utc),
        },
        merge=True,
    )
    logger.info("firestore_media_saved", deity=deity, field=field)


async def delete_media_field(db: Any, deity: str, field: str) -> None:
    """Remove a URL field from `deity_media/{deity}`."""
    from google.cloud.firestore_v1 import DELETE_FIELD  # noqa: PLC0415
    doc_ref = db.collection(_COLLECTION).document(deity)
    await doc_ref.update(
        {
            field: DELETE_FIELD,
            f"{field.removesuffix('_url')}_size_kb": DELETE_FIELD,
            "updated_at": datetime.now(timezone.utc),
        }
    )
    logger.info("firestore_media_field_deleted", deity=deity, field=field)


async def get_media_record(db: Any, deity: str) -> dict[str, Any]:
    """Return the deity_media document for a single deity, or {}."""
    doc = await db.collection(_COLLECTION).document(deity).get()
    return doc.to_dict() or {}


async def list_all_media(db: Any) -> dict[str, dict[str, Any]]:
    """Return all deity_media documents keyed by deity name."""
    result: dict[str, dict] = {}
    async for doc in db.collection(_COLLECTION).stream():
        data = doc.to_dict() or {}
        result[doc.id] = {
            k: v for k, v in data.items()
            if k in ("image_url", "music_url", "image_size_kb", "music_size_kb", "updated_at")
        }
    return result
