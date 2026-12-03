"""User rows: created by the bot on /start (the API only reads them)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Credential, CredentialStatus, Language, Provider, User
from app.i18n import normalize_lang


async def by_telegram_id(session: AsyncSession, telegram_id: int) -> User | None:
    user: User | None = await session.scalar(select(User).where(User.telegram_id == telegram_id))
    return user


async def get_or_create(
    session: AsyncSession,
    telegram_id: int,
    *,
    first_name: str | None,
    language_code: str | None,
) -> tuple[User, bool]:
    """(user, created). Language comes from Telegram's `language_code` on creation only;
    `/language` changes it later. Safe against two concurrent /start updates."""
    existing = await by_telegram_id(session, telegram_id)
    if existing is not None:
        return existing, False
    result = await session.execute(
        insert(User)
        .values(
            telegram_id=telegram_id,
            first_name=(first_name or "")[:255] or None,
            language=Language(normalize_lang(language_code)),
            is_admin=get_settings().is_env_admin(telegram_id),
        )
        .on_conflict_do_nothing(index_elements=["telegram_id"])
        .returning(User.id)
    )
    created = result.scalar_one_or_none() is not None
    user = await by_telegram_id(session, telegram_id)
    if user is None:  # pragma: no cover - the row exists after the upsert
        raise LookupError(f"user {telegram_id} vanished")
    return user, created


async def openai_ready(session: AsyncSession, user_id: int) -> bool:
    credential = await session.get(Credential, (user_id, Provider.OPENAI))
    return credential is not None and credential.status is CredentialStatus.VALID
