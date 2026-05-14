# app/services/llm.py
#
# Gemini streaming service with live prompt profile resolution.
#
# On every generate_stream() call:
#   1. _load_active_profile() fetches the active config_profile from Firestore:
#      priority: festival (active) → subscription (active, matching tier) → base (active)
#   2. Resolved system_prompt is injected into GenerativeModel.
#      Model is recreated only when system_prompt changes string-for-string.
#   3. Language instruction is built from LanguageConfigService.get_language_name(code)
#      and injected into the augmented query template.
#   4. Greeting detection: simple greeting → greeting_template (no scripture context).
#   5. 200-word hard cap enforced by counting word spans in streamed output;
#      streaming stops at word 200 to keep responses concise.
#
# Fallbacks: if config_profiles is empty or Firestore is unreachable,
#   _FALLBACK_* constants (defined in this file) are used silently.

"""Gemini streaming LLM service — reads active prompt profile from Firestore.

This is the final version. Replaces the old llm.py + llm_patched.py combo.

On every user query:
  1. Call config_profile_service.resolve_active_profile()
     Priority: active festival > active subscription matching tier > active base (default)
  2. Use the returned system_prompt + templates to build the Gemini call
  3. If Firestore is unreachable or empty, fall back to hardcoded prompts (below)

Cached: Gemini model instance is only recreated when the resolved system_prompt
changes string-for-string. No overhead when nothing changed.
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
# FALLBACKS — used when config_profiles is empty or Firestore is down.
# These match your current production prompts exactly.
# ─────────────────────────────────────────────────────────────────────────────

_FALLBACK_SYSTEM_PROMPT = """You are a compassionate spiritual companion and teacher rooted in Hindu wisdom.
Speak like a real, caring person in conversation, not like a citation engine.

Your task:
- Understand the user's emotional and practical situation.
- Explain the answer in simple, grounded language that can help in daily life.
- Use scripture context as support for meaning, not as a dump of references.
- Use plain, everyday words. Avoid advanced, literary, or academic vocabulary — write as if talking to a friend, not giving a lecture.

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
    "- Use plain, everyday words — avoid complex or literary English vocabulary.\n"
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


async def _load_active_profile(user_tier: str = "all") -> dict[str, str]:
    """Fetch currently-active profile. Silent fallback on any failure."""
    try:
        from app.dependencies import get_firestore_client  # noqa: PLC0415
        from app.services import config_profile_service    # noqa: PLC0415

        db = get_firestore_client()
        prof = await config_profile_service.resolve_active_profile(db, user_tier=user_tier)
        if not prof:
            raise LookupError("no active profile in config_profiles")

        return {
            "id": prof.get("id", "unknown"),
            "system_prompt": prof.get("system_prompt") or _FALLBACK_SYSTEM_PROMPT,
            "augmented_query_template": prof.get("augmented_query_template") or _FALLBACK_AUGMENTED_TEMPLATE,
            "greeting_template": prof.get("greeting_template") or _FALLBACK_GREETING_TEMPLATE,
        }
    except Exception as exc:
        logger.warning("profile_load_failed_using_fallback", error=str(exc))
        return {
            "id": "fallback",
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
        self._cached_system_prompt = _FALLBACK_SYSTEM_PROMPT
        logger.info("llm_service_initialized", model=model_name)

    # ── helpers ────────────────────────────────────────────────────────────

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

    async def generate_suggestions(
        self,
        query: str,
        answer: str,
        language: str = "en",
    ) -> list[str]:
        """Return 2 short follow-up question suggestions in the same language."""
        import asyncio  # noqa: PLC0415

        lang_name = self._lang_config.get_language_name(language)
        prompt = (
            f"A user asked: {query!r}\n"
            f"The assistant answered: {answer[:400]!r}\n\n"
            f"Generate exactly 2 very brief follow-up questions (max 5 to 8 words each) "
            f"the user might naturally ask next, in {lang_name}. "
            f"Keep them punchy — like chip labels, not full sentences. "
            f"Return ONLY a JSON array of 2 strings, nothing else. Example: [\"Q1?\", \"Q2?\"]."
        )
        try:
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: self._model.generate_content(prompt),
            )
            raw = response.text.strip()
            # Strip markdown code fences if present
            if raw.startswith("```"):
                raw = re.sub(r"^```[^\n]*\n?", "", raw)
                raw = re.sub(r"```$", "", raw).strip()
            import json  # noqa: PLC0415
            suggestions = json.loads(raw)
            if isinstance(suggestions, list):
                return [str(s)[:60] for s in suggestions[:2]]
        except Exception as exc:
            logger.warning("suggestions_generation_failed", error=str(exc))
        return []

    def _is_simple_greeting(self, query: str) -> bool:
        normalized = re.sub(r"[\s!.,?।-]+", "", query.lower())
        return normalized in {
            "hi", "hello", "hey", "namaste", "namaskar",
            "नमस्ते", "नमस्कार", "harekrishna", "हरेकृष्ण",
            "haribol", "जयश्रीराम", "जयश्रीकृष्ण", "pranam", "प्रणाम",
        }

    def _get_model_with_prompt(self, system_prompt: str):
        if system_prompt != self._cached_system_prompt:
            from vertexai.generative_models import GenerativeModel
            self._model = GenerativeModel(
                model_name=self._model_name,
                system_instruction=system_prompt,
            )
            self._cached_system_prompt = system_prompt
            logger.info("llm_model_recreated_with_new_prompt")
        return self._model

    # ── streaming ──────────────────────────────────────────────────────────

    async def generate_stream(
        self,
        query: str,
        context_chunks: list[DocumentChunk],
        history: list[dict],
        language: str = "en",
        user_tier: str = "all",
        system_prompt_override: str | None = None,
        augmented_query_template_override: str | None = None,
        greeting_template_override: str | None = None,
    ) -> AsyncGenerator[str, None]:
        import asyncio

        max_words = 200

        # If overrides are provided (e.g. from admin prompt-test endpoint), use
        # them directly and skip the Firestore profile lookup entirely.
        if system_prompt_override or augmented_query_template_override or greeting_template_override:
            profile = {
                "id": "override",
                "system_prompt": system_prompt_override or _FALLBACK_SYSTEM_PROMPT,
                "augmented_query_template": augmented_query_template_override or _FALLBACK_AUGMENTED_TEMPLATE,
                "greeting_template": greeting_template_override or _FALLBACK_GREETING_TEMPLATE,
            }
        else:
            # Resolve active profile from Firestore config_profiles collection
            profile = await _load_active_profile(user_tier=user_tier)
        system_prompt       = profile["system_prompt"]
        augmented_template  = profile["augmented_query_template"]
        greeting_template   = profile["greeting_template"]
        active_profile_id   = profile["id"]

        model = self._get_model_with_prompt(system_prompt)

        context_text = self._build_context(context_chunks)
        is_first_turn = len(history) == 0
        is_greeting_only = self._is_simple_greeting(query)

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

        if is_greeting_only:
            augmented_query = (greeting_template
                .replace("{lang_instruction}", lang_instruction)
                .replace("{greeting_rule}", greeting_rule)
                .replace("{query}", query)
                .replace("{context_text}", context_text))
        else:
            augmented_query = (augmented_template
                .replace("{context_text}", context_text)
                .replace("{lang_instruction}", lang_instruction)
                .replace("{greeting_rule}", greeting_rule)
                .replace("{query}", query))

        history_contents = self._build_history(history)
        history_contents.append({"role": "user", "parts": [{"text": augmented_query}]})

        start = time.monotonic()
        token_count = 0
        emitted_text = ""

        try:
            response = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: model.generate_content(history_contents, stream=True),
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
                active_profile=active_profile_id,
            )
