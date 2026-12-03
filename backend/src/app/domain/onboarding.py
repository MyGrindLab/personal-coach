"""Onboarding state machine + the conversation flows that change `users.onboarding_state`.

State lives in `users.onboarding_state` / `users.onboarding_step`, so a restart resumes
where the user was. Order (design H7 + task T6):

    NEW → DISCLAIMER → PROFILE → HEALTH → DOCS → CONNECT → GOAL → GOAL_CONFIRM
        → PLAN_PROPOSED → ACTIVE

`onboarding_step` holds:
- PROFILE / HEALTH: the key of the question being asked;
- `edit:<key>`: a `/profile` single-field edit is waiting for an answer (any later state);
- `checkin`: `/checkin` is waiting for the check-in text.

Every function returns `Reply` objects (text + buttons) that the bot or a worker job sends.
Functions only flush; the caller commits. Callback data handled here: `ob:*`, `q:*`, `pe:*`.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import render, service
from app.coach.context import local_today
from app.coach.service import CoachMessage
from app.db.models import (
    Goal,
    GoalStatus,
    Job,
    JobKind,
    JobStatus,
    OnboardingState,
    Plan,
    PlanStatus,
    User,
)
from app.domain import goals as goals_domain
from app.domain import profile as profile_domain
from app.domain import users as users_domain
from app.domain.plans import service as plans_service
from app.domain.plans.schema import Plan as PlanBody
from app.domain.profile import CB_CANCEL, CB_CHOICE, CB_DONE, CB_SKIP, CB_TOGGLE, Question
from app.domain.replies import Reply, mini_app_button, with_rows
from app.i18n import t
from app.jobs import queue
from app.notify.base import Button

S = OnboardingState

STEP_CHECKIN = "checkin"
EDIT_PREFIX = "edit:"
# Documents sent before the OpenAI key exists wait for it (released at the CONNECT exit);
# if the key never comes, they run after this delay and fail with a "connect key" notice.
DEFERRED_DOCUMENT_DELAY = timedelta(days=30)

SETUP_STATES = frozenset({S.NEW, S.LANGUAGE, S.DISCLAIMER, S.PROFILE, S.HEALTH, S.DOCS, S.CONNECT})
INTERVIEW_STATES = frozenset({S.PROFILE, S.HEALTH})


def _lang(user: User) -> str:
    return str(user.language)


def _set(user: User, state: OnboardingState, step: str | None = None) -> None:
    user.onboarding_state = state
    user.onboarding_step = step


def from_coach(message: CoachMessage) -> Reply:
    return Reply(message.text, message.buttons)


def in_setup(user: User) -> bool:
    return user.onboarding_state in SETUP_STATES


# --- prompts -----------------------------------------------------------------------------


def disclaimer_reply(user: User, *, welcome: bool) -> Reply:
    lang = _lang(user)
    text = t("onboarding.disclaimer", lang)
    if welcome:
        name = user.first_name or t("bot.default_name", lang)
        welcome_text = t("onboarding.welcome", lang, name=name)
        text = f"{welcome_text}\n\n{text}\n\n{t('bot.language_hint', lang)}"
    return Reply(text, [[Button(t("onboarding.disclaimer_ack", lang), callback_data="ob:ack")]])


async def question_reply(
    session: AsyncSession, user: User, q: Question, *, editing: bool = False
) -> Reply:
    lang = _lang(user)
    profile = await profile_domain.load(session, user.id)
    progress = (
        None if editing else (profile_domain.index_of(q.key) + 1, len(profile_domain.QUESTIONS))
    )
    text = profile_domain.ask_text(q, lang, progress=progress)
    if editing:
        current = profile_domain.format_value(q, profile_domain.get_value(profile, q), lang)
        text += "\n" + t("bot.profile.current", lang, value=current)
    return Reply(text, profile_domain.keyboard(q, profile, lang, editing=editing))


def docs_reply(user: User) -> Reply:
    lang = _lang(user)
    return Reply(
        t("bot.docs.ask", lang),
        with_rows(
            None,
            [mini_app_button(t("bot.app.upload", lang), "upload")],
            [Button(t("bot.docs.done", lang), callback_data="ob:docs")],
        ),
    )


def connect_reply(user: User, *, not_yet: bool = False) -> Reply:
    lang = _lang(user)
    app_button = mini_app_button(t("bot.app.connect", lang), "connect")
    text = t("bot.connect.not_yet", lang) if not_yet else t("bot.connect.ask", lang)
    if app_button is None:
        text += "\n\n" + t("bot.app.missing", lang)
    return Reply(
        text,
        with_rows(
            None, [app_button], [Button(t("bot.connect.check", lang), callback_data="ob:cc")]
        ),
    )


async def goal_reply(session: AsyncSession, user: User) -> Reply:
    lang = _lang(user)
    cancel = None
    if await plans_service.active_plan(session, user.id) is not None:
        cancel = Button(t("common.buttons.cancel", lang), callback_data="ob:px")
    return Reply(t("bot.goal.ask", lang), with_rows(None, [cancel]))


def _goal_buttons(goal: Goal, lang: str) -> list[list[Button]]:
    assessment = goal.assessment or {}
    rows: list[list[Button]] = []
    if not assessment.get("realistic", True) and assessment.get("adjusted_target"):
        rows.append(
            [
                Button(t("bot.goal.accept_adjusted", lang), callback_data=f"ob:ga:{goal.id}"),
                Button(t("bot.goal.keep", lang), callback_data=f"ob:gk:{goal.id}"),
            ]
        )
    else:
        rows.append([Button(t("common.buttons.accept", lang), callback_data=f"ob:gk:{goal.id}")])
    rows.append([Button(t("bot.goal.rephrase", lang), callback_data="ob:gr")])
    return rows


def _plan_reply(user: User, plan: Plan, text: str, buttons: list[list[Button]] | None) -> Reply:
    lang = _lang(user)
    actions = [
        Button(t("common.buttons.accept", lang), callback_data=f"ob:pa:{plan.id}"),
        Button(t("common.buttons.change", lang), callback_data="ob:pc"),
    ]
    return Reply(f"{text}\n\n{t('bot.plan.accept_hint', lang)}", [actions, *(buttons or [])])


async def _proposed_plan_reply(session: AsyncSession, user: User) -> Reply:
    lang = _lang(user)
    plan = await plans_service.latest_proposed(session, user.id)
    if plan is None:
        return Reply(
            t("bot.plan.none_proposed", lang),
            [[Button(t("bot.plan.retry", lang), callback_data="ob:pr")]],
        )
    body = PlanBody.model_validate(plan.body)
    first = body.weeks[0].sessions if body.weeks else []
    return _plan_reply(
        user, plan, render.plan_text(body, lang), render.exercise_buttons(first, lang)
    )


async def resume(session: AsyncSession, user: User) -> list[Reply]:
    """The prompt for the current state (after /start, a restart, or an off-script message)."""
    state = user.onboarding_state
    if state in (S.NEW, S.LANGUAGE, S.DISCLAIMER):
        _set(user, S.DISCLAIMER)
        return [disclaimer_reply(user, welcome=state is not S.DISCLAIMER)]
    if state in INTERVIEW_STATES:
        q = profile_domain.question(user.onboarding_step or "") or _first(state)
        user.onboarding_step = q.key
        return [await question_reply(session, user, q)]
    if state is S.DOCS:
        return [docs_reply(user)]
    if state is S.CONNECT:
        advanced = await finish_connect(session, user)
        return advanced if advanced is not None else [connect_reply(user)]
    if state is S.GOAL:
        return [await goal_reply(session, user)]
    if state is S.GOAL_CONFIRM:
        goal = await _latest_proposed_goal(session, user)
        if goal is None:
            _set(user, S.GOAL)
            return [await goal_reply(session, user)]
        text = t("bot.goal.pending", _lang(user), description=goal.description)
        return [Reply(text, _goal_buttons(goal, _lang(user)))]
    if state is S.PLAN_PROPOSED:
        return [await _proposed_plan_reply(session, user)]
    return [Reply(t("bot.start.active", _lang(user)))]


def _first(state: OnboardingState) -> Question:
    questions = (
        profile_domain.HEALTH_QUESTIONS if state is S.HEALTH else profile_domain.PROFILE_QUESTIONS
    )
    return questions[0]


async def start(session: AsyncSession, user: User) -> list[Reply]:
    """`/start`: a new user gets the welcome + disclaimer; everyone else resumes."""
    if user.onboarding_state in (S.NEW, S.LANGUAGE):
        _set(user, S.DISCLAIMER)
        return [disclaimer_reply(user, welcome=True)]
    if user.onboarding_state is S.ACTIVE and not user.onboarding_step:
        name = user.first_name or t("bot.default_name", _lang(user))
        return [Reply(t("bot.start.welcome_back", _lang(user), name=name))]
    return await resume(session, user)


# --- transitions -------------------------------------------------------------------------


async def _acknowledge(session: AsyncSession, user: User) -> list[Reply]:
    if user.onboarding_state not in (S.NEW, S.LANGUAGE, S.DISCLAIMER):
        return await resume(session, user)
    first = profile_domain.PROFILE_QUESTIONS[0]
    _set(user, S.PROFILE, first.key)
    return [await question_reply(session, user, first)]


async def _next_question(session: AsyncSession, user: User, answered: Question) -> list[Reply]:
    """After an interview answer/skip: ask the next question or move to DOCS."""
    index = profile_domain.index_of(answered.key) + 1
    if index < len(profile_domain.QUESTIONS):
        nxt = profile_domain.QUESTIONS[index]
        _set(user, S.HEALTH if nxt.health else S.PROFILE, nxt.key)
        return [await question_reply(session, user, nxt)]
    _set(user, S.DOCS)
    return [docs_reply(user)]


async def _enter_connect(session: AsyncSession, user: User) -> list[Reply]:
    _set(user, S.CONNECT)
    advanced = await finish_connect(session, user)
    return advanced if advanced is not None else [connect_reply(user)]


async def finish_connect(session: AsyncSession, user: User) -> list[Reply] | None:
    """CONNECT exit: needs a valid OpenAI key. Moves to GOAL, enqueues constraint extraction
    from the health answers, and releases documents that waited for the key.

    Returns None when not advanced (wrong state or no key). Locks the user row, so the
    `onboarding_advance` job and the bot's "I've connected" button can't both advance.
    """
    await session.flush()
    await session.refresh(user, with_for_update=True)
    if user.onboarding_state is not S.CONNECT:
        return None
    if not await users_domain.openai_ready(session, user.id):
        return None
    _set(user, S.GOAL)
    profile = await profile_domain.load(session, user.id)
    if profile_domain.has_health_text(profile):
        await queue.enqueue_unique(
            session, JobKind.CONSTRAINTS_EXTRACT, user_id=user.id, payload={"source": "profile"}
        )
    await release_deferred_documents(session, user.id)
    await session.flush()
    return [Reply(t("bot.connect.done", _lang(user))), await goal_reply(session, user)]


async def release_deferred_documents(session: AsyncSession, user_id: int) -> int:
    result = await session.execute(
        update(Job)
        .where(
            Job.user_id == user_id,
            Job.kind == JobKind.DOCUMENT,
            Job.status == JobStatus.QUEUED,
            Job.payload.contains({"deferred": True}),
        )
        .values(run_after=func.now())
    )
    return int(getattr(result, "rowcount", 0) or 0)


async def _latest_proposed_goal(session: AsyncSession, user: User) -> Goal | None:
    goal: Goal | None = await session.scalar(
        select(Goal)
        .where(Goal.user_id == user.id, Goal.status == GoalStatus.PROPOSED)
        .order_by(Goal.id.desc())
        .limit(1)
    )
    return goal


async def submit_goal(
    session: AsyncSession, user: User, text: str, *, now: datetime | None = None
) -> list[Reply]:
    outcome = await service.assess_goal(session, user, text, now=now)
    if outcome.goal is None:
        _set(user, S.GOAL)
        return [from_coach(outcome.message)]
    _set(user, S.GOAL_CONFIRM)
    return [Reply(outcome.message.text, _goal_buttons(outcome.goal, _lang(user)))]


async def accept_goal(
    session: AsyncSession,
    user: User,
    goal_id: int,
    *,
    use_adjusted: bool,
    now: datetime | None = None,
) -> list[Reply]:
    lang = _lang(user)
    goal = await session.get(Goal, goal_id)
    if (
        goal is None
        or goal.user_id != user.id
        or goal.status is not GoalStatus.PROPOSED
        or user.onboarding_state is not S.GOAL_CONFIRM
    ):
        return [Reply(t("bot.outdated", lang))]
    goal = await goals_domain.accept(session, user.id, goal_id, use_adjusted=use_adjusted)
    replies = [Reply(t("bot.goal.accepted", lang, description=goal.description))]
    return replies + await propose_plan(session, user, now=now)


async def propose_plan(
    session: AsyncSession,
    user: User,
    *,
    change_request: str | None = None,
    now: datetime | None = None,
) -> list[Reply]:
    """Generate (or regenerate) a proposed plan; the user stays in PLAN_PROPOSED until Accept."""
    lang = _lang(user)
    _set(user, S.PLAN_PROPOSED)
    outcome = await service.generate_plan(session, user, change_request=change_request, now=now)
    if outcome.plan is None:
        retry = [Button(t("bot.plan.retry", lang), callback_data="ob:pr")]
        return [Reply(outcome.message.text, with_rows(outcome.message.buttons, retry))]
    return [_plan_reply(user, outcome.plan, outcome.message.text, outcome.message.buttons)]


async def accept_plan(session: AsyncSession, user: User, plan_id: int) -> list[Reply]:
    lang = _lang(user)
    plan = await session.get(Plan, plan_id)
    if plan is None or plan.user_id != user.id or plan.status is not PlanStatus.PROPOSED:
        return [Reply(t("bot.plan.outdated", lang))]
    await plans_service.accept(session, user.id, plan_id)
    _set(user, S.ACTIVE)
    return [Reply(t("bot.plan.accepted", lang))]


async def request_plan_change(session: AsyncSession, user: User) -> list[Reply]:
    lang = _lang(user)
    if in_setup(user) or user.onboarding_state in (S.GOAL, S.GOAL_CONFIRM):
        return await resume(session, user)
    _set(user, S.PLAN_PROPOSED)
    cancel = None
    if await plans_service.active_plan(session, user.id) is not None:
        cancel = Button(t("common.buttons.cancel", lang), callback_data="ob:px")
    return [Reply(t("bot.plan.change_prompt", lang), with_rows(None, [cancel]))]


async def cancel_to_active(session: AsyncSession, user: User) -> list[Reply]:
    """ "Cancel" on /goal or a plan change: back to ACTIVE if a plan is already running."""
    if user.onboarding_state in (S.GOAL, S.GOAL_CONFIRM, S.PLAN_PROPOSED) and (
        await plans_service.active_plan(session, user.id) is not None
    ):
        _set(user, S.ACTIVE)
        return [Reply(t("bot.plan.kept", _lang(user)))]
    return await resume(session, user)


async def goal_command(session: AsyncSession, user: User) -> list[Reply]:
    """`/goal`: re-enter GOAL (needs the OpenAI key, so not during setup)."""
    if in_setup(user):
        return [Reply(t("bot.finish_setup", _lang(user))), *await resume(session, user)]
    _set(user, S.GOAL)
    return [await goal_reply(session, user)]


# --- /profile -------------------------------------------------------------------------------


async def profile_command(session: AsyncSession, user: User) -> list[Reply]:
    lang = _lang(user)
    profile = await profile_domain.load(session, user.id)
    view = profile_domain.view_text(profile, lang)
    if user.onboarding_state in INTERVIEW_STATES or user.onboarding_state in (
        S.NEW,
        S.LANGUAGE,
        S.DISCLAIMER,
    ):
        return [
            Reply(f"{view}\n\n{t('bot.profile.in_progress', lang)}"),
            *await resume(session, user),
        ]
    return [
        Reply(
            f"{view}\n\n{t('bot.profile.tap_to_edit', lang)}",
            with_rows(
                profile_domain.edit_keyboard(lang),
                [mini_app_button(t("bot.app.profile", lang), "profile")],
            ),
        )
    ]


async def start_edit(session: AsyncSession, user: User, key: str) -> list[Reply]:
    q = profile_domain.question(key)
    if (
        q is None
        or user.onboarding_state in INTERVIEW_STATES
        or user.onboarding_state
        in (
            S.NEW,
            S.LANGUAGE,
            S.DISCLAIMER,
        )
    ):
        return await resume(session, user)
    user.onboarding_step = EDIT_PREFIX + key
    return [await question_reply(session, user, q, editing=True)]


def pending_question(user: User) -> tuple[Question | None, bool]:
    """(question waiting for an answer, is it a /profile edit)."""
    step = user.onboarding_step or ""
    if step.startswith(EDIT_PREFIX):
        return profile_domain.question(step.removeprefix(EDIT_PREFIX)), True
    if user.onboarding_state in INTERVIEW_STATES:
        return profile_domain.question(step), False
    return None, False


async def _after_answer(
    session: AsyncSession,
    user: User,
    q: Question,
    editing: bool,
    *,
    red_flags: Sequence[str] = (),
    health_changed: bool = False,
) -> list[Reply]:
    lang = _lang(user)
    replies: list[Reply] = []
    if red_flags:
        replies.append(from_coach(service.safety_reply(lang, red_flags)))
    if not editing:
        return replies + await _next_question(session, user, q)
    user.onboarding_step = None
    # A red flag already wrote its safety event and reply; extraction would only re-run the
    # guard on the same text and record a second event.
    if health_changed and not red_flags and await users_domain.openai_ready(session, user.id):
        await queue.enqueue_unique(
            session, JobKind.CONSTRAINTS_EXTRACT, user_id=user.id, payload={"source": "profile"}
        )
    profile = await profile_domain.load(session, user.id)
    value = profile_domain.format_value(q, profile_domain.get_value(profile, q), lang)
    if profile_domain.is_skipped(profile, q.key):
        value = t("bot.profile.skipped", lang)
    replies.append(
        Reply(t("bot.profile.saved", lang, field=profile_domain.label(q, lang), value=value))
    )
    return replies


async def answer_text(
    session: AsyncSession, user: User, q: Question, editing: bool, text: str
) -> list[Reply]:
    lang = _lang(user)
    profile = await profile_domain.load(session, user.id)
    try:
        value = profile_domain.parse_answer(q, text, lang)
    except profile_domain.InvalidAnswer:
        return [
            Reply(
                profile_domain.hint(q, lang),
                profile_domain.keyboard(q, profile, lang, editing=editing),
            )
        ]
    answered = await profile_domain.store_answer(session, user, profile, q, value)
    return await _after_answer(
        session,
        user,
        q,
        editing,
        red_flags=answered.red_flags,
        health_changed=answered.health_changed,
    )


async def _question_callback(session: AsyncSession, user: User, data: str) -> list[Reply]:
    parts = data.split(":")
    op, key = ":".join(parts[:2]), parts[2] if len(parts) > 2 else ""
    option = parts[3] if len(parts) > 3 else None
    q, editing = pending_question(user)
    lang = _lang(user)
    if q is None or q.key != key:
        return [Reply(t("bot.outdated", lang))]
    profile = await profile_domain.load(session, user.id)
    if op == CB_CANCEL and editing:
        user.onboarding_step = None
        return [Reply(t("bot.profile.unchanged", lang))]
    if op == CB_SKIP:
        removed = await profile_domain.skip(session, profile, q)
        replies = [] if editing else [Reply(t("onboarding.skipped", lang))]
        return replies + await _after_answer(session, user, q, editing, health_changed=removed)
    if op == CB_TOGGLE and option is not None:
        try:
            await profile_domain.toggle(session, profile, q, option)
        except profile_domain.InvalidAnswer:
            return [Reply(t("bot.outdated", lang))]
        return [Reply("", profile_domain.keyboard(q, profile, lang, editing=editing), edit=True)]
    if op == CB_DONE:
        if not profile_domain.get_value(profile, q):
            removed = await profile_domain.skip(session, profile, q)
            return await _after_answer(session, user, q, editing, health_changed=removed)
        return await _after_answer(session, user, q, editing)
    if op == CB_CHOICE and option is not None:
        try:
            value = profile_domain.option_value(q, option)
        except profile_domain.InvalidAnswer:
            return [Reply(t("bot.outdated", lang))]
        answered = await profile_domain.store_answer(session, user, profile, q, value)
        return await _after_answer(
            session, user, q, editing, health_changed=answered.health_changed
        )
    return [Reply(t("bot.outdated", lang))]


# --- entry points used by the bot -----------------------------------------------------------


async def on_text(
    session: AsyncSession, user: User, text: str, *, now: datetime | None = None
) -> list[Reply]:
    """Any non-command text message."""
    if user.onboarding_step == STEP_CHECKIN:
        user.onboarding_step = None
        outcome = await service.submit_checkin(session, user, text, now=now)
        return [from_coach(outcome.message)]
    q, editing = pending_question(user)
    if q is not None:
        return await answer_text(session, user, q, editing, text)
    state = user.onboarding_state
    if state is S.ACTIVE:
        outcome = await service.chat_reply(session, user, text, now=now)
        reply = from_coach(outcome.message)
        if outcome.plan_change_request and not user.training_hold:
            change = Button(t("bot.plan.change_button", _lang(user)), callback_data="ob:pc")
            reply = Reply(reply.text, with_rows(reply.buttons, [change]))
        return [reply]
    if state in (S.GOAL, S.GOAL_CONFIRM):
        return await submit_goal(session, user, text, now=now)
    if state is S.PLAN_PROPOSED:
        return await propose_plan(session, user, change_request=text, now=now)
    return await resume(session, user)


async def on_callback(
    session: AsyncSession, user: User, data: str, *, now: datetime | None = None
) -> list[Reply]:
    """Buttons `ob:*`, `q:*`, `pe:*`."""
    if data.startswith("q:"):
        return await _question_callback(session, user, data)
    if data.startswith("pe:"):
        return await start_edit(session, user, data.removeprefix("pe:"))
    action, _, arg = data.removeprefix("ob:").partition(":")
    if action == "ack":
        return await _acknowledge(session, user)
    if action == "docs":
        if user.onboarding_state is not S.DOCS:
            return await resume(session, user)
        return await _enter_connect(session, user)
    if action == "cc":
        if user.onboarding_state is not S.CONNECT:
            return await resume(session, user)
        advanced = await finish_connect(session, user)
        return advanced if advanced is not None else [connect_reply(user, not_yet=True)]
    if action in ("ga", "gk") and arg.isdigit():
        return await accept_goal(session, user, int(arg), use_adjusted=action == "ga", now=now)
    if action == "gr":
        if user.onboarding_state not in (S.GOAL, S.GOAL_CONFIRM):
            return await resume(session, user)
        _set(user, S.GOAL)
        return [Reply(t("bot.goal.rephrase_prompt", _lang(user)))]
    if action == "pa" and arg.isdigit():
        return await accept_plan(session, user, int(arg))
    if action == "pc":
        return await request_plan_change(session, user)
    if action == "pr":
        if user.onboarding_state is not S.PLAN_PROPOSED:
            return await resume(session, user)
        return await propose_plan(session, user, now=now)
    if action == "px":
        return await cancel_to_active(session, user)
    return [Reply(t("bot.outdated", _lang(user)))]


async def checkin_command(session: AsyncSession, user: User) -> list[Reply]:
    if user.onboarding_state in INTERVIEW_STATES or user.onboarding_state in (
        S.NEW,
        S.LANGUAGE,
        S.DISCLAIMER,
    ):
        return [Reply(t("bot.finish_setup", _lang(user))), *await resume(session, user)]
    user.onboarding_step = STEP_CHECKIN
    return [Reply(t("bot.checkin.ask", _lang(user)))]


# --- /plan ----------------------------------------------------------------------------------


async def plan_command(
    session: AsyncSession, user: User, *, today: dt.date | None = None
) -> list[Reply]:
    """This week's sessions (Mon–Sun, user's time zone) with "How to" buttons."""
    lang = _lang(user)
    if in_setup(user) or user.onboarding_state in (S.GOAL, S.GOAL_CONFIRM):
        return [Reply(t("bot.finish_setup", lang)), *await resume(session, user)]
    if user.onboarding_state is S.PLAN_PROPOSED:
        return [await _proposed_plan_reply(session, user)]
    if user.training_hold:
        return [from_coach(service.hold_reminder(lang))]
    if await plans_service.active_plan(session, user.id) is None:
        return [Reply(t("bot.plan.none", lang))]
    day = today or local_today(user)
    start = day - dt.timedelta(days=day.weekday())
    end = start + dt.timedelta(days=6)
    rows = await plans_service.sessions_between(session, user.id, start, end)
    bodies = [plans_service.session_body(r) for r in rows]
    header = t(
        "bot.plan.week_header", lang, start=start.strftime("%d.%m"), end=end.strftime("%d.%m")
    )
    if not bodies:
        text = f"{header}\n{t('bot.plan.week_empty', lang)}"
    else:
        text = "\n\n".join(
            [header, *(render.session_text(b, lang, with_date=True) for b in bodies)]
        )
    change = Button(t("bot.plan.change_button", lang), callback_data="ob:pc")
    return [Reply(text, with_rows(render.exercise_buttons(bodies, lang), [change]))]


def deferred_until(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) + DEFERRED_DOCUMENT_DELAY
