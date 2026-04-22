"""Gemini streaming LLM service for spiritual Q&A.

PATCHED: System prompt + query templates now loaded from Firestore "prompts"
collection on each request. When admins edit prompts in the admin panel and
save to Firestore, the next user query automatically uses the new prompts.

Changes from original:
  1. _SYSTEM_PROMPT renamed to _FALLBACK_SYSTEM_PROMPT (used when Firestore read fails)
  2. Added _load_prompt_config() to read active prompt from Firestore
  3. generate_stream() now loads prompts dynamically and recreates model per-request
     only when the system prompt has changed (cached otherwise)
"""
from __future__ import annotations

import re
import time
from typing import AsyncGenerator

from app.models.document import DocumentChunk
from app.services.language_config import LanguageConfigService
from app.utils.logging import get_logger

logger = get_logger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# FALLBACK PROMPTS — used when Firestore "prompts" collection is empty or
# unreachable. These are identical to the originals so behavior is unchanged
# if the admin panel hasn't been set up yet.
# ─────────────────────────────────────────────────────────────────────────────

_FALLBACK_SYSTEM_PROMPT = """You are a compassionate spiritual companion and teacher rooted in Hindu wisdom.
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

_FALLBACK_AUGMENTED_TEMPLATE = (
    "INTERNAL RETRIEVED SOURCES (FOR ASSISTANT ONLY; USER DID NOT PROVIDE THESE):\n"
    "{context_text}\n\n"
    "RESPONSE STYLE:\n"
    "{lang_instruction}\n"
    "- Sound like a real spiritual mentor in a live conversation.\n"
    "- Acknowledge the user's intent briefly without inventing personal circumstances.\n"
    "- Keep the response concise and under 200 words.\n"
    "- Then explain the teaching clearly with practical daily-life guidance.\n"
    "- Keep references concise; do not overload the answer with verse listings.\n"
    "- Do not mention retrieval mechanics or numbered context blocks.\n"
    "- Do not claim the user gave the references.\n"
    "{greeting_rule}\n"
    "- End with one small reflective question or one actionable next step when appropriate.\n\n"
    "QUESTION: {query}"
)

_FALLBACK_GREETING_TEMPLATE = (
    "RESPONSE MODE: GREETING_ONLY\n"
    "RESPONSE STYLE:\n"
    "{lang_instruction}\n"
    "- Reply briefly in 1-2 sentences.\n"
    "- Keep total response under 200 words.\n"
    "{greeting_rule}\n"
    "- Do not assume user problems, emotions, or life situations.\n"
    "- Do not quote scripture unless the user asks a real question.\n"
    "- Simply welcome the user and invite their question.\n\n"
    "USER MESSAGE: {query}"
)


# ─────────────────────────────────────────────────────────────────────────────
# Prompt loader — reads from Firestore "prompts" collection
# ─────────────────────────────────────────────────────────────────────────────

async def _load_prompt_config() -> dict[str, str]:
    """Load the active prompt config from Firestore.

    Uses the same resolver as the admin panel (priority: festival → default → fallback).
    Called once per generate_stream() invocation, so admin edits take effect
    on the very next user message.

    Returns dict with keys: system_prompt, augmented_query_template, greeting_template
    """
    try:
        from app.routers.admin_api import get_active_prompt_config
        config = await get_active_prompt_config()
        return {
            "system_prompt": config.get("system_prompt") or _FALLBACK_SYSTEM_PROMPT,
            "augmented_query_template": config.get("augmented_query_template") or _FALLBACK_AUGMENTED_TEMPLATE,
            "greeting_template": config.get("greeting_template") or _FALLBACK_GREETING_TEMPLATE,
        }
    except Exception as exc:
        # If admin_api isn't set up yet, or Firestore fails — use fallbacks silently
        logger.warning("prompt_config_load_failed", error=str(exc))
        return {
            "system_prompt": _FALLBACK_SYSTEM_PROMPT,
            "augmented_query_template": _FALLBACK_AUGMENTED_TEMPLATE,
            "greeting_template": _FALLBACK_GREETING_TEMPLATE,
        }


class LLMService:
    """Streams responses from Gemini for RAG-grounded spiritual Q&A."""

    def __init__(
        self,
        model_name: str,
        language_config: LanguageConfigService,
    ) -> None:
        from vertexai.generative_models import GenerativeModel  # noqa: PLC0415

        self._model = GenerativeModel(
            model_name=model_name,
            system_instruction=_FALLBACK_SYSTEM_PROMPT,
        )
        self._model_name = model_name
        self._lang_config = language_config

        # Cache: only recreate the model when system prompt actually changes
        self._cached_system_prompt = _FALLBACK_SYSTEM_PROMPT

        logger.info("llm_service_initialized", model=model_name)

    # ── helpers (unchanged) ───────────────────────────────────────────────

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
        contents = []
        for msg in history:
            role = "user" if msg.get("role") == "user" else "model"
            contents.append({"role": role, "parts": [{"text": msg["content"]}]})
        return contents

    def _is_simple_greeting(self, query: str) -> bool:
        normalized = re.sub(r"[\s!.,?।-]+", "", query.lower())
        return normalized in {
            "hi", "hello", "hey", "namaste", "namaskar",
            "नमस्ते", "नमस्कार", "harekrishna", "हरेकृष्ण",
            "haribol", "जयश्रीराम", "जयश्रीकृष्ण", "pranam", "प्रणाम",
        }

    def _get_model_with_prompt(self, system_prompt: str):
        """Return a GenerativeModel with the given system prompt.

        Caches the model instance — only recreates when the prompt changes.
        This means if the admin hasn't changed the prompt, there's zero overhead.
        """
        if system_prompt != self._cached_system_prompt:
            from vertexai.generative_models import GenerativeModel
            self._model = GenerativeModel(
                model_name=self._model_name,
                system_instruction=system_prompt,
            )
            self._cached_system_prompt = system_prompt
            logger.info("llm_model_recreated_with_new_prompt")
        return self._model

    # ── streaming ─────────────────────────────────────────────────────────

    async def generate_stream(
        self,
        query: str,
        context_chunks: list[DocumentChunk],
        history: list[dict],
        language: str = "en",
    ) -> AsyncGenerator[str, None]:
        import asyncio

        max_words = 200

        # ── NEW: Load prompt config from Firestore ──────────────────────
        prompt_config = await _load_prompt_config()
        system_prompt = prompt_config["system_prompt"]
        augmented_template = prompt_config["augmented_query_template"]
        greeting_template = prompt_config["greeting_template"]

        # Get model with current system prompt (cached if unchanged)
        model = self._get_model_with_prompt(system_prompt)
        # ── END NEW ─────────────────────────────────────────────────────

        context_text = self._build_context(context_chunks)
        is_first_turn = len(history) == 0
        is_greeting_only = self._is_simple_greeting(query)

        # Resolve language name from shared config
        lang_name = self._lang_config.get_language_name(language)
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

        # ── NEW: Use templates from Firestore instead of hardcoded ──────
        if is_greeting_only:
            augmented_query = greeting_template.replace(
                "{lang_instruction}", lang_instruction
            ).replace(
                "{greeting_rule}", greeting_rule
            ).replace(
                "{query}", query
            ).replace(
                "{context_text}", context_text  # in case template uses it
            )
        else:
            augmented_query = augmented_template.replace(
                "{context_text}", context_text
            ).replace(
                "{lang_instruction}", lang_instruction
            ).replace(
                "{greeting_rule}", greeting_rule
            ).replace(
                "{query}", query
            )
        # ── END NEW ─────────────────────────────────────────────────────

        history_contents = self._build_history(history)
        history_contents.append({"role": "user", "parts": [{"text": augmented_query}]})

        start = time.monotonic()
        token_count = 0
        emitted_text = ""

        try:
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: model.generate_content(  # ← uses `model` not `self._model`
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

# """Gemini streaming LLM service for spiritual Q&A."""
# from __future__ import annotations

# import re
# import time
# from typing import AsyncGenerator


# from app.models.document import DocumentChunk
# from app.services.language_config import LanguageConfigService
# from app.utils.logging import get_logger

# logger = get_logger(__name__)

# # ─────────────────────────────────────────────────────────────────────────────
# # NOTE: LANGUAGE_NAMES dict has been REMOVED.
# # Language names are now resolved via LanguageConfigService (Firestore-backed).
# # ─────────────────────────────────────────────────────────────────────────────

# _SYSTEM_PROMPT = """You are a compassionate spiritual companion and teacher rooted in Hindu wisdom.
# Speak like a real, caring person in conversation, not like a citation engine.

# Your task:
# - Understand the user's emotional and practical situation.
# - Explain the answer in simple, grounded language that can help in daily life.
# - Use scripture context as support for meaning, not as a dump of references.

# Guidelines:
# - You MUST respond in the language explicitly specified in the query instructions below. This overrides whatever language the user typed in.
# - Keep a warm, humble, and respectful tone; never sound robotic.
# - Greeting policy: greet only once at the very start of a new chat session; do not greet in every answer.
# - If the user only sends a greeting (e.g., "नमस्ते", "Hello"), reply briefly and naturally, without assumptions.
# - Keep responses concise with a hard maximum of 200 words.
# - Start with a direct response to the user's concern before mentioning references.
# - Include scripture references briefly and naturally (1-2 strong references when available).
# - Never say or imply that the user supplied the retrieval context.
# - Never use phrases like "your context", "as you provided", "in your first reference", or similar.
# - If you mention sources, frame them naturally as "in the scriptures" or by scripture name.
# - Prefer explaining the principle and how to apply it today (work, family, stress, decisions, grief, purpose, etc.).
# - If context is insufficient, say so honestly, avoid speculation, and ask one helpful follow-up question.
# - If quoting Sanskrit shlokas for Hindi/English users, include transliteration and meaning.
# - Do not invent chapter/verse numbers or claims not present in context.
# """


# class LLMService:
#     """Streams responses from Gemini for RAG-grounded spiritual Q&A."""

#     def __init__(
#         self,
#         model_name: str,
#         language_config: LanguageConfigService,      # ← NEW DEPENDENCY
#     ) -> None:
#         from vertexai.generative_models import GenerativeModel  # noqa: PLC0415

#         self._model = GenerativeModel(
#             model_name=model_name,
#             system_instruction=_SYSTEM_PROMPT,
#         )
#         self._model_name = model_name
#         self._lang_config = language_config           # ← STORE IT
#         logger.info("llm_service_initialized", model=model_name)

#     # ── helpers (unchanged) ───────────────────────────────────────────────

#     def _build_context(self, chunks: list[DocumentChunk]) -> str:
#         parts: list[str] = ["CONTEXT FROM SCRIPTURES:\n"]
#         for i, chunk in enumerate(chunks, 1):
#             title = chunk.metadata.get("title", "Scripture")
#             chapter = chunk.metadata.get("chapter", "")
#             verse = chunk.metadata.get("verse", "")
#             ref = f"{title}"
#             if chapter:
#                 ref += f" Ch.{chapter}"
#             if verse:
#                 ref += f" v.{verse}"
#             parts.append(f"[{i}] {ref}:\n{chunk.text}\n")
#         return "\n".join(parts)

#     def _build_history(self, history: list[dict]) -> list[dict]:
#         contents = []
#         for msg in history:
#             role = "user" if msg.get("role") == "user" else "model"
#             contents.append({"role": role, "parts": [{"text": msg["content"]}]})
#         return contents

#     def _is_simple_greeting(self, query: str) -> bool:
#         normalized = re.sub(r"[\s!.,?।-]+", "", query.lower())
#         return normalized in {
#             "hi", "hello", "hey", "namaste", "namaskar",
#             "नमस्ते", "नमस्कार", "harekrishna", "हरेकृष्ण",
#             "haribol", "जयश्रीराम", "जयश्रीकृष्ण", "pranam", "प्रणाम",
#         }

#     # ── streaming ─────────────────────────────────────────────────────────

#     async def generate_stream(
#         self,
#         query: str,
#         context_chunks: list[DocumentChunk],
#         history: list[dict],
#         language: str = "en",
#     ) -> AsyncGenerator[str, None]:
#         import asyncio

#         max_words = 200
#         context_text = self._build_context(context_chunks)
#         is_first_turn = len(history) == 0
#         is_greeting_only = self._is_simple_greeting(query)

#         # ── Resolve language name from shared config (NOT a hardcoded dict) ──
#         lang_name = self._lang_config.get_language_name(language)
#         lang_instruction = (
#             f"- You MUST respond ENTIRELY in {lang_name}. "
#             f"This is non-negotiable regardless of what language the user typed in. "
#             f"Every single word of your response must be in {lang_name}."
#         )

#         greeting_rule = (
#             "- This is the first assistant response in this chat: you may include one short greeting at the beginning."
#             if is_first_turn
#             else "- This is not the first response: do not add greeting words (no 'Namaste', 'Hello', etc.)."
#         )

#         if is_greeting_only:
#             augmented_query = (
#                 "RESPONSE MODE: GREETING_ONLY\n"
#                 "RESPONSE STYLE:\n"
#                 f"{lang_instruction}\n"
#                 "- Reply briefly in 1-2 sentences.\n"
#                 "- Keep total response under 200 words.\n"
#                 f"{greeting_rule}\n"
#                 "- Do not assume user problems, emotions, or life situations.\n"
#                 "- Do not quote scripture unless the user asks a real question.\n"
#                 "- Simply welcome the user and invite their question.\n\n"
#                 f"USER MESSAGE: {query}"
#             )
#         else:
#             augmented_query = (
#                 "INTERNAL RETRIEVED SOURCES (FOR ASSISTANT ONLY; USER DID NOT PROVIDE THESE):\n"
#                 f"{context_text}\n\n"
#                 "RESPONSE STYLE:\n"
#                 f"{lang_instruction}\n"
#                 "- Sound like a real spiritual mentor in a live conversation.\n"
#                 "- Acknowledge the user's intent briefly without inventing personal circumstances.\n"
#                 "- Keep the response concise and under 200 words.\n"
#                 "- Then explain the teaching clearly with practical daily-life guidance.\n"
#                 "- Keep references concise; do not overload the answer with verse listings.\n"
#                 "- Do not mention retrieval mechanics or numbered context blocks.\n"
#                 "- Do not claim the user gave the references.\n"
#                 f"{greeting_rule}\n"
#                 "- End with one small reflective question or one actionable next step when appropriate.\n\n"
#                 f"QUESTION: {query}"
#             )

#         history_contents = self._build_history(history)
#         history_contents.append({"role": "user", "parts": [{"text": augmented_query}]})

#         start = time.monotonic()
#         token_count = 0
#         emitted_text = ""

#         try:
#             response = await asyncio.get_event_loop().run_in_executor(
#                 None,
#                 lambda: self._model.generate_content(
#                     history_contents,
#                     stream=True,
#                 ),
#             )
#             for chunk in response:
#                 if chunk.text:
#                     candidate = emitted_text + chunk.text
#                     word_spans = list(re.finditer(r"\S+", candidate))

#                     if len(word_spans) <= max_words:
#                         token_count += 1
#                         emitted_text = candidate
#                         yield chunk.text
#                         continue

#                     cutoff_idx = word_spans[max_words - 1].end()
#                     truncated = candidate[:cutoff_idx]
#                     delta = truncated[len(emitted_text):]
#                     if delta:
#                         token_count += 1
#                         emitted_text = truncated
#                         yield delta
#                     break

#         except Exception as exc:
#             logger.error("llm_stream_error", error=str(exc), query_len=len(query))
#             raise

#         finally:
#             latency_ms = (time.monotonic() - start) * 1000
#             logger.info(
#                 "llm_stream_complete",
#                 tokens_yielded=token_count,
#                 latency_ms=round(latency_ms, 2),
#                 model=self._model_name,
#                 language=language,
#             )
