# app/services/retrieval.py
#
# Retrieval pipeline for scripture chunks.
#
# Stage 1 — KNN search (Firestore find_nearest):
#   Embeds the user query, then queries the `chunks` collection using
#   Firestore's native vector search (COSINE distance). Returns up to
#   max_retrieval_docs=20 candidates, already in cosine-similarity order.
#   For gods in _HYDE_GODS the embedded text is a HyDE passage, not the raw
#   message (see _hyde / _hyde_target).
#
# Stage 2 — Multi-book merge sort (only when multiple books queried):
#   text-multilingual-embedding-002 returns unit-normalized vectors, so
#   dot product == cosine similarity exactly. For single-book/no-book paths
#   the KNN order IS the final order. For multi-book paths (separate KNN
#   per book, results concatenated) a dot-product sort is used to merge
#   the per-book results into a single global ranking.
#
# Measured with scripts/retrieval_eval.py (22 EN/Hinglish/Hindi problems,
# Krishna): plain KNN 14/22 expected verses in top 5 (Hinglish 3/8), HyDE
# 18–20/22; Shiva better on 3/8 blind-graded problems, worse on 0. Tried
# and dropped: Vertex Ranking API rerank (13–18/22, worse
# than HyDE alone on these multi-verse Hindi/Sanskrit chunks) and
# gemini-embedding-001 at 768 dims (9/22).
#
# store_chunk(chunk): persists a DocumentChunk to Firestore with embedding
#   as a Firestore Vector type (required for native KNN queries to work).

"""Firestore Vector Search retrieval — KNN order trusted directly for single queries."""
from __future__ import annotations

import asyncio
import math
import time
from typing import Any

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1 import FieldFilter
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from google.cloud.firestore_v1.vector import Vector

from app.models.document import DocumentChunk
from app.services.embedding import EmbeddingService
from app.services.prompt_deities import normalize_god_key
from app.utils.logging import get_logger

logger = get_logger(__name__)

_DEITY_MAPPINGS_COLLECTION = "deity_mappings"

# corpus_god values where HyDE measurably helps. Off by default: on a blind
# check (retrieval_eval --blind, graded in chat) it helped Krishna and Shiva
# but HURT Ambe Maa and Kali, whose raw queries already land on fitting
# stories (e.g. Suratha/Samadhi) that a generic HyDE passage steers away
# from. A new god joins only after its own --blind check shows a gain.
_HYDE_GODS: frozenset[str] = frozenset({"krishna", "shiva"})
_HYDE_MODEL = "gemini-2.5-flash-lite"
_HYDE_PROMPT = (
    "A devotee wrote this to {deity}. Write 2-3 sentences in the style of an "
    "English translation of {scripture}, as the teaching that speaks to this "
    "exact problem. No verse numbers, no preamble.\n\nMessage: {query}"
)

# Code-level alias fallback — used when a deity_mappings Firestore document
# doesn't exist yet. Maps app deity key → corpus_god field value on chunks.
_CORPUS_GOD_ALIASES: dict[str, str] = {
    "khatu_shyam":     "khatushaam",
    "khatushyam":      "khatushaam",
    "khatoo_shyam":    "khatushaam",
    "khatoo_shyam_ji": "khatushaam",
    "ganesha":         "ganesh",
    "parvati":         "devi",
    # Ambe Ma's corpus is tagged god="ambe" on the chunks, but her app deity key
    # is "ambe_maa" (formerly "maata_rani"). Without these the key resolves to
    # itself, matches zero chunks, and retrieval silently returns nothing.
    "ambe_maa":        "ambe",
    "ambe_ma":         "ambe",
    "maata_rani":      "ambe",
    "mata_rani":       "ambe",
    "durga":           "ambe",
    # Kali's corpus is canonical "kali" (migrated from the old "kaali"). god="kali"
    # resolves via its deity_mappings doc; these aliases just catch stray "kaali"/
    # "maa kali" spellings and send them to the canonical "kali" corpus.
    "kaali":           "kali",
    "kali_maa":        "kali",
    "maa_kali":        "kali",
    # Sai Baba's KB is tagged god="saibaba" on the chunks; his canonical app key
    # is "sai_baba" (prompt_deities.DEITY_PERSONAS). Same shape as ambe_maa→ambe.
    "sai_baba":        "saibaba",
    "shirdi_sai":      "saibaba",
}


def _hyde_target(god: str, books: list[str]) -> tuple[str, str]:
    """(deity, scripture) for the HyDE prompt, derived from data every god
    already has, so a newly added god gets HyDE with no code change:
    "ambe_maa" + ["devi gita"] → ("Ambe Maa", "Devi Gita").
    """
    deity = god.replace("_", " ").title()
    scripture = " / ".join(b.replace("_", " ").title() for b in books) or f"the scriptures of {deity}"
    return deity, scripture


def build_contextual_query(
    query: str,
    history: list[dict] | None = None,
    *,
    max_user_turns: int = 3,
    max_chars: int = 1000,
) -> str:
    """Compose the embedding query for retrieval from the CURRENT message plus the
    recent user turns.

    Why: a thin request like "give me a verse" / "ek shlok sunao" carries no
    topical signal on its own, so KNN would surface generic chunks instead of
    ones that fit what the person has actually been talking about (grief, a job
    loss, fear). Folding in the last few user messages biases retrieval toward
    the live conversation, so the verse the model is grounded on SUITS the chat.

    Only the user's own turns are used (the deity's replies would feed its prior
    answers back into the query and drift the topic). The current query is placed
    last so a clear NEW topic still carries weight. Length is capped so the
    embedding call stays cheap.
    """
    if not history:
        return query
    recent = [
        (m.get("content") or "").strip()
        for m in history
        if m.get("role") == "user" and (m.get("content") or "").strip()
    ][-max_user_turns:]
    combined = "\n".join([*recent, query]).strip()
    if len(combined) > max_chars:
        combined = combined[-max_chars:]
    return combined or query


def _dedup_by_text(chunks: list[DocumentChunk], limit: int) -> list[DocumentChunk]:
    """Keep the first (highest-ranked) chunk of each DISTINCT text, up to `limit`.

    The corpus contains passages ingested more than once, so KNN can return
    identical text in several slots (e.g. slots [1]≡[2]). Those duplicates waste
    the top-k budget and weaken grounding — collapse them, comparing on
    whitespace-normalised, case-folded text so only truly identical passages
    merge (two distinct verses are never combined).
    """
    seen: set[str] = set()
    out: list[DocumentChunk] = []
    for c in chunks:
        key = " ".join((c.text or "").split()).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
        if len(out) >= limit:
            break
    return out


# Passage kind (RG-H142): set by a one-off tagging pass on gods whose corpus is
# mostly battles and hymns (Kali: 145 battle + 112 hymn of 338). Among the 20
# nearest candidates, battles and hymns move to the back. Teaching and lesson
# stories rank EQUAL: ranking stories lower dropped the Devis' best fits (the
# king who lost his kingdom, for a job loss) in the blind check. Untagged chunks
# keep their place, so gods that aren't tagged are unaffected.
# [R-C68] The verse books' other kinds (scripts/tag_verse_kinds.py) never answer a problem, so
# they rank after hymns, not level with them (a hell verse used to tie with praise).
_KIND_RANK = {"teaching": 0, "lesson_story": 0, "hymn": 1, "battle": 2, "warning": 2, "ritual": 2,
              "narrative": 2, "transmission": 2, "place_list": 2, "yoga_technique": 2}


def _prefer_teaching(chunks: list[DocumentChunk], demote_cautions: bool = False) -> list[DocumentChunk]:
    """Stable re-order of the KNN candidates by passage kind; similarity order is
    kept within each kind. A no-op when no candidate is tagged.

    [R-H51] demote_cautions (deity_mappings/{god}.demote_cautions, owner 21 Nov): a verse
    with any `cautions` tag ranks after every verse without one, whatever its kind. It is
    never dropped, so a verse still comes back when only cautioned ones match."""
    if not demote_cautions and not any(c.metadata.get("kind") for c in chunks):
        return chunks
    return sorted(chunks, key=lambda c: (demote_cautions and bool(c.metadata.get("cautions")),
                                         _KIND_RANK.get(c.metadata.get("kind"), 1)))


# [R-H21] A passage this person was already quoted may only be swapped for one whose
# distance is within the best + GIVEN_BAND, so a fresh passage never costs fit.
# ponytail: one band for every god (0.03, free sim on the 18 Nov searches); per-god if
# the R-H33 replay says so.
GIVEN_BAND = 0.03


def _skip_given(pool: list[DocumentChunk], distances: list[float | None],
                given: dict[str, str], top_k: int, band: float = GIVEN_BAND) -> list[DocumentChunk]:
    """[R-H21] Today's top_k, with passages already given to this person swapped for fresh
    ones inside the band. Order: fresh inside the band (search order), given inside the band
    (given longest ago first), then everything outside the band (search order)."""
    top = pool[:top_k]
    if not any(c.chunk_id in given for c in top):
        return top
    dist = {c.chunk_id: d for c, d in zip(pool, distances)}
    known = [d for d in distances if d is not None]
    edge = min(known) + band if known else None

    def inside(c: DocumentChunk) -> bool:
        d = dist.get(c.chunk_id)
        return edge is not None and d is not None and d <= edge

    spare = iter([c for c in pool[top_k:] if inside(c) and c.chunk_id not in given])
    picked = [next(spare, c) if c.chunk_id in given else c for c in top]
    rank = {c.chunk_id: i for i, c in enumerate(pool)}

    def order(c: DocumentChunk) -> tuple:
        if not inside(c):
            return (2, rank[c.chunk_id])
        if c.chunk_id in given:
            return (1, given[c.chunk_id], rank[c.chunk_id])
        return (0, rank[c.chunk_id])

    return sorted(picked, key=order)


def _cosine_distance(query: list[float], emb: Any) -> float | None:
    """1 - cosine similarity (Firestore's COSINE measure); None without an embedding."""
    if not emb:
        return None
    emb = list(emb)
    norm = math.hypot(*query) * math.hypot(*emb)
    if not norm:
        return None
    return round(1 - sum(q * c for q, c in zip(query, emb)) / norm, 4)


def _doc_to_chunk(data: dict) -> DocumentChunk:
    return DocumentChunk(
        chunk_id=data["chunk_id"],
        doc_id=data["doc_id"],
        text=data["text"],
        language=data.get("language", "unknown"),
        god=data.get("god"),
        scripture=data.get("scripture"),
        chunk_index=data.get("chunk_index", 0),
        char_start=data.get("char_start", 0),
        char_end=data.get("char_end", 0),
        metadata={**data.get("metadata", {}), **({"kind": data["kind"]} if data.get("kind") else {})},
        created_at=data.get("created_at"),
    )


class RetrievalService:
    """Retrieve relevant scripture chunks via Firestore KNN."""

    def __init__(
        self,
        db: AsyncClient,
        embedding_svc: EmbeddingService,
        max_retrieval_docs: int = 20,
        rerank_top_k: int = 5,
    ) -> None:
        self._db = db
        self._embedding_svc = embedding_svc
        self._max_docs = max_retrieval_docs
        self._top_k = rerank_top_k
        self._genai = None  # lazy: client creation reads ADC

    async def _hyde(self, query: str, deity: str, scripture: str) -> str:
        """HyDE: have flash-lite write the passage we hope to find, and embed THAT.

        Why: users write Hinglish/Hindi problems ("wife ke sath banti nahi"),
        chunks are scripture translations. A short scripture-style passage
        sits much closer to the right chunks than the raw message does
        (Hinglish hit@5 3/8 → 6-7/8 in retrieval_eval). Raises on failure;
        the caller falls back to the raw query.
        """
        from google import genai  # noqa: PLC0415
        from google.genai import types  # noqa: PLC0415

        from app.config import get_settings  # noqa: PLC0415

        if self._genai is None:
            s = get_settings()
            self._genai = genai.Client(vertexai=True, project=s.google_cloud_project, location="global")
        # One retry inside the same ~3.5 s budget: live logs showed the misses are a
        # transient 429 or one slow call; the second try usually lands, and a miss
        # still falls back to the raw query in the caller.
        last_exc: Exception | None = None
        for timeout in (2.0, 1.5):
            try:
                resp = await asyncio.wait_for(
                    self._genai.aio.models.generate_content(
                        model=_HYDE_MODEL,
                        contents=_HYDE_PROMPT.format(deity=deity, scripture=scripture, query=query),
                        config=types.GenerateContentConfig(temperature=0, max_output_tokens=120),
                    ),
                    timeout=timeout,
                )
                break
            except Exception as exc:  # noqa: BLE001 — 429 / timeout / transient
                last_exc = exc
        else:
            raise last_exc or TimeoutError("HyDE")
        text = (resp.text or "").strip()
        if not text:
            raise ValueError("empty HyDE passage")
        return text

    async def _resolve_deity_mapping(self, deity: str, verse_books: bool = False,
                                     used: dict | None = None) -> tuple[str, list[str]]:
        """Look up deity_mappings/{deity} and return (corpus_god, allowed_books).

        verse_books ([R-H48]) — when True and the doc lists `verse_books` (the god's
                        verse-level books), those are returned instead of allowed_books.

        corpus_god    — the 'god' field value on Firestore chunks (may differ
                        from the app deity key, e.g. "khatushyam" → "khatushaam")
        allowed_books — list of book IDs to restrict retrieval to; [] = all books
        used          — if given, used["verse_books"] = True when the verse-level books
                        were returned ([R-H18]: the chat streams those verse replies), and
                        used["demote_cautions"] = the doc's switch ([R-H51]). With the verse
                        books also used["hub_ids"] and used["verse_hyde"] when the doc has
                        them ([R-H77]); the old-book path never reads either.
        """
        try:
            # [R-M59] the doc id is the canonical god id: the app sends "khatu_shyam", the doc
            # is "khatoo_shyam", and without this Khatu's books were never read.
            doc_id = normalize_god_key(deity)
            doc = await self._db.collection(_DEITY_MAPPINGS_COLLECTION).document(doc_id).get()
            if doc.exists:
                data = doc.to_dict() or {}
                # Fall back to the alias table, NOT to `deity`, when the document
                # exists but carries no corpus_god. deity_profile_service writes
                # persona overrides onto THIS SAME document, so an admin persona
                # edit creates a mapping doc with no retrieval fields — and the
                # old `or deity` then filtered on a god value no chunk carries,
                # returning zero chunks with no error (the sai_baba → saibaba
                # failure). The alias table is the right answer in both cases.
                corpus_god = (
                    data.get("corpus_god") or _CORPUS_GOD_ALIASES.get(deity, deity)
                ).lower().strip()
                allowed_books = [b.lower().strip() for b in data.get("allowed_books", []) if b]
                if used is not None:
                    used["demote_cautions"] = bool(data.get("demote_cautions"))
                if verse_books and data.get("verse_books"):
                    allowed_books = [b.lower().strip() for b in data["verse_books"] if b]
                    if used is not None:
                        used["verse_books"] = True
                        used.update({k: data[k] for k in ("hub_ids", "verse_hyde") if k in data})
                logger.info(
                    "deity_mapping_resolved",
                    deity=deity,
                    corpus_god=corpus_god,
                    allowed_books=allowed_books,
                )
                return corpus_god, allowed_books
        except Exception as exc:  # noqa: BLE001
            logger.warning("deity_mapping_lookup_failed", deity=deity, error=str(exc))
        # Code-level fallback alias when Firestore document is absent
        corpus_god = _CORPUS_GOD_ALIASES.get(deity, deity)
        logger.info("deity_mapping_alias_fallback", deity=deity, corpus_god=corpus_god)
        return corpus_god, []

    async def _knn_query(
        self,
        query_embedding: list[float],
        god: str,
        book: str | None = None,
    ) -> list[Any]:
        """Run one Firestore find_nearest call, optionally filtered by god + book.

        Both god and book are stored inside the metadata dict on chunks, so we
        use the dot-notation paths "metadata.god" and "metadata.book" for
        Firestore filters.
        """
        chunks_ref = self._db.collection("chunks").where(filter=FieldFilter("metadata.god", "==", god))
        if book:
            chunks_ref = chunks_ref.where(filter=FieldFilter("metadata.book", "==", book))
        vq = chunks_ref.find_nearest(
            vector_field="embedding",
            query_vector=Vector(query_embedding),
            distance_measure=DistanceMeasure.COSINE,
            limit=self._max_docs,
        )
        return await vq.get()

    async def retrieve(
        self,
        query: str,
        top_k: int | None = None,
        god: str | None = None,
        book: str | None = None,
        stats: dict | None = None,
        verse_books: bool = False,
        given: dict[str, str] | None = None,
        demote_cautions: bool | None = None,
        verse_hyde: bool | None = None,
    ) -> list[DocumentChunk]:
        """
        Embed query → KNN search (optionally filtered by god/books) → return top_k chunks.

        When `god` is provided the service looks up `deity_mappings/{god}` in
        Firestore to resolve:
          • corpus_god    — actual 'god' field to filter on (alias support)
          • allowed_books — restrict retrieval to specific books; [] = all books

        `book` overrides the allowed_books from deity_mappings — use it when you
        need to target a specific ingested book directly (e.g. a pooja guide).

        `stats`, if given, gets verse_books=True when the god's verse-level books were
        searched ([R-H18]), and hyde ("ok" | "failed" | "off") and hyde_ms, so the
        chat turn log can show how much of the search was HyDE ([R-H11]), and
        distances: the cosine distance of each returned chunk, in order ([R-H13]).

        `demote_cautions` ([R-H51]): caution-tagged verses rank last. None = the god's
        deity_mappings switch (default off); True/False overrides it for an eval arm.
        stats["demote_cautions"] records the value used.

        [R-H77] With the verse books, deity_mappings/{god}.hub_ids join `given` as
        "0000-00-00", so a hub gives way to a fresh passage inside the band (stats
        "hubs_skipped"), and .verse_hyde (bool) turns HyDE on or off for those books (absent =
        _HYDE_GODS). `verse_hyde` True/False overrides both paths, for book_ab's arms.

        If multiple books are allowed, a separate KNN query is issued per book
        and results are merge-sorted by dot product (== cosine similarity for
        unit-normalized embeddings) before returning top_k.
        """
        top_k = top_k or self._top_k
        start = time.monotonic()

        # [R-H48]; off = today's call. [R-H18] stats learn whether the verse-level books were used.
        # [R-H51] demote_cautions: None = the god's deity_mappings switch; True/False = an eval arm.
        found: dict = stats if stats is not None else {}
        mapping_args = {"verse_books": True} if verse_books and not book else {}
        corpus_god, allowed_books = (await self._resolve_deity_mapping(god, used=found, **mapping_args)
                                     if god else (None, []))
        if demote_cautions is None:
            demote_cautions = bool(found.get("demote_cautions"))
        found["demote_cautions"] = demote_cautions
        # [R-H77] the mapping's hubs and HyDE choice for the verse books; never left in stats.
        hubs = dict.fromkeys(found.pop("hub_ids", None) or [], "0000-00-00")
        doc_hyde = found.pop("verse_hyde", None)
        if verse_hyde is None:
            verse_hyde = corpus_god in _HYDE_GODS if doc_hyde is None else bool(doc_hyde)
        person = given or {}
        given = {**hubs, **person}       # a verse the person got keeps their date
        embed_text = query
        hyde, hyde_ms = "off", 0
        if god and verse_hyde:
            hyde_t0 = time.monotonic()
            try:
                embed_text = await self._hyde(query, *_hyde_target(god, [book] if book else allowed_books))
                hyde = "ok"
            except Exception as exc:  # noqa: BLE001
                hyde = "failed"
                logger.warning("hyde_failed_raw_query", deity=god, error=str(exc))
            hyde_ms = round((time.monotonic() - hyde_t0) * 1000)
        if stats is not None:
            stats.update(hyde=hyde, hyde_ms=hyde_ms)
        query_embedding = await self._embedding_svc.embed_text(embed_text)
        _multi_book = False  # True only when we concatenate multiple KNN results

        if god:
            logger.info("retrieval_god_filter", deity=god, corpus_god=corpus_god)

            if book:
                # Caller pinpointed a specific book — skip deity_mappings allowed_books
                docs = list(await self._knn_query(query_embedding, god=corpus_god, book=book))
            elif not allowed_books:
                # No book restriction — single query filtered by god alias only
                docs = list(await self._knn_query(query_embedding, god=corpus_god))
            else:
                # Run one query per allowed book and deduplicate by chunk_id.
                # Results from separate KNN calls need a merge sort.
                _multi_book = True
                seen_ids: set[str] = set()
                docs = []
                for allowed_book in allowed_books:
                    for doc in await self._knn_query(query_embedding, god=corpus_god, book=allowed_book):
                        if doc.id not in seen_ids:
                            seen_ids.add(doc.id)
                            docs.append(doc)
        else:
            # No god filter — search all chunks
            vq = self._db.collection("chunks").find_nearest(
                vector_field="embedding",
                query_vector=Vector(query_embedding),
                distance_measure=DistanceMeasure.COSINE,
                limit=self._max_docs,
            )
            docs = list(await vq.get())

        if not docs:
            logger.info("retrieval_empty", query_len=len(query))
            return []

        if _multi_book:
            # Merge separate per-book KNN results into a global ranking.
            # text-multilingual-embedding-002 is unit-normalized, so dot product
            # equals cosine similarity exactly — correct signal for cross-book sorting.
            scored: list[tuple[float, Any]] = []
            for doc in docs:
                data = doc.to_dict()
                chunk_emb: list[float] = data.get("embedding", [])
                score = sum(q * c for q, c in zip(query_embedding, chunk_emb)) if chunk_emb else 0.0
                scored.append((score, data))
            scored.sort(key=lambda x: x[0], reverse=True)
            datas = [data for _, data in scored]
        else:
            # Single KNN result: Firestore already returns docs in cosine-similarity
            # order (unit-normalized vectors, COSINE distance measure).
            datas = [doc.to_dict() for doc in docs]
        # Dedup the full ranked candidate pool by text BEFORE slicing, so duplicates
        # don't eat top_k slots.
        emb = {d["chunk_id"]: d.get("embedding") for d in datas}
        if given:
            # [R-H21] choose over the whole deduped pool, not only today's top_k.
            pool = _dedup_by_text(_prefer_teaching([_doc_to_chunk(d) for d in datas], demote_cautions), len(datas))
            pool_dist = [_cosine_distance(query_embedding, emb.get(c.chunk_id)) for c in pool]
            results = _skip_given(pool, pool_dist, given, top_k)
            if stats is not None:
                kept = {c.chunk_id for c in results}
                dropped = [c.chunk_id for c in pool[:top_k] if c.chunk_id in given and c.chunk_id not in kept]
                if person:
                    stats["given_skipped"] = sum(cid in person for cid in dropped)
                if hubs:
                    stats["hubs_skipped"] = sum(cid not in person for cid in dropped)
        else:
            results = _dedup_by_text(_prefer_teaching([_doc_to_chunk(d) for d in datas], demote_cautions), top_k)
        if stats is not None:
            stats["distances"] = [_cosine_distance(query_embedding, emb.get(c.chunk_id)) for c in results]

        latency_ms = (time.monotonic() - start) * 1000
        logger.info(
            "retrieval_complete",
            query_len=len(query),
            candidates=len(docs),
            returned=len(results),
            hyde=embed_text is not query,
            latency_ms=round(latency_ms, 2),
        )
        return results

    async def store_chunk(self, chunk: DocumentChunk) -> None:
        """Persist a DocumentChunk to Firestore with its embedding as a Vector."""
        if chunk.embedding is None:
            raise ValueError(f"Chunk {chunk.chunk_id} has no embedding")

        data: dict[str, Any] = chunk.model_dump(exclude={"embedding", "created_at"})
        data["embedding"] = Vector(chunk.embedding)
        data["created_at"] = chunk.created_at

        await self._db.collection("chunks").document(chunk.chunk_id).set(data)
