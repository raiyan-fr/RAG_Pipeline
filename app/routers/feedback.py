# app/routers/feedback.py
#
# User-feedback collection + dev triage CRUD.
#
# Write path (called by the server, NOT by mobile clients directly):
#   POST /admin/api/feedback
#     Body: { uid, message?, phone?, screen?, app_version?, platform?, category?,
#             rating?, recommend?, liked?, disliked?, to_add?, day?, source? }
#     The in-app feedback pop-up sends rating (1-4), recommend (yes|maybe|no),
#     liked / disliked / to_add (free text), day (days after install it was
#     shown) and source ("popup"). At least one of message, liked, disliked,
#     to_add, rating or recommend is required.
#     The server authenticates the end-user via Firebase ID token, extracts
#     uid/phone, then forwards here using its X-API-Key. The mobile app never
#     calls this endpoint directly — which is why the body carries identity
#     instead of inferring it from a token.
#
# Admin read/triage path (called by the rag admin panel):
#   GET   /admin/api/feedback?phone=&status=&limit=&cursor=
#         status: "all" | "new" (noted=false, fixed=false)
#                 | "noted" (noted=true, fixed=false)
#                 | "fixed" (fixed=true)
#   PATCH /admin/api/feedback/{id}
#         Body: { noted?: bool, fixed?: bool }  — toggles the two dev flags
#
# Both routes use the shared `_resolve_identity` from admin_api_v2 — same auth
# boundary as every other admin endpoint (X-API-Key or X-Admin-Session). No
# new middleware exemption needed.
#
# Firestore collection: `feedback` (top-level, in the harehare-ai DB).
# Required composite indexes (see firestore.indexes.json):
#   - phone ASC + created_at DESC                 (phone search)
#   - noted ASC + fixed ASC + created_at DESC     (status filter)

"""User feedback collection + dev triage."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from google.cloud.firestore_v1 import SERVER_TIMESTAMP
from google.cloud.firestore_v1 import FieldFilter
from pydantic import BaseModel, Field

from app.dependencies import get_firestore_client
from app.routers.admin_api_v2 import _actor_label, _resolve_identity
from app.utils.logging import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/admin/api", tags=["feedback"])

COLLECTION = "feedback"

# Statuses the admin UI can filter by. Kept here so the route is the single
# source of truth — the React side just sends one of these strings.
_VALID_STATUSES = {"all", "new", "noted", "fixed"}


class FeedbackIn(BaseModel):
    """Incoming write — server has already verified the user."""
    message:     Optional[str] = Field(None, max_length=4000)
    uid:         str = Field(..., min_length=1)
    phone:       Optional[str] = None
    screen:      Optional[str] = None
    app_version: Optional[str] = None
    platform:    Optional[str] = None
    category:    Optional[str] = None
    # In-app feedback pop-up answers (all optional).
    # rating: 1 = Bad, 2 = Okay, 3 = Good, 4 = Love it
    rating:      Optional[int] = Field(None, ge=1, le=4)
    # "Would you recommend HareHare to a friend?"
    recommend:   Optional[Literal["yes", "maybe", "no"]] = None
    liked:       Optional[str] = Field(None, max_length=1000)  # "What did you like?"
    disliked:    Optional[str] = Field(None, max_length=1000)  # "What didn't you like?"
    to_add:      Optional[str] = Field(None, max_length=1000)  # "What should we add?"
    # Day after install the pop-up was shown (1, 3, 6 today; a range so it can change).
    day:         Optional[int] = Field(None, ge=1, le=60)
    source:      Optional[str] = Field(None, max_length=40)    # e.g. "popup"


class FeedbackPatch(BaseModel):
    """Dev triage toggles. Either or both may be set; unset fields are left alone."""
    noted: Optional[bool] = None
    fixed: Optional[bool] = None


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# CREATE — called by server forwarding from mobile clients
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.post("/feedback")
async def create_feedback(req: Request, body: FeedbackIn) -> dict[str, Any]:
    """Insert a feedback document. Caller (server) must hold an admin API key."""
    identity = await _resolve_identity(req)

    def _clean(v: Optional[str]) -> Optional[str]:
        return (v or "").strip() or None

    msg = _clean(body.message)
    liked = _clean(body.liked)
    disliked = _clean(body.disliked)
    to_add = _clean(body.to_add)
    if (msg is None and liked is None and disliked is None and to_add is None
            and body.rating is None and body.recommend is None):
        raise HTTPException(status_code=400, detail="feedback is empty")

    db = get_firestore_client()
    doc: dict[str, Any] = {
        "message":      msg,
        "uid":          body.uid,
        "phone":        (body.phone or "").strip() or None,
        "screen":       body.screen,
        "app_version":  body.app_version,
        "platform":     body.platform,
        "category":     body.category,
        "rating":       body.rating,
        "recommend":    body.recommend,
        "liked":        liked,
        "disliked":     disliked,
        "to_add":       to_add,
        "day":          body.day,
        "source":       body.source,
        "noted":        False,
        "fixed":        False,
        "created_at":   SERVER_TIMESTAMP,
        "submitted_by": _actor_label(identity),  # which key/session forwarded it
    }
    ref = db.collection(COLLECTION).document()
    await ref.set(doc)

    logger.info("feedback_created", id=ref.id, uid=body.uid, phone=doc["phone"],
                rating=body.rating, recommend=body.recommend, day=body.day)
    return {"ok": True, "id": ref.id}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# LIST — called by the rag admin panel
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.get("/feedback")
async def list_feedback(
    req: Request,
    phone:  Optional[str] = Query(None, description="Exact phone match (E.164, e.g. +9198…)"),
    status: str           = Query("all", description="all | new | noted | fixed"),
    limit:  int           = Query(50, ge=1, le=200),
    cursor: Optional[str] = Query(None, description="Last doc id from previous page"),
) -> dict[str, Any]:
    """List feedback, newest first. Filters: phone OR status (not both)."""
    await _resolve_identity(req)

    if status not in _VALID_STATUSES:
        raise HTTPException(status_code=400, detail=f"status must be one of {sorted(_VALID_STATUSES)}")

    db = get_firestore_client()
    q = db.collection(COLLECTION)

    # Filters are mutually exclusive to keep composite-index requirements small.
    # The admin UI lets the user pick one mode.
    if phone:
        q = q.where(filter=FieldFilter("phone", "==", phone.strip()))
    elif status == "noted":
        q = q.where(filter=FieldFilter("noted", "==", True)).where(filter=FieldFilter("fixed", "==", False))
    elif status == "fixed":
        q = q.where(filter=FieldFilter("fixed", "==", True))
    elif status == "new":
        q = q.where(filter=FieldFilter("noted", "==", False)).where(filter=FieldFilter("fixed", "==", False))
    # status == "all" and no phone → no filter, just orderBy

    q = q.order_by("created_at", direction="DESCENDING").limit(limit)

    if cursor:
        cursor_snap = await db.collection(COLLECTION).document(cursor).get()
        if cursor_snap.exists:
            q = q.start_after(cursor_snap)

    items: list[dict[str, Any]] = []
    async for snap in q.stream():
        d = snap.to_dict() or {}
        # Firestore timestamps come back as datetime — make them JSON-safe.
        for ts_field in ("created_at", "updated_at"):
            v = d.get(ts_field)
            if isinstance(v, datetime):
                d[ts_field] = v.astimezone(timezone.utc).isoformat()
        d["id"] = snap.id
        items.append(d)

    # Only return a cursor when we filled the page — otherwise there's nothing left.
    next_cursor = items[-1]["id"] if len(items) == limit else None
    return {"items": items, "next_cursor": next_cursor}


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# PATCH — toggle the two dev flags
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

@router.patch("/feedback/{feedback_id}")
async def patch_feedback(req: Request, feedback_id: str, body: FeedbackPatch) -> dict[str, Any]:
    """Toggle `noted` and/or `fixed`. Unset fields are left untouched."""
    identity = await _resolve_identity(req)

    patch: dict[str, Any] = {}
    if body.noted is not None:
        patch["noted"] = bool(body.noted)
    if body.fixed is not None:
        patch["fixed"] = bool(body.fixed)
    if not patch:
        raise HTTPException(status_code=400, detail="No fields to update")

    patch["updated_at"] = SERVER_TIMESTAMP
    patch["updated_by"] = _actor_label(identity)

    db = get_firestore_client()
    ref = db.collection(COLLECTION).document(feedback_id)
    snap = await ref.get()
    if not snap.exists:
        raise HTTPException(status_code=404, detail="Feedback not found")
    await ref.update(patch)

    logger.info(
        "feedback_patched",
        id=feedback_id,
        by=patch["updated_by"],
        noted=patch.get("noted"),
        fixed=patch.get("fixed"),
    )
    return {"ok": True, "id": feedback_id}
