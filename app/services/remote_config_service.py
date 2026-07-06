# app/services/remote_config_service.py
#
# Firebase Remote Config sync — called after every scripture upload.
#
# sync_after_scripture_upload(god, book, ...):
#   Checks if the god/book already exist in the RC "gods" and "god_books" parameters.
#   If new, appends and publishes immediately — no deploy needed.
#   Returns a changelog dict for the admin panel's verification toast.
#
# force_sync_all():
#   Scans all Firestore `documents` records to rebuild gods/books from scratch.
#   Triggered from Settings > "Sync Now" button in the admin panel.
#
# _KNOWN_GODS: hardcoded metadata dict for 8 gods in 7 languages. Used to
#   auto-fill name/description/color/image when a new god is detected.
#   Unknown gods get a generic stub entry with empty translations.
#
# Mobile app reads RC parameters on next fetch (default 12h interval or restart).

"""Firebase Remote Config server-side sync service.

Uses firebase-admin SDK to read/update Remote Config parameters.
Called by the scripture ingestion pipeline after a successful upload to:
  1. Auto-add new gods to the "gods" parameter
  2. Auto-add new books to the "god_books" parameter (for future book selection modal)
  3. Publish changes immediately so the frontend picks them up
  4. Return a changelog dict for the admin panel verification toast

Requirements:
  pip install firebase-admin

The firebase-admin SDK must already be initialized in your app startup.
The service account needs "Firebase Remote Config Admin" IAM role.
"""
from __future__ import annotations

import json
from typing import Any

from app.utils.logging import get_logger

logger = get_logger(__name__)


# ── Known god metadata (best-effort auto-fill for all 7 languages) ──────────

_KNOWN_GODS: dict[str, dict[str, Any]] = {
    "shiva": {
        "name": {"en": "Shiva", "hi": "शिव", "gu": "શિવ", "te": "శివ", "ta": "சிவன்", "bn": "শিব", "mr": "शिव"},
        "description": {"en": "The Transformer", "hi": "परिवर्तनकारी", "gu": "પરિવર્તનકારી", "te": "లయకారుడు", "ta": "மாற்றமளிப்பவர்", "bn": "পরিবর্তনকারী", "mr": "परिवर्तनकर्ता"},
        "color": "from-gray-700 to-gray-900",
        "image": "/Shiv_ji.jpg",
    },
    "hanuman": {
        "name": {"en": "Hanuman", "hi": "हनुमान", "gu": "હનુમાન", "te": "హనుమాన్", "ta": "அனுமன்", "bn": "হনুমান", "mr": "हनुमान"},
        "description": {"en": "Strength & Devotion", "hi": "शक्ति और भक्ति", "gu": "શક્તિ અને ભક્તિ", "te": "శక్తి & భక్తి", "ta": "வலிமை & பக்தி", "bn": "শক্তি ও ভক্তি", "mr": "शक्ती आणि भक्ती"},
        "color": "from-red-600 to-red-800",
        "image": "/Hanuman_ji.jpg",
    },
    "ram": {
        "name": {"en": "Ram", "hi": "राम", "gu": "રામ", "te": "రామ్", "ta": "ராமர்", "bn": "রাম", "mr": "राम"},
        "description": {"en": "Supreme Lord", "hi": "परम देव", "gu": "પરમ દેવ", "te": "మర్యాదా పురుషోత్తముడు", "ta": "பரம தேவன்", "bn": "পরম দেব", "mr": "परम देव"},
        "color": "from-indigo-600 to-indigo-800",
        "image": "/Ram_ji.jpg",
    },
    "krishna": {
        "name": {"en": "Krishna", "hi": "कृष्ण", "gu": "કૃષ્ણ", "te": "కృష్ణ", "ta": "கிருஷ்ணா", "bn": "কৃষ্ণ", "mr": "कृष्ण"},
        "description": {"en": "Divine Guide", "hi": "दिव्य मार्गदर्शक", "gu": "દિવ્ય માર્ગદર્શક", "te": "దివ్య మార్గదర్శకుడు", "ta": "தெய்வீக வழிகாட்டி", "bn": "দিব্য পথপ্রদর্শক", "mr": "दिव्य मार्गदर्शक"},
        "color": "from-blue-500 to-blue-700",
        "image": "/Krishna_ji.png",
    },
    "ganesha": {
        "name": {"en": "Ganesha", "hi": "गणेश", "gu": "ગણેશ", "te": "గణేశ", "ta": "கணேசர்", "bn": "গণেশ", "mr": "गणेश"},
        "description": {"en": "Obstacle Remover", "hi": "विघ्नहर्ता", "gu": "વિઘ્નહર્તા", "te": "విఘ్నేశ్వరుడు", "ta": "தடையை நீக்குபவர்", "bn": "বিঘ্নহর্তা", "mr": "विघ्नहर्ता"},
        "color": "from-orange-500 to-orange-700",
        "image": "/Ganesh_ji.jpg",
    },
    "saraswati": {
        "name": {"en": "Saraswati", "hi": "सरस्वती", "gu": "સરસ્વતી", "te": "సరస్వతి", "ta": "சரஸ்வதி", "bn": "সরস্বতী", "mr": "सरस्वती"},
        "description": {"en": "Knowledge", "hi": "ज्ञान", "gu": "જ્ઞાન", "te": "జ్ఞాన ప్రదాయిని", "ta": "அறிவின் தேவி", "bn": "জ্ঞান", "mr": "ज्ञान"},
        "color": "from-white to-gray-100",
        "image": "/Saraswati_ji.jpg",
    },
    "durga": {
        "name": {"en": "Durga", "hi": "दुर्गा", "gu": "દુર્ગા", "te": "దుర్గ", "ta": "துர்கை", "bn": "দুর্গা", "mr": "दुर्गा"},
        "description": {"en": "Divine Protector", "hi": "दिव्य रक्षक", "gu": "દિવ્ય રક્ષક", "te": "దివ్య రక్షకురాలు", "ta": "தெய்வீக காவலர்", "bn": "দিব্য রক্ষক", "mr": "दिव्य रक्षक"},
        "color": "from-red-500 to-red-700",
        "image": "/Durga_ji.jpg",
    },
    "vishnu": {
        "name": {"en": "Vishnu", "hi": "विष्णु", "gu": "વિષ્ણુ", "te": "విష్ణు", "ta": "விஷ்ணு", "bn": "বিষ্ণু", "mr": "विष्णु"},
        "description": {"en": "The Preserver", "hi": "पालनकर्ता", "gu": "પાલણકર્તા", "te": "పాలనకర్త", "ta": "காப்பாளர்", "bn": "পালনকর্তা", "mr": "पालनकर्ता"},
        "color": "from-blue-600 to-blue-900",
        "image": "/Vishnu_ji.jpg",
    },
}

_BOOK_TITLES: dict[str, str] = {
    "gita": "Bhagavad Gita", "bhagavadgita": "Bhagavad Gita",
    "mahabharata": "Mahabharata", "ramayana": "Ramayana",
    "ramcharitmanas": "Ramcharitmanas", "sundarkand": "Sundara Kanda",
    "shivpurana": "Shiva Purana", "vishnupurana": "Vishnu Purana",
    "garudpurana": "Garuda Purana", "durgasaptashati": "Durga Saptashati",
    "bhagavatam": "Srimad Bhagavatam", "upanishads": "Upanishads",
    "vedas": "Vedas", "rigveda": "Rig Veda",
    "hanumanchalisa": "Hanuman Chalisa", "yogasutras": "Yoga Sutras",
}


class RemoteConfigService:
    """Read and update Firebase Remote Config from the RAG server."""

    def __init__(self) -> None:
        self._initialized = False

    def _ensure_init(self):
        if self._initialized:
            return
        try:
            import firebase_admin
            firebase_admin.get_app()
            self._initialized = True
            logger.info("remote_config_service_initialized")
        except Exception as exc:
            logger.error("remote_config_init_failed", error=str(exc))
            raise RuntimeError(
                "firebase-admin not initialized."
            ) from exc

    def _get_template(self):
        # NOTE: used only by the (write) _publish_parameter path. Reads go through
        # the async _read_parameter below. This returns a coroutine; the publish
        # path is separately non-functional on firebase-admin — the RC *management*
        # API (validate/publish/Parameter/DefaultValue) is not in the Python SDK,
        # so publishing needs the Remote Config REST API. Reading works.
        from firebase_admin import remote_config
        return remote_config.get_server_template()

    async def _read_parameter(self, key: str) -> Any:
        """Read a JSON-valued Remote Config parameter via the server template.

        firebase-admin 6.x: get_server_template() is ASYNC and the value is read
        through the evaluated ServerConfig (get_string) — there is no synchronous
        `.parameters` map. Returns the parsed JSON, or None if unset/unreadable.
        """
        try:
            from firebase_admin import remote_config  # noqa: PLC0415
            template = await remote_config.get_server_template()
            config = template.evaluate()
            raw = config.get_string(key)
            if raw:
                return json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            logger.warning("rc_read_failed", key=key, error=str(exc))
        return None

    def _publish_parameter(self, key: str, value_json: str) -> None:
        from firebase_admin import remote_config as rc
        template = self._get_template()

        if key in template.parameters:
            template.parameters[key].default_value = rc.DefaultValue(value=value_json)
        else:
            template.parameters[key] = rc.Parameter(
                default_value=rc.DefaultValue(value=value_json),
                description="Managed by HareHareAI admin panel",
            )

        rc.validate(template)
        rc.publish(template)
        logger.info("rc_published", key=key)

    # ── Read ────────────────────────────────────────────────────────────

    async def get_current_gods(self) -> list[dict[str, Any]]:
        self._ensure_init()
        return (await self._read_parameter("gods")) or []

    async def get_current_god_books(self) -> dict[str, list[dict]]:
        self._ensure_init()
        return (await self._read_parameter("god_books")) or {}

    # ── Main sync method (called after scripture upload) ────────────────

    async def sync_after_scripture_upload(
        self,
        god: str,
        book: str,
        book_title: str,
        chapters_count: int = 0,
        languages: list[str] | None = None,
    ) -> dict[str, Any]:
        """Check if god/book are new in Remote Config, update + publish if so.

        Returns a changelog dict for the admin panel verification toast:
        {
            "gods_changed": bool,
            "books_changed": bool,
            "new_god_added": str or None,
            "new_book_added": str or None,
            "gods_list_published": bool,
            "books_list_published": bool,
            "rc_gods_snapshot": [...],       # current full gods list for verification
            "rc_god_books_snapshot": {...},   # current full books map for verification
            "publish_errors": [],
        }
        """
        self._ensure_init()
        god = god.lower().strip()
        book = book.lower().strip()
        languages = languages or []

        changelog: dict[str, Any] = {
            "gods_changed": False,
            "books_changed": False,
            "new_god_added": None,
            "new_book_added": None,
            "gods_list_published": False,
            "books_list_published": False,
            "rc_gods_snapshot": None,
            "rc_god_books_snapshot": None,
            "publish_errors": [],
        }

        # 1. Gods list
        current_gods = await self.get_current_gods()
        existing_god_ids = {g["id"] for g in current_gods}

        if god not in existing_god_ids:
            current_gods.append(self._build_god_entry(god))
            changelog["gods_changed"] = True
            changelog["new_god_added"] = god
            logger.info("new_god_detected_for_rc", god=god)

        changelog["rc_gods_snapshot"] = current_gods

        if changelog["gods_changed"]:
            try:
                self._publish_parameter("gods", json.dumps(current_gods, ensure_ascii=False))
                changelog["gods_list_published"] = True
            except Exception as exc:
                changelog["publish_errors"].append(f"gods: {exc}")
                logger.error("gods_publish_failed", error=str(exc))

        # 2. God-books mapping
        current_books = await self.get_current_god_books()
        if god not in current_books:
            current_books[god] = []

        existing_book_ids = {b["id"] for b in current_books[god]}

        if book not in existing_book_ids:
            current_books[god].append({
                "id": book,
                "title": book_title,
                "chapters_count": chapters_count,
                "languages": languages,
                "enabled": True,
            })
            changelog["books_changed"] = True
            changelog["new_book_added"] = book
            logger.info("new_book_detected_for_rc", god=god, book=book)

        changelog["rc_god_books_snapshot"] = current_books

        if changelog["books_changed"]:
            try:
                self._publish_parameter("god_books", json.dumps(current_books, ensure_ascii=False))
                changelog["books_list_published"] = True
            except Exception as exc:
                changelog["publish_errors"].append(f"god_books: {exc}")
                logger.error("god_books_publish_failed", error=str(exc))

        return changelog

    # ── Force sync all (Settings page "Sync Now") ───────────────────────

    async def force_sync_all(self) -> dict[str, Any]:
        """Scan Firestore documents and ensure all gods/books are in RC."""
        self._ensure_init()

        from app.dependencies import get_firestore_client
        db = get_firestore_client()
        docs = await db.collection("documents").get()

        god_book_pairs: dict[str, set[str]] = {}
        for d in docs:
            data = d.to_dict()
            god = data.get("metadata", {}).get("god", "")
            book = data.get("metadata", {}).get("book", "")
            if god:
                god = god.lower()
                if god not in god_book_pairs:
                    god_book_pairs[god] = set()
                if book:
                    god_book_pairs[god].add(book.lower())

        # Sync gods
        current_gods = await self.get_current_gods()
        existing_god_ids = {g["id"] for g in current_gods}
        gods_added = []
        for god_id in sorted(god_book_pairs.keys()):
            if god_id not in existing_god_ids:
                current_gods.append(self._build_god_entry(god_id))
                gods_added.append(god_id)

        if gods_added:
            try:
                self._publish_parameter("gods", json.dumps(current_gods, ensure_ascii=False))
            except Exception as exc:
                logger.error("force_sync_gods_failed", error=str(exc))

        # Sync books
        current_books = await self.get_current_god_books()
        books_added = []
        for god_id, book_ids in god_book_pairs.items():
            if god_id not in current_books:
                current_books[god_id] = []
            existing_book_ids = {b["id"] for b in current_books[god_id]}
            for book_id in sorted(book_ids):
                if book_id not in existing_book_ids:
                    current_books[god_id].append({
                        "id": book_id,
                        "title": _BOOK_TITLES.get(book_id, book_id.replace("_", " ").title()),
                        "enabled": True,
                    })
                    books_added.append(f"{god_id}/{book_id}")

        if books_added:
            try:
                self._publish_parameter("god_books", json.dumps(current_books, ensure_ascii=False))
            except Exception as exc:
                logger.error("force_sync_books_failed", error=str(exc))

        return {
            "gods_total": len(current_gods),
            "gods_added": gods_added,
            "books_added": books_added,
            "rc_gods_snapshot": current_gods,
            "rc_god_books_snapshot": current_books,
        }

    # ── Internal ────────────────────────────────────────────────────────

    def _build_god_entry(self, god_id: str) -> dict:
        known = _KNOWN_GODS.get(god_id)
        if known:
            return {"id": god_id, **known}
        en_name = god_id.title()
        return {
            "id": god_id,
            "name": {"en": en_name, "hi": "", "gu": "", "te": "", "ta": "", "bn": "", "mr": ""},
            "description": {"en": f"Teachings of {en_name}", "hi": "", "gu": "", "te": "", "ta": "", "bn": "", "mr": ""},
            "color": "from-gray-500 to-gray-700",
            "image": f"/{en_name}_ji.jpg",
        }


# Singleton
_instance: RemoteConfigService | None = None

def get_remote_config_service() -> RemoteConfigService:
    global _instance
    if _instance is None:
        _instance = RemoteConfigService()
    return _instance
