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
    _resolve_chat_language,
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


async def _timed_retrieve(retrieval_svc, query: str, god: str | None, stats: dict, scope: str = "live",
                          given: dict | None = None) -> list:
    """retrieve() that also puts its own duration in stats["ms"] ([R-H11]). Every chat search
    (app and panel preview) goes through here, so it applies the scope's verse_books switch
    ([R-H48]): passed only when on, so off is exactly today's call. `given` ([R-H21]) is
    passed only when there is some."""
    t0 = time.monotonic()
    try:
        vb = await chat_settings_service.resolve_verse_books(get_firestore_client(), scope)
        return await retrieval_svc.retrieve(query, god=god, stats=stats, **({"verse_books": True} if vb else {}),
                                            **({"given": given} if given else {}))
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


def _typed_language(query: str, history: list[dict], language: str) -> str:
    """"hindi" | "hinglish" | "en": what this person types, for the fixed reply ([R-H69]). The app
    sends only hi / en, so a Hinglish typer used to get Devanagari."""
    resolved = _resolve_chat_language(query, history)
    if resolved:
        return resolved
    if any("\u0900" <= ch <= "\u097f" for ch in query or ""):
        return "hindi"
    return "hinglish" if (language or "").lower().startswith("hi") else "en"


async def _crisis_turn(*, pattern: str, log, query: str, session_id, uid, language: str, god,
                       scope: str, history: list[dict], history_svc, db):
    """The fixed crisis reply: never the model. Nothing downstream can weaken it: no prompt to
    ignore, no panel override to shadow it, no provider swap to lose it, no word cap to cut the
    helpline off the end. Then the audit row and the 24 h hold for every god (live only)."""
    reply = safety.crisis_reply(language, god=god, chat_lang=_typed_language(query, history, language))
    log.warning("safety_crisis_intercepted", session_id=session_id, uid=uid, language=language,
                god=god, pattern=pattern)
    # Streamed in chunks so every app build renders it like any other reply; the helpline
    # number is inside the text for the same reason.
    yield "chunks", []
    for piece in reply.split("\n\n"):
        yield "token", piece + "\n\n"
    # No suggestions on purpose: chips invite the chat onward; this reply's only ask is a call.
    yield "done", None
    if history_svc:
        await history_svc.add_message(session_id, "user", query)
        await history_svc.add_message(session_id, "assistant", reply, stage=SAFETY_STAGE)
    if scope == "live":     # safety_events is the list real people's check-ins are sent to
        await _record_safety_event(uid=uid, session_id=session_id, language=language, god=god,
                                   category=safety.CRISIS, pattern=pattern)
        await devotee_profile.mark_crisis(db, uid)      # the 24 h hold, for every god


class _TestScopeLog:
    """[R-H31] A panel preview turn logs every line as prompt_test_<live name>, so live
    dashboards, alerts, the ops_logs sink and the morning mail never count a panel turn."""

    def __init__(self, log):
        self._log = log

    def __getattr__(self, level):
        write = getattr(self._log, level)
        return lambda event, **kw: write(f"prompt_test_{event}", **kw)


async def run_turn(
    *,
    query: str,
    session_id: str | None,
    language: str,
    uid: str | None,
    god: str | None,
    scope: str,
    llm_svc,
    history_svc,
    retrieval_svc,
    opening: bool = False,
    return_open: bool = False,
    user_name: str = "",
    birth_frame: dict | None = None,
    flow_profile_id: str | None = None,
    llm_overrides: dict | None = None,
    keep_verse_numbers: bool = False,
):
    """ONE chat turn, for the app (/ws/chat, scope "live") and the panel preview
    (/admin/api/profiles/test, scope "test") [R-H31]. Every switch is read from `scope`.

    Yields (kind, value) in this order; each route turns them into its own frames:
      ("chunks", list)      once the search is done (not on a skipped return opening)
      ("token", str)        many
      ("done", stage)       the reply is complete (stage may be None)
      ("correction", str)   the guards changed the reply
      ("suggestions", list) follow-up chips, if any

    Panel-only knobs: flow_profile_id (the previewed profile), llm_overrides (prompt and model
    overrides, passed straight to generate_stream), keep_verse_numbers (test flags that force-keep
    verse numbers). history_svc None = a one-shot preview: no history read or write.
    """
    turn_t0 = time.monotonic()
    log = logger if scope == "live" else _TestScopeLog(logger)
    db = get_firestore_client()
    log.info(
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
        history_svc.get_history(session_id) if history_svc else asyncio.sleep(0, result=[]),
        devotee_profile.get_profile(db, uid),
    )
    devotee_name = devotee_profile.display_name(profile, user_name)
    if user_name and user_name != profile.get("registered_name"):
        asyncio.create_task(devotee_profile.save_registered_name(db, uid, user_name))
    # [RG-C171] A crisis with any god in the last 24 h keeps this turn out of the
    # teaching arc too (chat_flow._session_flagged reads it). Set every turn, so it
    # never carries over to the next one.
    crisis_hold = devotee_profile.crisis_hold_on(profile)
    chat_flow.CRISIS_HOLD.set(crisis_hold)
    # [R-H75] Back within 14 days of a crisis or a care note: the god's opener checks in, with any
    # god, once per event. Only on the opener of a new visit, never over a message they typed.
    care_kind = None
    if (opening and uid and not return_flow.current_visit(history, datetime.now(timezone.utc))
            and await chat_settings_service.resolve_care_return(db, scope)):
        care_kind = devotee_profile.care_return_kind(profile)
    chat_flow.CARE_RETURN_KIND.set(care_kind)

    # CROSS-SESSION MEMORY: only at the START of a session (history
    # empty) do we load what THIS deity remembers about THIS devotee
    # and inject it, so a returning devotee's first reply opens with
    # the update-ask ("how has the last problem been? did you keep up
    # the remedy?"). One Firestore read + one prompt injection per
    # conversation — not per message — so the cost stays negligible.
    # Within a session, the live history already carries the context.
    devotee_note, devotee_last_seen, devotee_lang = "", None, None
    if not history and uid and god:
        devotee_note, devotee_last_seen, devotee_lang = await devotee_memory.get_memory_record(db, uid, god)

    # ── CRISIS INTERCEPT (code-side, before anything else) ──────
    # A confirmed self-harm signal does not go to the model: a fixed backend-owned reply
    # (safety.crisis_reply, in this god's voice) streams and the turn stops (_crisis_turn).
    # [RG-C171] Also a crisis: "haa" (or any yes) right after the god asked whether they
    # are thinking of harming themselves.
    # [R-H69] With the risk_judge switch on, a small model call judges this message too,
    # alongside the planner. A pattern hit waits for it only to hear a joke ("hasi se mar
    # gaya" = care, level 2, never nothing); otherwise the judge is read after the planner,
    # so an ordinary turn waits no longer. Level 3 = this fixed reply; level 2 = care mode.
    last_god = next((m.get("content") or "" for m in reversed(history) if m.get("role") == "assistant"), "")
    crisis_pattern = safety.detect_crisis(query) or (
        safety.CONFIRMED_ASK if safety.confirms_self_harm(last_god, query) else None)
    chat_flow.CARE_TURN.set(False)          # per turn, never carried over
    chat_flow.HARM_TURN.set(False)
    judge_task = None
    ask = getattr(llm_svc, "read_issue_message", None)
    if not opening and ask is not None and await chat_settings_service.resolve_risk_judge(db, scope):
        judge_task = asyncio.create_task(safety.judge_risk(ask, history, query, devotee_note))
    level = 3 if crisis_pattern else 0
    judged = None
    if crisis_pattern and judge_task is not None:
        level = safety.risk_level(crisis_pattern, await judge_task)
    crisis_args = dict(log=log, query=query, session_id=session_id, uid=uid, language=language, god=god,
                       scope=scope, history=history, history_svc=history_svc, db=db)
    if level == 3:
        async for frame in _crisis_turn(pattern=crisis_pattern, **crisis_args):
            yield frame
        return
    # ── End crisis intercept ───────────────────────────────────

    # Has this session ALREADY carried a crisis turn? If so the
    # teaching arc stays closed (chat_flow.decide_stage returns OPEN
    # for the rest of the session) and the reply guards below also
    # strip any paid-ritual mention — nobody gets sold a puja on the
    # turn after they said they wanted to die.
    # History is capped at max_turns*2, so a crisis far enough back scrolls
    # out of the window; the 24 h hold ([RG-C171], devotee_profile.crisis_at)
    # covers that, and every other god's session, until it ends.
    session_flagged = crisis_hold or any(m.get("stage") == SAFETY_STAGE for m in history)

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
    # Return chat (the scope's return_chat_enabled switch, any V23-flow profile): BEFORE the reply, load the
    # person's problem records, run the small reader (3.5 s limit, one model call) and pick the
    # active problem and the step. None = no records, or not a return chat, or any failure:
    # then the turn is exactly a v24 turn. The reading is handed to devotee_issues.process_turn
    # below so the model is not called a second time.
    ret = None
    try:
        return_chat_on = getattr(llm_svc, "return_chat_on", None)
        # The app asks about the live profile and scope; the preview about its own profile and the test scope.
        on_args = () if scope == "live" else (flow_profile_id, scope)
        if (return_chat_on is not None and uid and god and not session_flagged and not care_kind
                and await return_chat_on(*on_args)):
            # Win trophies (plan v2): the trophies_enabled switch, per scope (on for test, off for live).
            trophies_on = bool((await chat_settings_service.resolve_settings(db, scope)).get("trophies_enabled"))
            ret = await return_flow.plan_turn(
                db, uid, god, session_id, history, query,
                getattr(llm_svc, "read_issue_message", None), opening=opening,
                trophies=trophies_on, chat_lang=_resolve_chat_language(query, history), app_lang=language,
            )
    except Exception as exc:  # noqa: BLE001 — never block a turn on planning
        log.warning("v25_plan_failed", error=type(exc).__name__)
    if return_open and not return_flow.may_open(ret) and not care_kind:
        yield "done", None
        return
    if ret and history and uid and god:
        # The return chat has its memory in the prompt on every turn of the visit.
        devotee_note, devotee_last_seen, devotee_lang = await devotee_memory.get_memory_record(db, uid, god)
    # [R-H15] early_search: the verse search needs only the
    # message and the history, so start it now and let it run while the
    # planner works. Not on the opening greeting, a safety-flagged session
    # or a return chat (its verse search uses another query). If the
    # planner says it is not the verse step, the search is cancelled.
    search: dict = {}       # hyde, hyde_ms, ms from the search ([R-H11])
    # [R-H21] verse_choice_v2: passages this person was already quoted with this god.
    today = devotee_memory._today_ist().isoformat()
    given = (devotee_profile.given_verses(profile, god, history, today)
             if god and await chat_settings_service.resolve_verse_choice_v2(db, scope) else None)
    early_task = None
    if (not (opening or session_flagged or ret)
            and await chat_settings_service.resolve_early_search(db, scope)
            and await chat_settings_service.resolve_rag_enabled(db, scope=scope)):
        early_task = asyncio.create_task(_timed_retrieve(
            retrieval_svc, build_contextual_query(query, history), god, search, scope, given))
    v20_plan = None
    plan_t0 = time.monotonic()
    try:
        v20_plan = await llm_svc.plan_v20_turn(
            query, history, uid=uid, god=god, birth_frame=birth_frame or None,
            **({"flow_profile_id": flow_profile_id} if flow_profile_id else {}),
            **({"return_plan": ret} if ret else {}),
        )
    except Exception as exc:  # noqa: BLE001 — never block a turn on planning
        log.warning("v20_plan_failed", error=str(exc))
    plan_ms = round((time.monotonic() - plan_t0) * 1000)
    # [R-H69] The judge ran alongside the planner; it decides before the search does.
    if judge_task is not None and not crisis_pattern:
        judged = await judge_task
        level = safety.risk_level(None, judged, held=session_flagged)
        if level == 3:
            if early_task:
                early_task.cancel()
                await asyncio.gather(early_task, return_exceptions=True)
            async for frame in _crisis_turn(pattern=safety.JUDGED, **crisis_args):
                yield frame
            return
    if level == 2 and safety.harms_other(judged):  # chat 2c: "this is not the way", never care
        chat_flow.HARM_TURN.set(True)       # judged is set only when no pattern hit
    elif level == 2:
        chat_flow.CARE_TURN.set(True)       # llm.v23_stage → chat_flow.CARE: no verse, no practice
        if scope == "live":                 # care_at: the return check-in reads it (chat 3)
            asyncio.create_task(devotee_profile.mark_care(db, uid))
    chunks: list = []
    try:
        rag_enabled = await chat_settings_service.resolve_rag_enabled(db, scope=scope)
        # V23 (Aryaman 2026-10-14, cost + speed): only the verse step
        # searches the books; every other step has no verse to quote.
        skip_reason = llm_svc.retrieval_skip_reason(query, history, v20_plan)
        if skip_reason:
            log.info("ws_retrieval_skipped_v23_not_verse", session_id=session_id, stage=skip_reason)
            if early_task:
                early_task.cancel()
                await asyncio.gather(early_task, return_exceptions=True)
                search.clear()       # the turn log shows no search, as when skipped
                log.info("speculative_retrieval_wasted", session_id=session_id, stage=skip_reason)
        elif early_task:
            chunks = await early_task
            log.info("ws_retrieval_done", session_id=session_id, god=god, chunks=len(chunks), early=True)
        elif rag_enabled:
            # V25 return chat, verse step: a new session has no context, so the search is the
            # problem plus the latest message; passages already given on this problem are
            # removed and only the top remaining one is context and source (if none remain, the
            # one given longest ago, used again).
            ret_verse = bool(ret and ret.get("mode") == "return"
                             and chat_flow.base_stage(ret.get("stage")) == chat_flow.C_VERSE)
            retrieval_query = (return_flow.verse_query(ret.get("summary"), query) if ret_verse
                               else build_contextual_query(query, history))
            # [R-H21] the return chat skips what this person was given too, then keeps its own
            # pick (return_flow.pick_verse: drops this problem's verses) on the verse step.
            chunks = await _timed_retrieve(retrieval_svc, retrieval_query, god, search, scope, given)
            if ret_verse:
                chunks, reused = return_flow.pick_verse(chunks, ret["issue"])
                if reused:
                    log.info("return_verse_reused", session_id=session_id)
            log.info("ws_retrieval_done", session_id=session_id, god=god, chunks=len(chunks))
        else:
            # Master RAG switch OFF → pure LLM-direct. Every RAG
            # behaviour downstream keys off chunks, so leaving it empty
            # cleanly disables the whole pipeline.
            log.info("ws_retrieval_skipped_rag_disabled", session_id=session_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("ws_retrieval_failed_llm_direct", session_id=session_id, god=god, error=str(exc))
        chunks = []
    yield "chunks", chunks

    # Stream LLM response. stage_result is filled in by
    # generate_stream with the chat_flow stage (understand/wisdom/
    # listen/practice) that produced this reply, if any — persisted
    # below alongside the message so the NEXT turn's decide_stage()
    # can read it directly instead of re-parsing the reply text
    # (see RG-H53: verse-less Khatu Shyam wisdom blocks used to
    # never register as "wisdom delivered").
    stage_result: dict = {}
    full_response = []
    # [R-H14] the scope's verse retry switch.
    verse_retry = await chat_settings_service.resolve_verse_retry(db, scope)
    # [R-H18] stream the verse reply only when its search used verse-level books.
    verse_stream = bool(search.get("verse_books")) and await chat_settings_service.resolve_verse_stream(db, scope)
    # The practice map in the chat's language.
    practice_lang = await chat_settings_service.resolve_practice_lang(db, scope)
    stream_filter = await chat_settings_service.resolve_stream_filter(db, scope)   # [R-H28]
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
        stream_filter=stream_filter,
        **({"flow_profile_id": flow_profile_id} if flow_profile_id else {}),
        **(llm_overrides or {}),
    ):
        if ttft_ms is None:
            ttft_ms = round((time.monotonic() - llm_t0) * 1000)
        yield "token", token
        full_response.append(token)
    llm_ms = round((time.monotonic() - llm_t0) * 1000)

    # Win trophies: the trophy this reply celebrates, for the app's trophy card (sent with "done").
    # Only when the reply really took the win step (a safety signal can drop it): the same test
    # devotee_issues.process_turn uses to mark the problem solved, so the two never disagree.
    if (ret and ret.get("trophy")
            and chat_flow.base_stage(stage_result.get("stage")) == chat_flow.R_WIN):
        yield "trophy", ret["trophy"]

    # Done (with the stage, so the app can offer practice reminder times)
    yield "done", stage_result.get("stage")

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
    sanitized = safety.sanitize_reply(sanitized,
                                      in_flagged_session=session_flagged or level == 2 or care_kind == "crisis")
    # Verse-number display is a RUNTIME toggle (runtime_config/
    # chat_settings.show_verse_numbers), flippable from the admin panel
    # with no redeploy. Default ON = keep the model's chapter.verse
    # number. Flip OFF to strip it instantly if the corpus numbering
    # (issue #14) surfaces a wrong reference in production. Only touches
    # corpus-cited turns; LLM-only turns already have nothing to strip.
    # The preview's issue-14 test flags (keep_verse_numbers) force-keep them.
    show_verse_numbers = await chat_settings_service.resolve_show_verse_numbers(db, scope=scope)
    if chunks and not (show_verse_numbers or keep_verse_numbers):
        sanitized = _strip_citation_verse_numbers(sanitized)
    if sanitized != answer:
        log.warning(
            "citation_sanitizer_applied",
            session_id=session_id,
            deity=god,
            original_len=len(answer),
            sanitized_len=len(sanitized),
        )
        # Notify the client so the displayed text can be updated
        yield "correction", sanitized
        answer = sanitized
    # ── End sanitizer ──────────────────────────────────────────

    # Persist to history BEFORE suggestions: if the user sends a
    # fast follow-up while suggestions are still generating, its
    # get_history() (on a new WS connection) must already see this
    # exchange. Sequential, not gathered — add_message stamps
    # datetime.utcnow() at call time and get_history orders by it,
    # so concurrent writes risk an inverted/duplicate timestamp and
    # a role-order flip on reconstruction.
    # The ids of the sources sent with this reply, saved only when there were
    # some (V25 problem memory records which passage a verse came from).
    source_ids = [c.chunk_id for c in chunks]
    if history_svc:
        if not opening:
            await history_svc.add_message(session_id, "user", query)
        await history_svc.add_message(
            session_id, "assistant", answer, stage=stage_result.get("stage"),
            **({"source_ids": source_ids} if source_ids else {}),
            **({"issue_id": ret["issue_id"]} if ret else {}),
            # [R-M20] the passage the verse was actually copied from
            **({"quoted_ids": [stage_result["quoted_chunk_id"]]}
               if stage_result.get("quoted_chunk_id") else {}),
        )
    # [R-H75] the check-in went out: this event never gets another (live only, like care_at).
    checked_in = bool(care_kind and answer.strip()
                      and chat_flow.base_stage(stage_result.get("stage")) == chat_flow.CARE_RETURN)
    if checked_in and scope == "live":
        await devotee_profile.mark_care_checkin(db, uid)

    # Background: refresh THIS deity's memory of the devotee (problems,
    # remedies, life facts) — only for the versions that use memory (v14,
    # companion; stage_result["memory"], set by generate_stream), and only
    # at the moments that matter (devotee_memory.should_update: their 2nd
    # message, every 4th after, and the remedy turn) instead of after
    # every reply. Runs alongside chips and never delays the reply; the
    # turn waits for it (bounded) further down. Crisis turns returned
    # above and never reach here.
    memory_tasks: list[asyncio.Task] = []
    # [R-H21] the passage this reply quoted joins the person's given verses (switch on or
    # off, so past quotes already count when verse_choice_v2 goes on).
    if uid and god and stage_result.get("quoted_chunk_id"):
        memory_tasks.append(asyncio.create_task(devotee_profile.record_given_verse(
            db, uid, god, stage_result["quoted_chunk_id"], today, profile)))
    if uid and god and stage_result.get("memory"):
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
                **({"pre_read": ret["pre_read"], "target_id": ret["issue_id"],
                    "trophy": ret.get("trophy")} if ret else {}),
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
            yield "suggestions", suggestions
    except Exception as exc:
        log.warning("suggestions_send_failed", error=str(exc))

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
            log.warning("ws_memory_update_outlived_turn", pending=len(pending))

    # Per-turn latency split (FE-H112). pre_llm_ms = everything before
    # the model call (history, safety, retrieval); the app's
    # chat_reply_timing minus ttft_ms here = server + network overhead.
    log.info(
        "ws_response_complete",
        session_id=session_id,
        uid=uid,
        god=god,
        # which version + flow step answered (v13 understand/wisdom…,
        # v14 mood, companion explain/practice; ack = a bare "ok")
        profile=stage_result.get("profile"),
        stage=stage_result.get("stage"),
        memory_on=bool(stage_result.get("memory")),
        sources=len(chunks),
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
        given_skipped=search.get("given_skipped"),
        hubs_skipped=search.get("hubs_skipped"),     # [R-H77]
        risk_level=level if judge_task is not None else None,     # [R-H69] None = judge off
        care_return=care_kind if checked_in else None,            # [R-H75] crisis / care / None
        ttft_ms=ttft_ms,
        llm_ms=llm_ms,
        suggestions_ms=round((time.monotonic() - sugg_t0) * 1000),
        total_ms=round((time.monotonic() - turn_t0) * 1000),
    )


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
                # Owner 23 Nov: pandit pujas only while the server's RC puja_booking_in_chat is on.
                # Per message, never carried over; an older server sends nothing = off.
                chat_flow.PUJA_BOOKING.set(data.get("puja_booking") is True)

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

                # The turn itself (shared with the panel preview, [R-H31]); this loop only
                # turns its events into frames: tokens, then sources + done, then any
                # correction and chips.
                chunks = None
                trophy = None
                async for kind, value in run_turn(
                    query=query, session_id=session_id, language=language, uid=uid, god=god,
                    scope="live", llm_svc=llm_svc, history_svc=history_svc, retrieval_svc=retrieval_svc,
                    opening=opening, return_open=return_open, user_name=user_name, birth_frame=birth_frame,
                ):
                    if kind == "chunks":
                        chunks = value
                    elif kind == "token":
                        await websocket.send_text(WSTokenMessage(content=value).model_dump_json())
                    elif kind == "trophy":
                        trophy = value
                    elif kind == "done":
                        if chunks is not None:     # a skipped return opening sends only "done"
                            await websocket.send_text(WSSourcesMessage(sources=[
                                SourceReference(
                                    chunk_id=c.chunk_id,
                                    title=c.metadata.get("title", "Scripture"),
                                    language=c.language,
                                    excerpt=c.text[:300],
                                    god=c.metadata.get("god", ""),
                                    book=c.metadata.get("book", ""),
                                )
                                for c in chunks
                            ]).model_dump_json())
                        await websocket.send_text(
                            WSDoneMessage(stage=chat_flow.base_stage(value), trophy=trophy).model_dump_json())
                    elif kind == "correction":
                        await websocket.send_text(WSCorrectionMessage(text=value).model_dump_json())
                    elif kind == "suggestions":
                        await websocket.send_text(WSSuggestionsMessage(suggestions=value).model_dump_json())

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
