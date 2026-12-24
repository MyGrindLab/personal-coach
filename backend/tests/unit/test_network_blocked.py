"""Guard: tests can't reach the internet (OpenAI, Garmin, Telegram)."""

from __future__ import annotations

import socket

import httpx
import pytest
from pytest_socket import SocketBlockedError, SocketConnectBlockedError

pytestmark = pytest.mark.filterwarnings("ignore:A test tried to use socket:UserWarning")

_BLOCKED = (SocketBlockedError, SocketConnectBlockedError)


def _blocked_somewhere(exc: BaseException) -> bool:
    """True if a pytest-socket error is anywhere in the cause chain / exception group."""
    if isinstance(exc, _BLOCKED):
        return True
    if isinstance(exc, BaseExceptionGroup):
        return any(_blocked_somewhere(inner) for inner in exc.exceptions)
    for linked in (exc.__cause__, exc.__context__):
        if linked is not None and _blocked_somewhere(linked):
            return True
    return False


def test_raw_socket_to_public_ip_is_blocked() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(_BLOCKED):
            sock.connect(("1.1.1.1", 443))
    finally:
        sock.close()


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1/models",
        "https://personal.connectapi.garmin.com/",
        "https://api.telegram.org/",
    ],
)
async def test_http_clients_cannot_reach_providers(url: str) -> None:
    async with httpx.AsyncClient(timeout=2) as client:
        with pytest.raises(BaseException) as exc_info:  # noqa: PT011
            await client.get(url)
    # Either the connect was blocked, or DNS isn't available at all; never a response.
    assert _blocked_somewhere(exc_info.value) or isinstance(exc_info.value, httpx.ConnectError)
