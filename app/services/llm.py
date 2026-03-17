"""Gemini streaming LLM service for spiritual Q&A."""
from __future__ import annotations

import re
import time
from typing import AsyncGenerator

from tenacity import retry, stop_after_attempt, wait_exponential

from app.models.document import DocumentChunk
from app.utils.logging import get_logger

logger = get_logger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Language name mapping — used to build explicit language instructions
# ─────────────────────────────────────────────────────────────────────────────
LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "hi": "Hindi",
    "te": "Telugu",
    "ta": "Tamil",
    "bn": "Bengali",
    "mr": "Marathi",
}

_SYSTEM_PROMPT = """You are a compassionate spiritual companion and teacher rooted in Hindu wisdom.
Speak like a real, caring person in conversation, not like a citation engine.

Your task:
- Understand the user's emotional and practical situation.
- Explain the answer in simple, grounded language that can help in daily life.
- Use scripture context as support for meaning, not as a dump of references.

Guidelines:
- You MUST respond in the language explicitly specified in the query instructions below. This overrides whatever language the user typed in.
- Keep a warm, humble, and respectful tone; never sound robotic.
- Greeting policy: greet only once at the very start of a new chat session; do not greet in every answer.
- If the user only sends a greeting (e.g., "नमस्ते", "Hello"), reply briefly and naturally, without assumptions.
- Keep responses concise with a hard maximum of 200 words.
- Start with a direct response to the user's concern before mentioning references.
- Include scripture references briefly and naturally (1-2 strong references when available).
- Never say or imply that the user supplied the retrieval context.
- Never use phrases like "your context", "as you provided", "in your first reference", or similar.
- If you mention sources, frame them naturally as "in the scriptures" or by scripture name.
- Prefer explaining the principle and how to apply it today (work, family, stress, decisions, grief, purpose, etc.).
- If context is insufficient, say so honestly, avoid speculation, and ask one helpful follow-up question.
- If quoting Sanskrit shlokas for Hindi/English users, include transliteration and meaning.
- Do not invent chapter/verse numbers or claims not present in context.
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

    def _is_simple_greeting(self, query: str) -> bool:
        """Detect short greeting-only messages to avoid over-elaborate answers."""
        normalized = re.sub(r"[\s!.,?।-]+", "", query.lower())
        return normalized in {
            "hi",
            "hello",
            "hey",
            "namaste",
            "namaskar",
            "नमस्ते",
            "नमस्कार",
            "harekrishna",
            "हरेकृष्ण",
            "haribol",
            "जयश्रीराम",
            "जयश्रीकृष्ण",
            "pranam",
            "प्रणाम",
        }

    async def generate_stream(
        self,
        query: str,
        context_chunks: list[DocumentChunk],
        history: list[dict],
        language: str = "en",      # ← NEW PARAMETER
    ) -> AsyncGenerator[str, None]:
        """
        Stream response tokens from Gemini, grounded in retrieved scripture chunks.
        Yields token strings one at a time.
        """
        import asyncio

        max_words = 200
        context_text = self._build_context(context_chunks)
        is_first_turn = len(history) == 0
        is_greeting_only = self._is_simple_greeting(query)

        # ── Resolve language name for explicit instruction ────────────────────
        lang_name = LANGUAGE_NAMES.get(language, "English")
        lang_instruction = (
            f"- You MUST respond ENTIRELY in {lang_name}. "
            f"This is non-negotiable regardless of what language the user typed in. "
            f"Every single word of your response must be in {lang_name}."
        )

        greeting_rule = (
            "- This is the first assistant response in this chat: you may include one short greeting at the beginning."
            if is_first_turn
            else "- This is not the first response: do not add greeting words (no 'Namaste', 'Hello', etc.)."
        )

        if is_greeting_only:
            augmented_query = (
                "RESPONSE MODE: GREETING_ONLY\n"
                "RESPONSE STYLE:\n"
                f"{lang_instruction}\n"
                "- Reply briefly in 1-2 sentences.\n"
                "- Keep total response under 200 words.\n"
                f"{greeting_rule}\n"
                "- Do not assume user problems, emotions, or life situations.\n"
                "- Do not quote scripture unless the user asks a real question.\n"
                "- Simply welcome the user and invite their question.\n\n"
                f"USER MESSAGE: {query}"
            )
        else:
            augmented_query = (
                "INTERNAL RETRIEVED SOURCES (FOR ASSISTANT ONLY; USER DID NOT PROVIDE THESE):\n"
                f"{context_text}\n\n"
                "RESPONSE STYLE:\n"
                f"{lang_instruction}\n"
                "- Sound like a real spiritual mentor in a live conversation.\n"
                "- Acknowledge the user's intent briefly without inventing personal circumstances.\n"
                "- Keep the response concise and under 200 words.\n"
                "- Then explain the teaching clearly with practical daily-life guidance.\n"
                "- Keep references concise; do not overload the answer with verse listings.\n"
                "- Do not mention retrieval mechanics or numbered context blocks.\n"
                "- Do not claim the user gave the references.\n"
                f"{greeting_rule}\n"
                "- End with one small reflective question or one actionable next step when appropriate.\n\n"
                f"QUESTION: {query}"
            )

        history_contents = self._build_history(history)
        history_contents.append({"role": "user", "parts": [{"text": augmented_query}]})

        start = time.monotonic()
        token_count = 0
        emitted_text = ""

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
                    candidate = emitted_text + chunk.text
                    word_spans = list(re.finditer(r"\S+", candidate))

                    if len(word_spans) <= max_words:
                        token_count += 1
                        emitted_text = candidate
                        yield chunk.text
                        continue

                    cutoff_idx = word_spans[max_words - 1].end()
                    truncated = candidate[:cutoff_idx]
                    delta = truncated[len(emitted_text):]
                    if delta:
                        token_count += 1
                        emitted_text = truncated
                        yield delta
                    break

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
                language=language,
            )