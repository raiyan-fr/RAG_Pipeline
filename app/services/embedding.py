"""Vertex AI multilingual embedding service with batching and retry."""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from tenacity import retry, stop_after_attempt, wait_exponential

from app.utils.logging import get_logger

if TYPE_CHECKING:
    pass

logger = get_logger(__name__)

_BATCH_SIZE = 250  # Vertex AI limit per request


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
        inputs = [t for t in texts]
        response = self._model.get_embeddings(inputs) # type: ignore
        return [r.values for r in response]

    async def embed_text(self, text: str) -> list[float]:
        """Embed a single text string."""
        results = await self.embed_batch([text])
        return results[0]

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        """
        Embed a list of texts, splitting into batches of 250 automatically.
        Returns embeddings in the same order as input.
        """
        import asyncio

        if not texts:
            return []

        start = time.monotonic()
        all_embeddings: list[list[float]] = []

        for i in range(0, len(texts), _BATCH_SIZE):
            batch = texts[i : i + _BATCH_SIZE]
            loop = asyncio.get_event_loop()
            embeddings = await loop.run_in_executor(
                None, self._embed_batch_sync, batch
            )
            all_embeddings.extend(embeddings)

        latency_ms = (time.monotonic() - start) * 1000
        logger.info(
            "batch_embedded",
            count=len(texts),
            latency_ms=round(latency_ms, 2),
            model=self._model_name,
        )
        return all_embeddings
