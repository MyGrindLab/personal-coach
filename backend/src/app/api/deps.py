"""Request dependencies: DB session and the authenticated user.

Every `/api/v1` route except `/healthz` depends on `current_user`:
1. `Authorization: tma <initData>`, valid signature, fresh `auth_date` -> else 401 `unauthorized`;
2. the Telegram id is allowlisted (env or `allowlist` row) -> else 403 `not_allowed`;
3. a `users` row exists (the bot creates it on /start) -> else 403 `start_bot_first`.
   Under `APP_ENV=e2e` no bot runs, so the row is created here instead.

Sessions are not auto-committed: services that write call `await session.commit()`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import InitDataError, TelegramUser, parse_authorization, validate_init_data
from app.api.errors import ApiError, ErrorCode
from app.config import get_settings
from app.db.models import Allowlist, Language, User
from app.db.session import get_sessionmaker
from app.i18n import normalize_lang
from app.logging import get_logger

log = get_logger(__name__)


async def get_session() -> AsyncIterator[AsyncSession]:
    """One session per request; uncommitted work is rolled back on close."""
    async with get_sessionmaker()() as session:
        yield session


SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def is_allowed(session: AsyncSession, telegram_id: int) -> bool:
    if get_settings().is_env_allowed(telegram_id):
        return True
    return await session.get(Allowlist, telegram_id) is not None


async def _provision_e2e_user(session: AsyncSession, tg_user: TelegramUser) -> User:
    user = User(
        telegram_id=tg_user.id,
        first_name=tg_user.first_name,
        language=Language(normalize_lang(tg_user.language_code)),
        is_admin=get_settings().is_env_admin(tg_user.id),
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError:
        # A concurrent first request created it.
        await session.rollback()
        existing = await session.scalar(select(User).where(User.telegram_id == tg_user.id))
        if existing is None:
            raise
        return existing
    return user


async def current_user(request: Request, session: SessionDep) -> User:
    settings = get_settings()
    try:
        raw = parse_authorization(request.headers.get("Authorization"))
        init_data = validate_init_data(
            raw,
            bot_token=settings.telegram_bot_token.get_secret_value(),
            max_age_s=settings.initdata_max_age_s,
        )
    except InitDataError as exc:
        log.info("api.auth_rejected", reason=str(exc))
        raise ApiError(ErrorCode.UNAUTHORIZED, "invalid or expired initData") from None

    tg_user = init_data.user
    if not await is_allowed(session, tg_user.id):
        raise ApiError(ErrorCode.NOT_ALLOWED, "this bot is invite-only")

    user = await session.scalar(select(User).where(User.telegram_id == tg_user.id))
    if user is None:
        if settings.is_e2e:
            return await _provision_e2e_user(session, tg_user)
        raise ApiError(ErrorCode.START_BOT_FIRST, "open the bot and press /start first")
    return user


UserDep = Annotated[User, Depends(current_user)]
