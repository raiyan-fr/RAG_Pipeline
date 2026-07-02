# app/routers/chat.py
#
# WebSocket endpoint: GET /ws/chat
#
# Two-frame protocol (connection lifecycle):
#   Frame 1 (auth):  { "type": "auth", "api_key": "..." }
#   Frame 2+ (query): { "query": "...", "session_id": "...", "language": "en", "uid": "..." }
#
# Server streams back per query:
#   Many: { "type": "token", "content": "..." }
#        { "type": "sources", "sources": [...] }
#        { "type": "done" }
#   On error: { "type": "error", "message": "..." }
#
# Subscription/token gating is NOT done here — the server's chat_service.py
# calls check_and_deduct_token() BEFORE establishing this WebSocket connection.
#
# Retrieval fallback: if Firestore vector index is missing or KNN fails,
# chunks=[] is passed to LLM (LLM-only mode, no RAG context).

"""WebSocket chat endpoint with streaming RAG responses.

CHANGES FROM ORIGINAL:
  1. Log uid with every query (audit trail)
  2. Log language with every query
  3. uid logged in response_complete and error events
  NOTE: Subscription validation is NOT done here.
  The FastAPI server's chat_service.send_message() calls
  check_and_deduct_token() BEFORE calling this RAG engine.
"""
from __future__ import annotations

import asyncio
import json
import uuid
import os
import re

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.dependencies import (
    get_chat_history_service,
    get_llm_service,
    get_retrieval_service,
)
from app.middleware.auth import validate_ws_api_key
from app.models.schemas import (
    SourceReference,
    WSDoneMessage,
    WSCorrectionMessage,
    WSErrorMessage,
    WSSourcesMessage,
    WSSuggestionsMessage,
    WSTokenMessage,
)
from app.services.llm import (
    _sanitize_response_citations,
    _strip_citation_verse_numbers,
    build_allowed_citation_titles,
)
from app.utils.logging import get_logger, request_id_var

router = APIRouter(tags=["chat"])
logger = get_logger(__name__)


def _is_dev_env() -> bool:
    env = (os.getenv("ENV") or os.getenv("ENVIRONMENT") or "").strip().lower()
    if env in {"dev", "development", "local"}:
        return True
    if (os.getenv("DEBUG") or "").strip() == "1":
        return True
    if os.getenv("PYTEST_CURRENT_TEST"):
        return True
    return False


@router.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket) -> None:
    """
    WebSocket chat endpoint.

    Protocol:
      1. Client sends: {"type": "auth", "api_key": "..."}
      2. Client sends: {"query": "...", "session_id": "...", "language": "...", "uid": "..."}
      3. Server streams: {"type": "token", "content": "..."}  (many)
      4. Server sends:   {"type": "sources", "sources": [...]}
      5. Server sends:   {"type": "done"}
      Errors: {"type": "error", "message": "..."}
    """
    await websocket.accept()
    logger.info("ws_connected", client=str(websocket.client))

    # ── Step 1: Auth ──────────────────────────────────────────────────────
    try:
        raw = await websocket.receive_text()
        auth_msg = json.loads(raw)
        if auth_msg.get("type") != "auth" or not auth_msg.get("api_key"):
            await websocket.send_text(
                WSErrorMessage(message="First message must be auth").model_dump_json()
            )
            await websocket.close(code=4001)
            return

        api_key = auth_msg["api_key"]
        if not await validate_ws_api_key(api_key):
            await websocket.send_text(
                WSErrorMessage(message="Invalid or inactive API key").model_dump_json()
            )
            await websocket.close(code=4003)
            return

        logger.info("ws_authenticated")

    except Exception as exc:
        logger.error("ws_auth_error", error=str(exc))
        await websocket.close(code=1011)
        return

    retrieval_svc = get_retrieval_service()
    llm_svc = get_llm_service()
    history_svc = get_chat_history_service()

    # ── Step 2+: Query loop ───────────────────────────────────────────────
    try:
        while True:
            raw = await websocket.receive_text()
            req_id = str(uuid.uuid4())[:8]
            request_id_var.set(req_id)

            try:
                data = json.loads(raw)
                query = data.get("query", "").strip()
                session_id = data.get("session_id", "").strip()
                language = data.get("language", "en").strip()
                uid = data.get("uid", "").strip()
                god = (data.get("god") or "").strip().lower() or None

                if not query or not session_id:
                    await websocket.send_text(
                        WSErrorMessage(
                            message="Both 'query' and 'session_id' are required"
                        ).model_dump_json()
                    )
                    continue

                # Defense-in-depth: the FastAPI server is supposed to forward
                # the verified uid (so message-credit gating can be tied to a
                # real user). Missing uid means an unauthenticated path slipped
                # through. Refuse rather than silently allow it.
                if not uid:
                    logger.warning(
                        "ws_query_missing_uid_rejected",
                        session_id=session_id,
                        query_len=len(query),
                    )
                    await websocket.send_text(
                        WSErrorMessage(
                            message="uid is required"
                        ).model_dump_json()
                    )
                    continue

                logger.info(
                    "ws_query_received",
                    session_id=session_id,
                    query_len=len(query),
                    uid=uid,
                    language=language,
                )

                # Retrieve relevant chunks — optionally narrow by god
                try:
                    chunks = await retrieval_svc.retrieve(query, god=god)
                except Exception as exc:
                    # Most commonly: Firestore vector index missing / misconfigured.
                    # We still want the chat to work, so we fall back to LLM-only.
                    logger.error(
                        "retrieval_failed_fallback",
                        error=str(exc),
                        session_id=session_id,
                        uid=uid,
                        language=language,
                        god=god,
                    )
                    chunks = []

                # Secondary puja-guide retrieval: when the query is puja-related,
                # re-query the deity's dedicated pooja guide book so those
                # chunks surface ahead of general scripture content.
                is_direct_pooja = bool(re.search(
                    r"pooja|puja|vidhi|vrat|upay|anushthan|mantra|jaap"
                    r"|\u0905\u0928\u0941\u0937\u094d\u0920\u093e\u0928|\u092a\u0942\u091c\u093e|\u0935\u093f\u0927\u093f|\u0935\u094d\u0930\u0924|\u0909\u092a\u093e\u092f",
                    query, re.IGNORECASE,
                ))
                has_puja_context = bool(re.search(
                    r"naukri|job|vyapar|business|shaadi|vivah|marriage|bimari|illness"
                    r"|health|pregnant|bachcha|child|pariksha|exam|kya\s+kar[au]n?",
                    query, re.IGNORECASE,
                ))
                if is_direct_pooja or has_puja_context:
                    try:
                        # Look up the pooja guide book name for this deity from deity_mappings
                        pooja_guide_book: str | None = None
                        if god:
                            try:
                                dm_doc = await retrieval_svc._db.collection("deity_mappings").document(god.lower()).get()
                                if dm_doc.exists:
                                    pooja_guide_book = (dm_doc.to_dict() or {}).get("pooja_guide_book")
                            except Exception:
                                pass

                        has_pooja_terms = bool(re.search(
                            r"pooja|puja|vidhi|vrat|upay|anushthan|अनुष्ठान|पूजा|विधि|व्रत|उपाय",
                            query,
                            re.IGNORECASE,
                        ))
                        pooja_query = query if (is_direct_pooja and has_pooja_terms) else f"pooja vidhi upay {query}"
                        pooja_top_k = 4 if is_direct_pooja else 2
                        pooja_chunks = await retrieval_svc.retrieve(
                            pooja_query, god=god, top_k=pooja_top_k,
                            book=pooja_guide_book or None,
                        )
                        existing_ids = {c.chunk_id for c in chunks}
                        added = 0
                        for pc in pooja_chunks:
                            if pc.chunk_id not in existing_ids:
                                # Direct queries: prepend so the guide ranks first in context.
                                # Indirect nudges: append so they don't displace the scripture.
                                if is_direct_pooja:
                                    chunks.insert(0, pc)
                                else:
                                    chunks.append(pc)
                                existing_ids.add(pc.chunk_id)
                                added += 1
                        logger.info(
                            "pooja_chunks_supplemented",
                            direct=is_direct_pooja,
                            book=pooja_guide_book,
                            added=added,
                            session_id=session_id,
                        )
                    except Exception as exc:
                        logger.warning("pooja_retrieval_failed", error=str(exc))

                # Load conversation history
                history = await history_svc.get_history(session_id)

                # Stream LLM response
                full_response = []
                async for token in llm_svc.generate_stream(query, chunks, history, language, god=god):
                    await websocket.send_text(
                        WSTokenMessage(content=token).model_dump_json()
                    )
                    full_response.append(token)

                # Send sources
                sources = [
                    SourceReference(
                        chunk_id=c.chunk_id,
                        title=c.metadata.get("title", "Scripture"),
                        language=c.language,
                        excerpt=c.text[:300],
                        god=c.metadata.get("god", ""),
                        book=c.metadata.get("book", ""),
                    )
                    for c in chunks
                ]
                await websocket.send_text(
                    WSSourcesMessage(sources=sources).model_dump_json()
                )

                # Done
                await websocket.send_text(WSDoneMessage().model_dump_json())

                answer = "".join(full_response)

                # ── Post-stream citation sanitizer ─────────────────────────
                # Build the set of scripture titles that were actually retrieved
                # for this query.  Any blockquote citation in the response that
                # does NOT match one of these titles is a hallucinated cross-
                # deity citation and is silently removed.  Works for every deity
                # automatically — no per-deity configuration required.
                allowed_titles = build_allowed_citation_titles(chunks)
                sanitized = _sanitize_response_citations(answer, allowed_titles)
                # Drop unreliable verse numbers (our translation is misaligned to
                # the Sanskrit). Only for corpus-cited turns; leave LLM-only turns.
                if chunks:
                    sanitized = _strip_citation_verse_numbers(sanitized)
                if sanitized != answer:
                    logger.warning(
                        "citation_sanitizer_applied",
                        session_id=session_id,
                        deity=god,
                        original_len=len(answer),
                        sanitized_len=len(sanitized),
                    )
                    # Notify the client so the displayed text can be updated
                    await websocket.send_text(
                        WSCorrectionMessage(text=sanitized).model_dump_json()
                    )
                    answer = sanitized
                # ── End sanitizer ──────────────────────────────────────────

                # Persist to history BEFORE suggestions: if the user sends a
                # fast follow-up while suggestions are still generating, its
                # get_history() (on a new WS connection) must already see this
                # exchange. Sequential, not gathered — add_message stamps
                # datetime.utcnow() at call time and get_history orders by it,
                # so concurrent writes risk an inverted/duplicate timestamp and
                # a role-order flip on reconstruction.
                await history_svc.add_message(session_id, "user", query)
                await history_svc.add_message(session_id, "assistant", answer)

                # Suggested follow-up queries — bounded so a hung call never
                # blocks this connection's loop indefinitely. History is
                # already safe above, so a timeout here costs nothing but chips.
                try:
                    suggestions = await asyncio.wait_for(
                        llm_svc.generate_suggestions(query, answer, language), timeout=5.0
                    )
                    if suggestions:
                        await websocket.send_text(
                            WSSuggestionsMessage(suggestions=suggestions).model_dump_json()
                        )
                except Exception as exc:
                    logger.warning("suggestions_send_failed", error=str(exc))

                logger.info(
                    "ws_response_complete",
                    session_id=session_id,
                    uid=uid,
                    sources=len(sources),
                    response_len=len(answer),
                )

            except json.JSONDecodeError:
                await websocket.send_text(
                    WSErrorMessage(message="Invalid JSON").model_dump_json()
                )
            except Exception as exc:
                logger.error(
                    "ws_query_error",
                    error=str(exc),
                    uid=uid if "uid" in dir() else "unknown",
                )
                await websocket.send_text(
                    WSErrorMessage(
                        message=str(exc) if _is_dev_env() else "An error occurred. Please try again."
                    ).model_dump_json()
                )

    except WebSocketDisconnect:
        logger.info("ws_disconnected")
    except Exception as exc:
        logger.error("ws_fatal_error", error=str(exc))
