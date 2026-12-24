"""Job kind -> handler registry, consumed by `worker/runner.py`.

A handler runs inside the transaction that also marks the job done, so its writes
and the completion commit together. To fail a job:

- raise `JobPermanentError` -> `failed` now, no retry;
- raise `JobRetryLater(retry_after=...)` -> re-queued after that delay;
- any other exception -> re-queued with the queue's exponential backoff (max 5 attempts).

`on_failure(ctx, session, job, exc, final)` runs in its own transaction after a
failure is recorded (`final`: no more retries). `after_commit(ctx, job)` runs
after a successful commit (e.g. deleting the raw upload).

Add a kind with `@register(JobKind.X)`; modules with handlers are imported by
`load_handlers()` (listed in `HANDLER_MODULES`).
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job
from app.notify.base import Notifier


@dataclass
class JobContext:
    """Process-wide dependencies for handlers. `notifier` is None when the bot token is unset."""

    notifier: Notifier | None = None
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def now(self) -> datetime:
        return self.clock()


class JobPermanentError(Exception):
    """Fail the job without retrying. The message is stored on the job: no secrets/user text."""


class JobRetryLater(Exception):
    def __init__(self, message: str, *, retry_after: timedelta | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


Handler = Callable[[JobContext, AsyncSession, Job], Awaitable[None]]
FailureHook = Callable[[JobContext, AsyncSession, Job, BaseException, bool], Awaitable[None]]
CommitHook = Callable[[JobContext, Job], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class JobSpec:
    run: Handler
    on_failure: FailureHook | None = None
    after_commit: CommitHook | None = None


REGISTRY: dict[str, JobSpec] = {}

# Modules whose import registers handlers. Append yours.
HANDLER_MODULES: list[str] = [
    "app.jobs.garmin_jobs",
    "app.coach.jobs",
    "app.jobs.onboarding_jobs",
    "app.jobs.notification_jobs",
]


def register(
    kind: str,
    *,
    on_failure: FailureHook | None = None,
    after_commit: CommitHook | None = None,
) -> Callable[[Handler], Handler]:
    def decorator(handler: Handler) -> Handler:
        if kind in REGISTRY:
            raise RuntimeError(f"job kind {kind!r} registered twice")
        REGISTRY[str(kind)] = JobSpec(handler, on_failure, after_commit)
        return handler

    return decorator


def load_handlers() -> dict[str, JobSpec]:
    """Import every handler module (idempotent) and return the registry."""
    for module in HANDLER_MODULES:
        importlib.import_module(module)
    return REGISTRY
