"""Chat-first onboarding: users.onboarding_state becomes new | chatting | active; profiles.meta.

Old questionnaire states are mapped: ACTIVE → active, PLAN_PROPOSED → chatting, anything
earlier → chatting if the user has a valid OpenAI key, else new. Questionnaire steps in
`onboarding_step` (question keys) are cleared; `/profile` edits (`edit:<key>`) and a
pending `/checkin` survive.

Revision ID: 0003_chat_first_onboarding
Revises: 0002_users_bot_blocked_at
Create Date: 2026-12-04 10:00:00.000000+00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003_chat_first_onboarding"
down_revision: str | None = "0002_users_bot_blocked_at"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "ck_users_onboarding_state"
NEW_STATES = ("new", "chatting", "active")
OLD_STATES = (
    "NEW",
    "LANGUAGE",
    "DISCLAIMER",
    "PROFILE",
    "HEALTH",
    "CONNECT",
    "GOAL",
    "GOAL_CONFIRM",
    "DOCS",
    "PLAN_PROPOSED",
    "ACTIVE",
)

_HAS_VALID_OPENAI_KEY = """EXISTS (
    SELECT 1 FROM credentials c
    WHERE c.user_id = users.id AND c.provider = 'openai' AND c.status = 'valid'
)"""


def _check(states: Sequence[str]) -> str:
    listed = ", ".join(f"'{s}'" for s in states)
    return f"ALTER TABLE users ADD CONSTRAINT {CONSTRAINT} CHECK (onboarding_state IN ({listed}))"


def upgrade() -> None:
    op.add_column(
        "profiles",
        sa.Column(
            "meta",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.execute(
        f"""UPDATE users SET onboarding_state = CASE
            WHEN onboarding_state = 'ACTIVE' THEN 'active'
            WHEN onboarding_state = 'PLAN_PROPOSED' THEN 'chatting'
            WHEN {_HAS_VALID_OPENAI_KEY} THEN 'chatting'
            ELSE 'new'
        END"""
    )
    op.execute(
        """UPDATE users SET onboarding_step = NULL
        WHERE onboarding_step IS NOT NULL
          AND onboarding_step <> 'checkin'
          AND onboarding_step NOT LIKE 'edit:%'"""
    )
    op.execute(_check(NEW_STATES))
    op.alter_column("users", "onboarding_state", server_default="new")


def downgrade() -> None:
    op.drop_constraint(op.f(CONSTRAINT), "users", type_="check")
    op.execute(
        """UPDATE users SET onboarding_state = CASE
            WHEN onboarding_state = 'active' THEN 'ACTIVE'
            WHEN onboarding_state = 'chatting' AND EXISTS (
                SELECT 1 FROM plans p WHERE p.user_id = users.id AND p.status = 'proposed'
            ) THEN 'PLAN_PROPOSED'
            WHEN onboarding_state = 'chatting' THEN 'GOAL'
            ELSE 'NEW'
        END"""
    )
    op.execute(_check(OLD_STATES))
    op.alter_column("users", "onboarding_state", server_default="NEW")
    op.drop_column("profiles", "meta")
