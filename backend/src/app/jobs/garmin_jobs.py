"""Handlers for `garmin_sync` and `activity_import`.

Payloads (the contract with the API/bot that enqueue them):
- `garmin_sync`: `{"backfill_days": int?}` (absent = incremental), `user_id` on the job.
- `activity_import`: `{"path": "<absolute path under UPLOAD_DIR>", "filename": "<original
  name, used for the extension>", "notify": bool = true}`, `user_id` on the job. The raw
  file is deleted after a successful import and after a final failure (design H5).
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Activity, Job, JobKind, User
from app.garmin.base import GarminAuthError, GarminRateLimited, GarminUnavailable
from app.garmin.sync import (
    GarminNotConnected,
    mark_credential_invalid,
    maybe_enqueue_review,
    record_failure,
    sync_user,
)
from app.i18n import t
from app.ingest.errors import ArchiveLimitExceeded, IngestError, UnsupportedFile
from app.ingest.importer import extension, import_activity_file
from app.jobs.handlers import JobContext, JobPermanentError, JobRetryLater, register
from app.logging import get_logger
from app.notify.base import Button, NotifyError

log = get_logger(__name__)

MAX_BACKFILL_DAYS = 90
_REVIEWABLE_UPLOADS = frozenset({".fit", ".gpx", ".tcx"})


async def _send(
    ctx: JobContext, user: User | None, text: str, button: Button | None = None
) -> None:
    """Best effort: a failed Telegram send never fails the job."""
    if ctx.notifier is None or user is None:
        return
    try:
        await ctx.notifier.send_text(
            user.telegram_id, text, buttons=[[button]] if button is not None else None
        )
    except NotifyError as exc:
        log.warning("notify.failed", user_id=user.id, error=type(exc).__name__)


def _require_user_id(job: Job) -> int:
    if job.user_id is None:
        raise JobPermanentError("job has no user")
    return job.user_id


# --- garmin_sync -------------------------------------------------------------------------


def _backfill_days(payload: dict[str, Any]) -> int | None:
    value = payload.get("backfill_days")
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise JobPermanentError("invalid backfill_days")
    return min(value, MAX_BACKFILL_DAYS)


async def _sync_failed(
    ctx: JobContext, session: AsyncSession, job: Job, exc: BaseException, final: bool
) -> None:
    if job.user_id is None:
        return
    cause = exc.__cause__ or exc
    await record_failure(
        session, job.user_id, job.last_error or type(cause).__name__, now=ctx.now()
    )
    if isinstance(cause, GarminAuthError) and await mark_credential_invalid(
        session, job.user_id, "key rejected by Garmin"
    ):
        user = await session.get(User, job.user_id)
        lang = user.language if user is not None else None
        url = get_settings().mini_app_url
        button = (
            Button(t("garmin.open_connect", lang), web_app_url=f"{url.rstrip('/')}/#/connect")
            if url.startswith("https://")
            else None
        )
        await _send(ctx, user, t("garmin.key_invalid", lang), button)


@register(JobKind.GARMIN_SYNC, on_failure=_sync_failed)
async def handle_garmin_sync(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user_id = _require_user_id(job)
    backfill = _backfill_days(job.payload or {})
    try:
        await sync_user(session, user_id, backfill_days=backfill, now=ctx.now())
    except GarminNotConnected as exc:
        raise JobPermanentError("garmin_not_connected") from exc
    except GarminAuthError as exc:
        raise JobPermanentError("garmin_auth_failed") from exc
    except GarminRateLimited as exc:
        delay = timedelta(seconds=exc.retry_after_s) if exc.retry_after_s else None
        raise JobRetryLater("garmin_rate_limited", retry_after=delay) from exc
    except GarminUnavailable as exc:
        raise JobRetryLater("garmin_unavailable") from exc


# --- activity_import ---------------------------------------------------------------------


def _upload_path(payload: dict[str, Any]) -> Path:
    """The payload path, which must resolve inside UPLOAD_DIR (never trust a path blindly)."""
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
        log.warning("ingest.delete_failed", job_id=job.id, error=type(exc).__name__)


def _failure_key(exc: BaseException) -> str:
    cause = exc.__cause__ or exc
    if isinstance(cause, UnsupportedFile):
        return "unsupported"
    if isinstance(cause, ArchiveLimitExceeded):
        return "too_large"
    if isinstance(cause, IngestError):
        return "missing" if "missing" in str(cause) else "corrupt"
    return "other"


async def _import_failed(
    ctx: JobContext, session: AsyncSession, job: Job, exc: BaseException, final: bool
) -> None:
    if not final:
        return
    _delete_upload(job)
    if job.user_id is not None and (job.payload or {}).get("notify", True):
        user = await session.get(User, job.user_id)
        lang = user.language if user is not None else None
        await _send(ctx, user, t(f"garmin.import_failed.{_failure_key(exc)}", lang))


async def _import_committed(ctx: JobContext, job: Job) -> None:
    _delete_upload(job)


@register(JobKind.ACTIVITY_IMPORT, on_failure=_import_failed, after_commit=_import_committed)
async def handle_activity_import(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    user_id = _require_user_id(job)
    payload = job.payload or {}
    path = _upload_path(payload)
    filename = payload.get("filename") if isinstance(payload.get("filename"), str) else path.name
    user = await session.get(User, user_id)
    if user is None:
        raise JobPermanentError("user not found")
    try:
        result = await import_activity_file(
            session, user, path, str(filename), max_bytes=get_settings().max_upload_bytes
        )
    except IngestError as exc:
        raise JobPermanentError(f"import_failed: {exc}") from exc

    if extension(str(filename)) in _REVIEWABLE_UPLOADS:
        for activity_id in result.created_ids:
            activity = await session.get(Activity, activity_id)
            if activity is not None:
                await maybe_enqueue_review(session, activity, now=ctx.now(), backfill=False)

    if payload.get("notify", True):
        await _send(
            ctx,
            user,
            t(
                "garmin.import_done",
                user.language,
                created=result.created,
                duplicates=result.duplicates,
                failed=result.failed,
            ),
        )
