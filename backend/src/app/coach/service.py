"""Coach service: the only entry point the bot (T6), worker jobs (T8), and API use for coaching.

Contract for every function here:
- Takes the caller's `AsyncSession` and only flushes; the caller commits.
- Runs the deterministic red-flag guard BEFORE any LLM call on user-provided text.
- Never raises for a missing/invalid/out-of-quota key or a model refusal: it returns a
  message with `status=DEGRADED` and `degraded_reason`, using a deterministic fallback
  where one exists. An invalid key / no quota also marks the OpenAI credential `invalid`.
  Exceptions: `process_document` re-raises `LLMUnavailable` so its job is retried.
- Every generated or adjusted session goes through `domain.plans.validate` (one re-ask
  listing violations, then replacement by rest/mobility).
"""

from __future__ import annotations

import datetime as dt
import enum
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TypeVar

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import prompts, render
from app.coach.context import ContextBundle, activity_line, build_context, local_today
from app.coach.documents import UnsupportedDocument, extract_text, kind_of
from app.coach.schemas import ChatIntent, ChatReply, DocExtract, ExerciseExplanation
from app.db.models import (
    Activity,
    Checkin,
    ConstraintSource,
    Credential,
    CredentialStatus,
    Document,
    DocumentStatus,
    Goal,
    HealthConstraint,
    JobKind,
    Message,
    MessageKind,
    MessageRole,
    PlanSession,
    Profile,
    Provider,
    SafetySource,
    SessionStatus,
    User,
)
from app.db.models import (
    ExerciseExplanation as ExplanationRow,
)
from app.db.models import (
    Plan as PlanRow,
)
from app.domain import checkins as checkins_domain
from app.domain import goals as goals_domain
from app.domain import profile as profile_domain
from app.domain.health import constraints as constraints_domain
from app.domain.health import safety
from app.domain.health.constraints import ConstraintProposals, Rules
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Intensity, Plan, PlanWeek, Session, normalize_exercise_key
from app.domain.plans.validate import (
    check_sessions,
    enforce_plan,
    enforce_sessions,
    violations_prompt,
)
from app.domain.readiness import Readiness, readiness_for
from app.i18n import t
from app.jobs import queue
from app.llm import factory as llm_factory
from app.llm.base import (
    LLMAuthError,
    LLMClient,
    LLMError,
    LLMNotConfigured,
    LLMQuotaError,
    LLMRefusal,
    LLMUnavailable,
    Msg,
    Purpose,
)
from app.logging import get_logger
from app.notify.base import Keyboard

log = get_logger("app.coach")

M = TypeVar("M", bound=BaseModel)

PLAN_DETAIL_DAYS = 14


class Status(enum.StrEnum):
    OK = "ok"
    SAFETY = "safety"  # red flag matched: fixed see-a-doctor message, hold set, no LLM call
    HOLD = "hold"  # training hold active: hold reminder instead of a plan
    DEGRADED = "degraded"  # LLM unusable: fallback/notice (see degraded_reason)


class FailureReason(enum.StrEnum):
    NO_KEY = "no_key"
    KEY_INVALID = "key_invalid"
    QUOTA = "quota"
    UNAVAILABLE = "unavailable"
    REFUSAL = "refusal"


@dataclass
class CoachMessage:
    text: str
    status: Status = Status.OK
    buttons: Keyboard | None = None
    degraded_reason: FailureReason | None = None
    matched_rules: tuple[str, ...] = ()


@dataclass
class ChatOutcome:
    message: CoachMessage
    intent: ChatIntent = ChatIntent.NONE
    checkin: Checkin | None = None
    profile_changed: tuple[str, ...] = ()

    @property
    def plan_change_request(self) -> bool:
        return self.intent is ChatIntent.PLAN_CHANGE


@dataclass
class GoalOutcome:
    message: CoachMessage
    goal: Goal | None = None
    assessment: goals_domain.GoalAssessment | None = None


@dataclass
class PlanOutcome:
    message: CoachMessage
    plan: PlanRow | None = None
    body: Plan | None = None
    replaced: int = 0


@dataclass
class AdjustOutcome:
    session: Session | None
    changed: bool = False
    replaced: int = 0
    degraded_reason: FailureReason | None = None


@dataclass
class WeekOutcome:
    status: Status
    sessions: list[PlanSession] = field(default_factory=list)
    replaced: int = 0
    degraded_reason: FailureReason | None = None


@dataclass
class DocumentOutcome:
    message: CoachMessage
    document: Document | None = None
    constraints: list[HealthConstraint] = field(default_factory=list)
    red_flags: tuple[str, ...] = ()


@dataclass
class ConstraintsOutcome:
    message: CoachMessage
    constraints: list[HealthConstraint] = field(default_factory=list)


# --- shared helpers -----------------------------------------------------------------


def _lang(user: User) -> str:
    return str(user.language)


def failure_notice(reason: FailureReason, lang: str) -> str:
    """User-facing fallback text for an unusable LLM (missing/invalid key, no quota, ...)."""
    if reason is FailureReason.KEY_INVALID:
        return t("coach.key_invalid", lang, provider="OpenAI")
    return t(f"coaching.failure.{reason.value}", lang)


async def _failure(session: AsyncSession, user: User, exc: LLMError) -> FailureReason:
    """Map an LLM error; invalid key / no quota marks the credential `invalid`."""
    if isinstance(exc, LLMAuthError | LLMQuotaError):
        reason = FailureReason.KEY_INVALID if isinstance(exc, LLMAuthError) else FailureReason.QUOTA
        credential = await session.get(Credential, (user.id, Provider.OPENAI))
        if credential is not None:
            credential.status = CredentialStatus.INVALID
            credential.last_error = reason.value
            await session.flush()
    elif isinstance(exc, LLMNotConfigured):
        reason = FailureReason.NO_KEY
    elif isinstance(exc, LLMRefusal):
        reason = FailureReason.REFUSAL
    else:
        reason = FailureReason.UNAVAILABLE
    log.warning("coach.llm_failed", user_id=user.id, reason=reason.value, error=type(exc).__name__)
    return reason


def _degraded(reason: FailureReason, lang: str, fallback: str | None = None) -> CoachMessage:
    notice = failure_notice(reason, lang)
    text = f"{fallback}\n\n{notice}" if fallback else notice
    return CoachMessage(text=text, status=Status.DEGRADED, degraded_reason=reason)


def safety_reply(lang: str, matched: Sequence[str] = ()) -> CoachMessage:
    """The fixed localized stop-training / see-a-doctor message (+ "cleared" button)."""
    return CoachMessage(
        text=t("coach.safety_stop", lang),
        status=Status.SAFETY,
        buttons=render.hold_buttons(lang),
        matched_rules=tuple(matched),
    )


def hold_reminder(lang: str) -> CoachMessage:
    return CoachMessage(
        text=t("coach.hold_reminder", lang), status=Status.HOLD, buttons=render.hold_buttons(lang)
    )


async def clear_hold(session: AsyncSession, user: User) -> CoachMessage:
    """`/clearhold` or the "Checked by a doctor / false alarm" button (callback `hold:clear`)."""
    safety.clear_hold(user)
    await session.flush()
    return CoachMessage(text=t("coach.hold_cleared", _lang(user)))


async def _store(
    session: AsyncSession, user_id: int, role: MessageRole, kind: MessageKind, text: str
) -> None:
    session.add(Message(user_id=user_id, role=role, kind=kind, content_enc=text))
    await session.flush()


async def remember(session: AsyncSession, user: User, role: MessageRole, text: str) -> None:
    """Add a chat turn produced outside `chat_reply` (e.g. the app's one-time goal/health
    question and its answer) to the history the coach sees."""
    await _store(session, user.id, role, MessageKind.CHAT, text)


async def _structured_enforced[S: BaseModel](
    llm: LLMClient,
    messages: list[Msg],
    schema: type[S],
    purpose: Purpose,
    sessions_of: Callable[[S], list[Session]],
    rules: Rules,
) -> S:
    """One structured call; if any session violates `rules`, exactly one re-ask listing them."""
    output = await llm.structured(messages, schema, purpose=purpose)
    sessions = sessions_of(output)
    found = check_sessions(sessions, rules)
    if not found:
        return output
    retry = [
        *messages,
        Msg("assistant", output.model_dump_json(by_alias=True)),
        Msg("user", violations_prompt(sessions, found)),
    ]
    try:
        return await llm.structured(retry, schema, purpose=purpose)
    except LLMRefusal:
        return output  # the caller's hard filter replaces what still violates


async def _context(
    session: AsyncSession, user: User, day: dt.date, *, history: bool
) -> ContextBundle:
    return await build_context(session, user, today=day, with_history=history)


def _system(user: User) -> str:
    return prompts.system_prompt(_lang(user), hold=user.training_hold)


# --- chat / check-in ----------------------------------------------------------------


async def _chat_notes(session: AsyncSession, user: User, profile: Profile) -> str:
    """What the coach already asked/suggested and what's unknown, so it never nags."""
    garmin = await session.get(Credential, (user.id, Provider.GARMIN))
    asked = profile_domain.asked(profile)
    if garmin is not None and garmin.status is CredentialStatus.VALID:
        lines = ["Garmin: connected."]
    elif profile_domain.TOPIC_GARMIN in asked:
        lines = ["Garmin: not connected; already suggested, don't suggest it again."]
    else:
        lines = ["Garmin: not connected; not suggested yet."]
    topics = [k for k in asked if k != profile_domain.TOPIC_GARMIN]
    if topics:
        lines.append("Already asked (don't ask again): " + ", ".join(topics) + ".")
    declined = profile_domain.declined_keys(profile)
    if declined:
        lines.append("Declined (never ask): " + ", ".join(declined) + ".")
    lines.append(f"Health status: {profile_domain.health_status(profile)}.")
    return "\nNotes:\n" + "\n".join(lines)


async def _apply_chat_output(
    session: AsyncSession, user: User, profile: Profile, result: ChatReply
) -> profile_domain.Applied:
    applied = profile_domain.Applied()
    if result.profile_updates is not None:
        applied = await profile_domain.apply_updates(
            session, user, profile, result.profile_updates, source=SafetySource.CHAT
        )
    for topic in result.declined_topics[:10]:
        profile_domain.mark_declined(profile, topic)
    if result.asked_topic:
        profile_domain.mark_asked(profile, result.asked_topic)
    if result.mentioned_garmin:
        profile_domain.mark_asked(profile, profile_domain.TOPIC_GARMIN)
    # A red flag already wrote its safety event; extraction would re-guard the same text.
    if applied.health_changed and not applied.red_flags:
        await queue.enqueue_unique(
            session, JobKind.CONSTRAINTS_EXTRACT, user_id=user.id, payload={"source": "profile"}
        )
    await session.flush()
    return applied


async def chat_reply(
    session: AsyncSession, user: User, text: str, *, now: datetime | None = None
) -> ChatOutcome:
    """Free-text chat (any state with a key). One structured call returns the reply plus a
    check-in, explicitly stated profile facts (merged here; health text is guarded and
    re-extracted into constraints), and the athlete's intent for the caller to act on."""
    lang = _lang(user)
    day = local_today(user, now)
    matched = await safety.guard(session, user, text, SafetySource.CHAT)
    if matched:
        await _store(session, user.id, MessageRole.USER, MessageKind.CHAT, text)
        reply = safety_reply(lang, matched)
        await _store(session, user.id, MessageRole.ASSISTANT, MessageKind.CHAT, reply.text)
        return ChatOutcome(message=reply)
    profile = await profile_domain.load(session, user.id)
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=True)
        task = prompts.task(Purpose.CHAT_REPLY) + await _chat_notes(session, user, profile)
        messages = bundle.messages(_system(user), task, text)
        result = await llm.structured(messages, ChatReply, purpose=Purpose.CHAT_REPLY)
    except LLMError as exc:
        reason = await _failure(session, user, exc)
        await _store(session, user.id, MessageRole.USER, MessageKind.CHAT, text)
        return ChatOutcome(message=_degraded(reason, lang))
    await _store(session, user.id, MessageRole.USER, MessageKind.CHAT, text)
    checkin = None
    if result.checkin is not None and not result.checkin.is_empty():
        checkin = await checkins_domain.record(session, user.id, day, text, result.checkin)
    applied = await _apply_chat_output(session, user, profile, result)
    if applied.red_flags:
        reply = safety_reply(lang, applied.red_flags)
        await _store(session, user.id, MessageRole.ASSISTANT, MessageKind.CHAT, reply.text)
        return ChatOutcome(message=reply, checkin=checkin, profile_changed=applied.changed)
    await _store(session, user.id, MessageRole.ASSISTANT, MessageKind.CHAT, result.reply)
    return ChatOutcome(
        message=CoachMessage(text=result.reply),
        intent=result.intent,
        checkin=checkin,
        profile_changed=applied.changed,
    )


async def submit_checkin(
    session: AsyncSession, user: User, text: str, *, now: datetime | None = None
) -> ChatOutcome:
    """`/checkin` answer. Always stores the check-in (parsed=None if the LLM is unusable)."""
    lang = _lang(user)
    day = local_today(user, now)
    matched = await safety.guard(session, user, text, SafetySource.CHECKIN)
    if matched:
        row = await checkins_domain.record(session, user.id, day, text, None, red_flag=True)
        return ChatOutcome(message=safety_reply(lang, matched), checkin=row)
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=False)
        messages = bundle.messages(_system(user), prompts.CHECKIN_TASK, text)
        result = await llm.structured(messages, ChatReply, purpose=Purpose.CHAT_REPLY)
    except LLMError as exc:
        reason = await _failure(session, user, exc)
        row = await checkins_domain.record(session, user.id, day, text, None)
        return ChatOutcome(
            message=_degraded(reason, lang, t("coaching.checkin_saved", lang)), checkin=row
        )
    row = await checkins_domain.record(session, user.id, day, text, result.checkin)
    return ChatOutcome(
        message=CoachMessage(text=result.reply),
        intent=ChatIntent.PLAN_CHANGE
        if result.intent is ChatIntent.PLAN_CHANGE
        else ChatIntent.NONE,
        checkin=row,
    )


# --- goal / plan --------------------------------------------------------------------


async def assess_goal(
    session: AsyncSession, user: User, text: str, *, now: datetime | None = None
) -> GoalOutcome:
    """GOAL step: parse + realism check. On success a `proposed` goal is stored; the caller
    then offers "Accept adjusted" / "Keep mine" / "Rephrase" and calls `goals.accept(...)`.
    """
    lang = _lang(user)
    day = local_today(user, now)
    matched = await safety.guard(session, user, text, SafetySource.CHAT)
    if matched:
        return GoalOutcome(message=safety_reply(lang, matched))
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=False)
        task = f"{prompts.task(Purpose.GOAL_ASSESSMENT)}\nToday: {day.isoformat()}."
        messages = bundle.messages(_system(user), task, text)
        assessment = await llm.structured(
            messages, goals_domain.GoalAssessment, purpose=Purpose.GOAL_ASSESSMENT
        )
    except LLMError as exc:
        return GoalOutcome(message=_degraded(await _failure(session, user, exc), lang))
    goal = await goals_domain.create_proposed(session, user.id, text, assessment)
    return GoalOutcome(
        message=CoachMessage(text=render.assessment_text(assessment, lang)),
        goal=goal,
        assessment=assessment,
    )


def _plan_window(day: dt.date) -> tuple[dt.date, dt.date]:
    start = day + dt.timedelta(days=1)
    return start, start + dt.timedelta(days=PLAN_DETAIL_DAYS - 1)


def _clip_plan(plan: Plan, start: dt.date, end: dt.date) -> Plan:
    weeks = [
        week.model_copy(update={"sessions": [s for s in week.sessions if start <= s.date <= end]})
        for week in plan.weeks
    ]
    return plan.model_copy(update={"weeks": weeks})


async def generate_plan(
    session: AsyncSession,
    user: User,
    *,
    change_request: str | None = None,
    health_note: str | None = None,
    now: datetime | None = None,
) -> PlanOutcome:
    """Generate (or regenerate with a change request) a `proposed` plan for the active goal.

    The plan starts tomorrow; only the next 14 days are detailed. `health_note` (e.g.
    `prompts.HEALTH_UNKNOWN_NOTE`) tells the model how much it knows about the athlete's
    health. Accept with `domain.plans.service.accept(session, user.id, plan_id)`.
    """
    lang = _lang(user)
    day = local_today(user, now)
    if change_request:
        matched = await safety.guard(session, user, change_request, SafetySource.CHAT)
        if matched:
            return PlanOutcome(message=safety_reply(lang, matched))
    if user.training_hold:
        return PlanOutcome(message=hold_reminder(lang))
    rules = await constraints_domain.load_rules(session, user)
    start, end = _plan_window(day)
    goal = await goals_domain.active_goal(session, user.id)
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=False)
        task = prompts.task(Purpose.PLAN_GENERATE, start=start.isoformat(), end=end.isoformat())
        if goal is None:
            task += "\n" + prompts.NO_GOAL_NOTE
        if health_note:
            task += "\n" + health_note
        previous = await plans_service.latest_proposed(session, user.id)
        if change_request and previous is not None:
            task += "\nThe athlete asked to change the previous proposal (below). Apply it."
            previous_json = Plan.model_validate(previous.body).model_dump_json(by_alias=True)
            task += f"\nPrevious plan JSON: {previous_json}"
        body = await _structured_enforced(
            llm,
            bundle.messages(_system(user), task, change_request),
            Plan,
            Purpose.PLAN_GENERATE,
            lambda plan: plan.sessions(),
            rules,
        )
    except LLMError as exc:
        return PlanOutcome(message=_degraded(await _failure(session, user, exc), lang))
    body, replaced = enforce_plan(_clip_plan(body, start, end), rules, lang)
    row = await plans_service.save_proposed(
        session, user.id, body, goal_id=goal.id if goal else None
    )
    first_week = body.weeks[0].sessions if body.weeks else []
    return PlanOutcome(
        message=CoachMessage(
            text=render.plan_text(body, lang), buttons=render.exercise_buttons(first_week, lang)
        ),
        plan=row,
        body=body,
        replaced=replaced,
    )


def _week_gap(
    body: Plan, rows: Sequence[PlanSession], week_start: dt.date, end: dt.date
) -> list[dt.date]:
    """Days of week_start..end the active plan doesn't cover yet.

    Covered: a plan week already starts on week_start (the plan detailed this week, or an
    earlier weekly run filled it), a day on or before the plan's last detailed session
    (inside the plan's own window an empty day is a rest day), or a day that already has a
    session row (done/skipped history included).
    """
    if any(week.start_date == week_start for week in body.weeks):
        return []
    horizon = max((s.date for s in body.sessions()), default=None)
    taken = {row.date for row in rows}
    days = (week_start + dt.timedelta(days=n) for n in range((end - week_start).days + 1))
    return [d for d in days if (horizon is None or d > horizon) and d not in taken]


async def plan_next_week(session: AsyncSession, user: User, *, week_start: dt.date) -> WeekOutcome:
    """Weekly job: generate + validate sessions for the days of week_start..+6 the active
    plan doesn't cover yet (see `_week_gap`; a plan accepted mid-week leaves the tail of the
    following week empty) and add them to the plan. Existing sessions are never touched.
    Idempotent (no-op once the week is covered). No LLM call on hold.
    """
    if user.training_hold:
        return WeekOutcome(status=Status.HOLD)
    plan = await plans_service.active_plan(session, user.id)
    if plan is None:
        return WeekOutcome(status=Status.OK)
    end = week_start + dt.timedelta(days=6)
    body = Plan.model_validate(plan.body)
    rows = await plans_service.sessions_between(session, user.id, week_start, end)
    gap = _week_gap(body, rows, week_start, end)
    if not gap:
        return WeekOutcome(status=Status.OK)
    lang = _lang(user)
    rules = await constraints_domain.load_rules(session, user)
    index = max((w.index for w in body.weeks), default=0) + 1
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, week_start - dt.timedelta(days=1), history=False)
        outline = "Plan outline: " + "; ".join(
            f"{p.name} ({p.weeks} wk): {p.focus}" for p in body.phases
        )
        task = prompts.week_task(gap[0], end, index)
        if len(gap) < (end - gap[0]).days + 1:
            task += "\nOnly these dates are free: " + ", ".join(d.isoformat() for d in gap) + "."
        week = await _structured_enforced(
            llm,
            bundle.messages(_system(user), f"{task}\n{outline}"),
            PlanWeek,
            Purpose.PLAN_GENERATE,
            lambda w: w.sessions,
            rules,
        )
    except LLMError as exc:
        return WeekOutcome(
            status=Status.DEGRADED, degraded_reason=await _failure(session, user, exc)
        )
    free = set(gap)
    in_gap = [s for s in week.sessions if s.date in free]
    sessions, replaced = enforce_sessions(in_gap, rules, lang)
    week = week.model_copy(update={"index": index, "start_date": week_start, "sessions": sessions})
    plan.body = body.model_copy(update={"weeks": [*body.weeks, week]}).to_payload()
    added = await plans_service.add_sessions(session, plan, sessions)
    log.info(
        "coach.week_planned",
        user_id=user.id,
        week_start=week_start.isoformat(),
        gap_days=len(gap),
        sessions=len(added),
        replaced=replaced,
    )
    return WeekOutcome(status=Status.OK, sessions=added, replaced=replaced)


# --- daily flow ---------------------------------------------------------------------


def _easier(session_body: Session) -> Session:
    """Deterministic downgrade when the LLM can't adjust: easy, Z<=2, RPE<=4, 70% duration."""
    if session_body.type in ("rest", "mobility"):
        return session_body
    zone = session_body.intensity.hr_zone
    rpe = session_body.intensity.rpe
    blocks = [
        b.model_copy(
            update={
                "exercises": [
                    e
                    for e in b.exercises
                    if not {"high_intensity", "jumping", "heavy_lifting"}.intersection(e.tags)
                ]
            }
        )
        for b in session_body.blocks
    ]
    return session_body.model_copy(
        update={
            "type": "easy" if session_body.type != "strength" else "strength",
            "duration_min": max(10, round(session_body.duration_min * 0.7)),
            "intensity": Intensity(
                hr_zone=min(zone or 2, 2), pace_min_km=None, rpe=min(rpe or 4, 4)
            ),
            "blocks": blocks,
        }
    )


async def _enforce_stored(
    session: AsyncSession, rows: Sequence[PlanSession], rules: Rules, lang: str
) -> list[Session]:
    """Re-validate stored sessions (constraints may have changed since planning)."""
    out: list[Session] = []
    for row in rows:
        body = plans_service.session_body(row)
        if row.status in (SessionStatus.DONE, SessionStatus.SKIPPED):
            out.append(body)  # history is never rewritten
            continue
        [fixed], replaced = enforce_sessions([body], rules, lang)
        if replaced:
            await plans_service.replace_session(session, row, fixed)
        out.append(fixed)
    return out


async def adjust_today(
    session: AsyncSession, user: User, *, day: dt.date | None = None
) -> AdjustOutcome:
    """Adapt the day's planned session to readiness/check-in (LLM, validated).

    Falls back to a deterministic easier version if the LLM is unusable. The stored
    `plan_sessions` row is updated (status `modified`).
    """
    lang = _lang(user)
    day = day or local_today(user)
    rows = [
        r
        for r in await plans_service.sessions_on(session, user.id, day)
        if r.status is SessionStatus.PLANNED
    ]
    if not rows:
        return AdjustOutcome(session=None)
    row = rows[0]
    current = plans_service.session_body(row)
    rules = await constraints_domain.load_rules(session, user)
    reason: FailureReason | None = None
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=False)
        task = prompts.task(Purpose.PLAN_ADJUST_DAY, day=day.isoformat())
        task += f"\nPlanned session JSON: {current.model_dump_json(by_alias=True)}"
        adjusted = await _structured_enforced(
            llm,
            bundle.messages(_system(user), task),
            Session,
            Purpose.PLAN_ADJUST_DAY,
            lambda s: [s],
            rules,
        )
        adjusted = adjusted.model_copy(update={"date": day})
    except LLMError as exc:
        reason = await _failure(session, user, exc)
        adjusted = _easier(current)
    [final], replaced = enforce_sessions([adjusted], rules, lang)
    changed = final != current
    if changed:
        await plans_service.replace_session(session, row, final)
    return AdjustOutcome(session=final, changed=changed, replaced=replaced, degraded_reason=reason)


async def today_message(
    session: AsyncSession, user: User, *, day: dt.date | None = None
) -> CoachMessage:
    """Deterministic `/today`: readiness + today's validated session(s) + exercise buttons."""
    lang = _lang(user)
    day = day or local_today(user)
    if user.training_hold:
        return hold_reminder(lang)
    readiness = await readiness_for(session, user.id, day)
    rules = await constraints_domain.load_rules(session, user)
    sessions = await _enforce_stored(
        session, await plans_service.sessions_on(session, user.id, day), rules, lang
    )
    return CoachMessage(
        text=_today_text(readiness, sessions, lang), buttons=render.exercise_buttons(sessions, lang)
    )


def _today_text(readiness: Readiness, sessions: Sequence[Session], lang: str) -> str:
    lines = [render.readiness_text(readiness, lang)]
    if sessions:
        lines.extend(render.session_text(s, lang) for s in sessions)
    else:
        lines.append(t("coaching.no_session_today", lang))
    return "\n\n".join(lines)


async def morning_message(
    session: AsyncSession, user: User, *, day: dt.date | None = None
) -> CoachMessage:
    """Morning job text. Hold → hold reminder. Low readiness or pain → `adjust_today` first.
    LLM unusable → deterministic template (readiness numbers + planned session) + notice.
    """
    lang = _lang(user)
    day = day or local_today(user)
    if user.training_hold:
        return hold_reminder(lang)
    readiness = await readiness_for(session, user.id, day)
    rules = await constraints_domain.load_rules(session, user)
    rows = await plans_service.sessions_on(session, user.id, day)
    sessions = await _enforce_stored(session, rows, rules, lang)
    checkin = await checkins_domain.latest_on(session, user.id, day)
    if sessions and (readiness.label == "low" or checkins_domain.has_pain(checkin)):
        adjusted = await adjust_today(session, user, day=day)
        if adjusted.session is not None:
            sessions = [
                plans_service.session_body(r)
                for r in await plans_service.sessions_on(session, user.id, day)
            ]
    buttons = render.exercise_buttons(sessions, lang)
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=False)
        task = prompts.task(Purpose.MORNING, day=day.isoformat())
        task += "\nToday's sessions:\n" + (
            "\n".join(s.model_dump_json(by_alias=True) for s in sessions) or "none"
        )
        text = await llm.text(bundle.messages(_system(user), task), purpose=Purpose.MORNING)
        message = CoachMessage(text=text, buttons=buttons)
    except LLMError as exc:
        message = _degraded(
            await _failure(session, user, exc), lang, _today_text(readiness, sessions, lang)
        )
        message.buttons = buttons
    await _store(session, user.id, MessageRole.ASSISTANT, MessageKind.MORNING, message.text)
    return message


async def review_message(session: AsyncSession, user: User, activity_id: int) -> CoachMessage:
    """Post-workout review for a newly synced activity. Sets `activities.reviewed_at`."""
    lang = _lang(user)
    activity = await session.get(Activity, activity_id)
    if activity is None or activity.user_id != user.id:
        raise LookupError(f"activity {activity_id}")
    tz_day = local_today(user, activity.start_time)
    planned = [
        plans_service.session_body(r)
        for r in await plans_service.sessions_on(session, user.id, tz_day)
    ]
    fallback = t("coaching.review_fallback", lang, summary=activity_line(activity))
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, tz_day, history=False)
        task = prompts.task(Purpose.REVIEW)
        task += f"\nWorkout: {activity_line(activity)}"
        if activity.laps:
            task += f"\nLaps: {str(activity.laps)[:1500]}"
        task += "\nPlanned that day: " + (
            "; ".join(s.model_dump_json(by_alias=True) for s in planned) or "nothing"
        )
        text = await llm.text(bundle.messages(_system(user), task), purpose=Purpose.REVIEW)
        message = CoachMessage(text=text)
    except LLMError as exc:
        message = _degraded(await _failure(session, user, exc), lang, fallback)
    activity.reviewed_at = datetime.now(UTC)
    await _store(session, user.id, MessageRole.ASSISTANT, MessageKind.REVIEW, message.text)
    return message


@dataclass(frozen=True)
class WeekStats:
    planned: int
    done: int
    minutes: int
    km: float
    load: float


async def week_stats(
    session: AsyncSession, user_id: int, start: dt.date, end: dt.date
) -> WeekStats:
    rows = await plans_service.sessions_between(session, user_id, start, end)
    planned = [r for r in rows if r.payload.get("type") != "rest"]
    done = [r for r in planned if r.status is SessionStatus.DONE]
    activities = list(
        await session.scalars(
            select(Activity).where(
                Activity.user_id == user_id,
                Activity.start_time
                >= datetime.combine(start, dt.time(), UTC) - dt.timedelta(hours=14),
                Activity.start_time
                < datetime.combine(end + dt.timedelta(days=1), dt.time(), UTC)
                + dt.timedelta(hours=12),
            )
        )
    )
    return WeekStats(
        planned=len(planned),
        done=len(done),
        minutes=round(sum(a.duration_s or 0 for a in activities) / 60),
        km=round(sum(a.distance_m or 0 for a in activities) / 1000, 1),
        load=round(sum(a.training_load or 0 for a in activities)),
    )


async def weekly_message(
    session: AsyncSession, user: User, *, day: dt.date | None = None
) -> CoachMessage:
    """Sunday summary of the week ending `day` (Mon..day). Hold → stats + hold reminder."""
    lang = _lang(user)
    day = day or local_today(user)
    start = day - dt.timedelta(days=day.weekday())
    stats = await week_stats(session, user.id, start, day)
    stats_text = t(
        "coaching.weekly_stats",
        lang,
        done=stats.done,
        planned=stats.planned,
        minutes=stats.minutes,
        km=stats.km,
        load=stats.load,
    )
    if user.training_hold:
        hold = hold_reminder(lang)
        hold.text = f"{stats_text}\n\n{hold.text}"
        return hold
    try:
        llm = await llm_factory.for_user(session, user.id)
        bundle = await _context(session, user, day, history=False)
        task = (
            f"{prompts.task(Purpose.WEEKLY)}\nWeek {start.isoformat()}..{day.isoformat()}: {stats}"
        )
        text = await llm.text(bundle.messages(_system(user), task), purpose=Purpose.WEEKLY)
        message = CoachMessage(text=text)
    except LLMError as exc:
        message = _degraded(await _failure(session, user, exc), lang, stats_text)
    await _store(session, user.id, MessageRole.ASSISTANT, MessageKind.WEEKLY, message.text)
    return message


# --- exercise explanations ----------------------------------------------------------


async def _exercise_name(session: AsyncSession, user_id: int, key: str) -> str | None:
    rows = await session.scalars(
        select(PlanSession)
        .where(PlanSession.user_id == user_id)
        .order_by(PlanSession.date.desc())
        .limit(60)
    )
    for row in rows:
        for block in row.payload.get("blocks") or []:
            for exercise in block.get("exercises") or []:
                if exercise.get("exercise_key") == key and exercise.get("name"):
                    return str(exercise["name"])
    return None


async def explain_exercise(
    session: AsyncSession, user: User, exercise_key: str, *, name: str | None = None
) -> CoachMessage:
    """Callback `ex:<exercise_key>`. Shared cache by (exercise_key, language) (design H4)."""
    lang = _lang(user)
    key = normalize_exercise_key(exercise_key)
    cached = await session.get(ExplanationRow, (key, lang))
    if cached is not None:
        content = ExerciseExplanation.model_validate(cached.content)
        title = str(cached.content.get("name") or name or key)
        return CoachMessage(text=render.explanation_text(title, content, lang))
    title = name or await _exercise_name(session, user.id, key) or key.replace("_", " ")
    try:
        llm = await llm_factory.for_user(session, user.id)
        messages = [
            Msg("system", prompts.system_prompt(lang, hold=False)),
            Msg("user", prompts.task(Purpose.EXERCISE_EXPLAIN, exercise_key=key, name=title)),
        ]
        content = await llm.structured(
            messages, ExerciseExplanation, purpose=Purpose.EXERCISE_EXPLAIN
        )
    except LLMError as exc:
        return _degraded(await _failure(session, user, exc), lang)
    payload = {**content.model_dump(mode="json"), "name": title}
    await session.execute(
        insert(ExplanationRow)
        .values(exercise_key=key, language=lang, content=payload)
        .on_conflict_do_nothing(index_elements=["exercise_key", "language"])
    )
    return CoachMessage(text=render.explanation_text(title, content, lang))


# --- health documents and constraints -----------------------------------------------


def _constraints_list(rows: Sequence[HealthConstraint]) -> str:
    return "\n".join(f"• {constraints_domain.render_constraint(c)}" for c in rows)


async def process_document(
    session: AsyncSession, user: User, document_id: int, data: bytes
) -> DocumentOutcome:
    """`document` job: extract text (pdf/image/text) → red-flag guard → `doc_extract` →
    summary + constraints applied immediately (H3). Never blocks the upload on a red flag:
    it adds a `no_training` constraint, logs a safety event, and tells the user.

    Raises `LLMUnavailable` (transient) so the job is retried; everything else is handled.
    """
    lang = _lang(user)
    document = await session.get(Document, document_id)
    if document is None or document.user_id != user.id:
        raise LookupError(f"document {document_id}")
    try:
        kind = kind_of(document.filename, document.mime)
    except UnsupportedDocument:
        document.status = DocumentStatus.FAILED
        await session.flush()
        return DocumentOutcome(
            message=CoachMessage(text=t("coaching.doc_unsupported", lang), status=Status.DEGRADED),
            document=document,
        )
    llm: LLMClient | None
    try:
        llm = await llm_factory.for_user(session, user.id)
    except LLMNotConfigured:
        llm = None
    if llm is None and kind == "image":
        document.status = DocumentStatus.FAILED
        await session.flush()
        return DocumentOutcome(message=_degraded(FailureReason.NO_KEY, lang), document=document)
    try:
        text = await extract_text(
            data, filename=document.filename, mime=document.mime, llm=llm or _NoLLM()
        )
    except UnsupportedDocument:
        document.status = DocumentStatus.FAILED
        await session.flush()
        return DocumentOutcome(
            message=CoachMessage(text=t("coaching.doc_unsupported", lang), status=Status.DEGRADED),
            document=document,
        )
    except LLMUnavailable:
        raise
    except LLMError as exc:
        document.status = DocumentStatus.FAILED
        await session.flush()
        return DocumentOutcome(
            message=_degraded(await _failure(session, user, exc), lang), document=document
        )
    document.text_enc = text

    red_flags = safety.match_red_flags(text)
    added: list[HealthConstraint] = []
    lines: list[str] = []
    if red_flags:
        await safety.record_event(session, user.id, SafetySource.DOCUMENT, red_flags)
        row = await constraints_domain.add_no_training(
            session,
            user.id,
            source=ConstraintSource.DOCUMENT,
            description=t("coaching.doc_red_flag_constraint", lang, filename=document.filename),
            document_id=document.id,
        )
        if row is not None:
            added.append(row)
        lines.append(t("coaching.doc_red_flag", lang))

    if llm is None or not text.strip():
        document.status = DocumentStatus.FAILED if llm is None else DocumentStatus.DONE
        await session.flush()
        if llm is None:
            lines.append(failure_notice(FailureReason.NO_KEY, lang))
        else:
            lines.append(t("coaching.doc_empty", lang))
        return DocumentOutcome(
            message=CoachMessage(text="\n\n".join(lines), status=Status.DEGRADED, buttons=None),
            document=document,
            constraints=added,
            red_flags=red_flags,
        )

    try:
        messages = [
            Msg("system", prompts.system_prompt(lang, hold=False)),
            Msg("user", f"{prompts.task(Purpose.DOC_EXTRACT)}\n\nDocument text:\n{text}"),
        ]
        extract = await llm.structured(messages, DocExtract, purpose=Purpose.DOC_EXTRACT)
    except LLMUnavailable:
        raise
    except LLMError as exc:
        document.status = DocumentStatus.FAILED
        await session.flush()
        lines.append(failure_notice(await _failure(session, user, exc), lang))
        return DocumentOutcome(
            message=CoachMessage(text="\n\n".join(lines), status=Status.DEGRADED),
            document=document,
            constraints=added,
            red_flags=red_flags,
        )
    document.summary_enc = extract.summary
    if not red_flags:
        findings = _llm_findings(extract.red_flags)
        if findings:
            # The regex missed what the model found: same handling as a regex hit on a document
            # (no_training constraint + safety event + notice; no hold). The event stores a
            # rule id only; the findings live in the encrypted constraint description.
            red_flags = (LLM_DOC_RED_FLAG,)
            await safety.record_event(session, user.id, SafetySource.DOCUMENT, red_flags)
            listed = "; ".join(findings)
            row = await constraints_domain.add_no_training(
                session,
                user.id,
                source=ConstraintSource.DOCUMENT,
                description=t(
                    "coaching.doc_llm_red_flag_constraint",
                    lang,
                    filename=document.filename,
                    findings=listed,
                ),
                document_id=document.id,
            )
            if row is not None:
                added.append(row)
            lines.append(t("coaching.doc_llm_red_flag", lang, findings=listed))
    added += await constraints_domain.add_proposals(
        session,
        user.id,
        extract.constraints,
        source=ConstraintSource.DOCUMENT,
        document_id=document.id,
    )
    document.status = DocumentStatus.DONE
    await session.flush()
    lines.insert(
        0, t("coaching.doc_done", lang, filename=document.filename, summary=extract.summary)
    )
    if added:
        lines.append(t("coaching.constraints_added", lang) + "\n" + _constraints_list(added))
    return DocumentOutcome(
        message=CoachMessage(
            text="\n\n".join(lines),
            status=Status.SAFETY if red_flags else Status.OK,
            matched_rules=red_flags,
        ),
        document=document,
        constraints=added,
        red_flags=red_flags,
    )


LLM_DOC_RED_FLAG = "llm_doc_flag"
"""Safety-event rule id for red flags reported by `doc_extract` but missed by the regex guard."""

_MAX_FINDINGS = 5
_MAX_FINDING_LEN = 80


def _llm_findings(raw: Sequence[str]) -> list[str]:
    """Clean, de-duplicated, bounded list of the model's red-flag findings."""
    findings: dict[str, str] = {}
    for item in raw:
        cleaned = " ".join(item.split())[:_MAX_FINDING_LEN].strip()
        if cleaned:
            findings.setdefault(cleaned.casefold(), cleaned)
    return list(findings.values())[:_MAX_FINDINGS]


class _NoLLM:
    """Stand-in for text/PDF extraction without a key; vision is unavailable."""

    async def text(self, messages: list[Msg], *, purpose: Purpose) -> str:
        raise LLMNotConfigured("no key")

    async def structured(self, messages: list[Msg], schema: type[M], *, purpose: Purpose) -> M:
        raise LLMNotConfigured("no key")

    async def image_to_text(self, image: bytes, mime: str, *, purpose: Purpose) -> str:
        raise LLMNotConfigured("no key")

    async def validate_key(self) -> None:
        raise LLMNotConfigured("no key")


def _health_text(profile: Profile | None) -> str:
    if profile is None or not profile.health_enc:
        return ""
    return "\n".join(
        f"{key}: {value}"
        for key, value in profile.health_enc.items()
        if value not in (None, "", [], {})
    )


async def extract_profile_constraints(session: AsyncSession, user: User) -> ConstraintsOutcome:
    """`constraints_extract` job (CONNECT exit hook, profile health edits): health answers →
    constraints (replacing earlier `profile`-sourced ones). Red-flag guard first.
    """
    lang = _lang(user)
    text = _health_text(await session.get(Profile, user.id))
    if not text:
        await constraints_domain.replace_profile_constraints(session, user.id, [])
        return ConstraintsOutcome(message=CoachMessage(text=""))
    matched = await safety.guard(session, user, text, SafetySource.ONBOARDING)
    if matched:
        return ConstraintsOutcome(message=safety_reply(lang, matched))
    try:
        llm = await llm_factory.for_user(session, user.id)
        messages = [
            Msg("system", prompts.system_prompt(lang, hold=user.training_hold)),
            Msg("user", f"{prompts.task(Purpose.CONSTRAINTS_EXTRACT)}\n\nHealth answers:\n{text}"),
        ]
        proposals = await llm.structured(
            messages, ConstraintProposals, purpose=Purpose.CONSTRAINTS_EXTRACT
        )
    except LLMError as exc:
        return ConstraintsOutcome(message=_degraded(await _failure(session, user, exc), lang))
    added = await constraints_domain.replace_profile_constraints(session, user.id, proposals.items)
    text_out = (
        t("coaching.constraints_added", lang) + "\n" + _constraints_list(added) if added else ""
    )
    return ConstraintsOutcome(message=CoachMessage(text=text_out), constraints=added)
