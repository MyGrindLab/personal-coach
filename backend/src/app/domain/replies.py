"""Transport-agnostic outgoing messages produced by the conversation flows.

The bot sends them with aiogram; worker jobs send them through a `Notifier`. Buttons are
`notify.base.Button`, so no Telegram types leak into `domain/`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from app.config import get_settings
from app.notify.base import Button, Keyboard


@dataclass(frozen=True, slots=True)
class Reply:
    text: str
    buttons: Keyboard | None = None
    # True: replace the keyboard of the message the button was pressed on (multi-select
    # toggles) instead of sending a new message. `text` is ignored then.
    edit: bool = False


def mini_app_button(text: str, route: str) -> Button | None:
    """A WebApp button to `MINI_APP_URL/#/<route>`; None unless the URL is https (Telegram
    rejects web_app buttons on anything else)."""
    url = get_settings().mini_app_url
    if not url.startswith("https://"):
        return None
    return Button(text, web_app_url=f"{url.rstrip('/')}/#/{route}")


def with_rows(buttons: Keyboard | None, *rows: Sequence[Button | None]) -> Keyboard | None:
    """`buttons` followed by `rows` (None entries and empty rows are dropped)."""
    out: Keyboard = list(buttons or [])
    for row in rows:
        clean = [b for b in row if b is not None]
        if clean:
            out.append(clean)
    return out or None
