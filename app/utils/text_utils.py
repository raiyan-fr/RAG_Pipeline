# app/utils/text_utils.py
#
# Text normalization and language detection for multilingual scripture text.
#
# normalize_text(text): NFC unicode normalization + collapse whitespace/newlines.
#   Called by ScriptureChunker before chunking.
#
# detect_language(text): uses langdetect on the first 500 chars.
#   Fallback: if text contains Devanagari script, returns "hi" (Hindi).
#   Returns "unknown" if detection fails entirely.
#
# clean_scripture_text(text): removes page numbers (standalone digit lines)
#   and decorative headers (===...===) common in scripture PDFs.
#   Called by IngestionService before chunking.
#
# is_devanagari(text): checks for any Unicode chars in U+0900–U+097F range.
#   Used by embedding.py for script-aware token estimation.

"""Text normalization and language detection utilities for multilingual scriptures."""
import re
import unicodedata

from app.utils.logging import get_logger

logger = get_logger(__name__)

# Devanagari Unicode block: U+0900–U+097F
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
# Common scripture noise patterns
_PAGE_NUM_RE = re.compile(r"^\s*\d+\s*$", re.MULTILINE)
_HEADER_RE = re.compile(r"^={3,}.*={3,}$", re.MULTILINE)


def normalize_text(text: str) -> str:
    """NFC-normalize unicode, collapse whitespace, strip trailing spaces."""
    text = unicodedata.normalize("NFC", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def detect_language(text: str) -> str:
    """Detect language code (ISO 639-1). Returns 'unknown' on failure."""
    try:
        from langdetect import detect  # lazy import
        sample = text[:500]
        return detect(sample)
    except Exception:
        # Fallback: if Devanagari script, guess Hindi
        if is_devanagari(text):
            return "hi"
        return "unknown"


def is_devanagari(text: str) -> bool:
    """Return True if text contains Devanagari script characters."""
    return bool(_DEVANAGARI_RE.search(text))


def clean_scripture_text(text: str) -> str:
    """Remove page numbers and decorative headers common in scripture PDFs."""
    text = _PAGE_NUM_RE.sub("", text)
    text = _HEADER_RE.sub("", text)
    text = normalize_text(text)
    return text
