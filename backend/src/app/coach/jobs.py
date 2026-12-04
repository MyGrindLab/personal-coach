"""Worker handlers owned by the coach: `document` and `constraints_extract`.

Payloads (contract with the API/bot that enqueue them; `user_id` is set on the job):
- `document`: `{"path": "<absolute path under UPLOAD_DIR>", "filename": str, "mime": str,
  "document_id": int?}`. Without `document_id` a `documents` row is created from
  filename/mime (and its id written back into the payload, so a retry reuses it). The raw
  file is deleted after success and after a final failure (design H5).
- `constraints_extract`: `{}`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path, PurePath
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import service
from app.coach.documents import IMAGE_EXTENSIONS
from app.config import get_settings
from app.db.models import Document, DocumentStatus, Job, JobKind, User
from app.i18n import t
from app.jobs.handlers import JobContext, JobPermanentError, JobRetryLater, register
from app.llm.base import LLMUnavailable
from app.logging import get_logger
from app.notify.base import Keyboard, NotifyError

log = get_logger(__name__)

_MIME_BY_EXT = {**IMAGE_EXTENSIONS, ".pdf": "application/pdf", ".txt": "text/plain"}


async def _send(ctx: JobContext, user: User, text: str, buttons: Keyboard | None = None) -> None:
    """Best effort: a failed Telegram send never fails the job."""
    if ctx.notifier is None or not text:
        return
    try:
        await ctx.notifier.send_text(user.telegram_id, text, buttons=buttons)
    except NotifyError as exc:
        log.warning("notify.failed", user_id=user.id, error=type(exc).__name__)


def _upload_path(payload: dict[str, Any]) -> Path:
    raw = payload.get("path")
    if not isinstance(raw, str) or not raw:
        raise JobPermanentError("missing file path")
    root = get_settings().upload_dir.resolve()
    path = Path(raw).resolve()
    if not path.is_relative_to(root) or path == root:
        raise JobPermanentError("file path outside the upload directory")
    return path


def _delete_upload(job: Job) -> None:
    try:
        path = _upload_path(job.payload or {})
    except JobPermanentError:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("document.delete_failed", job_id=job.id, error=type(exc).__name__)


async def _user(session: AsyncSession, job: Job) -> User:
    if job.user_id is None:
        raise JobPermanentError("job has no user")
    user = await session.get(User, job.user_id)
    if user is None:
        raise JobPermanentError("user not found")
    return user


async def _document_row(session: AsyncSession, job: Job, user: User, path: Path) -> Document:
    payload = dict(job.payload or {})
    document_id = payload.get("document_id")
    if isinstance(document_id, int) and not isinstance(document_id, bool):
        document = await session.get(Document, document_id)
        if document is None or document.user_id != user.id:
            raise JobPermanentError("document not found")
        return document
    filename = payload.get("filename")
    name = filename if isinstance(filename, str) and filename else path.name
    mime = payload.get("mime")
    if not isinstance(mime, str) or not mime:
        mime = _MIME_BY_EXT.get(PurePath(name).suffix.lower(), "application/octet-stream")
    document = Document(user_id=user.id, filename=name[:255], mime=mime[:127])
    session.add(document)
    await session.flush()
    payload["document_id"] = document.id
    job.payload = payload
    return document


async def _document_failed(
    ctx: JobContext, session: AsyncSession, job: Job, exc: BaseException, final: bool
) -> None:
    if not final:
        return
    _delete_upload(job)
    if job.user_id is None:
        return
    user = await session.get(User, job.user_id)
    if user is None:
        return
    document_id = (job.payload or {}).get("document_id")
    if isinstance(document_id, int):
        document = await session.get(Document, document_id)
        if document is not None and document.status is DocumentStatus.QUEUED:
            document.status = DocumentStatus.FAILED
    await _send(ctx, user, t("coaching.doc_failed", user.language))


async def _document_committed(ctx: JobContext, job: Job) -> None:
    _delete_upload(job)


@register(JobKind.DOCUMENT, on_failure=_document_failed, after_commit=_document_committed)
async def handle_document(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user = await _user(session, job)
    path = _upload_path(job.payload or {})
    try:
        data = await asyncio.to_thread(path.read_bytes)
    except FileNotFoundError as exc:
        raise JobPermanentError("missing file") from exc
    document = await _document_row(session, job, user, path)
    try:
        outcome = await service.process_document(session, user, document.id, data)
    except LLMUnavailable as exc:
        raise JobRetryLater("openai unavailable") from exc
    await _send(ctx, user, outcome.message.text, outcome.message.buttons)


@register(JobKind.CONSTRAINTS_EXTRACT)
async def handle_constraints_extract(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user = await _user(session, job)
    outcome = await service.extract_profile_constraints(session, user)
    if outcome.message.status is service.Status.DEGRADED and (
        outcome.message.degraded_reason is service.FailureReason.UNAVAILABLE
    ):
        raise JobRetryLater("openai unavailable")
    await _send(ctx, user, outcome.message.text, outcome.message.buttons)
