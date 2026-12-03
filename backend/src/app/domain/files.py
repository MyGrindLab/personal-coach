"""Files sent to the bot in chat → the same jobs and payloads as `POST /uploads`.

`.fit/.gpx/.tcx/.csv/.zip` → `activity_import`; `.pdf/.png/.jpg/.jpeg/.txt` (and photos)
→ `document`. Telegram lets bots download at most 20 MB; bigger files go through the Mini
App Upload page. A document sent during setup before the OpenAI key exists is enqueued
deferred and released at the CONNECT exit (`onboarding.finish_connect`).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Job, JobKind, OnboardingState, User
from app.domain import onboarding
from app.domain import users as users_domain
from app.domain.replies import Reply, mini_app_button, with_rows
from app.i18n import t
from app.jobs import queue
from app.notify.base import Button
from app.uploads import MIME_BY_EXTENSION, UploadKindName, extension_of, safe_filename, upload_kind

TELEGRAM_DOWNLOAD_LIMIT_BYTES = 20 * 1024 * 1024
PHOTO_FILENAME = "photo.jpg"


def max_bytes() -> int:
    return min(TELEGRAM_DOWNLOAD_LIMIT_BYTES, get_settings().max_upload_bytes)


@dataclass(frozen=True, slots=True)
class Incoming:
    filename: str
    extension: str
    kind: UploadKindName


def classify(raw_filename: str | None) -> Incoming | None:
    """None = unsupported extension."""
    filename = safe_filename(raw_filename or "upload")
    extension = extension_of(filename)
    kind = upload_kind(extension)
    if kind is None:
        return None
    return Incoming(filename=filename, extension=extension, kind=kind)


def target_path(user: User, incoming: Incoming) -> Path:
    return get_settings().upload_dir / str(user.id) / f"{uuid.uuid4().hex}{incoming.extension}"


def digest(path: Path) -> tuple[int, str]:
    """(size, sha256) of a downloaded file. Blocking: call in a thread."""
    sha = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            size += len(chunk)
            sha.update(chunk)
    return size, sha.hexdigest()


@dataclass(frozen=True, slots=True)
class Queued:
    job: Job
    deferred: bool


async def enqueue(
    session: AsyncSession,
    user: User,
    incoming: Incoming,
    path: Path,
    *,
    size_bytes: int,
    sha256: str,
    now: datetime | None = None,
) -> Queued:
    payload = {
        "path": str(path),
        "filename": incoming.filename,
        "mime": MIME_BY_EXTENSION[incoming.extension],
        "size_bytes": size_bytes,
        "sha256": sha256,
        "source": "bot",
    }
    if incoming.kind == "activity_import":
        job = await queue.enqueue(
            session, JobKind.ACTIVITY_IMPORT, user_id=user.id, payload=payload
        )
        return Queued(job, deferred=False)
    deferred = onboarding.in_setup(user) and not await users_domain.openai_ready(session, user.id)
    if deferred:
        payload["deferred"] = True
    job = await queue.enqueue(
        session,
        JobKind.DOCUMENT,
        user_id=user.id,
        payload=payload,
        run_after=onboarding.deferred_until(now) if deferred else None,
    )
    return Queued(job, deferred=deferred)


def queued_reply(user: User, incoming: Incoming, queued: Queued) -> Reply:
    lang = str(user.language)
    if incoming.kind == "activity_import":
        key = "bot.files.activity_queued"
    elif queued.deferred:
        key = "bot.files.document_deferred"
    else:
        key = "bot.files.document_queued"
    text = t(key, lang, filename=incoming.filename)
    if user.onboarding_state is OnboardingState.DOCS:
        text += "\n" + t("bot.docs.more", lang)
        return Reply(text, [[Button(t("bot.docs.done", lang), callback_data="ob:docs")]])
    return Reply(text)


def too_big_reply(user: User) -> Reply:
    lang = str(user.language)
    button = mini_app_button(t("bot.app.upload", lang), "upload")
    text = t("bot.files.too_big", lang, mb=max_bytes() // (1024 * 1024))
    if button is None:
        text += "\n\n" + t("bot.app.missing", lang)
    return Reply(text, with_rows(None, [button]))


def unsupported_reply(user: User) -> Reply:
    return Reply(t("bot.files.unsupported", str(user.language)))


def failed_reply(user: User) -> Reply:
    return Reply(t("bot.files.download_failed", str(user.language)))
