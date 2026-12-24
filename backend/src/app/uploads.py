"""Upload file types shared by the API (`POST /uploads`) and the bot (files sent in chat).

Both enqueue the same jobs with the same payload shape (see `jobs/garmin_jobs.py` and
`coach/jobs.py`): `{"path", "filename", "mime", "size_bytes", "sha256", "source"}`.
"""

from __future__ import annotations

import re
from pathlib import PurePath
from typing import Literal

ACTIVITY_EXTENSIONS = frozenset({".fit", ".gpx", ".tcx", ".csv", ".zip"})
DOCUMENT_EXTENSIONS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".txt"})
MIME_BY_EXTENSION = {
    ".fit": "application/vnd.ant.fit",
    ".gpx": "application/gpx+xml",
    ".tcx": "application/vnd.garmin.tcx+xml",
    ".csv": "text/csv",
    ".zip": "application/zip",
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".txt": "text/plain",
}
_FILENAME_MAX_LEN = 255
_UNSAFE_CHARS = re.compile(r"[\x00-\x1f\x7f/\\]")

UploadKindName = Literal["activity_import", "document"]


def upload_kind(extension: str) -> UploadKindName | None:
    if extension in ACTIVITY_EXTENSIONS:
        return "activity_import"
    if extension in DOCUMENT_EXTENSIONS:
        return "document"
    return None


def safe_filename(raw: str) -> str:
    """Basename only, no control characters or separators, at most 255 chars."""
    name = PurePath(raw.replace("\\", "/")).name
    name = _UNSAFE_CHARS.sub("_", name).strip() or "upload"
    if len(name) > _FILENAME_MAX_LEN:
        stem, dot, ext = name.rpartition(".")
        keep = _FILENAME_MAX_LEN - len(ext) - 1
        name = f"{stem[:keep]}.{ext}" if dot and keep > 0 else name[:_FILENAME_MAX_LEN]
    return name


def extension_of(filename: str) -> str:
    return PurePath(filename).suffix.lower()
