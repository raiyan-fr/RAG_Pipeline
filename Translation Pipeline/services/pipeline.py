"""
Main pipeline: orchestrates extraction, processing, and translation.
"""

import hashlib
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path
from typing import List, Dict

from .config import PipelineConfig
from .extractor import TextExtractor
from .processor import TextProcessor
from .translator import TranslationEngine
from .gdrive import GoogleDriveUploader


class OutputStorage:
    """Saves translated files in correct folder structure."""

    def __init__(self, config, logger):
        self.config = config
        self.log = logger
        self.base = Path(config.output_folder)
        self.base.mkdir(parents=True, exist_ok=True)

    def _chapter_dir(self, god: str, book: str, chapter_idx: int) -> Path:
        god_safe = god.lower().replace("-", "_")
        book_safe = book.lower().replace("-", "_")
        d = self.base / god_safe / book_safe / f"chapter_{chapter_idx:02d}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def chunk_path(self, god: str, book: str, chapter_idx: int,
                   lang: str, chunk_idx: int) -> Path:
        return self._chapter_dir(god, book, chapter_idx) / f"{lang}.part_{chunk_idx:02d}.txt"

    def save_chunk(self, god: str, book: str, chapter_idx: int,
                   lang: str, chunk_idx: int, text: str) -> Path:
        path = self.chunk_path(god, book, chapter_idx, lang, chunk_idx)
        path.write_text(text, encoding="utf-8")
        return path

    def load_chunk(self, god: str, book: str, chapter_idx: int,
                   lang: str, chunk_idx: int) -> str | None:
        path = self.chunk_path(god, book, chapter_idx, lang, chunk_idx)
        if path.exists():
            return path.read_text(encoding="utf-8")
        return None

    def clear_chunks(self, god: str, book: str, chapter_idx: int, lang: str) -> None:
        chapter_dir = self._chapter_dir(god, book, chapter_idx)
        for p in chapter_dir.glob(f"{lang}.part_*.txt"):
            p.unlink()

    def save_chapter(self, god: str, book: str, chapter_idx: int,
                     lang: str, text: str) -> Path:
        """Save: translated_corpus/god/book/chapter_XX/lang.txt"""
        god_safe = god.lower().replace("-", "_")
        book_safe = book.lower().replace("-", "_")

        chapter_dir = self._chapter_dir(god, book, chapter_idx)

        filepath = chapter_dir / f"{lang}.txt"
        filepath.write_text(text, encoding="utf-8")
        self.log.info(f"    Saved: {god_safe}/{book_safe}/chapter_{chapter_idx:02d}/{lang}.txt")
        return filepath

    def save_flat(self, god: str, book: str, lang: str, full_text: str) -> Path:
        """Save combined: translated_corpus/god_book_lang.txt"""
        god_safe = god.lower().replace("-", "_")
        book_safe = book.lower().replace("-", "_")

        filename = f"{god_safe}_{book_safe}_{lang}.txt"
        filepath = self.base / filename
        filepath.write_text(full_text, encoding="utf-8")
        self.log.info(f"  Saved flat: {filename} ({len(full_text)} chars)")
        return filepath

    def save_metadata(self, god: str, book: str, translations: Dict,
                      source_file: str, source_lang: str,
                      chapters_count: int, processing_time: float) -> Path:
        """Save metadata JSON for RAG indexing."""
        god_safe = god.lower().replace("-", "_")
        book_safe = book.lower().replace("-", "_")

        meta = {
            "god": god_safe,
            "book": book_safe,
            "source_file": source_file,
            "source_language": source_lang,
            "chapters_count": chapters_count,
            "translated_languages": list(translations.keys()),
            "files": {},
            "processing_time_seconds": round(processing_time, 2),
            "created_at": datetime.utcnow().isoformat(),
            "pipeline_version": "2.0",
            "model": self.config.model,
            "structure": {
                "flat": f"{god_safe}_{book_safe}_english.txt",
                "chapter_wise": f"{god_safe}/{book_safe}/chapter_XX/",
            }
        }

        for lang, text in translations.items():
            filename = f"{god_safe}_{book_safe}_{lang}.txt"
            meta["files"][lang] = {
                "filename": filename,
                "char_count": len(text),
                "word_count": len(text.split()),
                "verse_count": self._count_verses(text),
                "checksum": hashlib.md5(text.encode()).hexdigest(),
            }

        meta_filename = f"{god_safe}_{book_safe}_metadata.json"
        meta_path = self.base / meta_filename
        with open(meta_path, "w", encoding="utf-8") as f:
            json.dump(meta, f, indent=2, ensure_ascii=False)

        self.log.info(f"  Saved metadata: {meta_filename}")
        return meta_path

    def _count_verses(self, text: str) -> int:
        """Count verse lines (format: N - ...)"""
        verse_re = re.compile(r"^\s*\d+.*-.*", re.MULTILINE)
        return len(verse_re.findall(text))


class CorpusPipeline:
    """Orchestrates the full translation pipeline."""

    KNOWN_GODS = {
        "krishna", "vishnu", "shiva", "brahma", "hanuman", "rama", "ram",
        "ganesh", "ganesha", "durga", "lakshmi", "saraswati", "kali",
        "surya", "indra", "devi", "shakti", "khatushaam",
    }

    SCRIPTURE_TO_GOD = {
        "gita": "krishna", "bhagavadgita": "krishna", "bhagavad": "krishna",
        "ramayana": "rama", "ramcharitmanas": "rama", "sundarkand": "hanuman",
        "shivpurana": "shiva", "shiv_purana": "shiva",
        "vishnupurana": "vishnu", "vishnu_purana": "vishnu",
        "durgasaptashati": "durga", "devimahatmya": "durga",
        "ganeshatharvasirsha": "ganesh",
    }

    def __init__(self, config: PipelineConfig):
        self.config = config

        logging.basicConfig(
            level=getattr(logging, config.log_level),
            format="%(asctime)s │ %(levelname)-7s │ %(message)s",
            datefmt="%H:%M:%S",
            handlers=[
                logging.FileHandler(config.log_file, encoding="utf-8"),
                logging.StreamHandler()
            ]
        )
        self.log = logging.getLogger("corpus_creator")

        self.extractor = TextExtractor(config, self.log)
        self.processor = TextProcessor(config, self.log)
        self.engine = TranslationEngine(config, self.log)
        self.storage = OutputStorage(config, self.log)

        # Initialize Google Drive uploader if configured
        self.uploader = None
        if getattr(config, 'gdrive_enabled', False):
            try:
                self.uploader = GoogleDriveUploader(config, self.log)
            except Exception as e:
                self.log.warning(f"Google Drive init failed: {e}")

    def _detect_god_book(self, filename: str) -> Dict:
        """Detect god and book from filename. Handles: god_book, god-book, book.chapter"""
        fname_stem = Path(filename).stem.lower()  # e.g., "khatushaam_kaumarika-khanda.66"

        # Extract chapter if present (e.g., "book.66" or "book-66")
        chapter = None
        chapter_match = re.search(r'[._-]?(\d+)$', fname_stem)
        if chapter_match:
            chapter = int(chapter_match.group(1))
            name_without_chapter = re.sub(r'[._-]?\d+$', '', fname_stem)
        else:
            name_without_chapter = fname_stem

        # Split by _ or - to find god and book
        parts = re.split(r'[_-]', name_without_chapter)

        god = "unknown"
        book = name_without_chapter

        # Check if first part is a known god
        if parts and parts[0] in self.KNOWN_GODS:
            god = parts[0]
            # Book is everything after god
            if len(parts) > 1:
                book = "_".join(parts[1:])
            else:
                # Only one part - could be just god name, use full as book
                book = name_without_chapter
        else:
            # No god found at start, use full name as book
            book = name_without_chapter

        # Try scripture to god mapping
        if god == "unknown":
            for scrip, g in self.SCRIPTURE_TO_GOD.items():
                if scrip in name_without_chapter:
                    book = scrip
                    god = g
                    break

        # If still unknown, try first part as potential god
        if god == "unknown" and parts:
            if parts[0] in self.KNOWN_GODS:
                god = parts[0]
                if len(parts) > 1:
                    book = "_".join(parts[1:])

        # Final cleanup - make sure book doesn't start with god again
        if god != "unknown" and book.startswith(god + "_"):
            book = book[len(god) + 1:]

        # If book is empty, use original
        if not book or book == "_":
            book = name_without_chapter

        return {"god": god, "book": book, "chapter": chapter}

    def _count_source_verses(self, text: str) -> int:
        """Count verses in source text by detecting verse labels."""
        # Match patterns like "1.", "1-5.", "63.", "18a."
        verse_pattern = re.compile(
            r"(?:^|\n)\s*(\d+)(?:[a-z])?(?:\s*[-–—]\s*(\d+))?\s*[.\-]\s",
            re.MULTILINE
        )

        verses = set()
        for m in verse_pattern.finditer(text):
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else start
            for v in range(start, end + 1):
                verses.add(v)

        return len(verses) if verses else len(text.split("\n")) // 3

    async def run(self, file_paths: List[Path]) -> List[Dict]:
        """Run full pipeline on all files."""
        results = []
        output_dir = Path(self.config.output_folder)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Group files by detected god/book
        file_groups = {}
        for file_path in file_paths:
            info = self._detect_god_book(file_path.name)

            # Override with filename parsing if needed - be more careful about book name
            if info["god"] == "unknown":
                parts = file_path.stem.replace("-", "_").split("_")
                info["god"] = parts[0] if parts else "unknown"

            if info["book"] == "unknown" or not info["book"]:
                parts = file_path.stem.replace("-", "_").split("_")
                if len(parts) > 1:
                    # Remove first part (god) from book name - don't include it!
                    book_parts = parts[1:]
                    # Also remove trailing chapter number if present
                    if book_parts and book_parts[-1].isdigit():
                        book_parts = book_parts[:-1]
                    info["book"] = "_".join(book_parts) if book_parts else file_path.stem.replace("-", "_")
                else:
                    info["book"] = file_path.stem.replace("-", "_")

            # Make sure book doesn't start with god again
            if info["god"] != "unknown" and info["book"].startswith(info["god"] + "_"):
                info["book"] = info["book"][len(info["god"]) + 1:]

            key = (info["god"], info["book"])
            if key not in file_groups:
                file_groups[key] = []
            file_groups[key].append((file_path, info))

        self.log.info(f"  Detected {len(file_groups)} unique books from {len(file_paths)} files")

        for (god, book), files_info in file_groups.items():
            self.log.info(f"\n{'='*50}\n  PROCESSING BOOK: {god}/{book} ({len(files_info)} files)\n{'='*50}")

            start_time = time.time()

            all_chapters = []
            all_translations = {lang: [] for lang in self.config.languages}

            source_lang = "unknown"

            for file_path, info in files_info:
                self.log.info(f"  Processing: {file_path.name}")

                raw_text = self.extractor.extract(file_path)
                if not raw_text:
                    self.log.error(f"Failed to extract text from {file_path.name}")
                    continue

                cleaned = self.processor.clean(raw_text)
                source_lang = self.processor.detect_language(cleaned)

                chapters = self.extractor.split_chapters(cleaned, file_path.name)
                all_chapters.extend(chapters)

            # Sort chapters by index
            all_chapters.sort(key=lambda x: x["index"])

            file_results = {
                "book": book,
                "god": god,
                "source_lang": source_lang,
                "chapters": [],
            }

            for chapter in all_chapters:
                self.log.info(f"  Chapter {chapter['index']}: {chapter['title']}")
                chapter_result = await self._translate_chapter(
                    chapter, source_lang, god, book
                )
                file_results["chapters"].append(chapter_result)

                # Validate verse counts
                source_text = chapter["content"]
                expected_verses = self._count_source_verses(source_text)

                for lang, text in chapter_result["translations"].items():
                    actual_verses = len(re.findall(r"^\s*\d+\s*-", text, re.MULTILINE))
                    if actual_verses < expected_verses:
                        self.log.warning(
                            f"    ⚠ {lang}: expected ~{expected_verses} verses, got {actual_verses}"
                        )

                    all_translations[lang].append(text)
                    # Save chapter-wise
                    self.storage.save_chapter(god, book, chapter["index"], lang, text)
                    self.storage.clear_chunks(god, book, chapter["index"], lang)

            # Save flat combined files
            for lang, texts in all_translations.items():
                full_text = "\n\n".join(texts)
                self.storage.save_flat(god, book, lang, full_text)

            processing_time = time.time() - start_time
            self.storage.save_metadata(
                god, book,
                {lang: "\n\n".join(texts) for lang, texts in all_translations.items()},
                f"{book} ({len(files_info)} files)", source_lang, len(all_chapters), processing_time
            )

            # Print cost summary
            stats = self.engine.stats
            cost = stats.get("cost_dollars", 0)
            self.log.info(
                f"\n  💰 COST SUMMARY for {god}/{book}:\n"
                f"     API Calls: {stats.get('calls', 0)}\n"
                f"     Tokens In: {stats.get('tokens_in', 0):,}\n"
                f"     Tokens Out: {stats.get('tokens_out', 0):,}\n"
                f"     Estimated Cost: ${cost:.4f}\n"
                f"     Processing Time: {processing_time:.1f}s"
            )

            results.append(file_results)

        # Final total cost and Google Drive upload
        total_stats = self.engine.stats
        total_cost = total_stats.get("cost_dollars", 0)

        self.log.info(
            f"\n{'='*50}\n  PIPELINE COMPLETE: {len(results)} books processed\n"
            f"  Total Cost: ${total_cost:.4f}\n{'='*50}"
        )

        # Upload to Google Drive if configured
        if self.uploader:
            self.log.info("  Starting Google Drive backup...")
            output_folder = self.config.output_folder
            subfolder = f"corpus_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            success = self.uploader.upload_folder(output_folder, subfolder)
            if success:
                self.log.info(f"  ✓ Uploaded to Google Drive: {subfolder}")
            else:
                self.log.warning("  ⚠ Google Drive upload failed")

        return results

    async def _translate_chapter(self, chapter: Dict, source_lang: str,
                                  god: str, book: str) -> Dict:
        """Translate a single chapter to all target languages with proper verse tracking."""
        text = chapter["content"]
        chunks = self.processor.chunk(text)

        translations = {}

        for target_lang in self.config.languages:
            self.log.info(f"    Translating to {target_lang}...")
            lang_chunks = []

            last_verse_ref = ""

            for i, chunk in enumerate(chunks):
                cached = self.storage.load_chunk(god, book, chapter["index"],
                                                 target_lang, i)
                if cached is not None:
                    self.log.info(
                        f"    ↻ {target_lang} chunk {i+1}/{len(chunks)}: resumed from disk"
                    )
                    translated = cached
                else:
                    translated = await self.engine.translate(
                        chunk, target_lang, source_lang,
                        chunk_idx=i, total_chunks=len(chunks),
                        last_verse_ref=last_verse_ref,
                        chapter_num=chapter["index"]
                    )

                    if not translated or "[TRANSLATION_FAILED" in translated:
                        self.log.warning(f"    ⚠ Chunk {i+1} failed for {target_lang}")
                    else:
                        self.storage.save_chunk(god, book, chapter["index"],
                                                target_lang, i, translated)

                lang_chunks.append(translated)

                # Track last verse number for continuation
                if translated:
                    lines = translated.split("\n")
                    for line in reversed(lines):
                        line = line.strip()
                        if not line or "-" not in line:
                            continue
                        # Try to extract verse number
                        try:
                            num_part = line.split("-")[0].strip().replace(" ", "")
                            if num_part.isdigit():
                                last_verse_ref = num_part
                                break
                            # Try chapter-verse format like "66-5"
                            if "-" in num_part:
                                parts = num_part.split("-")
                                if parts[1].isdigit():
                                    last_verse_ref = num_part
                                    break
                        except Exception:
                            continue

            full_translation = "\n\n".join(lang_chunks)

            # Log verse count for debugging
            verse_count = len(re.findall(r"^\s*\d+\s*-", full_translation, re.MULTILINE))
            self.log.info(f"    {target_lang}: {verse_count} verses translated")

            translations[target_lang] = full_translation

        return {
            "index": chapter["index"],
            "title": chapter["title"],
            "translations": translations
        }
