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
import time
import uuid
import os
from datetime import datetime, timezone

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.config import get_settings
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
from app.services import (
    astro_text, chat_flow, chat_settings_service, devotee_issues, devotee_memory, devotee_profile,
    return_flow, safety,
)
from app.services.chat_flow import SAFETY as SAFETY_STAGE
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

# How long a turn waits for its devotee-memory updates: under the server's 4s
# post-"done" hold on the socket (server rag_service.py), minus the history writes.
_MEMORY_WAIT_S = 3.5

# V22: the app sends this when a chat opens, so the god speaks first.
OPEN_SIGNAL = "__open__"
# The app sends this when a chat opens and the god should speak first ONLY if this is a return
# (return_flow.may_open). Otherwise nothing is said, nothing is saved, only "done" comes back,
# so a first chat stays exactly as it is and the app keeps its own welcome bubble.
RETURN_OPEN_SIGNAL = "__return_open__"


async def _record_safety_event(
    *, uid: str, session_id: str, language: str, god: str, category: str, pattern: str
) -> None:
    """Audit trail for a crisis interception, in Firestore `safety_events`.

    WHAT IS STORED, AND WHAT IS NOT: uid, session, language, deity, category and
    OUR OWN matched pattern — never the user's message. The message is already
    in chat history under the user's own account, where they can delete it; a
    second copy in an ops-facing collection is a copy nobody consented to and
    that account deletion would miss.

    This collection exists for three jobs, in order of how soon they matter:
      1. Answering "did the guardrail actually fire, and how often" — which
         nothing in this service could answer before.
      2. Tuning precision: every event carries the pattern that fired, so a
         noisy one can be found and narrowed without reading anyone's chats.
      3. Targeting. The follow-up in-app check-in must reach ONLY people who
         sent something like this — this is the list it will be built from.

    Never raises: an audit write must not be able to break a crisis reply.
    """
    try:
        await get_firestore_client().collection("safety_events").add(
            {
                "uid": uid,
                "session_id": session_id,
                "language": language,
                "god": god,
                "category": category,
                "pattern": pattern,
                "created_at": datetime.now(timezone.utc),
            }
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("safety_event_write_failed", session_id=session_id, error=str(exc))


async def _timed_retrieve(retrieval_svc, query: str, god: str | None, stats: dict) -> list:
    """retrieve() that also puts its own duration in stats["ms"] ([R-H11]). Every live search
    goes through here, so it applies the live verse_books switch ([R-H48]): passed only when
    on, so off is exactly today's call."""
    t0 = time.monotonic()
    try:
        vb = await chat_settings_service.resolve_verse_books(get_firestore_client(), "live")
        return await retrieval_svc.retrieve(query, god=god, stats=stats, **({"verse_books": True} if vb else {}))
    finally:           # a slow failure is still time the user waited
        stats["ms"] = round((time.monotonic() - t0) * 1000)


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
                turn_t0 = time.monotonic()
                data = json.loads(raw)
                query = data.get("query", "").strip()
                # V22 "god speaks first" (Aryaman 2026-10-10): when a chat opens, the app
                # sends OPEN_SIGNAL instead of a user message. The god answers with its
                # locked greeting (greeting bank); the signal itself is never stored as a
                # user message. Profiles before V22 just see a plain "namaste".
                return_open = query == RETURN_OPEN_SIGNAL
                opening = return_open or query == OPEN_SIGNAL
                if opening:
                    query = "namaste"
                session_id = data.get("session_id", "").strip()
                language = data.get("language", "en").strip()
                uid = data.get("uid", "").strip()
                god = (data.get("god") or "").strip().lower() or None
                # Registered name (users/{uid}.name) — the server sends it on a
                # session's first message only; stored on devotee_profile.
                user_name = (data.get("user_name") or "").strip()
                # V24: optional birth details, read the same way (missing fields are left out). The
                # values are never logged. Only the `v24` profile uses them (llm.plan_v20_turn).
                birth_frame = {k: data.get(k) for k in (
                    "birth_date", "birth_time", "birth_time_known", "birth_place", "birth_lat", "birth_lon",
                ) if data.get(k) not in (None, "")}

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
                # The devotee profile (name + short facts) loads alongside it — one
                # extra read, no extra wait.
                history, profile = await asyncio.gather(
                    history_svc.get_history(session_id),
                    devotee_profile.get_profile(get_firestore_client(), uid),
                )
                devotee_name = devotee_profile.display_name(profile, user_name)
                if user_name and user_name != profile.get("registered_name"):
                    asyncio.create_task(devotee_profile.save_registered_name(
                        get_firestore_client(), uid, user_name,
                    ))

                # CROSS-SESSION MEMORY: only at the START of a session (history
                # empty) do we load what THIS deity remembers about THIS devotee
                # and inject it, so a returning devotee's first reply opens with
                # the update-ask ("how has the last problem been? did you keep up
                # the remedy?"). One Firestore read + one prompt injection per
                # conversation — not per message — so the cost stays negligible.
                # Within a session, the live history already carries the context.
                devotee_note, devotee_last_seen, devotee_lang = "", None, None
                if not history and uid and god:
                    devotee_note, devotee_last_seen, devotee_lang = await devotee_memory.get_memory_record(
                        get_firestore_client(), uid, god
                    )

                # ── CRISIS INTERCEPT (code-side, before anything else) ──────
                # A confirmed self-harm signal does not go to the model. We
                # stream a fixed backend-owned template (app/services/safety.py)
                # and stop. Nothing downstream of here can weaken it: no prompt
                # to ignore, no admin-panel override to shadow it, no provider
                # swap to lose it, no 150-word cap to cut the helpline off the
                # end. The prompt's Rule 8 still exists and still handles the
                # softer, ambiguous phrasings this regex deliberately does not
                # match — it is now the second line, not the only one.
                crisis_pattern = safety.detect_crisis(query)
                if crisis_pattern:
                    reply = safety.crisis_reply(language)
                    logger.warning(
                        "safety_crisis_intercepted",
                        session_id=session_id,
                        uid=uid,
                        language=language,
                        god=god,
                        pattern=crisis_pattern,
                    )
                    # Streamed in chunks so the client's existing token handler
                    # renders it exactly like any other reply — no new WS message
                    # type, so older app builds are unaffected. The helpline
                    # number is inside the text itself for the same reason: every
                    # client already knows how to display it.
                    for piece in reply.split("\n\n"):
                        await websocket.send_text(
                            WSTokenMessage(content=piece + "\n\n").model_dump_json()
                        )
                    await websocket.send_text(
                        WSSourcesMessage(sources=[]).model_dump_json()
                    )
                    await websocket.send_text(WSDoneMessage().model_dump_json())
                    # No suggestions frame on purpose: follow-up chips invite the
                    # conversation onward, and this reply's only ask is that the
                    # person calls someone.
                    await history_svc.add_message(session_id, "user", query)
                    await history_svc.add_message(
                        session_id, "assistant", reply, stage=SAFETY_STAGE
                    )
                    await _record_safety_event(
                        uid=uid,
                        session_id=session_id,
                        language=language,
                        god=god,
                        category=safety.CRISIS,
                        pattern=crisis_pattern,
                    )
                    continue
                # ── End crisis intercept ───────────────────────────────────

                # Has this session ALREADY carried a crisis turn? If so the
                # teaching arc stays closed (chat_flow.decide_stage returns OPEN
                # for the rest of the session) and the reply guards below also
                # strip any paid-ritual mention — nobody gets sold a puja on the
                # turn after they said they wanted to die.
                # ponytail: history is capped at max_turns*2, so a crisis far
                # enough back scrolls out of the window and the session
                # un-flags. The durable record is safety_events; read from there
                # instead if a long-session gap ever shows up in the data.
                session_flagged = any(
                    m.get("stage") == SAFETY_STAGE for m in history
                )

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
                # V20: plan the turn (the problem card). Verse search is
                # unchanged — it still uses build_contextual_query below. None for
                # every other prompt version (one cached profile read).
                #
                # Return chat (the live return_chat_enabled switch, any V23-flow profile): BEFORE the reply, load the
                # person's problem records, run the small reader (3.5 s limit, one model call) and pick the
                # active problem and the step. None = no records, or not a return chat, or any failure:
                # then the turn is exactly a v24 turn. The reading is handed to devotee_issues.process_turn
                # below so the model is not called a second time.
                ret = None
                try:
                    return_chat_on = getattr(llm_svc, "return_chat_on", None)
                    if return_chat_on is not None and uid and god and not session_flagged and await return_chat_on():
                        ret = await return_flow.plan_turn(
                            get_firestore_client(), uid, god, session_id, history, query,
                            getattr(llm_svc, "read_issue_message", None), opening=opening,
                        )
                except Exception as exc:  # noqa: BLE001 — never block a turn on planning
                    logger.warning("v25_plan_failed", error=type(exc).__name__)
                if return_open and not return_flow.may_open(ret):
                    await websocket.send_text(WSDoneMessage().model_dump_json())
                    continue
                if ret and history and uid and god:
                    # The return chat has its memory in the prompt on every turn of the visit.
                    devotee_note, devotee_last_seen, devotee_lang = await devotee_memory.get_memory_record(
                        get_firestore_client(), uid, god
                    )
                # [R-H15] early_search (live switch): the verse search needs only the
                # message and the history, so start it now and let it run while the
                # planner works. Not on the opening greeting, a safety-flagged session
                # or a return chat (its verse search uses another query). If the
                # planner says it is not the verse step, the search is cancelled.
                search: dict = {}       # hyde, hyde_ms, ms from the search ([R-H11])
                early_task = None
                if (not (opening or session_flagged or ret)
                        and await chat_settings_service.resolve_early_search(get_firestore_client(), "live")
                        and await chat_settings_service.resolve_rag_enabled(get_firestore_client(), scope="live")):
                    early_task = asyncio.create_task(_timed_retrieve(
                        retrieval_svc, build_contextual_query(query, history), god, search))
                v20_plan = None
                plan_t0 = time.monotonic()
                try:
                    v20_plan = await llm_svc.plan_v20_turn(
                        query, history, uid=uid, god=god, birth_frame=birth_frame or None,
                        **({"return_plan": ret} if ret else {}),
                    )
                except Exception as exc:  # noqa: BLE001 — never block a turn on planning
                    logger.warning("v20_plan_failed", error=str(exc))
                plan_ms = round((time.monotonic() - plan_t0) * 1000)
                chunks: list = []
                try:
                    rag_enabled = await chat_settings_service.resolve_rag_enabled(
                        get_firestore_client(), scope="live"
                    )
                    # V23 (Aryaman 2026-10-14, cost + speed): only the verse step
                    # searches the books; every other step has no verse to quote.
                    skip_reason = llm_svc.retrieval_skip_reason(query, history, v20_plan)
                    if skip_reason:
                        logger.info("ws_retrieval_skipped_v23_not_verse", session_id=session_id,
                                    stage=skip_reason)
                        if early_task:
                            early_task.cancel()
                            await asyncio.gather(early_task, return_exceptions=True)
                            search.clear()       # the turn log shows no search, as when skipped
                            logger.info("speculative_retrieval_wasted", session_id=session_id,
                                        stage=skip_reason)
                    elif early_task:
                        chunks = await early_task
                        logger.info("ws_retrieval_done", session_id=session_id, god=god,
                                    chunks=len(chunks), early=True)
                    elif rag_enabled:
                        # V25 return chat, verse step: a new session has no context, so the search is the
                        # problem plus the latest message; passages already given on this problem are
                        # removed and only the top remaining one is context and source (if none remain, the
                        # one given longest ago, used again).
                        ret_verse = bool(ret and ret.get("mode") == "return"
                                         and chat_flow.base_stage(ret.get("stage")) == chat_flow.C_VERSE)
                        retrieval_query = (return_flow.verse_query(ret.get("summary"), query) if ret_verse
                                           else build_contextual_query(query, history))
                        chunks = await _timed_retrieve(retrieval_svc, retrieval_query, god, search)
                        if ret_verse:
                            chunks, reused = return_flow.pick_verse(chunks, ret["issue"])
                            if reused:
                                logger.info("return_verse_reused", session_id=session_id)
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
                # [R-H14] the app follows the LIVE scope's verse retry switch.
                verse_retry = await chat_settings_service.resolve_verse_retry(get_firestore_client(), "live")
                # [R-H18] stream the verse reply only when its search used verse-level books (LIVE scope).
                verse_stream = bool(search.get("verse_books")) and await chat_settings_service.resolve_verse_stream(
                    get_firestore_client(), "live")
                # The practice map in the chat's language (LIVE scope).
                practice_lang = await chat_settings_service.resolve_practice_lang(get_firestore_client(), "live")
                llm_t0 = time.monotonic()
                ttft_ms = None
                async for token in llm_svc.generate_stream(
                    query, chunks, history, language, god=god, uid=uid,
                    memory=devotee_note, memory_last_seen=devotee_last_seen,
                    memory_lang=devotee_lang,
                    devotee_name=devotee_name,
                    devotee_facts=devotee_profile.facts_for_god(profile, god),
                    stage_result=stage_result,
                    v20_plan=v20_plan,
                    birth_frame=birth_frame or None,
                    verse_retry=verse_retry,
                    verse_stream=verse_stream,
                    practice_lang=practice_lang,
                ):
                    if ttft_ms is None:
                        ttft_ms = round((time.monotonic() - llm_t0) * 1000)
                    await websocket.send_text(
                        WSTokenMessage(content=token).model_dump_json()
                    )
                    full_response.append(token)
                llm_ms = round((time.monotonic() - llm_t0) * 1000)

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

                # Done (with the stage, so the app can offer practice reminder times)
                await websocket.send_text(WSDoneMessage(
                    stage=chat_flow.base_stage(stage_result.get("stage")),
                ).model_dump_json())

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
                # Safety output guards (app/services/safety.py). Runs on EVERY
                # turn, not only flagged ones: "stop your medicine" and "this
                # puja will cure her" are dangerous regardless of what the user
                # said. The flagged-session flag adds the third guard, which
                # strips any paid-ritual mention.
                sanitized = safety.sanitize_reply(
                    sanitized, in_flagged_session=session_flagged
                )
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
                if not opening:
                    await history_svc.add_message(session_id, "user", query)
                # The ids of the sources sent with this reply, saved only when there were
                # some (V25 problem memory records which passage a verse came from).
                source_ids = [c.chunk_id for c in chunks]
                await history_svc.add_message(
                    session_id, "assistant", answer, stage=stage_result.get("stage"),
                    **({"source_ids": source_ids} if source_ids else {}),
                    **({"issue_id": ret["issue_id"]} if ret else {}),
                )

                # Background: refresh THIS deity's memory of the devotee (problems,
                # remedies, life facts) — only for the versions that use memory (v14,
                # companion; stage_result["memory"], set by generate_stream), and only
                # at the moments that matter (devotee_memory.should_update: their 2nd
                # message, every 4th after, and the remedy turn) instead of after
                # every reply. Runs alongside chips and never delays the reply; the
                # turn waits for it (bounded) further down. Crisis turns took the
                # early `continue` above and never reach here.
                memory_tasks: list[asyncio.Task] = []
                if uid and god and stage_result.get("memory"):
                    db = get_firestore_client()
                    if not history:  # first message of a session: "last spoke N days ago",
                        # and the previous session gets its one-off summary row
                        memory_tasks.append(asyncio.create_task(devotee_memory.start_session(
                            db, uid, god, session_id, llm_svc.summarize_memory_note,
                        )))
                    convo = history + [
                        {"role": "user", "content": query},
                        # V24: the code-written chart lines never go to a model, not even the helper
                        {"role": "assistant", "content": astro_text.strip_chart_block(answer)},
                    ]
                    if devotee_memory.should_update(convo, stage_result.get("stage")):
                        memory_tasks.append(asyncio.create_task(
                            devotee_memory.update_memory(
                                db, uid, god, convo, llm_svc.summarize_memory_note,
                                lang=stage_result.get("lang"),
                            )
                        ))
                    # Name + short facts (mother: Sunita, dream job: pilot): same
                    # moments as the note, plus right away when they say what to
                    # call them, so the next turn already uses it.
                    if (devotee_memory.should_update(convo, stage_result.get("stage"))
                            or devotee_profile.NAME_INTRO.search(query)):
                        memory_tasks.append(asyncio.create_task(devotee_profile.update_facts(
                            db, uid, god, convo, llm_svc.summarize_memory_note,
                            devotee_memory._today_ist().isoformat(),
                        )))
                    # V25 Phase A, SILENT: problem records (devotee_issues). Nothing reads
                    # them yet, so no reply, stage or greeting depends on this. It runs
                    # here, after the reply and the history write, so it cannot delay a
                    # reply; any failure is logged and does nothing. Kill switch:
                    # settings.issue_memory_enabled.
                    if get_settings().issue_memory_enabled:
                        memory_tasks.append(asyncio.create_task(devotee_issues.process_turn(
                            db, uid, god, session_id, history, query, answer,
                            stage_result.get("stage"), source_ids,
                            getattr(llm_svc, "read_issue_message", None), opening=opening,
                            **({"pre_read": ret["pre_read"], "target_id": ret["issue_id"]} if ret else {}),
                        )))

                # Suggested follow-up queries — bounded so a hung call never
                # blocks this connection's loop indefinitely. History is
                # already safe above, so a timeout here costs nothing but chips.
                sugg_t0 = time.monotonic()
                try:
                    suggestions = await asyncio.wait_for(
                        llm_svc.generate_suggestions(
                            query, astro_text.strip_chart_block(answer), language, history=history,
                            stage=stage_result.get("stage"),
                            companion=bool(stage_result.get("companion")),
                            v20=bool(stage_result.get("v20")),
                        ),
                        timeout=5.0,
                    )
                    if suggestions:
                        await websocket.send_text(
                            WSSuggestionsMessage(suggestions=suggestions).model_dump_json()
                        )
                except Exception as exc:
                    logger.warning("suggestions_send_failed", error=str(exc))

                # Cloud Run bills rag-engine per request (RG-H160): once the server
                # closes this socket the CPU is throttled and a memory update still
                # running would stall. The server holds the socket 4s after "done"
                # waiting for chips (V20+ sends none), so finish the updates inside
                # that window. Past the bound they keep running, just unhurried.
                # ponytail: a chips-sending profile (pre-V20) closes the socket as soon
                # as chips land, before this wait; move the wait above chips if one
                # goes live again.
                if memory_tasks:
                    _, pending = await asyncio.wait(memory_tasks, timeout=_MEMORY_WAIT_S)
                    if pending:
                        logger.warning("ws_memory_update_outlived_turn", pending=len(pending))

                # Per-turn latency split (FE-H112). pre_llm_ms = everything before
                # the model call (history, safety, retrieval); the app's
                # chat_reply_timing minus ttft_ms here = server + network overhead.
                logger.info(
                    "ws_response_complete",
                    session_id=session_id,
                    uid=uid,
                    god=god,
                    # which version + flow step answered (v13 understand/wisdom…,
                    # v14 mood, companion explain/practice; ack = a bare "ok")
                    profile=stage_result.get("profile"),
                    stage=stage_result.get("stage"),
                    memory_on=bool(stage_result.get("memory")),
                    sources=len(sources),
                    response_len=len(answer),
                    pre_llm_ms=round((llm_t0 - turn_t0) * 1000),
                    # [R-H11] where pre_llm_ms went, and the verse step's check
                    # (labels and numbers only, never text).
                    plan_ms=plan_ms,
                    retrieval_ms=search.get("ms", 0),
                    early_search=early_task is not None,
                    hyde=search.get("hyde"),
                    hyde_ms=search.get("hyde_ms"),
                    verse_retried=stage_result.get("verse_retried"),
                    verse_check=stage_result.get("verse_check"),
                    verse_streamed=stage_result.get("verse_streamed", False),
                    ttft_ms=ttft_ms,
                    llm_ms=llm_ms,
                    suggestions_ms=round((time.monotonic() - sugg_t0) * 1000),
                    total_ms=round((time.monotonic() - turn_t0) * 1000),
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
