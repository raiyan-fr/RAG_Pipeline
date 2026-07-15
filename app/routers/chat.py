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

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.dependencies import (
    get_chat_history_service,
    get_firestore_client,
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
from app.services import chat_settings_service
from app.services.llm import (
    _sanitize_response_citations,
    _sanitize_response_conduct,
    _strip_citation_verse_numbers,
    build_allowed_citation_titles,
)
from app.services.retrieval import build_contextual_query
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

    llm_svc = get_llm_service()
    history_svc = get_chat_history_service()
    retrieval_svc = get_retrieval_service()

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

                # Load conversation history FIRST — it feeds both the LLM turn and
                # the retrieval query below.
                history = await history_svc.get_history(session_id)

                # RAG MODE: fetch top-k scripture chunks for this deity via the
                # Firestore KNN retriever (deity_mappings resolves the corpus_god
                # alias + allowed books). The embedding query is built from the
                # recent conversation, not just the current message — so a thin
                # request like "give me a verse" still retrieves chunks that fit
                # what the person has been talking about (see build_contextual_query).
                # Retrieval is failure-safe: on ANY error (missing vector index,
                # KNN failure, no corpus for this deity) we fall back to chunks=[]
                # — the exact LLM-direct behaviour — so the reply never breaks, and
                # the persona's own scripture guards still hold. When chunks come
                # back, the downstream sources frame and the citation sanitizer
                # activate automatically.
                chunks: list = []
                try:
                    rag_enabled = await chat_settings_service.resolve_rag_enabled(
                        get_firestore_client(), scope="live"
                    )
                    if rag_enabled:
                        retrieval_query = build_contextual_query(query, history)
                        chunks = await retrieval_svc.retrieve(retrieval_query, god=god)
                        logger.info(
                            "ws_retrieval_done",
                            session_id=session_id,
                            god=god,
                            chunks=len(chunks),
                        )
                    else:
                        # Master RAG switch OFF → pure LLM-direct. Every RAG
                        # behaviour downstream keys off chunks, so leaving it empty
                        # cleanly disables the whole pipeline.
                        logger.info("ws_retrieval_skipped_rag_disabled", session_id=session_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "ws_retrieval_failed_llm_direct",
                        session_id=session_id,
                        god=god,
                        error=str(exc),
                    )
                    chunks = []

                # Stream LLM response. stage_result is filled in by
                # generate_stream with the chat_flow stage (understand/wisdom/
                # listen/practice) that produced this reply, if any — persisted
                # below alongside the message so the NEXT turn's decide_stage()
                # can read it directly instead of re-parsing the reply text
                # (see RG-H53: verse-less Khatu Shyam wisdom blocks used to
                # never register as "wisdom delivered").
                stage_result: dict = {}
                full_response = []
                async for token in llm_svc.generate_stream(
                    query, chunks, history, language, god=god, uid=uid, stage_result=stage_result
                ):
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
                allowed_titles = build_allowed_citation_titles(chunks, god=god)
                sanitized = _sanitize_response_citations(answer, allowed_titles)
                # Conduct guard (RG-H60): drop any sentence where the deity offers
                # its body or turns sexual. Deity-agnostic and retrieval-independent
                # — unlike the citation sanitizer above it runs on every turn, since
                # an LLM-direct turn (no chunks) can produce it just as easily.
                sanitized = _sanitize_response_conduct(sanitized)
                # Verse-number display is a RUNTIME toggle (runtime_config/
                # chat_settings.show_verse_numbers), flippable from the admin panel
                # with no redeploy. Default ON = keep the model's chapter.verse
                # number. Flip OFF to strip it instantly if the corpus numbering
                # (issue #14) surfaces a wrong reference in production. Only touches
                # corpus-cited turns; LLM-only turns already have nothing to strip.
                show_verse_numbers = await chat_settings_service.resolve_show_verse_numbers(
                    get_firestore_client(), scope="live"
                )
                if chunks and not show_verse_numbers:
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
                await history_svc.add_message(
                    session_id, "assistant", answer, stage=stage_result.get("stage")
                )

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
