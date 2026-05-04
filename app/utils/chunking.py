# app/utils/chunking.py
#
# Scripture-aware text chunker that respects verse boundaries.
#
# ScriptureChunker.chunk_text(text, metadata):
#   1. normalize_text() — NFC normalize, collapse whitespace
#   2. _split_into_sentences() — splits at ॥ (shloka boundary) first,
#      then at standard sentence boundaries (.!?।)
#   3. Greedy packing: sentences are added to the current chunk until
#      chunk_size (512 tokens, tiktoken cl100k_base) would be exceeded.
#   4. Overlap: trailing sentences from the previous chunk that fit within
#      chunk_overlap (64 tokens) are prepended to the next chunk.
#   5. Hard split: single sentences exceeding chunk_size are token-split directly.
#
# Returns list of chunk dicts with chunk_id, text, metadata, language,
# chunk_index, char_start, char_end. Language is auto-detected per chunk.

"""Scripture-aware multilingual text chunking."""
from __future__ import annotations

import re
import uuid
from typing import Any

import tiktoken

from app.utils.logging import get_logger
from app.utils.text_utils import detect_language, normalize_text

logger = get_logger(__name__)

# Sanskrit shloka boundary (double danda) and Hindi sentence boundary
_SHLOKA_RE = re.compile(r"॥[^॥]*?॥|।")
_SENTENCE_RE = re.compile(r"(?<=[.!?।॥])\s+")


class ScriptureChunker:
    """Chunk multilingual scripture text preserving verse boundaries."""

    def __init__(self, chunk_size: int = 512, chunk_overlap: int = 64) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self._enc = tiktoken.get_encoding("cl100k_base")

    def _token_len(self, text: str) -> int:
        return len(self._enc.encode(text))

    def _split_into_sentences(self, text: str) -> list[str]:
        """Split at shloka (॥...॥) and sentence boundaries."""
        # First try shloka splits
        parts = re.split(r"(॥)", text)
        sentences: list[str] = []
        buf = ""
        for part in parts:
            buf += part
            if part == "॥":
                s = buf.strip()
                if s:
                    sentences.append(s)
                buf = ""
        if buf.strip():
            sentences.extend(_SENTENCE_RE.split(buf.strip()))
        return [s for s in sentences if s.strip()]

    def chunk_text(self, text: str, metadata: dict[str, Any]) -> list[dict[str, Any]]:
        """
        Chunk text into overlapping windows respecting verse boundaries.

        Returns list of chunk dicts with keys:
            chunk_id, text, metadata, language, chunk_index, char_start, char_end
        """
        text = normalize_text(text)
        sentences = self._split_into_sentences(text)

        chunks: list[dict[str, Any]] = []
        current_sentences: list[str] = []
        current_tokens = 0
        char_pos = 0
        chunk_index = 0

        for sentence in sentences:
            s_tokens = self._token_len(sentence)

            # If single sentence exceeds chunk_size, hard-split by tokens
            if s_tokens > self.chunk_size:
                if current_sentences:
                    chunks.append(
                        self._make_chunk(
                            current_sentences, metadata, chunk_index, char_pos
                        )
                    )
                    char_pos += sum(len(s) for s in current_sentences)
                    chunk_index += 1
                    # Keep overlap sentences
                    overlap = self._get_overlap_sentences(current_sentences)
                    current_sentences = overlap
                    current_tokens = sum(self._token_len(s) for s in overlap)

                # Hard split the long sentence
                tokens = self._enc.encode(sentence)
                for i in range(0, len(tokens), self.chunk_size - self.chunk_overlap):
                    window = tokens[i : i + self.chunk_size]
                    chunk_text = self._enc.decode(window)
                    chunks.append(
                        self._make_chunk(
                            [chunk_text], metadata, chunk_index, char_pos
                        )
                    )
                    char_pos += len(chunk_text)
                    chunk_index += 1
                current_sentences = []
                current_tokens = 0
                continue

            if current_tokens + s_tokens > self.chunk_size and current_sentences:
                chunks.append(
                    self._make_chunk(current_sentences, metadata, chunk_index, char_pos)
                )
                char_pos += sum(len(s) for s in current_sentences)
                chunk_index += 1
                overlap = self._get_overlap_sentences(current_sentences)
                current_sentences = overlap
                current_tokens = sum(self._token_len(s) for s in overlap)

            current_sentences.append(sentence)
            current_tokens += s_tokens

        if current_sentences:
            chunks.append(
                self._make_chunk(current_sentences, metadata, chunk_index, char_pos)
            )

        logger.info(
            "text_chunked",
            total_chunks=len(chunks),
            doc_title=metadata.get("title", "unknown"),
        )
        return chunks

    def _get_overlap_sentences(self, sentences: list[str]) -> list[str]:
        """Return trailing sentences that fit within chunk_overlap tokens."""
        overlap: list[str] = []
        tokens = 0
        for s in reversed(sentences):
            t = self._token_len(s)
            if tokens + t > self.chunk_overlap:
                break
            overlap.insert(0, s)
            tokens += t
        return overlap

    def _make_chunk(
        self,
        sentences: list[str],
        metadata: dict[str, Any],
        index: int,
        char_start: int,
    ) -> dict[str, Any]:
        text = " ".join(sentences)
        return {
            "chunk_id": str(uuid.uuid4()),
            "text": text,
            "metadata": metadata,
            "language": detect_language(text),
            "chunk_index": index,
            "char_start": char_start,
            "char_end": char_start + len(text),
        }
