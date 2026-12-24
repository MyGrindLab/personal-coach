"""Invite-only access: IDs from env (ALLOWED/ADMIN_TELEGRAM_IDS) or an `allowlist` row."""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Allowlist, User


async def is_allowed(session: AsyncSession, telegram_id: int) -> bool:
    if get_settings().is_env_allowed(telegram_id):
        return True
    return await session.get(Allowlist, telegram_id) is not None


def is_admin(user: User) -> bool:
    return user.is_admin or get_settings().is_env_admin(user.telegram_id)


async def invite(session: AsyncSession, telegram_id: int, *, invited_by: User) -> bool:
    """Allow `telegram_id`. Returns False if it was already allowed."""
    if await is_allowed(session, telegram_id):
        return False
    await session.execute(
        insert(Allowlist)
        .values(telegram_id=telegram_id, invited_by=invited_by.id)
        .on_conflict_do_nothing(index_elements=["telegram_id"])
    )
    await session.flush()
    return True
