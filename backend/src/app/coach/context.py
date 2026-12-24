"""Context assembly (design 5.4): compact text blocks in priority order under a token budget.

Priority (1 = most important). Truncation trims from the bottom first: chat history
(oldest message first), then documents, check-ins, activities, metrics, plan, readiness,
goal, profile, each line by line (oldest/least important line first). Block 1 (HARD
constraints + hold + health notes) is never trimmed.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    Activity,
    DailyMetric,
    Document,
    DocumentStatus,
    Message,
    MessageKind,
    MessageRole,
    PlanSession,
    Profile,
    User,
)
from app.domain import checkins as checkins_domain
from app.domain import goals as goals_domain
from app.domain.health.constraints import active_constraints, render_constraint
from app.domain.plans import service as plans_service
from app.domain.readiness import Readiness, readiness_for
from app.llm.base import Msg

DEFAULT_BUDGET_TOKENS = 6000
CHARS_PER_TOKEN = 3  # conservative for mixed RU/EN text
HISTORY_LIMIT = 20
METRIC_DAYS = 14
ACTIVITY_LIMIT = 10
CHECKIN_LIMIT = 7
DOCUMENT_LIMIT = 3
DOCUMENT_SUMMARY_CHARS = 800
HEALTH_NOTE_CHARS = 400


def estimate_tokens(text: str) -> int:
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


def local_today(user: User, now: datetime | None = None) -> dt.date:
    try:
        tz = ZoneInfo(user.timezone)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo("UTC")
    return (now or datetime.now(UTC)).astimezone(tz).date()


@dataclass
class Block:
    priority: int
    title: str
    lines: list[str]
    header: str | None = None  # kept while any line remains (e.g. a table header)
    required: bool = False

    def render(self) -> str:
        if not self.lines:
            return ""
        body = "\n".join([self.header, *self.lines] if self.header else self.lines)
        return f"## {self.title}\n{body}"


@dataclass
class ContextData:
    """Everything the bundle needs, already loaded. Lines are ordered least important first."""

    lang: str
    today: dt.date
    hold: bool = False
    constraints: list[str] = field(default_factory=list)
    health_notes: list[str] = field(default_factory=list)
    profile: list[str] = field(default_factory=list)
    goal: list[str] = field(default_factory=list)
    readiness: list[str] = field(default_factory=list)
    plan: list[str] = field(default_factory=list)
    metrics: list[str] = field(default_factory=list)
    activities: list[str] = field(default_factory=list)
    checkins: list[str] = field(default_factory=list)
    documents: list[str] = field(default_factory=list)
    history: list[Msg] = field(default_factory=list)  # oldest first


@dataclass
class ContextBundle:
    blocks: list[Block]
    history: list[Msg]
    dropped_history: int = 0

    def text(self) -> str:
        return "\n\n".join(r for r in (b.render() for b in self.blocks) if r)

    def block(self, title: str) -> Block | None:
        return next((b for b in self.blocks if b.title == title), None)

    def messages(self, system: str, task: str, user_text: str | None = None) -> list[Msg]:
        """[system: prompt + context + task] + chat history + [user: text, or the task itself]."""
        system_text = f"{system}\n# Context\n{self.text()}\n\n# Task\n{task}"
        final = user_text if user_text is not None else task
        return [Msg("system", system_text), *self.history, Msg("user", final)]

    def tokens(self) -> int:
        return estimate_tokens(self.text()) + sum(estimate_tokens(m.content) for m in self.history)


TITLE_CONSTRAINTS = "HARD health constraints (never exceed)"
TITLE_PROFILE = "Profile"
TITLE_GOAL = "Goal"
TITLE_READINESS = "Readiness today"
TITLE_PLAN = "Plan this week"
TITLE_METRICS = "Daily metrics (last 14 days)"
TITLE_ACTIVITIES = "Recent activities"
TITLE_CHECKINS = "Recent check-ins"
TITLE_DOCUMENTS = "Medical documents (summaries)"


def assemble(data: ContextData, *, budget_tokens: int = DEFAULT_BUDGET_TOKENS) -> ContextBundle:
    """Pure: build blocks from `data` and trim to `budget_tokens`."""
    hard = [*data.constraints] or ["none recorded"]
    hard.insert(0, f"training_hold: {'YES — no training prescriptions' if data.hold else 'no'}")
    hard.extend(f"health note (user): {note}" for note in data.health_notes)
    blocks = [
        Block(1, TITLE_CONSTRAINTS, hard, required=True),
        Block(2, TITLE_PROFILE, list(data.profile)),
        Block(3, TITLE_GOAL, list(data.goal)),
        Block(4, TITLE_READINESS, list(data.readiness)),
        Block(5, TITLE_PLAN, list(data.plan)),
        Block(
            6,
            TITLE_METRICS,
            list(data.metrics),
            header="date | sleep_h | sleep_score | hrv | bb_max | rhr | stress | steps",
        ),
        Block(7, TITLE_ACTIVITIES, list(data.activities)),
        Block(8, TITLE_CHECKINS, list(data.checkins)),
        Block(9, TITLE_DOCUMENTS, list(data.documents)),
    ]
    bundle = ContextBundle(blocks=blocks, history=list(data.history))
    _trim(bundle, budget_tokens)
    return bundle


def _trim(bundle: ContextBundle, budget_tokens: int) -> None:
    total = bundle.tokens()
    while total > budget_tokens and bundle.history:
        dropped = bundle.history.pop(0)
        bundle.dropped_history += 1
        total -= estimate_tokens(dropped.content)
    for block in sorted(bundle.blocks, key=lambda b: -b.priority):
        if block.required:
            continue
        while total > budget_tokens and block.lines:
            block.lines.pop(0)
            total = bundle.tokens()
        if total <= budget_tokens:
            return


# --- loading ----------------------------------------------------------------------


def _fmt(value: Any, digits: int = 1) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _jsonish(value: Any) -> str:
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _profile_lines(profile: Profile | None) -> tuple[list[str], list[str]]:
    if profile is None:
        return [], []
    data = dict(profile.data or {})
    skipped = set(data.pop("skipped", None) or [])
    lines = [
        f"{key}: {_jsonish(value)}"
        for key, value in data.items()
        if key not in skipped and value not in (None, "", [], {})
    ]
    notes: list[str] = []
    for key, value in (profile.health_enc or {}).items():
        if value in (None, "", [], {}):
            continue
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        notes.append(f"{key}: {text[:HEALTH_NOTE_CHARS]}")
    # Least important first: profile lines are trimmed from the start.
    return list(reversed(lines)), notes


def _readiness_lines(readiness: Readiness) -> list[str]:
    head = (
        f"score {readiness.score if readiness.score is not None else 'unknown'} ({readiness.label})"
    )
    factors = [
        f"{f.name}: {f.value} (baseline {_fmt(f.baseline)}) → {f.effect}" for f in readiness.factors
    ]
    return [*reversed(factors), head]


def session_line(row_date: dt.date, payload: dict[str, Any], status: str, today: dt.date) -> str:
    intensity = payload.get("intensity") or {}
    parts = [
        f"{row_date.isoformat()} {row_date.strftime('%a')}",
        "TODAY" if row_date == today else "",
        f"[{status}]",
        f"{payload.get('type', '?')}/{payload.get('sport', '?')}",
        f"'{payload.get('title', '')}'",
        f"{payload.get('duration_min', '?')} min",
    ]
    if intensity.get("hr_zone") is not None:
        parts.append(f"Z{intensity['hr_zone']}")
    if intensity.get("rpe") is not None:
        parts.append(f"RPE {intensity['rpe']}")
    pace = intensity.get("pace_min_km")
    if isinstance(pace, dict):
        parts.append(f"pace {pace.get('from')}-{pace.get('to')} min/km")
    keys = [
        e.get("exercise_key")
        for block in payload.get("blocks") or []
        for e in (block.get("exercises") or [])
    ]
    if keys:
        parts.append("exercises: " + ", ".join(str(k) for k in keys[:8]))
    return " ".join(p for p in parts if p)


def _plan_lines(rows: Sequence[PlanSession], today: dt.date) -> list[str]:
    lines = [session_line(r.date, r.payload, str(r.status), today) for r in rows]
    # Keep today and the days around it longest: drop the furthest days first.
    return sorted(lines, key=lambda line: -abs((dt.date.fromisoformat(line[:10]) - today).days))


def _metric_line(m: DailyMetric) -> str:
    sleep_h = m.sleep_s / 3600 if m.sleep_s is not None else None
    return " | ".join(
        [
            m.date.isoformat(),
            _fmt(sleep_h),
            _fmt(m.sleep_score),
            _fmt(m.hrv_avg, 0),
            _fmt(m.bb_max),
            _fmt(m.resting_hr),
            _fmt(m.stress_avg),
            _fmt(m.steps),
        ]
    )


def activity_line(a: Activity) -> str:
    parts = [
        a.start_time.date().isoformat(),
        a.sport or "?",
        f"{round((a.duration_s or 0) / 60)} min" if a.duration_s else "",
        f"{(a.distance_m or 0) / 1000:.1f} km" if a.distance_m else "",
        f"avgHR {a.avg_hr}" if a.avg_hr else "",
        f"maxHR {a.max_hr}" if a.max_hr else "",
        f"load {a.training_load:.0f}" if a.training_load is not None else "",
    ]
    if a.hr_zone_s:
        minutes = "/".join(str(round(float(s) / 60)) for s in a.hr_zone_s)
        parts.append(f"zones min {minutes}")
    return " ".join(p for p in parts if p)


def _checkin_line(row_date: dt.date, parsed: dict[str, Any] | None, text: str) -> str:
    parsed = parsed or {}
    fields = [
        f"{key} {parsed[key]}"
        for key in ("fatigue", "soreness", "mood", "sleep_quality")
        if parsed.get(key) is not None
    ]
    pain = parsed.get("pain_locations") or []
    if pain:
        fields.append("pain: " + ", ".join(map(str, pain)))
    snippet = " ".join(text.split())[:160]
    return f'{row_date.isoformat()} {"; ".join(fields) or "unparsed"} — "{snippet}"'


async def load_data(
    session: AsyncSession, user: User, *, today: dt.date, with_history: bool = True
) -> ContextData:
    lang = str(user.language)
    constraints = await active_constraints(session, user.id)
    profile = await session.get(Profile, user.id)
    profile_lines, health_notes = _profile_lines(profile)

    goal_lines: list[str] = []
    goal = await goals_domain.active_goal(session, user.id)
    if goal is not None:
        goal_lines.append(f"goal: {goal.description} (sport: {goal.sport or '-'})")
        if goal.target:
            goal_lines.append("target: " + json.dumps(goal.target, ensure_ascii=False))
            event = goal.target.get("event_date")
            if isinstance(event, str):
                with contextlib.suppress(ValueError):
                    days_left = (dt.date.fromisoformat(event) - today).days
                    goal_lines.append(f"days to event: {days_left}")
        if goal.assessment:
            goal_lines.append(
                f"assessment: realistic={goal.assessment.get('realistic')}; "
                f"{goal.assessment.get('reason', '')}"
            )
        goal_lines.reverse()

    readiness = await readiness_for(session, user.id, today)
    week_start = today - dt.timedelta(days=today.weekday())
    plan_rows = await plans_service.sessions_between(
        session, user.id, week_start, week_start + dt.timedelta(days=6)
    )

    metrics = list(
        await session.scalars(
            select(DailyMetric)
            .where(
                DailyMetric.user_id == user.id,
                DailyMetric.date.between(today - dt.timedelta(days=METRIC_DAYS - 1), today),
            )
            .order_by(DailyMetric.date)
        )
    )
    activities = list(
        await session.scalars(
            select(Activity)
            .where(Activity.user_id == user.id)
            .order_by(Activity.start_time.desc())
            .limit(ACTIVITY_LIMIT)
        )
    )
    recent_checkins = await checkins_domain.recent(session, user.id, CHECKIN_LIMIT)
    documents = list(
        await session.scalars(
            select(Document)
            .where(Document.user_id == user.id, Document.status == DocumentStatus.DONE)
            .order_by(Document.created_at.desc(), Document.id.desc())
            .limit(DOCUMENT_LIMIT)
        )
    )
    history: list[Msg] = []
    if with_history:
        rows = list(
            await session.scalars(
                select(Message)
                .where(Message.user_id == user.id, Message.kind != MessageKind.ONBOARDING)
                .order_by(Message.created_at.desc(), Message.id.desc())
                .limit(HISTORY_LIMIT)
            )
        )
        history = [
            Msg("user" if m.role is MessageRole.USER else "assistant", m.content_enc)
            for m in reversed(rows)
        ]

    return ContextData(
        lang=lang,
        today=today,
        hold=user.training_hold,
        constraints=[render_constraint(c) for c in constraints],
        health_notes=health_notes,
        profile=profile_lines,
        goal=goal_lines,
        readiness=_readiness_lines(readiness),
        plan=_plan_lines(plan_rows, today),
        metrics=[_metric_line(m) for m in metrics],
        activities=[activity_line(a) for a in reversed(activities)],
        checkins=[
            _checkin_line(c.local_date, c.parsed, c.text_enc) for c in reversed(recent_checkins)
        ],
        documents=[
            f"{d.filename}: {(d.summary_enc or '')[:DOCUMENT_SUMMARY_CHARS]}"
            for d in reversed(documents)
            if d.summary_enc
        ],
        history=history,
    )


async def build_context(
    session: AsyncSession,
    user: User,
    *,
    today: dt.date | None = None,
    with_history: bool = True,
    budget_tokens: int = DEFAULT_BUDGET_TOKENS,
) -> ContextBundle:
    day = today or local_today(user)
    data = await load_data(session, user, today=day, with_history=with_history)
    return assemble(data, budget_tokens=budget_tokens)
