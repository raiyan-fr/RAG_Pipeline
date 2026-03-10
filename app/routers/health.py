"""Health and readiness probe endpoints."""
from fastapi import APIRouter
from app.config import get_settings
from app.models.schemas import HealthResponse
from app.utils.logging import get_logger

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


@router.get("/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    """Liveness probe — always returns ok if the process is running."""
    return HealthResponse(
        status="ok",
        version=get_settings().app_version,
        checks={"process": "ok"},
    )


@router.get("/ready", response_model=HealthResponse)
async def ready() -> HealthResponse:
    """Readiness probe — checks Firestore connectivity."""
    settings = get_settings()
    checks: dict[str, str] = {}

    try:
        from app.dependencies import get_firestore_client  # noqa: PLC0415
        db = get_firestore_client()
        await db.collection("_health").document("ping").get()
        checks["firestore"] = "ok"
    except Exception as exc:
        logger.warning("readiness_firestore_fail", error=str(exc))
        checks["firestore"] = f"error: {exc}"

    overall = "ok" if all(v == "ok" for v in checks.values()) else "degraded"
    return HealthResponse(status=overall, version=settings.app_version, checks=checks)
