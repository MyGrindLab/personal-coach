"""ZIP archives, incl. nested zips and the full Garmin account export.

Yields `.fit/.gpx/.tcx` members as bytes. Zip-bomb guard (design 7): at most
5000 entries and 2 GB uncompressed across all nesting levels, a per-entry size
cap, a compression-ratio cap, and a nesting-depth cap. Sizes are enforced on the
bytes actually decompressed, not only on the (forgeable) header values.
"""

from __future__ import annotations

import tempfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import IO

from app.ingest.errors import ArchiveLimitExceeded, IngestError

ACTIVITY_EXTENSIONS = frozenset({".fit", ".gpx", ".tcx"})
_CHUNK = 1024 * 1024
# Encrypted member, unsupported compression, or corrupt data: skip that member.
_MEMBER_ERRORS = (RuntimeError, NotImplementedError, zipfile.BadZipFile, EOFError, OSError)


@dataclass(frozen=True, slots=True)
class ZipLimits:
    max_entries: int = 5000
    max_total_bytes: int = 2 * 1024**3
    max_entry_bytes: int = 512 * 1024**2
    max_ratio: float = 100.0
    ratio_min_bytes: int = 1024 * 1024  # tiny members may compress extremely well
    max_depth: int = 3


@dataclass
class _Budget:
    limits: ZipLimits
    entries: int = 0
    total_bytes: int = 0
    skipped: list[str] = field(default_factory=list)

    def add_entry(self) -> None:
        self.entries += 1
        if self.entries > self.limits.max_entries:
            raise ArchiveLimitExceeded(f"archive has more than {self.limits.max_entries} entries")

    def add_bytes(self, count: int) -> None:
        self.total_bytes += count
        if self.total_bytes > self.limits.max_total_bytes:
            raise ArchiveLimitExceeded("archive expands beyond the uncompressed size limit")


@dataclass(frozen=True, slots=True)
class ZipMember:
    name: str
    data: bytes


def _suffix(name: str) -> str:
    return PurePosixPath(name).suffix.lower()


def _ignored(name: str) -> bool:
    path = PurePosixPath(name)
    return name.startswith("__MACOSX/") or path.name.startswith("._") or not path.name


def _check_header(info: zipfile.ZipInfo, limits: ZipLimits) -> None:
    if info.file_size > limits.max_entry_bytes:
        raise ArchiveLimitExceeded("an archive member exceeds the per-file size limit")
    if info.file_size >= limits.ratio_min_bytes and info.file_size > limits.max_ratio * max(
        info.compress_size, 1
    ):
        raise ArchiveLimitExceeded("suspicious compression ratio (zip bomb?)")


def _copy_member(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, budget: _Budget, out: IO[bytes]
) -> None:
    """Decompress `info` into `out`, enforcing limits on the real byte count."""
    limits = budget.limits
    written = 0
    with archive.open(info) as member:
        while chunk := member.read(_CHUNK):
            written += len(chunk)
            budget.add_bytes(len(chunk))
            if written > limits.max_entry_bytes or written > info.file_size:
                raise ArchiveLimitExceeded("an archive member is larger than declared")
            if written >= limits.ratio_min_bytes and written > limits.max_ratio * max(
                info.compress_size, 1
            ):
                raise ArchiveLimitExceeded("suspicious compression ratio (zip bomb?)")
            out.write(chunk)


def _iter(source: IO[bytes], budget: _Budget, depth: int) -> Iterator[ZipMember]:
    if depth > budget.limits.max_depth:
        raise ArchiveLimitExceeded("archives are nested too deeply")
    try:
        archive = zipfile.ZipFile(source)
    except (zipfile.BadZipFile, ValueError) as exc:
        raise IngestError("corrupt ZIP archive") from exc
    with archive:
        infos = archive.infolist()
        for info in infos:
            budget.add_entry()
            if info.is_dir() or _ignored(info.filename):
                continue
            suffix = _suffix(info.filename)
            if suffix not in ACTIVITY_EXTENSIONS and suffix != ".zip":
                continue
            _check_header(info, budget.limits)
            if suffix == ".zip":
                with tempfile.TemporaryFile() as nested:
                    try:
                        _copy_member(archive, info, budget, nested)
                    except _MEMBER_ERRORS:
                        budget.skipped.append(PurePosixPath(info.filename).name)
                        continue
                    nested.seek(0)
                    try:
                        yield from _iter(nested, budget, depth + 1)
                    except ArchiveLimitExceeded:
                        raise
                    except IngestError:  # corrupt nested zip: skip it, keep the rest
                        budget.skipped.append(PurePosixPath(info.filename).name)
                continue
            try:
                with tempfile.SpooledTemporaryFile(max_size=32 * 1024**2) as buffer:
                    _copy_member(archive, info, budget, buffer)
                    buffer.seek(0)
                    data = buffer.read()
            except _MEMBER_ERRORS:
                budget.skipped.append(PurePosixPath(info.filename).name)
                continue
            yield ZipMember(name=info.filename, data=data)


def iter_activity_files(
    source: IO[bytes], limits: ZipLimits | None = None, *, skipped: list[str] | None = None
) -> Iterator[ZipMember]:
    """Activity files inside `source` (a seekable binary file), recursing into nested zips.

    Raises `ArchiveLimitExceeded` on the zip-bomb guard and `IngestError` on a corrupt
    outer archive. Unreadable members are skipped; their names go into `skipped`.
    """
    budget = _Budget(limits or ZipLimits())
    try:
        yield from _iter(source, budget, depth=0)
    finally:
        if skipped is not None:
            skipped.extend(budget.skipped)
