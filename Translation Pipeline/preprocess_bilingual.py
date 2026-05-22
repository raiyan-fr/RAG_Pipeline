"""
Standalone preprocessing script for bilingual scripture PDFs.

Layout assumption: Sanskrit on LEFT column, Hindi on RIGHT column.
Splits each page image vertically, OCRs each half separately, and
writes two output text files ready to drop into the main pipeline.

Usage:
    python preprocess_bilingual.py <input.pdf> [--split 50] [--dpi 300] [--out-dir .]

Outputs:
    <stem>_sanskrit.txt
    <stem>_hindi.txt

This script does NOT touch the main Translation Pipeline in any way.
"""

import argparse
import sys
from pathlib import Path

try:
    import pdf2image
except ImportError:
    print("ERROR: pdf2image not installed. Run: pip install pdf2image")
    sys.exit(1)

try:
    from PIL import Image, ImageFilter, ImageEnhance
except ImportError:
    print("ERROR: Pillow not installed. Run: pip install Pillow")
    sys.exit(1)

try:
    import pytesseract
except ImportError:
    print("ERROR: pytesseract not installed. Run: pip install pytesseract")
    sys.exit(1)


def preprocess_image(img: Image.Image) -> Image.Image:
    img = img.convert("L")
    w, h = img.size
    if w < 1200 or h < 1200:
        scale = max(1200 / w, 1200 / h)
        img = img.resize((int(w * scale), int(h * scale)), Image.LANCZOS)
    enhancer = ImageEnhance.Contrast(img)
    img = enhancer.enhance(2.0)
    img = img.filter(ImageFilter.SHARPEN)
    return img


def split_and_ocr(img: Image.Image, split_pct: float, preprocess: bool):
    w, h = img.size
    split_x = int(w * split_pct / 100)

    left = img.crop((0, 0, split_x, h))
    right = img.crop((split_x, 0, w, h))

    if preprocess:
        left = preprocess_image(left)
        right = preprocess_image(right)

    # Sanskrit: san+eng covers Devanagari + verse numbers/English labels
    # Hindi:    hin+eng same reason
    left_text = pytesseract.image_to_string(left, lang="san+eng")
    right_text = pytesseract.image_to_string(right, lang="hin+eng")

    return left_text, right_text


def process_pdf(pdf_path: Path, split_pct: float, dpi: int, out_dir: Path, preprocess: bool):
    stem = pdf_path.stem

    sanskrit_out = out_dir / f"{stem}_sanskrit.txt"
    hindi_out = out_dir / f"{stem}_hindi.txt"

    print(f"Converting PDF to images at {dpi} DPI...")
    try:
        page_count_info = pdf2image.pdfinfo_from_path(str(pdf_path))
        total_pages = page_count_info.get("Pages", "?")
    except Exception:
        total_pages = "?"
    print(f"Total pages: {total_pages}")

    sanskrit_pages = []
    hindi_pages = []

    # Process in batches to avoid memory spikes on large PDFs
    batch_size = 10
    page_num = 0

    try:
        if isinstance(total_pages, int) and total_pages > batch_size:
            for start in range(1, total_pages + 1, batch_size):
                end = min(start + batch_size - 1, total_pages)
                images = pdf2image.convert_from_path(
                    str(pdf_path), dpi=dpi, first_page=start, last_page=end
                )
                for img in images:
                    page_num += 1
                    left_text, right_text = split_and_ocr(img, split_pct, preprocess)
                    sanskrit_pages.append(f"--- Page {page_num} ---\n{left_text.strip()}")
                    hindi_pages.append(f"--- Page {page_num} ---\n{right_text.strip()}")
                    del img
                    if page_num % 10 == 0:
                        print(f"  Processed {page_num}/{total_pages} pages...")
        else:
            images = pdf2image.convert_from_path(str(pdf_path), dpi=dpi)
            for img in images:
                page_num += 1
                left_text, right_text = split_and_ocr(img, split_pct, preprocess)
                sanskrit_pages.append(f"--- Page {page_num} ---\n{left_text.strip()}")
                hindi_pages.append(f"--- Page {page_num} ---\n{right_text.strip()}")
                del img
                if page_num % 10 == 0:
                    print(f"  Processed {page_num}/{total_pages} pages...")

    except Exception as e:
        print(f"ERROR at page {page_num}: {e}")
        if not sanskrit_pages:
            sys.exit(1)
        print("Saving partial results...")

    sanskrit_out.write_text("\n\n".join(sanskrit_pages), encoding="utf-8")
    hindi_out.write_text("\n\n".join(hindi_pages), encoding="utf-8")

    print(f"\nDone. {page_num} pages processed.")
    print(f"  Sanskrit → {sanskrit_out}")
    print(f"  Hindi    → {hindi_out}")
    print("\nNext step: upload these two .txt files separately into the Translation Pipeline.")


def main():
    parser = argparse.ArgumentParser(
        description="Split bilingual Sanskrit/Hindi PDF into two separate text files."
    )
    parser.add_argument("pdf", help="Path to the bilingual PDF")
    parser.add_argument(
        "--split", type=float, default=50.0,
        help="Vertical split point as %% of page width (default: 50)"
    )
    parser.add_argument(
        "--dpi", type=int, default=300,
        help="DPI for PDF-to-image conversion (default: 300)"
    )
    parser.add_argument(
        "--out-dir", default=".",
        help="Output directory for the two .txt files (default: current dir)"
    )
    parser.add_argument(
        "--no-preprocess", action="store_true",
        help="Skip image enhancement before OCR (faster but lower quality)"
    )
    args = parser.parse_args()

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(f"ERROR: File not found: {pdf_path}")
        sys.exit(1)
    if pdf_path.suffix.lower() != ".pdf":
        print(f"ERROR: Expected a .pdf file, got: {pdf_path.suffix}")
        sys.exit(1)

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    process_pdf(
        pdf_path=pdf_path,
        split_pct=args.split,
        dpi=args.dpi,
        out_dir=out_dir,
        preprocess=not args.no_preprocess,
    )


if __name__ == "__main__":
    main()
