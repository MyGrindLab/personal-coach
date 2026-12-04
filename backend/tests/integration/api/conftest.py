"""API test client on the rolled-back `db` session, plus user/auth helpers."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app import config
from app.api.deps import get_session
from app.api.main import create_app
from app.db.models import User
from tests.initdata_signer import auth_header

ALLOWED_ID = 1001  # in ALLOWED_TELEGRAM_IDS (tests/conftest.py)


@pytest.fixture
def upload_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    target = tmp_path / "uploads"
    monkeypatch.setenv("UPLOAD_DIR", str(target))
    config.get_settings.cache_clear()
    return target


@pytest.fixture
async def client(db: AsyncSession, upload_dir: Path) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app()

    async def _session() -> AsyncIterator[AsyncSession]:
        yield db

    app.dependency_overrides[get_session] = _session
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://api.test") as http:
        yield http


@pytest.fixture
async def user(db: AsyncSession) -> User:
    return await make_user(db, ALLOWED_ID)


@pytest.fixture
def auth() -> dict[str, str]:
    return auth_header(ALLOWED_ID)


async def make_user(db: AsyncSession, telegram_id: int, **fields: Any) -> User:
    row = User(telegram_id=telegram_id, first_name="Test", **fields)
    db.add(row)
    await db.flush()
    return row


def error_code(response: httpx.Response) -> str:
    body = response.json()
    assert set(body) == {"error"}, body
    code: str = body["error"]["code"]
    assert isinstance(body["error"]["message"], str)
    return code
