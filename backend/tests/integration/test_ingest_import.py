"""`import_activity_file`: every format into `activities`, with sha256 and +-60 s dedupe."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Activity, ActivitySource, Physiology, User
from app.ingest.errors import ArchiveLimitExceeded, IngestError, UnsupportedFile
from app.ingest.importer import import_activity_file
from app.ingest.zip_ import ZipLimits
from tests.fitgen import build_fit

FILES = Path(__file__).parent.parent / "fixtures" / "files"
START = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
MAX = 50 * 1024 * 1024


@pytest.fixture
async def user(db: AsyncSession) -> User:
    user = User(telegram_id=66_001, timezone="Europe/Berlin")
    db.add(user)
    await db.flush()
    return user


async def activities(db: AsyncSession, user: User) -> list[Activity]:
    return list(
        await db.scalars(
            select(Activity).where(Activity.user_id == user.id).order_by(Activity.start_time)
        )
    )


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


async def test_fit_import_with_zone_seconds_and_sha_dedupe(
    db: AsyncSession, user: User, tmp_path: Path
) -> None:
    db.add(
        Physiology(
            user_id=user.id,
            hr_zones=[
                {"zone": i, "min": floor, "max": floor + 19}
                for i, floor in enumerate((100, 120, 140, 160, 180), 1)
            ],
        )
    )
    await db.flush()
    path = write(tmp_path, "upload-1.bin", build_fit(START, heart_rates=(110, 130, 150, 170)))
    result = await import_activity_file(db, user, path, "Morning.FIT", max_bytes=MAX)
    assert (result.created, result.duplicates) == (1, 0)
    (stored,) = await activities(db, user)
    assert stored.source is ActivitySource.UPLOAD
    assert stored.sport == "running"
    assert stored.file_sha256 is not None
    assert stored.hr_zone_s == [30.0, 30.0, 30.0, 0.0, 0.0]  # 600 s gaps capped at 30 s

    again = await import_activity_file(db, user, path, "copy.fit", max_bytes=MAX)
    assert (again.created, again.duplicates) == (0, 1)


async def test_cross_format_dedupe_within_60_seconds(
    db: AsyncSession, user: User, tmp_path: Path
) -> None:
    gpx = (FILES / "run.gpx").read_bytes()
    await import_activity_file(db, user, write(tmp_path, "a", gpx), "run.gpx", max_bytes=MAX)
    # A FIT of the same run starting 30 s later is the same activity.
    fit = build_fit(datetime(2026, 11, 28, 7, 0, 30, tzinfo=UTC))
    result = await import_activity_file(db, user, write(tmp_path, "b", fit), "r.fit", max_bytes=MAX)
    assert (result.created, result.duplicates) == (0, 1)
    # A ride at the same time is a different activity.
    ride = build_fit(datetime(2026, 11, 28, 7, 0, 30, tzinfo=UTC), sport="cycling")
    result = await import_activity_file(
        db, user, write(tmp_path, "c", ride), "c.fit", max_bytes=MAX
    )
    assert result.created == 1


async def test_tcx_and_csv(db: AsyncSession, user: User, tmp_path: Path) -> None:
    tcx = write(tmp_path, "t", (FILES / "ride.tcx").read_bytes())
    assert (await import_activity_file(db, user, tcx, "ride.tcx", max_bytes=MAX)).created == 1
    csv_path = write(tmp_path, "c", (FILES / "activities.csv").read_bytes())
    first = await import_activity_file(db, user, csv_path, "Activities.csv", max_bytes=MAX)
    assert first.created == 3
    second = await import_activity_file(db, user, csv_path, "Activities.csv", max_bytes=MAX)
    assert (second.created, second.duplicates) == (0, 3)
    sports = [a.sport for a in await activities(db, user)]
    assert sports == ["running", "swimming", "strength", "cycling"]


async def test_zip_import_counts_unreadable_members(
    db: AsyncSession, user: User, tmp_path: Path
) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("a.fit", build_fit(START))
        archive.writestr("b.fit", build_fit(START.replace(day=29)))
        archive.writestr("broken.fit", b"garbage")
        archive.writestr("ride.tcx", (FILES / "ride.tcx").read_bytes())
    path = write(tmp_path, "z", buffer.getvalue())
    result = await import_activity_file(db, user, path, "export.zip", max_bytes=MAX)
    assert (result.created, result.duplicates, result.failed) == (3, 0, 1)


async def test_zip_bomb_is_rejected(db: AsyncSession, user: User, tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("x.fit", b"\0" * (4 * 1024 * 1024))
    path = write(tmp_path, "z", buffer.getvalue())
    with pytest.raises(ArchiveLimitExceeded):
        await import_activity_file(db, user, path, "x.zip", max_bytes=MAX, zip_limits=ZipLimits())
    assert await activities(db, user) == []


async def test_rejections(db: AsyncSession, user: User, tmp_path: Path) -> None:
    path = write(tmp_path, "p", b"%PDF-1.4")
    with pytest.raises(UnsupportedFile):
        await import_activity_file(db, user, path, "doc.pdf", max_bytes=MAX)
    with pytest.raises(IngestError):
        await import_activity_file(db, user, tmp_path / "missing", "a.fit", max_bytes=MAX)
    with pytest.raises(IngestError):
        await import_activity_file(db, user, path, "a.fit", max_bytes=3)
    with pytest.raises(IngestError):
        await import_activity_file(db, user, path, "a.fit", max_bytes=MAX)  # not a FIT
