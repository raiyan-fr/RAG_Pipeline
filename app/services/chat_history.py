"""Firestore-backed conversation history service."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from google.cloud.firestore_v1 import AsyncClient
from google.cloud.firestore_v1.base_query import FieldFilter

from app.utils.logging import get_logger

logger = get_logger(__name__)


class ChatHistoryService:
    """Store and retrieve per-session conversation turns in Firestore."""

    def __init__(self, db: AsyncClient, max_turns: int = 10) -> None:
        self._db = db
        self._max_turns = max_turns

    def _session_ref(self, session_id: str):
        return self._db.collection("chat_sessions").document(session_id)

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        """Return the last max_turns * 2 messages for a session."""
        try:
            msgs_ref = (
                self._session_ref(session_id)
                .collection("messages")
                .order_by("timestamp")
                .limit_to_last(self._max_turns * 2)
            )
            docs = await msgs_ref.get()
            history = [d.to_dict() for d in docs]
            logger.info(
                "history_loaded",
                session_id=session_id,
                message_count=len(history),
            )
            return history
        except Exception as exc:
            logger.warning("history_load_failed", session_id=session_id, error=str(exc))
            return []

    async def add_message(
        self, session_id: str, role: str, content: str
    ) -> None:
        """Append a message to the session history."""
        try:
            msgs_ref = (
                self._session_ref(session_id).collection("messages")
            )
            await msgs_ref.add(
                {
                    "role": role,
                    "content": content,
                    "timestamp": datetime.utcnow(),
                }
            )
        except Exception as exc:
            logger.error(
                "history_write_failed",
                session_id=session_id,
                role=role,
                error=str(exc),
            )

    async def clear_session(self, session_id: str) -> None:
        """Delete all messages for a session."""
        msgs_ref = self._session_ref(session_id).collection("messages")
        async for doc in msgs_ref.stream():
            await doc.reference.delete()
        logger.info("session_cleared", session_id=session_id)
