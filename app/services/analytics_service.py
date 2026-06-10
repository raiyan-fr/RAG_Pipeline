# app/services/analytics_service.py
#
# Analytics aggregations for the admin panel dashboard.
#
# scriptures_summary(db): reads ALL chunks from Firestore, groups by (god, book, language).
#   Uses chunks (not documents.total_chunks) as source of truth — document records
#   don't track per-language chunk counts accurately after bulk ingestion runs.
#
# queries_per_day(db, days=7): 7-day histogram of user queries, broken down by language.
#   Reads from chat_sessions.messages[] (role=user). Degrades to empty if collection
#   doesn't exist or has no message arrays (e.g. early deploy state).
#
# trending_queries(db, limit=10, days=30): top-N most frequent user queries.
#   Simple normalization (lowercase, strip punctuation) + Counter.
#
# dashboard_overview(db): single call that aggregates all three above into one payload
#   for the Analytics tab in the admin panel.

"""Analytics service — real aggregates from Firestore.

Reads:
  - chunks:        for book/language totals (the source of truth, not `documents.total_chunks`)
  - chat_sessions: for queries-per-day and trending queries (if you log them)
  - documents:     for book metadata (god/book/title)

If chat_sessions doesn't exist yet or doesn't contain user queries, the
queries-based stats return empty lists — the frontend handles this gracefully.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1 import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# BOOK + LANGUAGE TOTALS — fixes the "(0)" bug from the last round.
#
# Previous impl relied on `documents.total_chunks` per-language record. But when
# ingest_bulk.py wrote with uuid doc_ids, it created one document record per
# file, not per (god, book, language) tuple — so grouping broke. We now count
# chunks directly from the `chunks` collection which is always source-of-truth.
# ─────────────────────────────────────────────────────────────────────────────

async def scriptures_summary(db: AsyncClient) -> dict[str, Any]:
    """Return per-(god, book, language) chunk counts grouped by book.

    Shape:
      {
        "books": [
          {
            "god": "krishna", "book": "gita", "title": "Bhagavad Gita",
            "languages": {"en": 120, "hi": 180, "sa": 185},
            "total_chunks": 485
          },
          ...
        ],
        "total_books": 8,
        "total_chunks": 718,
        "total_gods": 4
      }
    """
    # Grab all chunks — ok up to ~10k; for bigger corpora, paginate.
    all_chunks = await db.collection("chunks").get()

    # Group by (god, book) → language → count
    grouped: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    titles: dict[tuple[str, str], str] = {}

    for doc in all_chunks:
        data = doc.to_dict() or {}
        meta = data.get("metadata") or {}
        god  = (meta.get("god") or "").lower()
        book = (meta.get("book") or "").lower()
        lang = (data.get("language") or meta.get("language") or "unknown")
        if not god or not book:
            # Legacy chunks from old ingest_bulk runs without god/book in metadata
            continue
        grouped[(god, book)][lang] += 1
        if (god, book) not in titles and meta.get("title"):
            titles[(god, book)] = meta["title"]

    books = []
    total_chunks = 0
    for (god, book), lang_counts in grouped.items():
        book_total = sum(lang_counts.values())
        total_chunks += book_total
        books.append({
            "god": god, "book": book,
            "title": titles.get((god, book), book.replace("_", " ").title()),
            "languages": dict(lang_counts),
            "total_chunks": book_total,
        })

    # Sort by total_chunks desc so biggest books appear first
    books.sort(key=lambda b: b["total_chunks"], reverse=True)

    return {
        "books": books,
        "total_books": len(books),
        "total_chunks": total_chunks,
        "total_gods": len({b["god"] for b in books}),
    }


# ─────────────────────────────────────────────────────────────────────────────
# QUERIES PER DAY — last 7 days, grouped by language.
# ─────────────────────────────────────────────────────────────────────────────

async def queries_per_day(db: AsyncClient, days: int = 7) -> dict[str, Any]:
    """Returns a week-by-day histogram of user queries.

    Tries two sources in order:
      1. chat_sessions.messages[] (role=user) — if you log conversations
      2. Empty list (graceful degradation) if chat_sessions doesn't exist

    Shape:
      {
        "days":  ["M","T","W","T","F","S","S"],
        "dates": ["2026-04-15", ...],
        "counts": [45, 62, 38, 78, 95, 82, 100],
        "counts_by_lang": { "en": [12,20,...], "hi": [10,15,...] },
        "source": "chat_sessions" | "empty"
      }
    """
    since = datetime.now(timezone.utc) - timedelta(days=days)
    buckets_total = [0] * days
    buckets_by_lang: dict[str, list[int]] = {}
    dates: list[str] = []
    today = datetime.now(timezone.utc).date()
    for i in range(days):
        d = today - timedelta(days=days - 1 - i)
        dates.append(d.isoformat())

    source = "empty"

    try:
        # Scan recent chat_sessions. Expected shape:
        #   { "messages": [{"role":"user", "content":"...", "language":"en", "timestamp":"..."}, ...] }
        q = db.collection("chat_sessions").where(filter=FieldFilter("updated_at", ">=", since))
        sessions = await q.get()
        if sessions:
            source = "chat_sessions"
            for s in sessions:
                data = s.to_dict() or {}
                for msg in (data.get("messages") or []):
                    if msg.get("role") != "user":
                        continue
                    ts = msg.get("timestamp") or data.get("updated_at")
                    if not ts:
                        continue
                    if isinstance(ts, str):
                        try:
                            ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                        except ValueError:
                            continue
                    if ts < since:
                        continue
                    idx = (ts.date() - today).days + (days - 1)
                    if 0 <= idx < days:
                        buckets_total[idx] += 1
                        lang = (msg.get("language") or "unknown")
                        if lang not in buckets_by_lang:
                            buckets_by_lang[lang] = [0] * days
                        buckets_by_lang[lang][idx] += 1
    except Exception as exc:
        # Collection doesn't exist, index missing, etc. — degrade silently.
        logger.info("queries_per_day_unavailable", error=str(exc))

    day_letters = ["M", "T", "W", "T", "F", "S", "S"]
    # Start the labels from (today - days + 1)'s weekday
    start_weekday = (today - timedelta(days=days - 1)).weekday()
    labels = [day_letters[(start_weekday + i) % 7] for i in range(days)]

    return {
        "days": labels,
        "dates": dates,
        "counts": buckets_total,
        "counts_by_lang": buckets_by_lang,
        "source": source,
    }


# ─────────────────────────────────────────────────────────────────────────────
# TRENDING QUERIES — top N user questions over the given window.
# Uses simple normalization + counting; fine for small scale.
# ─────────────────────────────────────────────────────────────────────────────

_STOPWORDS = {"the", "a", "an", "is", "what", "how", "why", "when"}


def _normalize_query(text: str) -> str:
    # Lowercase, strip punctuation, collapse whitespace
    t = (text or "").strip().lower()
    t = re.sub(r"[^\w\s\u0900-\u097F]", " ", t, flags=re.UNICODE)
    t = re.sub(r"\s+", " ", t).strip()
    return t


async def trending_queries(
    db: AsyncClient, limit: int = 10, days: int = 30,
) -> dict[str, Any]:
    """Top-N most frequent user queries in the last `days` days.

    Shape:
      {
        "queries": [
          {"text": "how to meditate", "count": 42, "language": "en"},
          ...
        ],
        "source": "chat_sessions" | "empty"
      }
    """
    since = datetime.now(timezone.utc) - timedelta(days=days)
    counter: Counter = Counter()
    sample_lang: dict[str, str] = {}  # normalized → language (first-seen)

    source = "empty"

    try:
        q = db.collection("chat_sessions").where(filter=FieldFilter("updated_at", ">=", since))
        sessions = await q.get()
        if sessions:
            source = "chat_sessions"
            for s in sessions:
                data = s.to_dict() or {}
                for msg in (data.get("messages") or []):
                    if msg.get("role") != "user":
                        continue
                    content = (msg.get("content") or "").strip()
                    if len(content) < 4:
                        continue
                    norm = _normalize_query(content)
                    if not norm or norm in _STOPWORDS:
                        continue
                    counter[norm] += 1
                    if norm not in sample_lang:
                        sample_lang[norm] = msg.get("language") or "en"
    except Exception as exc:
        logger.info("trending_queries_unavailable", error=str(exc))

    top = counter.most_common(limit)
    return {
        "queries": [
            {"text": text, "count": count, "language": sample_lang.get(text, "en")}
            for text, count in top
        ],
        "source": source,
    }


# ─────────────────────────────────────────────────────────────────────────────
# AGGREGATE OVERVIEW — single payload for the dashboard
# ─────────────────────────────────────────────────────────────────────────────

async def dashboard_overview(db: AsyncClient) -> dict[str, Any]:
    """One call returns everything the Analytics page needs."""
    scripts = await scriptures_summary(db)
    qpd = await queries_per_day(db, days=7)
    trending = await trending_queries(db, limit=10, days=30)

    total_queries_week = sum(qpd["counts"])

    return {
        "stats": {
            "total_books": scripts["total_books"],
            "total_gods": scripts["total_gods"],
            "total_chunks": scripts["total_chunks"],
            "total_queries_week": total_queries_week,
        },
        "queries_per_day": qpd,
        "trending": trending["queries"],
        "scriptures_summary": scripts["books"],
        "data_sources": {
            "scriptures": "chunks_collection",
            "queries": qpd["source"],
            "trending": trending["source"],
        },
    }
