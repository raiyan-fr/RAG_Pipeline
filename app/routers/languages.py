# app/routers/languages.py
#
# GET /api/languages — returns all active language configs.
#
# Data comes from LanguageConfigService (loaded from Firestore `languages` collection
# at startup). The admin UI and mobile app should call this instead of hardcoding
# language lists. Same data that LLMService uses to build language instructions.

"""Languages endpoint — serves the shared language configuration to clients."""
from __future__ import annotations

from fastapi import APIRouter

from app.dependencies import get_language_config_service

router = APIRouter(prefix="/api", tags=["languages"])


@router.get("/languages")
async def list_languages():
    """Return all active languages.

    The UI should call this on startup instead of hardcoding
    SUPPORTED_LANGUAGES. Same Firestore collection that the
    LLM prompt builder reads from.
    """
    svc = get_language_config_service()
    return {"languages": svc.list_active()}
