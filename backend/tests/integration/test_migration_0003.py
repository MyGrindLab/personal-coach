"""`0003_chat_first_onboarding` maps the questionnaire states to new | chatting | active.

Runs the revision's downgrade + upgrade on the test connection inside the rolled-back
transaction (Postgres DDL is transactional), with users seeded in the old states.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

VERSIONS = Path(__file__).parents[2] / "alembic" / "versions"


def _revision() -> ModuleType:
    path = VERSIONS / "0003_chat_first_onboarding.py"
    spec = importlib.util.spec_from_file_location("rev_0003", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(conn: Connection, step: str) -> None:
    module = _revision()
    with Operations.context(MigrationContext.configure(conn)):
        getattr(module, step)()


OLD = {
    # telegram_id: (old state, old step, has a valid OpenAI key)
    7001: ("NEW", None, False),
    7002: ("DISCLAIMER", None, False),
    7003: ("PROFILE", "age", False),
    7004: ("HEALTH", "injuries", True),
    7005: ("CONNECT", None, False),
    7006: ("GOAL", "edit:age", True),
    7007: ("GOAL_CONFIRM", None, True),
    7008: ("PLAN_PROPOSED", None, True),
    7009: ("ACTIVE", "checkin", True),
    7010: ("DOCS", None, True),
}
EXPECTED = {
    7001: ("new", None),
    7002: ("new", None),
    7003: ("new", None),  # the questionnaire step is dropped
    7004: ("chatting", None),
    7005: ("new", None),
    7006: ("chatting", "edit:age"),  # a /profile edit survives
    7007: ("chatting", None),
    7008: ("chatting", None),
    7009: ("active", "checkin"),
    7010: ("new", None),  # its key is invalid
}


async def _users(conn: AsyncConnection) -> dict[int, tuple[str, str | None]]:
    rows = await conn.execute(
        text(
            "SELECT telegram_id, onboarding_state, onboarding_step FROM users "
            "WHERE telegram_id BETWEEN 7001 AND 7010"
        )
    )
    return {r[0]: (r[1], r[2]) for r in rows}


async def test_upgrade_maps_old_states_and_keeps_resumable_steps(db_conn: AsyncConnection) -> None:
    await db_conn.run_sync(_run, "downgrade")
    for telegram_id, (state, step, has_key) in OLD.items():
        user_id = await db_conn.scalar(
            text(
                "INSERT INTO users (telegram_id, onboarding_state, onboarding_step) "
                "VALUES (:tid, :state, :step) RETURNING id"
            ),
            {"tid": telegram_id, "state": state, "step": step},
        )
        if has_key:
            await db_conn.execute(
                text(
                    "INSERT INTO credentials (user_id, provider, secret_enc, last4, status) "
                    "VALUES (:uid, 'openai', 'x', '0000', 'valid')"
                ),
                {"uid": user_id},
            )
    # An invalid key doesn't count.
    await db_conn.execute(
        text(
            "UPDATE credentials SET status = 'invalid' WHERE user_id = "
            "(SELECT id FROM users WHERE telegram_id = 7010)"
        )
    )

    await db_conn.run_sync(_run, "upgrade")
    assert await _users(db_conn) == EXPECTED
    meta = await db_conn.scalar(text("SELECT meta FROM profiles LIMIT 0"))
    assert meta is None  # the column exists (no rows needed)
    default = await db_conn.scalar(
        text("INSERT INTO users (telegram_id) VALUES (7099) RETURNING onboarding_state")
    )
    assert default == "new"


async def test_check_constraint_rejects_old_values(db_conn: AsyncConnection) -> None:
    with pytest.raises(IntegrityError):
        await db_conn.execute(
            text("INSERT INTO users (telegram_id, onboarding_state) VALUES (7100, 'ACTIVE')")
        )


async def test_downgrade_maps_back(db_conn: AsyncConnection) -> None:
    for telegram_id, state in ((7201, "new"), (7202, "chatting"), (7203, "active")):
        await db_conn.execute(
            text("INSERT INTO users (telegram_id, onboarding_state) VALUES (:tid, :state)"),
            {"tid": telegram_id, "state": state},
        )
    await db_conn.run_sync(_run, "downgrade")
    rows = await db_conn.execute(
        text(
            "SELECT telegram_id, onboarding_state FROM users WHERE telegram_id > 7200 "
            "AND telegram_id < 7300 ORDER BY telegram_id"
        )
    )
    assert [r[1] for r in rows] == ["NEW", "GOAL", "ACTIVE"]
