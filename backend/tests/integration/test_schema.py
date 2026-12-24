"""The migrated test database matches the ORM models and the design's table list."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

import app.db.models  # noqa: F401
from app.db.base import Base
from app.db.models import (
    Checkin,
    Credential,
    CredentialStatus,
    OnboardingState,
    Profile,
    Provider,
    User,
)

DESIGN_TABLES = {
    "users",
    "allowlist",
    "profiles",
    "health_constraints",
    "documents",
    "credentials",
    "sync_state",
    "goals",
    "plans",
    "plan_sessions",
    "exercise_explanations",
    "checkins",
    "daily_metrics",
    "activities",
    "physiology",
    "messages",
    "jobs",
    "sent_notifications",
    "safety_events",
}


def _diff(sync_conn: Connection) -> list[Any]:
    context = MigrationContext.configure(
        sync_conn, opts={"compare_type": True, "compare_server_default": True}
    )
    return list(compare_metadata(context, Base.metadata))


async def test_migrations_match_models(db_conn: AsyncConnection) -> None:
    assert await db_conn.run_sync(_diff) == []


async def test_all_design_tables_exist(db_conn: AsyncConnection) -> None:
    tables = await db_conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    assert tables >= DESIGN_TABLES
    assert set(Base.metadata.tables) == DESIGN_TABLES


async def test_db_is_at_the_single_alembic_head(db_conn: AsyncConnection) -> None:
    script = ScriptDirectory(str(Path(__file__).parents[2] / "alembic"))
    [head] = script.get_heads()  # one linear history, no branches
    version = await db_conn.scalar(text("SELECT version_num FROM alembic_version"))
    assert version == head


async def test_user_defaults(db: AsyncSession) -> None:
    user = User(telegram_id=555)
    db.add(user)
    await db.flush()
    assert user.language == "en"
    assert user.timezone == "UTC"
    assert user.morning_time.isoformat() == "07:00:00"
    assert user.weekly_summary_time.isoformat() == "19:00:00"
    assert user.onboarding_state is OnboardingState.NEW
    assert user.training_hold is False
    assert user.created_at.tzinfo is not None


async def test_encrypted_columns_store_ciphertext(db: AsyncSession) -> None:
    user = User(telegram_id=556)
    db.add(user)
    await db.flush()
    db.add_all(
        [
            Credential(
                user_id=user.id,
                provider=Provider.OPENAI,
                secret_enc="sk-very-secret-1234",
                last4="1234",
                meta={"model": "m"},
            ),
            Profile(user_id=user.id, data={"age": 30}, health_enc={"injuries": "колено"}),
            Checkin(user_id=user.id, local_date=user.created_at.date(), text_enc="болит голова"),
        ]
    )
    await db.flush()

    raw = (
        await db.execute(
            text(
                "SELECT c.secret_enc, p.health_enc, k.text_enc FROM credentials c "
                "JOIN profiles p USING (user_id) JOIN checkins k USING (user_id) "
                "WHERE c.user_id = :uid"
            ),
            {"uid": user.id},
        )
    ).one()
    joined = " ".join(raw)
    for plaintext in ("sk-very-secret", "колено", "болит"):
        assert plaintext not in joined

    db.expunge_all()
    credential = await db.get(Credential, (user.id, Provider.OPENAI))
    assert credential is not None
    assert credential.secret_enc == "sk-very-secret-1234"
    assert credential.status is CredentialStatus.VALID
    profile = await db.scalar(select(Profile).where(Profile.user_id == user.id))
    assert profile is not None
    assert profile.health_enc == {"injuries": "колено"}


async def test_enum_check_constraint_rejects_unknown_value(db: AsyncSession) -> None:
    with pytest.raises(IntegrityError):
        await db.execute(text("INSERT INTO users (telegram_id, language) VALUES (557, 'de')"))
