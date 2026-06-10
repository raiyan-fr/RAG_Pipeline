# app/routers/ingestion.py
#
# Admin ingestion endpoints — thin HTTP controller over IngestionService.
#
# POST /admin/ingest/text (202 Accepted):
#   Accepts raw text + metadata. Immediately returns a doc_id and status="processing".
#   Actual ingestion runs in a BackgroundTask (non-blocking).
#
# POST /admin/ingest/file (202 Accepted):
#   Accepts .txt or .pdf upload. PDF text is extracted via PyPDF2 (optional dep).
#   Same background task processing as /ingest/text.
#
# GET /admin/documents: list all document records (with optional status filter).
# GET /admin/documents/{doc_id}: get status/details for a specific document.
#
# These endpoints require X-API-Key (or X-Admin-Session) unless ENFORCE_API_KEYS=false.

"""Admin document ingestion API."""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, BackgroundTasks, HTTPException, UploadFile, File, Form

from google.cloud.firestore_v1 import FieldFilter
from app.dependencies import get_firestore_client, get_ingestion_service
from app.models.schemas import DocumentDetail, DocumentListItem, IngestResponse, IngestTextRequest
from app.utils.logging import get_logger

router = APIRouter(prefix="/admin", tags=["ingestion"])
logger = get_logger(__name__)


async def _run_ingestion(
    title: str,
    text: str,
    source: str,
    language: str,
    metadata: dict,
) -> None:
    """Background task wrapper for ingestion."""
    svc = get_ingestion_service()
    await svc.ingest_document(
        title=title, text=text, source=source, language=language, metadata=metadata
    )


@router.post("/ingest/text", response_model=IngestResponse, status_code=202)
async def ingest_text(
    request: IngestTextRequest, background_tasks: BackgroundTasks
) -> IngestResponse:
    """Ingest a plain-text scripture document. Returns immediately; processes in background."""
    doc_id = str(uuid.uuid4())
    background_tasks.add_task(
        _run_ingestion,
        title=request.title,
        text=request.text_content,
        source=request.source,
        language=request.language,
        metadata={**request.metadata, "_doc_id_hint": doc_id},
    )
    logger.info("ingest_text_queued", title=request.title)
    return IngestResponse(
        doc_id=doc_id,
        status="processing",
        message="Document queued for ingestion",
    )


@router.post("/ingest/file", response_model=IngestResponse, status_code=202)
async def ingest_file(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    title: str = Form(...),
    source: str = Form(...),
    language: str = Form("auto"),
    metadata: str = Form("{}"),
) -> IngestResponse:
    """Upload a .txt or .pdf file for ingestion."""
    if file.content_type not in ("text/plain", "application/pdf"):
        raise HTTPException(
            status_code=415,
            detail="Only text/plain and application/pdf files are supported",
        )

    content = await file.read()

    if file.content_type == "application/pdf":
        try:
            import io
            import PyPDF2  # optional dependency

            reader = PyPDF2.PdfReader(io.BytesIO(content))
            text = "\n".join(page.extract_text() or "" for page in reader.pages)
        except ImportError:
            raise HTTPException(
                status_code=422,
                detail="PDF parsing requires PyPDF2: pip install PyPDF2",
            )
    else:
        text = content.decode("utf-8", errors="replace")

    try:
        meta = json.loads(metadata)
    except json.JSONDecodeError:
        meta = {}

    doc_id = str(uuid.uuid4())
    background_tasks.add_task(
        _run_ingestion,
        title=title,
        text=text,
        source=source,
        language=language,
        metadata=meta,
    )
    logger.info("ingest_file_queued", title=title, filename=file.filename)
    return IngestResponse(
        doc_id=doc_id,
        status="processing",
        message=f"File '{file.filename}' queued for ingestion",
    )


@router.get("/deity-mappings/{deity_id}")
async def get_deity_mapping(deity_id: str) -> dict:
    """Return the allowed_books list for a deity from the deity_mappings collection."""
    db = get_firestore_client()
    doc = await db.collection("deity_mappings").document(deity_id).get()
    if not doc.exists:
        return {"deity_id": deity_id, "allowed_books": []}
    data = doc.to_dict() or {}
    return {
        "deity_id": deity_id,
        "allowed_books": data.get("allowed_books", []),
    }


@router.get("/documents", response_model=list[DocumentListItem])
async def list_documents(
    status: str | None = None, limit: int = 50
) -> list[DocumentListItem]:
    """List all ingested documents with optional status filter."""
    db = get_firestore_client()
    ref = db.collection("documents").order_by("created_at", direction="DESCENDING").limit(limit)
    if status:
        ref = ref.where(filter=FieldFilter("status", "==", status))
    docs = await ref.get()
    return [DocumentListItem(**d.to_dict()) for d in docs]


@router.get("/documents/{doc_id}", response_model=DocumentDetail)
async def get_document(doc_id: str) -> DocumentDetail:
    """Get details and status of a specific document."""
    db = get_firestore_client()
    doc = await db.collection("documents").document(doc_id).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="Document not found")
    return DocumentDetail(**doc.to_dict())
