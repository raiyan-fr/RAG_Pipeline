"""
Text processing: cleaning, language detection, and chunking.
"""

import re
from typing import List, Optional, Tuple


try:
    import langdetect
    LANGDETECT_AVAILABLE = True
except ImportError:
    LANGDETECT_AVAILABLE = False


class TextProcessor:
    """Clean, detect language, and chunk text."""

    def __init__(self, config, logger):
        self.config = config
        self.log = logger

    def clean(self, text: str) -> str:
        """Remove junk whitespace, page numbers, headers/footers."""
        lines = text.splitlines()
        cleaned = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if re.match(r"^\d+$", line):
                continue
            if len(line) < 3 and not any(c.isalpha() for c in line):
                continue
            cleaned.append(line)
        return "\n".join(cleaned)

    def detect_language(self, text: str) -> str:
        """Detect source language of the text."""
        if not LANGDETECT_AVAILABLE:
            return "unknown"
        try:
            return langdetect.detect(text[:2000])
        except Exception:
            return "unknown"

    def detect_source_verse_range(self, text: str) -> Tuple[Optional[int], Optional[int]]:
        """Scan for verse labels, return (first_verse, last_verse)."""
        verse_label_re = re.compile(
            r"(?:^|\n)\s*(\d+)(?:[a-z])?(?:\s*[-–—]\s*(\d+)(?:[a-z])?)?\s*[.\-]\s",
            re.MULTILINE,
        )
        first, last = None, 0
        for m in verse_label_re.finditer(text):
            n1 = int(m.group(1))
            n2 = int(m.group(2)) if m.group(2) else n1
            if first is None:
                first = n1
            if n2 > last:
                last = n2
        return (first, last if last > 0 else None)

    def chunk(self, text: str) -> List[str]:
        """Split text into overlapping chunks for API calls."""
        if len(text) <= self.config.chunk_size:
            return [text]

        chunks = []
        start = 0
        while start < len(text):
            end = start + self.config.chunk_size

            if end < len(text):
                search_start = start + self.config.chunk_size // 2

                complete_verse_end = -1
                for m in re.finditer(r'॥[^॥]*॥', text[search_start:end]):
                    complete_verse_end = search_start + m.end()
                if complete_verse_end > search_start:
                    end = complete_verse_end
                else:
                    speaker_break_re = re.compile(
                        r"(?:[A-ZĀĪŪṚṜḶḸṆṬḌṢŚṄÑṂḤ][A-Za-zāīūṛṝḷḹṅñṭḍṇśṣḥṃ]+\s+said:"
                        r"|[\u0900-\u097F]+\s+उवाच"
                        r"|उवाच\s*[—:\-])\s*\n",
                    )
                    speaker_match = None
                    for m in speaker_break_re.finditer(text[search_start:end]):
                        speaker_match = m
                    if speaker_match:
                        end = search_start + speaker_match.start()
                    else:
                        for delim in ["\n\n", "॥", "।।", "।", "||", ".", "\n"]:
                            pos = text.rfind(delim, search_start, end)
                            if pos != -1:
                                end = pos + len(delim)
                                break

            chunk_text = text[start:end].strip()
            if chunk_text:
                chunks.append(chunk_text)

            start = end - self.config.chunk_overlap
            if start <= (end - self.config.chunk_size):
                start = end

        return chunks

    def estimate_tokens(self, text: str) -> int:
        """Rough token estimate."""
        ascii_chars = sum(1 for c in text if ord(c) < 128)
        non_ascii = len(text) - ascii_chars
        return int(ascii_chars / 4 + non_ascii / 2.5)
