# app/services/chat_history.py
#
# Per-session conversation history stored in Firestore.
#
# Firestore path: chat_sessions/{session_id}/messages/{auto_id}
# Each message doc: { role: "user"|"assistant", content: str, timestamp: datetime,
#                      stage: str|None, source_ids?: [str] }
# "stage" (assistant messages only) records which chat_flow stage
# (understand/wisdom/listen/practice) produced that reply, so the next turn's
# chat_flow.decide_stage() can read it directly instead of re-parsing the
# reply text for a verse. None on user messages and on rows written before
# this field existed — decide_stage() falls back to verse detection for those.
#
# "source_ids" (assistant messages only, optional): the chunk ids of the scripture
# sources sent with that reply. Written ONLY when there were sources, so rows
# without it (every older row, and every reply that had none) stay valid. V25
# problem memory reads it to record which passage a verse came from.
#
# "quoted_ids" (assistant messages only, optional, [R-M20]): the one passage of
# source_ids the reply's verse was copied from (verse_check found it there). Absent
# when no verse was found in the passages (a memory quote) or there was no verse.
#
# "issue_id" (assistant messages only, optional): the V25 problem this reply was about
# (devotee_issues). Written ONLY under profile v25 in a chat that has problem records, so
# old rows stay valid. The return chat counts verses and steps per problem with it.
#
# get_history(session_id): returns the last max_history_turns*2 messages, ordered by timestamp.
# add_message(session_id, role, content): appends a new message doc (auto-ID).
# clear_session(session_id): deletes all messages for a session.
#
# The RAG engine owns this subcollection for storing conversation context that
# is fed back into LLM calls. The server's Firestore (users/{uid}/chat_sessions)
# is a separate collection for the user-facing session list.

"""Firestore-backed conversation history service."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from google.cloud.firestore_v1 import AsyncClient, Query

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
                .order_by("timestamp", direction=Query.DESCENDING)
                .limit(self._max_turns * 2)
            )
            docs = await msgs_ref.get()
            # Reverse so messages are in chronological order (oldest first)
            history = [d.to_dict() for d in reversed(docs)]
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
        self, session_id: str, role: str, content: str, stage: str | None = None,
        source_ids: list[str] | None = None, issue_id: str | None = None,
        quoted_ids: list[str] | None = None,
    ) -> None:
        """Append a message to the session history. `stage` is the chat_flow
        stage that produced this reply (assistant messages only; see module
        docstring). `source_ids` (optional) are the ids of the sources sent with
        this reply; the field is only stored when there are some. `issue_id` (optional)
        is the problem this reply belongs to; also stored only when given."""
        try:
            msgs_ref = (
                self._session_ref(session_id).collection("messages")
            )
            doc = {
                "role": role,
                "content": content,
                "timestamp": datetime.utcnow(),
                "stage": stage,
            }
            if source_ids:
                doc["source_ids"] = list(source_ids)
            if issue_id:
                doc["issue_id"] = issue_id
            if quoted_ids:
                doc["quoted_ids"] = list(quoted_ids)
            await msgs_ref.add(doc)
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
