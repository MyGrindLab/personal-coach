"""Profile interview: declarative questions, deterministic parsing (no LLM), storage.

Non-sensitive answers go to `profiles.data` (shape in design 3); health answers go to the
encrypted `profiles.health_enc` and through the red-flag guard. Skips are recorded in
`profiles.data.skipped` by question key. Functions only flush; the caller commits.
"""

from __future__ import annotations

import enum
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Profile, SafetySource, User
from app.domain.health import safety
from app.i18n import t
from app.notify.base import Button, Keyboard

TEXT_MAX_LEN = 2000
LIST_MAX_ITEMS = 20
LABEL_MAX_LEN = 64


class QType(enum.StrEnum):
    INT = "int"
    FLOAT = "float"
    CHOICE = "choice"
    MULTI = "multi"
    VOLUME = "volume"
    DAYS = "days"
    MINUTES = "minutes"
    TEXT = "text"


@dataclass(frozen=True, slots=True)
class Question:
    key: str
    kind: QType
    options: tuple[str, ...] = ()
    low: float = 0
    high: float = 0
    health: bool = False  # stored in health_enc + red-flag guarded


DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MINUTE_PRESETS = ("30", "45", "60", "90")
NONE_OPTION = "none"

PROFILE_QUESTIONS: tuple[Question, ...] = (
    Question("age", QType.INT, low=10, high=100),
    Question("sex", QType.CHOICE, options=("male", "female")),
    Question("height_cm", QType.FLOAT, low=100, high=250),
    Question("weight_kg", QType.FLOAT, low=25, high=300),
    Question(
        "sports",
        QType.MULTI,
        options=("running", "cycling", "swimming", "strength", "triathlon", "walking", "skiing"),
    ),
    Question("experience", QType.CHOICE, options=("beginner", "intermediate", "advanced")),
    Question("weekly_volume", QType.VOLUME),
    Question("availability_days", QType.DAYS, options=DAYS),
    Question("availability_minutes", QType.MINUTES, options=MINUTE_PRESETS, low=10, high=600),
    Question(
        "equipment",
        QType.MULTI,
        options=(
            "none",
            "dumbbells",
            "kettlebell",
            "barbell",
            "pullup_bar",
            "bands",
            "bike_trainer",
            "treadmill",
        ),
    ),
    Question("location", QType.CHOICE, options=("home", "gym", "outdoors", "mixed")),
)
HEALTH_QUESTIONS: tuple[Question, ...] = (
    Question("injuries", QType.TEXT, health=True),
    Question("health_issues", QType.TEXT, health=True),
    Question("medications", QType.TEXT, health=True),
    Question("preferences", QType.TEXT, health=True),
)
QUESTIONS: tuple[Question, ...] = PROFILE_QUESTIONS + HEALTH_QUESTIONS
BY_KEY: dict[str, Question] = {q.key: q for q in QUESTIONS}

# Callback data (<= 64 bytes): q:<op>:<key>[:<option>]
CB_CHOICE = "q:c"
CB_TOGGLE = "q:t"
CB_DONE = "q:d"
CB_SKIP = "q:s"
CB_CANCEL = "q:x"


def question(key: str) -> Question | None:
    return BY_KEY.get(key)


def index_of(key: str) -> int:
    return QUESTIONS.index(BY_KEY[key])


# --- storage --------------------------------------------------------------------------


async def load(session: AsyncSession, user_id: int) -> Profile:
    profile = await session.get(Profile, user_id)
    if profile is None:
        profile = Profile(user_id=user_id, data={})
        session.add(profile)
        await session.flush()
    return profile


def get_value(profile: Profile, q: Question) -> Any:
    if q.health:
        return (profile.health_enc or {}).get(q.key)
    data = profile.data or {}
    if q.key == "availability_days":
        return (data.get("availability") or {}).get("days")
    if q.key == "availability_minutes":
        return (data.get("availability") or {}).get("minutes")
    return data.get(q.key)


def _set_value(profile: Profile, q: Question, value: Any) -> None:
    """Store (or clear with None) one answer; reassigns the JSON so it persists."""
    if q.health:
        health = dict(profile.health_enc or {})
        health[q.key] = value
        profile.health_enc = health
        return
    data = dict(profile.data or {})
    if q.key in ("availability_days", "availability_minutes"):
        availability = dict(data.get("availability") or {})
        availability["days" if q.key == "availability_days" else "minutes"] = value
        data["availability"] = availability
    else:
        data[q.key] = value
    profile.data = data


def _mark_skipped(profile: Profile, key: str, skipped: bool) -> None:
    data = dict(profile.data or {})
    current = [str(k) for k in data.get("skipped") or []]
    if skipped and key not in current:
        current.append(key)
    elif not skipped and key in current:
        current.remove(key)
    data["skipped"] = current
    profile.data = data


def is_skipped(profile: Profile, key: str) -> bool:
    return key in (profile.data or {}).get("skipped", [])


# --- parsing --------------------------------------------------------------------------

_NUMBER = re.compile(r"(\d+(?:[.,]\d+)?)")
_LIST_SPLIT = re.compile(r"\s*(?:[,;/\n+]|\band\b|\bи\b)\s*")
_DAY_PREFIXES = {
    "mo": "mon", "tu": "tue", "we": "wed", "th": "thu", "fr": "fri", "sa": "sat", "su": "sun",
    "пн": "mon", "по": "mon", "вт": "tue", "ср": "wed", "чт": "thu", "че": "thu",
    "пт": "fri", "пя": "fri", "сб": "sat", "су": "sat", "вс": "sun", "во": "sun",
}  # fmt: skip
_DAY_GROUPS = {
    "weekdays": DAYS[:5], "будни": DAYS[:5],
    "weekends": DAYS[5:], "weekend": DAYS[5:], "выходные": DAYS[5:],
    "everyday": DAYS, "daily": DAYS, "ежедневно": DAYS,
}  # fmt: skip
_SYNONYMS: dict[str, dict[str, str]] = {
    "sports": {
        "run": "running", "бег": "running", "cycl": "cycling", "bike": "cycling",
        "вело": "cycling", "swim": "swimming", "плав": "swimming", "strength": "strength",
        "gym": "strength", "сил": "strength", "зал": "strength", "триатл": "triathlon",
        "triath": "triathlon", "walk": "walking", "ходьб": "walking", "хайк": "walking",
        "ski": "skiing", "лыж": "skiing",
    },
    "equipment": {
        "nothing": "none", "нет": "none", "ничего": "none", "dumbb": "dumbbells",
        "гантел": "dumbbells", "kettle": "kettlebell", "гир": "kettlebell",
        "barb": "barbell", "штанг": "barbell", "pull": "pullup_bar", "турник": "pullup_bar",
        "band": "bands", "резин": "bands", "trainer": "bike_trainer", "станок": "bike_trainer",
        "тренаж": "bike_trainer", "treadm": "treadmill", "дорожк": "treadmill",
    },
}  # fmt: skip


class InvalidAnswer(ValueError):
    pass


def _number(text: str) -> float:
    match = _NUMBER.search(text)
    if match is None:
        raise InvalidAnswer("no number")
    return float(match.group(1).replace(",", "."))


def _in_range(value: float, q: Question) -> float:
    if not q.low <= value <= q.high:
        raise InvalidAnswer("out of range")
    return value


def _option_from_text(q: Question, token: str, lang: str) -> str | None:
    token = token.strip().lower()
    if not token:
        return None
    for option in q.options:
        label = t(f"bot.opt.{q.key}.{option}", lang).lower()
        if token in (option, label) or (len(token) >= 3 and label.startswith(token)):
            return option
    for stem, option in _SYNONYMS.get(q.key, {}).items():
        if stem in token:
            return option
    return None


def parse_days(text: str) -> list[str]:
    days: list[str] = []
    for token in re.split(r"[^\wа-яё]+", text.lower()):
        if not token:
            continue
        group = _DAY_GROUPS.get(token)
        if group is not None:
            days.extend(group)
            continue
        if token.isdigit() and 1 <= int(token) <= 7:
            days.append(DAYS[int(token) - 1])
            continue
        if token in ("и", "and"):
            continue
        day = _DAY_PREFIXES.get(token[:2])
        if day is None:
            raise InvalidAnswer("unknown day")
        days.append(day)
    if not days:
        raise InvalidAnswer("no days")
    return [d for d in DAYS if d in set(days)]


def parse_volume(text: str) -> dict[str, float | None]:
    hours: float | None = None
    km: float | None = None
    unit_re = re.compile(r"(\d+(?:[.,]\d+)?)\s*([a-zа-я]*)", re.IGNORECASE)
    for number, unit in unit_re.findall(text.lower()):
        value = float(number.replace(",", "."))
        if unit.startswith(("km", "к", "k")):
            km = value
        elif unit.startswith(("min", "мин")):
            hours = round(value / 60, 2)
        elif hours is None:
            hours = value
    if hours is None and km is None:
        raise InvalidAnswer("no numbers")
    if (hours is not None and hours > 100) or (km is not None and km > 2000):
        raise InvalidAnswer("out of range")
    return {"hours": hours, "km": km}


def parse_minutes(text: str, q: Question) -> int:
    value = _number(text)
    lowered = text.lower()
    if re.search(r"\d\s*(h|ч|час|hour)", lowered):
        value *= 60
    return int(_in_range(round(value), q))


def parse_answer(q: Question, text: str, lang: str) -> Any:
    """Typed answer → stored value. Raises InvalidAnswer (caller re-asks with a hint)."""
    text = text.strip()
    if not text:
        raise InvalidAnswer("empty")
    if q.kind is QType.INT:
        return int(_in_range(round(_number(text)), q))
    if q.kind is QType.FLOAT:
        value = _number(text)
        if q.key == "height_cm" and value < 3:  # "1.80" (metres)
            value *= 100
        return round(_in_range(value, q), 1)
    if q.kind is QType.CHOICE:
        option = _option_from_text(q, text, lang)
        if option is None:
            raise InvalidAnswer("unknown option")
        return option
    if q.kind is QType.MULTI:
        items: list[str] = []
        for token in _LIST_SPLIT.split(text):
            token = token.strip()
            if not token:
                continue
            items.append(_option_from_text(q, token, lang) or token.lower()[:LABEL_MAX_LEN])
        if not items:
            raise InvalidAnswer("empty")
        return list(dict.fromkeys(items))[:LIST_MAX_ITEMS]
    if q.kind is QType.DAYS:
        return parse_days(text)
    if q.kind is QType.VOLUME:
        return parse_volume(text)
    if q.kind is QType.MINUTES:
        return parse_minutes(text, q)
    return text[:TEXT_MAX_LEN]


def option_value(q: Question, option: str) -> Any:
    """A tapped button → stored value. Raises InvalidAnswer for a foreign option."""
    if q.kind is QType.VOLUME and option == "0":
        return {"hours": 0.0, "km": 0.0}
    if q.kind is QType.TEXT and option == NONE_OPTION:
        return NONE_OPTION
    if q.kind is QType.MINUTES and option in q.options:
        return int(option)
    if q.kind is QType.CHOICE and option in q.options:
        return option
    raise InvalidAnswer("unknown option")


# --- answering ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Answered:
    red_flags: tuple[str, ...] = ()
    health_changed: bool = False


async def store_answer(
    session: AsyncSession, user: User, profile: Profile, q: Question, value: Any
) -> Answered:
    """Store a parsed answer. Health text runs through the red-flag guard (hold + event)."""
    flags: tuple[str, ...] = ()
    changed = False
    if q.health:
        changed = get_value(profile, q) != value
        if isinstance(value, str) and value != NONE_OPTION:
            flags = await safety.guard(session, user, value, SafetySource.ONBOARDING)
    _set_value(profile, q, value)
    _mark_skipped(profile, q.key, False)
    await session.flush()
    return Answered(red_flags=flags, health_changed=changed)


async def skip(session: AsyncSession, profile: Profile, q: Question) -> bool:
    """Record a skip and clear the value. Returns whether a health value was removed."""
    had_health = q.health and get_value(profile, q) not in (None, "")
    _set_value(profile, q, None)
    _mark_skipped(profile, q.key, True)
    await session.flush()
    return had_health


async def toggle(session: AsyncSession, profile: Profile, q: Question, option: str) -> None:
    """Multi-select button: add/remove `option` (stored immediately)."""
    if option not in q.options:
        raise InvalidAnswer("unknown option")
    current = list(get_value(profile, q) or [])
    if option in current:
        current.remove(option)
    else:
        current.append(option)
    if q.kind is QType.DAYS:
        current = [d for d in DAYS if d in current]
    _set_value(profile, q, current)
    _mark_skipped(profile, q.key, False)
    await session.flush()


def has_health_text(profile: Profile | None) -> bool:
    if profile is None:
        return False
    return any(
        isinstance(v, str) and v.strip() and v != NONE_OPTION
        for v in (profile.health_enc or {}).values()
    )


# --- rendering ------------------------------------------------------------------------


def label(q: Question, lang: str) -> str:
    return t(f"bot.q.{q.key}.label", lang)


def _option_label(q: Question, option: str, lang: str) -> str:
    if q.kind is QType.MINUTES:
        return t("coaching.render.minutes", lang, n=option)
    return t(f"bot.opt.{q.key}.{option}", lang)


def format_value(q: Question, value: Any, lang: str) -> str:
    if value in (None, "", [], {}):
        return t("bot.profile.not_set", lang)
    if q.kind in (QType.CHOICE, QType.MULTI, QType.DAYS):
        items = value if isinstance(value, list) else [value]
        return ", ".join(
            _option_label(q, str(i), lang) if str(i) in q.options else str(i) for i in items
        )
    if q.kind is QType.VOLUME and isinstance(value, dict):
        parts = []
        if value.get("hours") is not None:
            parts.append(t("bot.profile.hours", lang, n=_num(value["hours"])))
        if value.get("km") is not None:
            parts.append(t("coaching.render.km", lang, km=_num(value["km"])))
        return ", ".join(parts) or t("bot.profile.not_set", lang)
    if q.kind is QType.MINUTES:
        return t("coaching.render.minutes", lang, n=value)
    if q.kind is QType.TEXT and value == NONE_OPTION:
        return t("bot.q.none_button", lang)
    if q.kind is QType.TEXT:
        text = str(value)
        return text if len(text) <= 200 else text[:199] + "…"
    return _num(value) if isinstance(value, float) else str(value)


def _num(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _cb(op: str, key: str, option: str | None = None) -> str:
    return f"{op}:{key}" + (f":{option}" if option is not None else "")


def _rows(buttons: Sequence[Button], per_row: int) -> Keyboard:
    return [list(buttons[i : i + per_row]) for i in range(0, len(buttons), per_row)]


def keyboard(q: Question, profile: Profile, lang: str, *, editing: bool) -> Keyboard:
    rows: Keyboard = []
    if q.kind in (QType.CHOICE, QType.MINUTES):
        choices = [
            Button(_option_label(q, o, lang), callback_data=_cb(CB_CHOICE, q.key, o))
            for o in q.options
        ]
        rows += _rows(choices, 2 if q.kind is QType.CHOICE else 4)
    elif q.kind in (QType.MULTI, QType.DAYS):
        selected = set(get_value(profile, q) or [])
        buttons = [
            Button(
                ("✓ " if o in selected else "") + _option_label(q, o, lang),
                callback_data=_cb(CB_TOGGLE, q.key, o),
            )
            for o in q.options
        ]
        rows += _rows(buttons, 4 if q.kind is QType.DAYS else 2)
        rows.append([Button(t("bot.q.done", lang), callback_data=_cb(CB_DONE, q.key))])
    elif q.kind is QType.VOLUME:
        rows.append(
            [Button(t("bot.q.volume_zero", lang), callback_data=_cb(CB_CHOICE, q.key, "0"))]
        )
    elif q.kind is QType.TEXT and q.key != "preferences":
        rows.append(
            [Button(t("bot.q.none_button", lang), callback_data=_cb(CB_CHOICE, q.key, NONE_OPTION))]
        )
    last = [Button(t("common.buttons.skip", lang), callback_data=_cb(CB_SKIP, q.key))]
    if editing:
        last.append(Button(t("common.buttons.cancel", lang), callback_data=_cb(CB_CANCEL, q.key)))
    rows.append(last)
    return rows


def ask_text(q: Question, lang: str, *, progress: tuple[int, int] | None = None) -> str:
    prefix = t("bot.q.progress", lang, n=progress[0], total=progress[1]) if progress else ""
    return prefix + t(f"bot.q.{q.key}.ask", lang)


def hint(q: Question, lang: str) -> str:
    return t("onboarding.invalid_answer", lang, hint=t(f"bot.q.{q.key}.hint", lang))


def view_text(profile: Profile | None, lang: str) -> str:
    lines = [t("bot.profile.header", lang)]
    for q in QUESTIONS:
        if profile is not None and is_skipped(profile, q.key):
            value = t("bot.profile.skipped", lang)
        else:
            value = format_value(q, get_value(profile, q) if profile else None, lang)
        lines.append(f"{label(q, lang)}: {value}")
    return "\n".join(lines)


def edit_keyboard(lang: str) -> Keyboard:
    buttons = [Button(label(q, lang), callback_data=f"pe:{q.key}") for q in QUESTIONS]
    return _rows(buttons, 2)
