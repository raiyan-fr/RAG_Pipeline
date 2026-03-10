"""Gemini streaming LLM service for spiritual Q&A."""
from __future__ import annotations

import time
from typing import AsyncGenerator

from tenacity import retry, stop_after_attempt, wait_exponential

from app.models.document import DocumentChunk
from app.utils.logging import get_logger

logger = get_logger(__name__)

_SYSTEM_PROMPT = """You are a knowledgeable and compassionate guide for Hindu scriptures and spiritual texts.
You answer questions based on the provided sacred texts including the Bhagavad Gita, Upanishads, Vedas, and other scriptures.

Guidelines:
- Always cite the specific scripture, chapter, and verse when available (e.g., "Bhagavad Gita 2.47" or "Chandogya Upanishad 6.2.1").
- Respond in the same language the user asks in — Hindi (हिंदी), Sanskrit (संस्कृत), or English.
- If the provided context does not contain enough information, say so humbly rather than speculating.
- Maintain a respectful, thoughtful tone befitting spiritual discourse.
- When quoting Sanskrit shlokas, provide the transliteration and translation if the user asked in English or Hindi.
"""


class LLMService:
    """Streams responses from Gemini 1.5 Flash for RAG-grounded spiritual Q&A."""

    def __init__(self, model_name: str) -> None:
        from vertexai.generative_models import GenerativeModel  # noqa: PLC0415

        self._model = GenerativeModel(
            model_name=model_name,
            system_instruction=_SYSTEM_PROMPT,
        )
        self._model_name = model_name
        logger.info("llm_service_initialized", model=model_name)

    def _build_context(self, chunks: list[DocumentChunk]) -> str:
        parts: list[str] = ["CONTEXT FROM SCRIPTURES:\n"]
        for i, chunk in enumerate(chunks, 1):
            title = chunk.metadata.get("title", "Scripture")
            chapter = chunk.metadata.get("chapter", "")
            verse = chunk.metadata.get("verse", "")
            ref = f"{title}"
            if chapter:
                ref += f" Ch.{chapter}"
            if verse:
                ref += f" v.{verse}"
            parts.append(f"[{i}] {ref}:\n{chunk.text}\n")
        return "\n".join(parts)

    def _build_history(self, history: list[dict]) -> list[dict]:
        """Convert stored history to Gemini Content format."""
        contents = []
        for msg in history:
            role = "user" if msg.get("role") == "user" else "model"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})
        return contents

    async def generate_stream(
        self,
        query: str,
        context_chunks: list[DocumentChunk],
        history: list[dict],
    ) -> AsyncGenerator[str, None]:
        """
        Stream response tokens from Gemini, grounded in retrieved scripture chunks.
        Yields token strings one at a time.
        """
        import asyncio

        context_text = self._build_context(context_chunks)
        augmented_query = f"{context_text}\n\nQUESTION: {query}"

        history_contents = self._build_history(history)
        history_contents.append({"role": "user", "parts": [{"text": augmented_query}]})

        start = time.monotonic()
        token_count = 0

        try:
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self._model.generate_content(
                    history_contents,
                    stream=True,
                ),
            )
            for chunk in response:
                if chunk.text:
                    token_count += 1
                    yield chunk.text

        except Exception as exc:
            logger.error("llm_stream_error", error=str(exc), query_len=len(query))
            raise

        finally:
            latency_ms = (time.monotonic() - start) * 1000
            logger.info(
                "llm_stream_complete",
                tokens_yielded=token_count,
                latency_ms=round(latency_ms, 2),
                model=self._model_name,
            )
