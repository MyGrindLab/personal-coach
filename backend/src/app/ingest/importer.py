"""Import an uploaded activity file (`.fit/.gpx/.tcx/.csv/.zip`) into `activities`.

Parsing runs in a thread (CPU-bound); DB writes stay on the event loop. HR samples
are reduced to zone seconds inside the thread so a large Garmin export never holds
every record in memory. The caller deletes the raw file (design H5).
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ActivitySource, User
from app.ingest.activities import (
    ParsedActivity,
    hr_zones_for,
    store_activity,
    user_zone,
    zone_seconds,
)
from app.ingest.csv_ import parse_csv
from app.ingest.errors import IngestError, UnsupportedFile
from app.ingest.fit import parse_fit
from app.ingest.gpx import parse_gpx
from app.ingest.tcx import parse_tcx
from app.ingest.zip_ import ZipLimits, iter_activity_files
from app.logging import get_logger

log = get_logger(__name__)

ACTIVITY_FILE_EXTENSIONS = frozenset({".fit", ".gpx", ".tcx", ".csv", ".zip"})
_PARSERS: dict[str, Callable[[bytes], ParsedActivity]] = {
    ".fit": parse_fit,
    ".gpx": parse_gpx,
    ".tcx": parse_tcx,
}


@dataclass
class ImportResult:
    created_ids: list[int] = field(default_factory=list)
    duplicates: int = 0
    failed: int = 0

    @property
    def created(self) -> int:
        return len(self.created_ids)


def extension(filename: str) -> str:
    return PurePosixPath(filename.lower()).suffix


def _finish(parsed: ParsedActivity, sha: str | None, zones: list[dict[str, Any]] | None) -> None:
    parsed.file_sha256 = sha
    if parsed.hr_zone_s is None and parsed.hr_samples:
        parsed.hr_zone_s = zone_seconds(parsed.hr_samples, zones)
    parsed.hr_samples = []


def _parse_single(
    data: bytes, ext: str, zones: list[dict[str, Any]] | None
) -> list[ParsedActivity]:
    parsed = _PARSERS[ext](data)
    _finish(parsed, hashlib.sha256(data).hexdigest(), zones)
    return [parsed]


def _parse_zip(
    path: Path, zones: list[dict[str, Any]] | None, limits: ZipLimits
) -> tuple[list[ParsedActivity], int]:
    out: list[ParsedActivity] = []
    failed = 0
    skipped: list[str] = []
    with path.open("rb") as handle:
        for member in iter_activity_files(handle, limits, skipped=skipped):
            try:
                out.extend(_parse_single(member.data, extension(member.name), zones))
            except IngestError:
                failed += 1
    return out, failed + len(skipped)


async def import_activity_file(
    session: AsyncSession,
    user: User,
    path: Path,
    filename: str,
    *,
    max_bytes: int,
    zip_limits: ZipLimits | None = None,
) -> ImportResult:
    """Parse `path` (original name `filename`) and store new activities for `user`.

    Raises `IngestError` for an unsupported/corrupt/unsafe file (not retryable).
    """
    ext = extension(filename)
    if ext not in ACTIVITY_FILE_EXTENSIONS:
        raise UnsupportedFile(f"unsupported activity file type {ext or '(none)'}")
    try:
        size = (await asyncio.to_thread(path.stat)).st_size
    except FileNotFoundError:
        raise IngestError("uploaded file is missing") from None
    if size > max_bytes:
        raise IngestError("file is too large")

    zones = await hr_zones_for(session, user.id)
    failed = 0
    if ext == ".zip":
        parsed, failed = await asyncio.to_thread(_parse_zip, path, zones, zip_limits or ZipLimits())
    else:
        data = await asyncio.to_thread(path.read_bytes)
        if ext == ".csv":
            parsed = await asyncio.to_thread(parse_csv, data, user_zone(user))
        else:
            parsed = await asyncio.to_thread(_parse_single, data, ext, zones)

    result = ImportResult(failed=failed)
    for item in parsed:
        stored = await store_activity(session, user, ActivitySource.UPLOAD, item)
        if stored.created:
            result.created_ids.append(stored.activity.id)
        else:
            result.duplicates += 1
    log.info(
        "ingest.imported",
        user_id=user.id,
        ext=ext,
        created=result.created,
        duplicates=result.duplicates,
        failed=result.failed,
    )
    return result
