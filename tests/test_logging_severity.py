"""Cloud Logging only reads `severity`. Without it rag-engine errors are invisible to alerts."""
import json

import structlog

from app.utils.logging import setup_logging


def _emit(capsys, write):
    saved = structlog.get_config()
    setup_logging("INFO")
    try:
        write(structlog.get_logger("test"))
    finally:
        structlog.configure(**saved)
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_every_level_writes_severity(capsys):
    def write(log):
        log.info("a")
        log.warning("b")
        log.error("c")

    lines = _emit(capsys, write)
    assert [line["severity"] for line in lines] == ["INFO", "WARNING", "ERROR"]
    assert lines[0]["level"] == "info"


def test_exception_is_logged_with_its_traceback(capsys):
    def write(log):
        try:
            raise ValueError("boom")
        except ValueError as exc:
            log.error("unhandled_exception", exc_info=exc)

    line = _emit(capsys, write)[0]
    assert line["severity"] == "ERROR"
    assert "Traceback" in line["exception"]
    assert "ValueError: boom" in line["exception"]
