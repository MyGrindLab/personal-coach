"""`POST /uploads`: stream one multipart `file` part to UPLOAD_DIR, then enqueue a parse job.

The body is parsed incrementally (python-multipart), so a 200 MB Garmin export is
written straight to `UPLOAD_DIR/<user_id>/<uuid><ext>` without being spooled to a
temp file or held in memory. Size (`MAX_UPLOAD_MB`) and extension are checked while
streaming; on any failure the partial file is deleted.

Job payload contract (consumed by `jobs/handlers.py`, both kinds):
`{"path": str, "filename": str, "mime": str, "size_bytes": int, "sha256": str, "source": "upload"}`.
The handler owns the file afterwards and deletes it after parsing (design H5).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Literal

import anyio
from fastapi import Request
from python_multipart.exceptions import ParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import ClientDisconnect

from app.api.errors import ApiError, ErrorCode, validation_error
from app.api.schemas import UploadAccepted
from app.config import get_settings
from app.db.models import JobKind, User
from app.jobs import queue
from app.logging import get_logger

if TYPE_CHECKING:
    from python_multipart.multipart import MultipartCallbacks

log = get_logger(__name__)

FILE_FIELD = "file"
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
# Multipart framing (boundaries, part headers, small extra fields) on top of the file.
MULTIPART_OVERHEAD_BYTES = 64 * 1024
_MAX_OTHER_PART_BYTES = 16 * 1024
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


def too_large() -> ApiError:
    return ApiError(
        ErrorCode.PAYLOAD_TOO_LARGE,
        f"file is larger than {get_settings().max_upload_mb} MB",
    )


@dataclass
class StoredUpload:
    path: Path
    filename: str
    extension: str
    kind: UploadKindName
    size_bytes: int
    sha256: str


@dataclass
class _Collector:
    """python-multipart callbacks. File bytes are buffered per chunk, then flushed async."""

    max_bytes: int
    header_name: bytes = b""
    header_value: bytes = b""
    disposition: bytes = b""
    in_file: bool = False
    other_bytes: int = 0
    filename: str | None = None
    extension: str = ""
    file_parts: int = 0
    size: int = 0
    ended: bool = False
    pending: list[bytes] = field(default_factory=list)
    digest: hashlib._Hash = field(default_factory=hashlib.sha256)

    def on_part_begin(self) -> None:
        self.disposition = b""
        self.in_file = False

    def on_header_field(self, data: bytes, start: int, end: int) -> None:
        self.header_name += data[start:end]

    def on_header_value(self, data: bytes, start: int, end: int) -> None:
        self.header_value += data[start:end]

    def on_header_end(self) -> None:
        if self.header_name.strip().lower() == b"content-disposition":
            self.disposition = self.header_value
        self.header_name = b""
        self.header_value = b""

    def on_headers_finished(self) -> None:
        _, options = parse_options_header(self.disposition)
        name = options.get(b"name", b"").decode("utf-8", "replace")
        raw_filename = options.get(b"filename")
        if name != FILE_FIELD or raw_filename is None:
            return
        self.file_parts += 1
        if self.file_parts > 1:
            raise validation_error("send exactly one file", file="only one file allowed")
        filename = safe_filename(raw_filename.decode("utf-8", "replace"))
        extension = PurePath(filename).suffix.lower()
        if upload_kind(extension) is None:
            raise validation_error("unsupported file type", file="extension")
        self.filename = filename
        self.extension = extension
        self.in_file = True

    def on_part_data(self, data: bytes, start: int, end: int) -> None:
        chunk = data[start:end]
        if not self.in_file:
            self.other_bytes += len(chunk)
            if self.other_bytes > _MAX_OTHER_PART_BYTES:
                raise validation_error("unexpected form data", file="required")
            return
        self.size += len(chunk)
        if self.size > self.max_bytes:
            raise too_large()
        self.digest.update(chunk)
        self.pending.append(chunk)

    def on_part_end(self) -> None:
        self.in_file = False

    def on_end(self) -> None:
        self.ended = True

    def callbacks(self) -> MultipartCallbacks:
        return {
            "on_part_begin": self.on_part_begin,
            "on_part_data": self.on_part_data,
            "on_part_end": self.on_part_end,
            "on_header_field": self.on_header_field,
            "on_header_value": self.on_header_value,
            "on_header_end": self.on_header_end,
            "on_headers_finished": self.on_headers_finished,
            "on_end": self.on_end,
        }


def _boundary(request: Request) -> bytes:
    content_type, params = parse_options_header(request.headers.get("content-type", ""))
    boundary = params.get(b"boundary")
    if content_type != b"multipart/form-data" or not boundary:
        raise validation_error("expected multipart/form-data with a `file` part", file="required")
    return boundary


async def receive_upload(request: Request, user_id: int) -> StoredUpload:
    """Stream the `file` part to disk. Raises ApiError (413 / 422) and leaves no partial file."""
    settings = get_settings()
    max_bytes = settings.max_upload_bytes
    declared = request.headers.get("content-length")
    if (
        declared is not None
        and declared.isdigit()
        and int(declared) > max_bytes + MULTIPART_OVERHEAD_BYTES
    ):
        raise too_large()
    boundary = _boundary(request)

    target_dir = anyio.Path(settings.upload_dir) / str(user_id)
    await target_dir.mkdir(parents=True, exist_ok=True)
    collector = _Collector(max_bytes=max_bytes)
    parser = MultipartParser(boundary, collector.callbacks())
    target: anyio.Path | None = None
    handle: anyio.AsyncFile[bytes] | None = None
    try:
        async for chunk in request.stream():
            parser.write(chunk)
            if collector.pending:
                if handle is None:
                    target = target_dir / f"{uuid.uuid4().hex}{collector.extension}"
                    handle = await anyio.open_file(target, "xb")
                await handle.write(b"".join(collector.pending))
                collector.pending.clear()
        parser.finalize()
        if not collector.ended:
            raise validation_error("truncated multipart body", file="incomplete")
        if collector.filename is None:
            raise validation_error("a `file` part is required", file="required")
        if collector.size == 0 or target is None:
            raise validation_error("the file is empty", file="empty")
    except BaseException as exc:
        if handle is not None:
            await handle.aclose()
            handle = None
        if target is not None:
            await target.unlink(missing_ok=True)
        if isinstance(exc, ParseError):
            raise validation_error("malformed multipart body", file="required") from None
        if isinstance(exc, ClientDisconnect):
            log.info("api.upload_client_disconnected")
        raise
    finally:
        if handle is not None:
            await handle.aclose()

    kind = upload_kind(collector.extension)
    assert kind is not None  # checked in on_headers_finished
    return StoredUpload(
        path=Path(target),
        filename=collector.filename,
        extension=collector.extension,
        kind=kind,
        size_bytes=collector.size,
        sha256=collector.digest.hexdigest(),
    )


async def accept_upload(session: AsyncSession, user: User, request: Request) -> UploadAccepted:
    stored = await receive_upload(request, user.id)
    job_kind = JobKind.ACTIVITY_IMPORT if stored.kind == "activity_import" else JobKind.DOCUMENT
    try:
        job = await queue.enqueue(
            session,
            job_kind,
            user_id=user.id,
            payload={
                "path": str(stored.path),
                "filename": stored.filename,
                "mime": MIME_BY_EXTENSION[stored.extension],
                "size_bytes": stored.size_bytes,
                "sha256": stored.sha256,
                "source": "upload",
            },
        )
        await session.commit()
    except BaseException:
        await anyio.Path(stored.path).unlink(missing_ok=True)
        raise
    log.info("api.upload_accepted", job_id=job.id, kind=stored.kind, size_bytes=stored.size_bytes)
    return UploadAccepted(job_id=job.id, kind=stored.kind)
