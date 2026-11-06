"""Structured JSON logging setup using structlog."""
import logging
import sys
from contextvars import ContextVar
from typing import Any

import structlog

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")


def add_request_id(
    logger: Any, method: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Inject current request_id into every log entry."""
    event_dict["request_id"] = request_id_var.get()
    return event_dict


def add_severity(
    logger: Any, method: str, event_dict: dict[str, Any]
) -> dict[str, Any]:
    """Copy `level` to `severity`, the only field Cloud Logging reads.

    Without it every line lands as DEFAULT, so alerts and Error Reporting never
    see an error. `level` stays for anything already reading it.
    """
    event_dict["severity"] = event_dict["level"].upper()
    return event_dict


def setup_logging(log_level: str = "INFO") -> None:
    """Configure structlog with JSON output for prod, pretty for dev."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    is_dev = log_level.upper() == "DEBUG"

    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        add_request_id,
        structlog.stdlib.add_log_level,
        add_severity,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.processors.StackInfoRenderer(),
    ]

    # The console renderer prints tracebacks itself; JSON needs them as a string.
    renderers: list[Any] = (
        [structlog.dev.ConsoleRenderer()]
        if is_dev
        else [structlog.processors.format_exc_info, structlog.processors.JSONRenderer()]
    )

    structlog.configure(
        processors=shared_processors + renderers,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(sys.stdout),
        cache_logger_on_first_use=True,
    )

    # Silence noisy third-party loggers
    for name in ("google", "urllib3", "httpx"):
        logging.getLogger(name).setLevel(logging.WARNING)


def get_logger(name: str) -> structlog.BoundLogger:
    """Return a bound structlog logger for the given module name."""
    return structlog.get_logger(name)
