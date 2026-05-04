# app/services/embedding.py
#
# Vertex AI embedding service with script-aware batching.
#
# Model: text-multilingual-embedding-002 (768-dim vectors).
# Limits per Vertex AI request: max 250 instances AND max 20,000 tokens.
#
# Batching strategy:
#   Chunks are greedily packed into batches until either cap would be exceeded.
#   Token estimation is script-aware: Devanagari (Hindi/Sanskrit) chars are
#   counted 1 token/char (vs 1 token/4 chars for Latin) because Devanagari
#   tokenizes much more densely. This prevents over-packing for Hindi scripture.
#   Oversized single chunks are sent alone (and logged as warnings).
#
# Retry: tenacity @retry(3 attempts, exponential backoff 1-10s) on Vertex errors.

"""Vertex AI multilingual embedding service with batching and retry."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from tenacity import retry, stop_after_attempt, wait_exponential

from app.utils.logging import get_logger

if TYPE_CHECKING:
    pass

logger = get_logger(__name__)

# Vertex AI has two limits per request:
#   - max 250 instances (chunks)
#   - max 20,000 input tokens across all instances
# We stay well under both. Token count is approximated as chars/4, which is
# a standard heuristic that over-estimates slightly for Latin scripts and
# under-estimates for Devanagari — so we leave generous headroom.
_MAX_BATCH_INSTANCES = 250
# _MAX_BATCH_TOKENS = 18_000   # headroom under the 20k hard limit
_MAX_BATCH_TOKENS = 15_000   # aggressive headroom; Vertex tokenization varies by script
_CHARS_PER_TOKEN = 4


# def _estimate_tokens(text: str) -> int:
#     # Cheap approximation; good enough for batching decisions.
#     return max(1, len(text) // _CHARS_PER_TOKEN)

def _estimate_tokens(text: str) -> int:
    """
    Rough token estimate. Devanagari (Hindi/Sanskrit) tokenizes much more
    densely than Latin text — roughly 1 token per character vs 1 per 4 chars.
    We use character-script detection to pick the right divisor.
    """
    if not text:
        return 1
    # Count Devanagari characters (U+0900 – U+097F)
    deva = sum(1 for ch in text if '\u0900' <= ch <= '\u097F')
    latin = len(text) - deva
    # Sanskrit/Hindi: ~1 token per char. Latin: ~1 token per 4 chars.
    return max(1, deva + (latin // 4))


class EmbeddingService:
    """Wraps Vertex AI TextEmbeddingModel for async-friendly batched embedding."""

    def __init__(self, model_name: str) -> None:
        from vertexai.language_models import TextEmbeddingModel  # noqa: PLC0415

        self._model = TextEmbeddingModel.from_pretrained(model_name)
        self._model_name = model_name
        logger.info("embedding_service_initialized", model=model_name)

    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=10),
        reraise=True,
    )
    def _embed_batch_sync(self, texts: list[str]) -> list[list[float]]:
        """Synchronous batch embed (called from async via run_in_executor)."""
        response = self._model.get_embeddings(texts)  # type: ignore
        return [r.values for r in response]

    async def embed_text(self, text: str) -> list[float]:
        """Embed a single text string."""
        results = await self.embed_batch([text])
        return results[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """
        Embed a list of texts, splitting into batches that respect BOTH
        Vertex AI limits: max 250 instances AND max 20,000 tokens per request.
        Returns embeddings in the same order as input.
        """
        import asyncio

        if not texts:
            return []

        start = time.monotonic()
        all_embeddings: list[list[float]] = []

        # Build batches greedily: add chunks until either the instance cap
        # or the token cap would be exceeded, then flush.
        batch: list[str] = []
        batch_tokens = 0

        async def flush(b: list[str]) -> None:
            if not b:
                return
            loop = asyncio.get_event_loop()
            embeddings = await loop.run_in_executor(
                None, self._embed_batch_sync, b
            )
            all_embeddings.extend(embeddings)

        for text in texts:
            tok = _estimate_tokens(text)

            # Edge case: a single chunk exceeds the per-request token limit.
            # Send it alone and let Vertex either accept it (if our estimate
            # was conservative) or error out loudly.
            if tok >= _MAX_BATCH_TOKENS:
                await flush(batch)
                batch, batch_tokens = [], 0
                logger.warning(
                    "oversize_chunk",
                    estimated_tokens=tok,
                    limit=_MAX_BATCH_TOKENS,
                    char_len=len(text),
                )
                await flush([text])
                continue

            would_exceed = (
                len(batch) >= _MAX_BATCH_INSTANCES
                or batch_tokens + tok > _MAX_BATCH_TOKENS
            )
            if would_exceed:
                await flush(batch)
                batch, batch_tokens = [], 0

            batch.append(text)
            batch_tokens += tok

        await flush(batch)

        latency_ms = (time.monotonic() - start) * 1000
        logger.info(
            "batch_embedded",
            count=len(texts),
            latency_ms=round(latency_ms, 2),
            model=self._model_name,
        )
        return all_embeddings

# """Vertex AI multilingual embedding service with batching and retry."""
# from __future__ import annotations

# import time
# from typing import TYPE_CHECKING

# from tenacity import retry, stop_after_attempt, wait_exponential

# from app.utils.logging import get_logger

# if TYPE_CHECKING:
#     pass

# logger = get_logger(__name__)

# _BATCH_SIZE = 250  # Vertex AI limit per request


# class EmbeddingService:
#     """Wraps Vertex AI TextEmbeddingModel for async-friendly batched embedding."""

#     def __init__(self, model_name: str) -> None:
#         from vertexai.language_models import TextEmbeddingModel  # noqa: PLC0415

#         self._model = TextEmbeddingModel.from_pretrained(model_name)
#         self._model_name = model_name
#         logger.info("embedding_service_initialized", model=model_name)

#     @retry(
#         stop=stop_after_attempt(3),
#         wait=wait_exponential(multiplier=1, min=1, max=10),
#         reraise=True,
#     )
#     def _embed_batch_sync(self, texts: list[str]) -> list[list[float]]:
#         """Synchronous batch embed (called from async via run_in_executor)."""
#         inputs = [t for t in texts]
#         response = self._model.get_embeddings(inputs) # type: ignore
#         return [r.values for r in response]

#     async def embed_text(self, text: str) -> list[float]:
#         """Embed a single text string."""
#         results = await self.embed_batch([text])
#         return results[0]

#     async def embed_batch(self, texts: list[str]) -> list[list[float]]:
#         """
#         Embed a list of texts, splitting into batches of 250 automatically.
#         Returns embeddings in the same order as input.
#         """
#         import asyncio

#         if not texts:
#             return []

#         start = time.monotonic()
#         all_embeddings: list[list[float]] = []

#         for i in range(0, len(texts), _BATCH_SIZE):
#             batch = texts[i : i + _BATCH_SIZE]
#             loop = asyncio.get_event_loop()
#             embeddings = await loop.run_in_executor(
#                 None, self._embed_batch_sync, batch
#             )
#             all_embeddings.extend(embeddings)

#         latency_ms = (time.monotonic() - start) * 1000
#         logger.info(
#             "batch_embedded",
#             count=len(texts),
#             latency_ms=round(latency_ms, 2),
#             model=self._model_name,
#         )
#         return all_embeddings
