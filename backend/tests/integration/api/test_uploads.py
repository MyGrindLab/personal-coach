"""POST /uploads: streamed to UPLOAD_DIR, size/extension checks, job enqueue."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from pathlib import Path

import anyio
import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import config
from app.db.models import Job, User
from tests.integration.api.conftest import error_code


def _files(upload_dir: Path) -> list[Path]:
    return [p for p in upload_dir.rglob("*") if p.is_file()] if upload_dir.exists() else []


async def _jobs(db: AsyncSession, user: User) -> list[Job]:
    return list(await db.scalars(select(Job).where(Job.user_id == user.id)))


@pytest.mark.parametrize(
    ("filename", "kind", "mime"),
    [
        ("Morning Run.FIT", "activity_import", "application/vnd.ant.fit"),
        ("export.zip", "activity_import", "application/zip"),
        ("track.gpx", "activity_import", "application/gpx+xml"),
        ("blood-test.pdf", "document", "application/pdf"),
        ("scan.jpeg", "document", "image/jpeg"),
        ("notes.txt", "document", "text/plain"),
    ],
)
async def test_upload_is_stored_and_enqueued(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    upload_dir: Path,
    filename: str,
    kind: str,
    mime: str,
) -> None:
    content = b"\x0e\x10payload" * 1000
    response = await client.post(
        "/api/v1/uploads",
        headers=auth,
        files={"file": (filename, content, "application/octet-stream")},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["kind"] == kind

    [job] = await _jobs(db, user)
    assert job.id == body["job_id"]
    assert job.kind == kind
    path = Path(job.payload["path"])
    assert path.parent == upload_dir / str(user.id)
    assert await anyio.Path(path).read_bytes() == content
    assert path.suffix == Path(filename).suffix.lower()
    assert job.payload == {
        "path": str(path),
        "filename": filename,
        "mime": mime,
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
        "source": "upload",
    }
    status = await client.get(f"/api/v1/jobs/{job.id}", headers=auth)
    assert status.json()["status"] == "queued"


async def test_unsupported_extension_is_rejected(
    client: httpx.AsyncClient, db: AsyncSession, user: User, auth: dict[str, str], upload_dir: Path
) -> None:
    response = await client.post(
        "/api/v1/uploads", headers=auth, files={"file": ("virus.exe", b"MZ" * 100)}
    )
    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {"file": "extension"}
    assert _files(upload_dir) == []
    assert await _jobs(db, user) == []


async def test_missing_file_part(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], upload_dir: Path
) -> None:
    response = await client.post(
        "/api/v1/uploads", headers=auth, data={"other": "x"}, files={"doc": ("a.pdf", b"%PDF")}
    )
    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {"file": "required"}
    assert _files(upload_dir) == []


async def test_empty_file(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], upload_dir: Path
) -> None:
    response = await client.post("/api/v1/uploads", headers=auth, files={"file": ("a.fit", b"")})
    assert response.status_code == 422
    assert response.json()["error"]["fields"] == {"file": "empty"}


async def test_not_multipart(client: httpx.AsyncClient, user: User, auth: dict[str, str]) -> None:
    response = await client.post("/api/v1/uploads", headers=auth, json={"file": "x"})
    assert response.status_code == 422
    assert error_code(response) == "validation_error"


async def test_two_files_are_rejected(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], upload_dir: Path
) -> None:
    response = await client.post(
        "/api/v1/uploads",
        headers=auth,
        files=[("file", ("a.fit", b"1" * 10)), ("file", ("b.fit", b"2" * 10))],
    )
    assert response.status_code == 422
    assert _files(upload_dir) == []


@pytest.fixture
def one_mb_limit(monkeypatch: pytest.MonkeyPatch, upload_dir: Path) -> int:
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    config.get_settings.cache_clear()
    return 1024 * 1024


async def test_file_at_the_limit_is_accepted(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], one_mb_limit: int
) -> None:
    response = await client.post(
        "/api/v1/uploads", headers=auth, files={"file": ("big.fit", b"x" * one_mb_limit)}
    )
    assert response.status_code == 202


async def test_too_large_while_streaming_leaves_no_file(
    client: httpx.AsyncClient,
    db: AsyncSession,
    user: User,
    auth: dict[str, str],
    upload_dir: Path,
    one_mb_limit: int,
) -> None:
    boundary = "testboundary"
    head = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.fit"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n"
    ).encode()

    async def stream() -> AsyncIterator[bytes]:
        yield head
        for _ in range(20):
            yield b"x" * (128 * 1024)
        yield f"\r\n--{boundary}--\r\n".encode()

    # No Content-Length (chunked), so only the streaming check can catch it.
    response = await client.post(
        "/api/v1/uploads",
        headers={**auth, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=stream(),
    )
    assert response.status_code == 413
    assert error_code(response) == "payload_too_large"
    assert _files(upload_dir) == []
    assert await _jobs(db, user) == []


async def test_declared_content_length_over_limit_is_rejected_early(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], one_mb_limit: int
) -> None:
    response = await client.post(
        "/api/v1/uploads",
        headers=auth,
        files={"file": ("big.fit", b"x" * (one_mb_limit + 128 * 1024))},
    )
    assert response.status_code == 413
    assert error_code(response) == "payload_too_large"


async def test_truncated_body_leaves_no_file(
    client: httpx.AsyncClient, user: User, auth: dict[str, str], upload_dir: Path
) -> None:
    boundary = "b0undary"
    body = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a.fit"\r\n\r\n'
    ).encode() + b"x" * 5000
    response = await client.post(
        "/api/v1/uploads",
        headers={**auth, "Content-Type": f"multipart/form-data; boundary={boundary}"},
        content=body,
    )
    assert response.status_code == 422
    assert _files(upload_dir) == []


async def test_unauthenticated_upload_writes_nothing(
    client: httpx.AsyncClient, user: User, upload_dir: Path
) -> None:
    response = await client.post("/api/v1/uploads", files={"file": ("a.fit", b"x" * 100)})
    assert response.status_code == 401
    assert _files(upload_dir) == []
