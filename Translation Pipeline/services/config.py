"""
Configuration dataclass for the translation pipeline.
"""

from dataclasses import dataclass, field
from typing import List


@dataclass
class PipelineConfig:
    """All tuneable knobs in one place."""

    input_folder: str = "input_files"
    output_folder: str = "translated_corpus"

    model: str = "gpt-4.1-mini"
    # --- GEMINI PIVOT (commented out) ---
    # model: str = "gemini-2.5-flash"
    api_key: str = ""
    # --- GEMINI PIVOT (commented out) ---
    # When pivoting, server.py reads GEMINI_API_KEY (see server.py upload handler)
    # and passes it here. The field name stays `api_key` to avoid touching call sites.
    max_retries: int = 3
    retry_delay: float = 2.0
    request_timeout: int = 120

    languages: List[str] = field(default_factory=lambda: ["english", "hindi", "sanskrit"])

    chunk_size: int = 8000
    chunk_overlap: int = 100

    ocr_preprocess: bool = True
    ocr_dpi: int = 300

    max_concurrent_translations: int = 5

    log_level: str = "INFO"
    log_file: str = "pipeline.log"

    # Google Drive backup
    gdrive_enabled: bool = False
    gdrive_credentials: str = ""  # Path to service account JSON
    gdrive_folder_id: str = ""    # Folder ID to upload to
