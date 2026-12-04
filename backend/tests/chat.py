"""Canned `ChatReply` payloads for FakeLLM (`Purpose.CHAT_REPLY`)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.coach.schemas import ProfileUpdates


def updates(**fields: Any) -> dict[str, Any]:
    """A `ProfileUpdates` payload: every field null except `fields`."""
    data: dict[str, Any] = dict.fromkeys(ProfileUpdates.model_fields)
    unknown = set(fields) - set(data)
    assert not unknown, unknown
    data.update(fields)
    return data


def chat_json(
    reply: str = "ok",
    *,
    intent: str = "none",
    checkin: dict[str, Any] | None = None,
    profile_updates: dict[str, Any] | None = None,
    asked_topic: str | None = None,
    declined_topics: Sequence[str] = (),
    mentioned_garmin: bool = False,
) -> dict[str, Any]:
    return {
        "reply": reply,
        "checkin": checkin,
        "profile_updates": profile_updates,
        "intent": intent,
        "asked_topic": asked_topic,
        "declined_topics": list(declined_topics),
        "mentioned_garmin": mentioned_garmin,
    }
