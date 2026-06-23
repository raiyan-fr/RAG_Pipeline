"""
Text extraction services for PDFs, images, and documents.
"""

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

try:
    from PIL import Image, ImageFilter, ImageEnhance
    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False

try:
    import pytesseract
    TESSERACT_AVAILABLE = True
except ImportError:
    TESSERACT_AVAILABLE = False

try:
    from pdfminer.high_level import extract_text as pdfminer_extract
    PDFMINER_AVAILABLE = True
except ImportError:
    PDFMINER_AVAILABLE = False


class TextExtractor:
    """Handles all file-type extractions with robust OCR fallback."""

    CHAPTER_PATTERNS = [
        r"\bchapter\s+\d+",
        r"\badhyaya\s+\d+",
        r"\badhyay\s+\d+",
        r"\bsarga\s+\d+",
        r"\bkanda\s+\d+",
        r"\bparva\s+\d+",
        r"अध्याय\s*\d+",
        r"अध्यायः?\s*\d+",
        r"अथ\S*ऽध्यायः",
        r"अथ\s+\S+ऽध्यायः",
        r"अथ\s+\S+\s*अध्यायः",
        r"─{5,}",
        r"={5,}",
    ]

    SANSKRIT_ORDINALS = {
        "प्रथम": 1, "द्वितीय": 2, "तृतीय": 3, "चतुर्थ": 4,
        "पञ्चम": 5, "षष्ठ": 6, "सप्तम": 7, "अष्टम": 8,
        "नवम": 9, "दशम": 10, "एकादश": 11, "द्वादश": 12,
        "त्रयोदश": 13, "चतुर्दश": 14, "पञ्चदश": 15,
        "षोडश": 16, "सप्तदश": 17, "अष्टादश": 18,
        "ाष्टादश": 18,
    }

    def __init__(self, config, logger):
        self.config = config
        self.log = logger
        # Catches both opening (अथ...) and closing (इति...) colophons that use
        # Sanskrit word-ordinals instead of digits, e.g. "इति ... षष्ठोऽध्यायः"
        ordinal_colophon = r"(?:" + "|".join(self.SANSKRIT_ORDINALS) + r")\S{0,3}ध्यायः"
        patterns = self.CHAPTER_PATTERNS + [ordinal_colophon]
        self._chapter_regex = re.compile(
            "|".join(patterns), re.MULTILINE | re.IGNORECASE
        )

    def extract(self, file_path: Path) -> str:
        """Main entry point for text extraction."""
        ext = file_path.suffix.lower()
        file_size_mb = file_path.stat().st_size / (1024 * 1024)
        self.log.info(f"Extracting: {file_path.name} ({ext}, {file_size_mb:.1f}MB)")

        try:
            if ext == ".pdf":
                return self._extract_pdf(file_path)
            elif ext in (".png", ".jpg", ".jpeg", ".tiff", ".bmp", ".webp"):
                return self._extract_image(file_path)
            elif ext in (".txt", ".md", ".rst"):
                return self._read_text_file(file_path)
            elif ext == ".docx":
                return self._extract_docx(file_path)
            else:
                self.log.warning(f"Unsupported: {ext}")
                return ""
        except Exception as e:
            self.log.error(f"Extraction failed: {e}")
            return ""

    def _read_text_file(self, path: Path) -> str:
        """Read text files with encoding detection."""
        for encoding in ["utf-8-sig", "utf-8", "utf-16", "latin-1", "cp1252"]:
            try:
                text = path.read_text(encoding=encoding)
                if text and len(text.strip()) > 0:
                    return text
            except (UnicodeDecodeError, UnicodeError):
                continue
        return path.read_text(encoding="utf-8", errors="replace")

    def _extract_docx(self, path: Path) -> str:
        """Extract text from .docx files."""
        try:
            text_parts = []
            with zipfile.ZipFile(str(path)) as z:
                if "word/document.xml" in z.namelist():
                    xml_content = z.read("word/document.xml")
                    root = ET.fromstring(xml_content)
                    for elem in root.iter():
                        if elem.tag.endswith("}t") and elem.text:
                            text_parts.append(elem.text)
                        elif elem.tag.endswith("}br") or elem.tag.endswith("}p"):
                            text_parts.append("\n")
            return "".join(text_parts)
        except Exception as e:
            self.log.error(f"DOCX failed: {e}")
            return ""

    def _extract_pdf(self, path: Path) -> str:
        """Smart PDF extraction with OCR fallback."""
        if not PDFMINER_AVAILABLE:
            self.log.error("pdfminer not installed")
            return ""

        text = pdfminer_extract(str(path))
        stripped = text.strip()

        needs_ocr = False
        reason = ""

        if len(stripped) < 50:
            needs_ocr = True
            reason = "too little text"
        elif not self._is_readable_text(stripped, path.name):
            needs_ocr = True
            reason = "garbled font encoding"

        if needs_ocr:
            self.log.info(f"PDF needs OCR: {reason}")
            if PIL_AVAILABLE and TESSERACT_AVAILABLE:
                ocr_text = self._ocr_pdf_with_progress(path)
                if ocr_text and len(ocr_text.strip()) > 50:
                    return self._post_process_ocr(ocr_text)

        return text

    def _is_readable_text(self, text: str, filename: str = "") -> bool:
        """Detect if text is readable or garbled."""
        sample = text[:2000]
        if not sample:
            return False

        devanagari = sum(1 for c in sample if '\u0900' <= c <= '\u097F')
        other_indic = sum(1 for c in sample if (
            '\u0980' <= c <= '\u09FF' or '\u0B80' <= c <= '\u0BFF' or
            '\u0C00' <= c <= '\u0C7F' or '\u0C80' <= c <= '\u0CFF' or
            '\u0D00' <= c <= '\u0D7F'
        ))
        latin_alpha = sum(1 for c in sample if c.isascii() and c.isalpha())
        total_alpha = devanagari + other_indic + latin_alpha

        if total_alpha == 0:
            return False

        if (devanagari + other_indic) / total_alpha > 0.2:
            return True

        scripture_indicators = {
            "hanuman", "chalisa", "gita", "bhagavad", "ramayana", "ramayan",
            "mahabharata", "mahabharat", "purana", "puran", "stotra", "stotram",
            "sahashranama", "sahasranama", "atharvashirsha", "tandava",
            "krishna", "shiva", "vishnu", "ganesh", "ganesha", "durga",
            "lakshmi", "saraswati", "ram", "rama", "devi", "shakti",
            "vedas", "veda", "upanishad", "sutra", "sundarkand", "kanda",
            "aarti", "bhajan", "mantra", "shloka",
        }
        fname_lower = filename.lower()
        has_scripture_name = any(ind in fname_lower for ind in scripture_indicators)

        if has_scripture_name and devanagari == 0 and other_indic == 0:
            return False

        if latin_alpha > 0:
            special_latin = sum(1 for c in sample if 127 < ord(c) < 256)
            uppercase_mid = 0
            words = sample.split()
            for word in words:
                for i, ch in enumerate(word):
                    if i > 0 and ch.isupper() and ch.isascii():
                        uppercase_mid += 1
            garble_score = (special_latin + uppercase_mid) / max(latin_alpha, 1)

            short_words = sum(1 for w in words if len(w) <= 2 and w.lower() not in {
                "a", "i", "an", "am", "as", "at", "be", "by", "do", "go",
                "he", "if", "in", "is", "it", "me", "my", "no", "of", "on",
                "or", "so", "to", "up", "us", "we", "।", "॥"
            })
            short_ratio = short_words / max(len(words), 1)

            if garble_score > 0.10 or short_ratio > 0.30:
                return False

        return True

    def _ocr_pdf_with_progress(self, path: Path) -> str:
        """OCR a PDF with page-by-page progress."""
        try:
            import pdf2image
        except ImportError:
            self.log.warning("pdf2image not installed")
            return ""

        file_size_mb = path.stat().st_size / (1024 * 1024)
        dpi = self.config.ocr_dpi
        if file_size_mb > 20:
            dpi = min(dpi, 200)

        try:
            page_count = pdf2image.pdfinfo_from_path(str(path))["Pages"]
            self.log.info(f"PDF has {page_count} pages")
        except Exception:
            page_count = None

        pages = []
        page_num = 0

        try:
            if page_count and page_count > 20:
                batch_size = 10
                for start_page in range(1, (page_count or 1) + 1, batch_size):
                    end_page = min(start_page + batch_size - 1, page_count)
                    images = pdf2image.convert_from_path(str(path), dpi=dpi, first_page=start_page, last_page=end_page)
                    for img in images:
                        page_num += 1
                        if self.config.ocr_preprocess:
                            img = self._preprocess_image(img)
                        page_text = pytesseract.image_to_string(img, lang="hin+san+eng")
                        pages.append(page_text)
                        if page_num % 5 == 0 or page_num == page_count:
                            self.log.info(f"  OCR: {page_num}/{page_count} ({page_num*100//page_count}%)")
                        del img
            else:
                images = pdf2image.convert_from_path(str(path), dpi=dpi)
                for i, img in enumerate(images):
                    page_num = i + 1
                    if self.config.ocr_preprocess:
                        img = self._preprocess_image(img)
                    page_text = pytesseract.image_to_string(img, lang="hin+san+eng")
                    pages.append(page_text)
        except Exception as e:
            self.log.error(f"OCR failed at page {page_num}: {e}")

        if pages:
            self.log.info(f"OCR complete: {len(pages)} pages, {sum(len(p) for p in pages)} chars")
        return "\n\n".join(pages)

    def _extract_image(self, path: Path) -> str:
        """Extract text from image using OCR."""
        if not PIL_AVAILABLE or not TESSERACT_AVAILABLE:
            self.log.error("PIL/pytesseract not available")
            return ""

        img = Image.open(path)
        if self.config.ocr_preprocess:
            img = self._preprocess_image(img)

        text = pytesseract.image_to_string(img, lang="hin+san+eng")
        return self._post_process_ocr(text)

    # Sparse pages (TOC/index entries, dotted leaders, mostly-blank pages) make
    # Tesseract's OSD guess near-randomly — observed confidence ~0.5-1.9 on wrong
    # guesses vs. 5+ on real rotated pages. Below this, treat the page as upright.
    MIN_ORIENTATION_CONFIDENCE = 3.0

    def _correct_orientation(self, img: Image.Image) -> Image.Image:
        """Detect and fix sideways/upside-down scans via Tesseract OSD."""
        try:
            osd = pytesseract.image_to_osd(img)
            rotate_match = re.search(r"Rotate:\s*(\d+)", osd)
            conf_match = re.search(r"Orientation confidence:\s*([\d.]+)", osd)
            confidence = float(conf_match.group(1)) if conf_match else 0.0
            if rotate_match:
                rotate_deg = int(rotate_match.group(1))
                if rotate_deg != 0 and confidence >= self.MIN_ORIENTATION_CONFIDENCE:
                    self.log.info(f"  Correcting page rotation: {rotate_deg}° (confidence {confidence:.2f})")
                    img = img.rotate(-rotate_deg, expand=True)
                elif rotate_deg != 0:
                    self.log.info(
                        f"  Ignoring low-confidence rotation guess: {rotate_deg}° "
                        f"(confidence {confidence:.2f} < {self.MIN_ORIENTATION_CONFIDENCE})"
                    )
        except Exception as e:
            self.log.warning(f"  Orientation detection skipped: {e}")
        return img

    def _preprocess_image(self, img: Image.Image) -> Image.Image:
        """Enhance image quality before OCR."""
        img = self._correct_orientation(img)
        img = img.convert("L")
        w, h = img.size
        if w < 1500 or h < 1500:
            scale = max(1500 / w, 1500 / h)
            img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)

        enhancer = ImageEnhance.Contrast(img)
        img = enhancer.enhance(2.0)
        img = img.filter(ImageFilter.SHARPEN)

        try:
            import numpy as np
            arr = np.array(img)
            if arr.std() < 40:
                threshold = arr.mean()
                img = Image.fromarray((arr > threshold).astype(np.uint8) * 255)
        except ImportError:
            pass

        return img

    def _post_process_ocr(self, text: str) -> str:
        """Clean up common OCR errors."""
        lines = text.splitlines()
        cleaned = []
        seen_lines = {}

        for line in lines:
            stripped = line.strip()
            if not stripped:
                if cleaned and cleaned[-1] != "":
                    cleaned.append("")
                continue
            if len(stripped) <= 2 and not any(c.isalpha() for c in stripped):
                continue
            if re.match(r'^\d{1,4}$', stripped):
                continue
            if re.match(r'^[_\-=~\.]{3,}$', stripped):
                continue

            if stripped in seen_lines:
                seen_lines[stripped] += 1
                if seen_lines[stripped] >= 3:
                    continue
            else:
                seen_lines[stripped] = 1

            cleaned.append(stripped)

        result = "\n".join(cleaned)
        result = re.sub(r'\n{3,}', '\n\n', result)
        return result.strip()

    def split_chapters(self, text: str, filename: str = ""):
        """Split text into chapters."""
        splits = list(self._chapter_regex.finditer(text))

        if not splits:
            self.log.info(f"No chapters in {filename}")
            return [{"index": 1, "title": "Full Text", "content": text}]

        chapters = []
        for i, match in enumerate(splits):
            start = 0 if i == 0 else match.start()
            end = splits[i + 1].start() if i + 1 < len(splits) else len(text)
            raw_title = match.group().strip()
            content = text[start:end].strip()

            ch_num = i + 1
            digit_match = re.search(r'\d+', raw_title)
            if digit_match:
                ch_num = int(digit_match.group())
            else:
                for ordinal, num in self.SANSKRIT_ORDINALS.items():
                    if ordinal in raw_title:
                        ch_num = num
                        break

            yoga_match = re.search(r'[।\.]\s*(\S+योगः?)', content[:200])
            if yoga_match:
                title = f"Chapter {ch_num} - {yoga_match.group(1)}"
            else:
                title = f"Chapter {ch_num}"

            chapters.append({"index": ch_num, "title": title, "content": content})

        self.log.info(f"Split into {len(chapters)} chapters from {filename}")
        return chapters
