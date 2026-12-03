"""`onboarding_advance`: enqueued by `PUT /credentials/openai` while the user is in CONNECT.

Payload: `{}` (`user_id` on the job). Advances CONNECT → GOAL (see
`domain.onboarding.finish_connect`) and sends the next prompt. A no-op if the user already
moved on (e.g. pressed "I've connected it" in the bot first) or the key is no longer valid.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Job, JobKind, User
from app.domain import onboarding
from app.jobs.handlers import JobContext, JobPermanentError, register
from app.logging import get_logger
from app.notify.base import NotifyError

log = get_logger(__name__)


@register(JobKind.ONBOARDING_ADVANCE)
async def handle_onboarding_advance(ctx: JobContext, session: AsyncSession, job: Job) -> None:
    if job.user_id is None:
        raise JobPermanentError("job has no user")
    user = await session.get(User, job.user_id)
    if user is None:
        raise JobPermanentError("user not found")
    replies = await onboarding.finish_connect(session, user)
    if replies is None:
        log.info("onboarding.advance_skipped", user_id=user.id, state=str(user.onboarding_state))
        return
    log.info("onboarding.advanced", user_id=user.id, state=str(user.onboarding_state))
    if ctx.notifier is None:
        return
    try:
        for reply in replies:
            await ctx.notifier.send_text(user.telegram_id, reply.text, buttons=reply.buttons)
    except NotifyError as exc:  # best effort: the state change still commits
        log.warning("notify.failed", user_id=user.id, error=type(exc).__name__)
