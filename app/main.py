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

import os

from dotenv import load_dotenv

# Load .env only if it exists — same pattern as the server (src/app.py).
# Works for local `make dev`; harmless on Cloud Run, which injects env vars
# directly. Runs BEFORE the app imports below so modules that read os.getenv
# at import time see the values. NB: load_dotenv never overrides variables
# already set in the shell/Cloud Run environment.
if os.path.exists(".env"):
    load_dotenv()

import firebase_admin

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi.staticfiles import StaticFiles

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, RedirectResponse

from app.config import get_settings
from app.dependencies import init_language_config, init_vertex_ai
from app.middleware.auth import APIKeyMiddleware, RoleGateMiddleware
from app.routers import chat, health, ingestion, languages      # ← NEW ROUTER
from app.routers import admin_api_v2
from app.routers import feedback  # user feedback collection + dev triage
from app.routers import astro_chart  # [RG-H186] Astro screen's chart (server-only)
from app.utils.logging import get_logger, setup_logging

if not firebase_admin._apps:
    firebase_admin.initialize_app()  # Uses ADC credentials (works on Cloud Run)

# ── CORS Origins ──────────────────────────────────────────────────────────────
#
# ALLOWED_ORIGINS env var (comma-separated). Mirror the server's approach.
#
#   Production (Cloud Run):
#     ALLOWED_ORIGINS=capacitor://localhost,https://localhost,https://yoursite.com
#     — capacitor://localhost → Capacitor Android WebView
#     — https://localhost    → Capacitor iOS WebView (future)
#
#   Development (.env or unset): defaults to "*" — no credentials sent with wildcard.
#
# WARNING: never set ALLOWED_ORIGINS=* in production — it defeats CORS protection.

_IS_PRODUCTION = os.getenv("K_SERVICE") is not None  # Cloud Run sets K_SERVICE automatically
_raw_rag_origins = os.getenv("ALLOWED_ORIGINS", "*").strip()

_rag_logger = get_logger(__name__)

if _raw_rag_origins == "*":
    if _IS_PRODUCTION:
        _rag_logger.warning(
            "SECURITY: ALLOWED_ORIGINS=* in production is not allowed. "
            "Set explicit origins in Cloud Run env vars. Blocking all cross-origin requests."
        )
        _cors_origins: list[str] = []
        _allow_credentials = False
    else:
        _cors_origins = ["*"]
        _allow_credentials = False  # wildcard + credentials is rejected by browsers
else:
    _cors_origins = [o.strip() for o in _raw_rag_origins.split(",") if o.strip()]
    _allow_credentials = True
    _rag_logger.info("CORS explicit origins: %s", _cors_origins)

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
    docs_url=None if _IS_PRODUCTION else "/docs",
    redoc_url=None if _IS_PRODUCTION else "/redoc",
)

# ── Middleware ────────────────────────────────────────────────────────────────
app.add_middleware(RoleGateMiddleware)  # inner: runs after the key check
app.add_middleware(APIKeyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_allow_credentials,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-API-Key", "X-Admin-Session", "Accept", "Origin"],
)

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(health.router)
app.include_router(chat.router)
app.include_router(ingestion.router)
app.include_router(languages.router)                             # NEW
app.include_router(admin_api_v2.router)                          # For rag admin portal
app.include_router(feedback.router)                              # User feedback + dev triage
app.include_router(astro_chart.router)                           # Astro screen's chart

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
    logger.error("unhandled_exception", exc_info=exc, error=str(exc), path=request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})
