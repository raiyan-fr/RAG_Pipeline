# app/services/partner_data.py
#
# [RG-H180] What the partner API returns to the outside team building its own chat engine:
#   - book_passages(): every ingested passage of one book, text + tags, never the vector;
#   - quality_snapshots(): stored chat quality numbers (written by
#     scripts/partner_quality_snapshot.py), aggregates only, never message text.
# Prompts, personas and practice maps come from the existing panel GET routes
# (auth.partner_may lists them).

"""Read-only data for the partner API."""
from __future__ import annotations

import re
from typing import Any

from google.cloud.firestore_v1 import AsyncClient, FieldFilter

QUALITY_COLLECTION = "partner_quality"
# Every stored chunk field except `embedding` (768 floats, of no use outside our index).
_FIELDS = ["chunk_id", "doc_id", "god", "language", "scripture", "text", "kind", "metadata"]
_META = ("title", "chapter", "verse", "speaker", "addressed_to", "voice")


def passage(d: dict[str, Any]) -> dict[str, Any]:
    """One stored chunk as the partner sees it."""
    m = d.get("metadata") or {}
    return {
        "id": d.get("chunk_id"),
        "god": m.get("god") or d.get("god"),
        "book": m.get("book") or d.get("doc_id"),
        **{k: m.get(k) for k in _META},
        "kind": m.get("kind") or d.get("kind"),
        "cautions": m.get("cautions") or [],
        "language": d.get("language"),
        "text": d.get("text", ""),
    }


def _natural(chunk_id: str | None) -> list:
    """'gita v2:2:10' after 'gita v2:2:9'."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", chunk_id or "")]


async def book_passages(db: AsyncClient, god: str, book: str) -> list[dict[str, Any]]:
    """Every passage of one book, in chapter and verse order. `god` and `book` as
    GET /admin/api/scriptures lists them (the corpus god, e.g. "khatushaam")."""
    q = (db.collection("chunks")
         .where(filter=FieldFilter("metadata.god", "==", god))
         .where(filter=FieldFilter("metadata.book", "==", book))
         .select(_FIELDS))
    return sorted((passage(doc.to_dict() or {}) for doc in await q.get()), key=lambda p: _natural(p["id"]))


def quality_snapshot(report: dict[str, dict], since: str, until: str, people: int) -> dict[str, Any]:
    """scripts.repeat_report.god_report() output → the stored snapshot. Numbers and verse
    keys (the first words of a quoted verse) only."""
    return {
        "window": {"since": since, "until": until},
        "people": people,
        "gods": {
            god: {
                "chats": r["chats"],
                "repeat_rate": r["repeat_rate"],
                "verse_replies": r["verse_replies"],
                "top5_verse_share": r["top5_verse_share"],
                "top_verses": [{"verse": v, "replies": n} for v, n in r["top_verses"]],
                "practice_replies": r["practice_replies"],
                "top_practice": r["top_practice"],
                "top_practice_share": r["top_practice_share"],
            }
            for god, r in report.items()
        },
    }


async def quality_snapshots(db: AsyncClient, limit: int = 12) -> list[dict[str, Any]]:
    """Newest first. ponytail: reads the whole (tiny, weekly) collection; a query when it grows."""
    docs = [d.to_dict() or {} for d in await db.collection(QUALITY_COLLECTION).get()]
    return sorted(docs, key=lambda s: (s.get("window") or {}).get("until", ""), reverse=True)[:limit]
