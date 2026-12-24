"""Shared test setup.

- Network: pytest-socket (configured in pyproject) blocks every socket except
  the compose `postgres` host and local unix sockets.
- Settings: safe dummy values, forced here before any app module reads them.
- Database: integration tests run against the `*_test` database
  (TEST_DATABASE_URL from compose). Each test gets a session inside a
  transaction that is rolled back afterwards; the schema comes from
  `alembic upgrade head`, which `make test-backend` runs before pytest.
- Providers: `fake_llm`, `fake_garmin`, `fake_notifier` install the fakes into
  the factories for the duration of a test.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

# Fixed test-only Fernet key: urlsafe base64 of b"test-only-key-do-not-use-in-prod".
TEST_ENCRYPTION_KEY = "dGVzdC1vbmx5LWtleS1kby1ub3QtdXNlLWluLXByb2Q="

_TEST_ENV = {
    "ENCRYPTION_KEYS": TEST_ENCRYPTION_KEY,
    "TELEGRAM_BOT_TOKEN": "123456:TEST-TOKEN-not-real",
    "ADMIN_TELEGRAM_IDS": "1000",
    "ALLOWED_TELEGRAM_IDS": "1001,1002",
    "MINI_APP_URL": "https://mini-app.test",
    "MINI_APP_ORIGIN": "https://mini-app.test",
    "OPENAI_MODEL": "test-model",
    "GARMIN_API_BASE": "https://garmin.test",
    "LOG_LEVEL": "WARNING",
}
os.environ.update(_TEST_ENV)
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://coach:coach@postgres:5432/coach_test")

from app import config, crypto  # noqa: E402
from app.db import session as db_session  # noqa: E402
from app.garmin import factory as garmin_factory  # noqa: E402
from app.garmin.fake import FakeGarmin  # noqa: E402
from app.llm import factory as llm_factory  # noqa: E402
from app.llm.fake import FakeLLM  # noqa: E402
from app.notify import factory as notify_factory  # noqa: E402
from app.notify.fake import FakeNotifier  # noqa: E402


def _test_database_url() -> str:
    url = os.environ["DATABASE_URL"]
    database = make_url(url).database or ""
    if not database.endswith("_test"):
        pytest.exit(f"refusing to run tests against non-test database {database!r}", returncode=2)
    return url


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "/tests/integration/" in str(item.path):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(autouse=True)
def _fresh_settings() -> Iterator[None]:
    """Each test starts from the env above; caches are cleared afterwards too."""
    config.get_settings.cache_clear()
    crypto.get_crypto.cache_clear()
    yield
    config.get_settings.cache_clear()
    crypto.get_crypto.cache_clear()


# --- database ------------------------------------------------------------------


@pytest.fixture
async def db_engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(_test_database_url(), poolclass=NullPool)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
async def db_conn(db_engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """A connection inside an outer transaction that is always rolled back."""
    async with db_engine.connect() as conn:
        transaction = await conn.begin()
        try:
            yield conn
        finally:
            if transaction.is_active:
                await transaction.rollback()


@pytest.fixture
async def db(db_conn: AsyncConnection) -> AsyncIterator[AsyncSession]:
    """ORM session bound to the rolled-back transaction; `commit()` only releases a savepoint."""
    session = AsyncSession(
        bind=db_conn, expire_on_commit=False, join_transaction_mode="create_savepoint"
    )
    try:
        yield session
    finally:
        await session.close()


@pytest.fixture
async def app_engine() -> AsyncIterator[AsyncEngine]:
    """The app's own process-wide engine (DATABASE_URL is the test DB here).

    Disposed after the test because asyncpg connections are bound to the test's event
    loop. Code using it commits for real, so such tests must clean up their rows.
    """
    _test_database_url()
    try:
        yield db_session.get_engine()
    finally:
        await db_session.dispose_engine()


# --- provider fakes --------------------------------------------------------------


@pytest.fixture
def fake_llm() -> Iterator[FakeLLM]:
    fake = FakeLLM()
    with llm_factory.override(fake):
        yield fake


@pytest.fixture
def fake_garmin() -> Iterator[FakeGarmin]:
    fake = FakeGarmin()
    with garmin_factory.override(fake):
        yield fake


@pytest.fixture
def fake_notifier() -> Iterator[FakeNotifier]:
    fake = FakeNotifier()
    with notify_factory.override(fake):
        yield fake
