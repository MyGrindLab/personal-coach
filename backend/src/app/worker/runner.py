"""Job-queue consumer.

Per job: tx 1 claims it (`FOR UPDATE SKIP LOCKED`); tx 2 runs the handler and marks
it done (one commit); on an exception tx 2 rolls back, tx 3 records the failure
(retry/backoff), and tx 4 runs the kind's `on_failure` hook. Only kinds present in
the registry are claimed, so kinds whose handler isn't deployed yet stay queued.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Mapping
from datetime import timedelta

from app.db.models import Job, JobStatus
from app.db.session import session_scope
from app.jobs import queue
from app.jobs.handlers import JobContext, JobPermanentError, JobRetryLater, JobSpec
from app.logging import get_logger

log = get_logger(__name__)


def classify(exc: BaseException) -> tuple[bool, timedelta | None, str]:
    """(retry, retry_after, stored error message)."""
    if isinstance(exc, JobPermanentError):
        return False, None, str(exc) or "failed"
    if isinstance(exc, JobRetryLater):
        return True, exc.retry_after, str(exc) or "retry"
    # Unknown errors: retry with backoff. Store only the type: messages may hold user data.
    return True, None, f"internal: {type(exc).__name__}"


class Runner:
    def __init__(
        self,
        ctx: JobContext,
        registry: Mapping[str, JobSpec],
        *,
        concurrency: int = 2,
        idle_sleep_s: float = 2.0,
    ) -> None:
        self._ctx = ctx
        self._registry = registry
        self._concurrency = concurrency
        self._idle_sleep_s = idle_sleep_s

    async def run_once(self) -> int | None:
        """Claim and process one due job. Returns its id, or None if nothing was due."""
        async with session_scope() as session:
            claimed = await queue.claim(session, kinds=list(self._registry))
            if claimed is None:
                return None
            job_id, kind = claimed.id, claimed.kind
        spec = self._registry[kind]
        log.info("job.started", job_id=job_id, kind=kind)
        try:
            async with session_scope() as session:
                job = await session.get(Job, job_id)
                if job is None:
                    return job_id
                await spec.run(self._ctx, session, job)
                await queue.complete(session, job_id)
        except Exception as exc:
            await self._record_failure(spec, job_id, kind, exc)
            return job_id
        log.info("job.done", job_id=job_id, kind=kind)
        if spec.after_commit is not None:
            try:
                async with session_scope() as session:
                    job = await session.get(Job, job_id)
                if job is not None:
                    await spec.after_commit(self._ctx, job)
            except Exception as exc:
                log.warning("job.after_commit_failed", job_id=job_id, error=type(exc).__name__)
        return job_id

    async def _record_failure(
        self, spec: JobSpec, job_id: int, kind: str, exc: BaseException
    ) -> None:
        retry, retry_after, message = classify(exc)
        async with session_scope() as session:
            job = await queue.fail(session, job_id, message, retry=retry, retry_after=retry_after)
            final = job.status is JobStatus.FAILED
        log.warning(
            "job.failed",
            job_id=job_id,
            kind=kind,
            error=message,
            final=final,
            exc_type=type(exc).__name__,
        )
        if spec.on_failure is None:
            return
        try:
            async with session_scope() as session:
                current = await session.get(Job, job_id)
                if current is not None:
                    await spec.on_failure(self._ctx, session, current, exc, final)
        except Exception as hook_exc:
            log.warning("job.on_failure_failed", job_id=job_id, error=type(hook_exc).__name__)

    async def _loop(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                processed = await self.run_once()
            except Exception as exc:  # DB down etc.: keep the worker alive
                log.error("job.loop_error", error=type(exc).__name__)
                processed = None
            if processed is None:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=self._idle_sleep_s)

    async def run_forever(self, stop: asyncio.Event) -> None:
        async with asyncio.TaskGroup() as group:
            for _ in range(self._concurrency):
                group.create_task(self._loop(stop))
