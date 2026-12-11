"""One-time seed script: populate the Firestore `languages` collection.

Run once from a machine that has your GCP credentials:
    python -m app.scripts.seed_languages

After this, both server and UI read from the same Firestore source.
"""
from __future__ import annotations

import asyncio

from google.cloud.firestore_v1 import AsyncClient

from app.config import get_settings

LANGUAGES = [
    {"code": "en", "name": "English", "native": "English",  "flag": "🇬🇧", "active": True, "display_order": 1},
    {"code": "hi", "name": "Hindi",   "native": "हिन्दी",   "flag": "🇮🇳", "active": True, "display_order": 2},
    {"code": "te", "name": "Telugu",  "native": "తెలుగు",  "flag": "🌺",  "active": True, "display_order": 3},
    {"code": "ta", "name": "Tamil",   "native": "தமிழ்",   "flag": "🌸",  "active": True, "display_order": 4},
    {"code": "bn", "name": "Bengali", "native": "বাংলা",    "flag": "🌻",  "active": True, "display_order": 5},
    {"code": "mr", "name": "Marathi", "native": "मराठी",    "flag": "🏔️", "active": True, "display_order": 6},
]


async def seed() -> None:
    settings = get_settings()
    db = AsyncClient(
        project=settings.google_cloud_project,
        database=settings.firestore_ai_database,
    )
    for lang in LANGUAGES:
        doc_ref = db.collection("languages").document(lang["code"])
        await doc_ref.set(lang, merge=True)
        print(f"  ✓ {lang['code']} — {lang['name']}")

    print(f"\nSeeded {len(LANGUAGES)} languages into Firestore.")


if __name__ == "__main__":
    asyncio.run(seed())
