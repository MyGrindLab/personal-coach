"""Process helpers shared by the `bot` and `worker` entrypoints."""

from __future__ import annotations

import asyncio
import signal


def install_shutdown_event() -> asyncio.Event:
    """An event set on SIGTERM/SIGINT (docker stop, Ctrl-C). Call inside the running loop."""
    event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, event.set)
    return event
