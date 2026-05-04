# app/main.py
#
# FastAPI application entry point for the RAG engine.
#
# Startup (lifespan):
#   1. Initializes Vertex AI SDK (project + region from Settings)
#   2. Loads language config from Firestore `languages` collection
#   3. Mounts all routers: health, chat (WS), ingestion, languages, admin_api_v2
#
# Static admin UI: compiled React bundle is mounted at `/` via StaticFiles.
# APIKeyMiddleware runs on every HTTP request; WebSocket handles auth in-protocol.
# Firebase Admin SDK is initialized once at module load using ADC credentials.
#
# Local dev: uvicorn app.main:app --reload --port 8090
# Cloud Run: serves on port 8080 (set by Cloud Run, not this file)

"""HareHareAI — FastAPI application entry point."""
from __future__ import annotations

import firebase_admin

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi.staticfiles import StaticFiles

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from app.config import get_settings
from app.dependencies import init_language_config, init_vertex_ai
from app.middleware.auth import APIKeyMiddleware
from app.routers import chat, health, ingestion, languages      # ← NEW ROUTER
from app.routers import admin_api_v2
from app.utils.logging import get_logger, setup_logging

if not firebase_admin._apps:
    firebase_admin.initialize_app()  # Uses ADC credentials (works on Cloud Run)

@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Startup and shutdown lifecycle."""
    settings = get_settings()
    setup_logging(settings.log_level)
    logger = get_logger(__name__)
    logger.info(
        "startup_begin",
        version=settings.app_version,
        project=settings.google_cloud_project,
    )

    init_vertex_ai()
    logger.info("vertex_ai_initialized")

    # Load language configuration from Firestore (shared with UI)
    await init_language_config()
    logger.info("language_config_initialized")

    yield
    logger.info("shutdown")


settings = get_settings()

app = FastAPI(
    title="HareHareAI",
    description="Multilingual RAG system for Hindu scriptures — Hindi, Sanskrit & English",
    version=settings.app_version,
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
)

# ── Middleware ────────────────────────────────────────────────────────────────
app.add_middleware(APIKeyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(health.router)
app.include_router(chat.router)
app.include_router(ingestion.router)
app.include_router(languages.router)                             # NEW
app.include_router(admin_api_v2.router)                          # For rag admin portal

# ── Static UI ─────────────────────────────────────────────────────────────────
# app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/", StaticFiles(directory="static", html=True), name="frontend")

@app.get("/", include_in_schema=False)
async def root() -> RedirectResponse:
    return RedirectResponse(url="/static/index.html")


# ── Exception handlers ────────────────────────────────────────────────────────
@app.exception_handler(ValueError)
async def value_error_handler(request: Request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def generic_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger = get_logger(__name__)
    logger.error("unhandled_exception", error=str(exc), path=request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
