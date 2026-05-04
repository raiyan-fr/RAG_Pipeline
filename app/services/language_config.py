# app/services/language_config.py
#
# Supported language configuration loaded from Firestore at startup.
#
# Firestore collection: `languages` (shared with the server and mobile UI)
# Each doc: { code, name, native, flag, active, display_order }
#
# load() is called once in app lifespan (main.py) via init_language_config().
# If Firestore read fails or returns empty, falls back to 6 hardcoded languages:
#   en, hi, te, ta, bn, mr
#
# Public API used by LLMService:
#   get_language_name("hi") → "Hindi"  (for building the language instruction string)
#   is_supported("hi")      → True
#   list_active()           → sorted list for GET /api/languages response

"""Language configuration service — single source of truth for supported languages.

Reads from Firestore `languages` collection so that server, AI prompts,
and client UI all consume the same data.
"""
from __future__ import annotations

from typing import Any

from google.cloud.firestore_v1 import AsyncClient

from app.utils.logging import get_logger

logger = get_logger(__name__)

LANGUAGES_COLLECTION = "languages"

# Fallback used only if Firestore read fails at startup
_FALLBACK_LANGUAGES: dict[str, dict[str, Any]] = {
    "en": {"code": "en", "name": "English", "native": "English", "flag": "🇬🇧", "active": True, "display_order": 1},
    "hi": {"code": "hi", "name": "Hindi", "native": "हिन्दी", "flag": "🇮🇳", "active": True, "display_order": 2},
    "te": {"code": "te", "name": "Telugu", "native": "తెలుగు", "flag": "🌺", "active": True, "display_order": 3},
    "ta": {"code": "ta", "name": "Tamil", "native": "தமிழ்", "flag": "🌸", "active": True, "display_order": 4},
    "bn": {"code": "bn", "name": "Bengali", "native": "বাংলা", "flag": "🌻", "active": True, "display_order": 5},
    "mr": {"code": "mr", "name": "Marathi", "native": "मराठी", "flag": "🏔️", "active": True, "display_order": 6},
}


class LanguageConfigService:
    """Loads and caches supported-language configuration from Firestore."""

    def __init__(self, db: AsyncClient) -> None:
        self._db = db
        self._languages: dict[str, dict[str, Any]] = {}
        self._loaded = False

    # ── Bootstrap ─────────────────────────────────────────────────────────
    async def load(self) -> None:
        """Fetch all language docs from Firestore. Call once at startup."""
        try:
            docs = self._db.collection(LANGUAGES_COLLECTION).order_by("display_order")
            result: dict[str, dict[str, Any]] = {}
            async for doc in docs.stream():
                data = doc.to_dict()
                code = data.get("code", doc.id)
                result[code] = data
            if result:
                self._languages = result
                self._loaded = True
                logger.info("language_config_loaded", count=len(result))
            else:
                logger.warning("language_config_empty_using_fallback")
                self._languages = dict(_FALLBACK_LANGUAGES)
                self._loaded = True
        except Exception as exc:
            logger.error("language_config_load_failed", error=str(exc))
            self._languages = dict(_FALLBACK_LANGUAGES)
            self._loaded = True

    # ── Public API ────────────────────────────────────────────────────────
    def get_language_name(self, code: str) -> str:
        """Return the display name (e.g. 'Hindi') for a language code."""
        lang = self._languages.get(code)
        if lang:
            return lang.get("name", "English")
        return "English"

    def is_supported(self, code: str) -> bool:
        """Check if a language code is known and active."""
        lang = self._languages.get(code)
        return lang is not None and lang.get("active", True)

    def list_active(self) -> list[dict[str, Any]]:
        """Return all active languages sorted by display_order (for API responses)."""
        return sorted(
            [lang for lang in self._languages.values() if lang.get("active", True)],
            key=lambda lang: lang.get("display_order", 99),
        )
