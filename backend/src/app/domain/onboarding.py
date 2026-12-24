"""Chat-first conversation flow and `users.onboarding_state` (design 5.1).

States: `new` (no valid OpenAI key) → `chatting` (key connected, no accepted plan) →
`active` (a plan was accepted). There is no questionnaire: free text goes to the coach
(`service.chat_reply`), which answers, merges the facts the athlete stated into the profile,
and reports an intent. This module acts on the intent:

- `sets_goal` → goal assessment + Accept / Keep mine / Rephrase buttons;
- `wants_plan` (or an accepted goal) → ask for the goal once if there is none, ask about
  health once if it's unknown (`profiles.meta.pending = "plan"` until the next message),
  then propose a plan (Accept / Change… / exercise buttons);
- `plan_change` → regenerate the plan with the message as the change request.

What was asked lives in `profiles.meta`, so nothing is asked twice; state lives in the DB, so
a restart resumes. `onboarding_step` holds the one text the bot is waiting for:
`edit:<key>` (a `/profile` field edit), `checkin`, `goal` (after /goal or Rephrase), or
`plan_change` (after "Change…").

Every function returns `Reply` objects (text + buttons) that the bot or a worker job sends.
Functions only flush; the caller commits. Callback data handled here: `ob:*`, `q:*`, `pe:*`.
"""

from __future__ import annotations

import datetime as dt
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.coach import prompts, render, service
from app.coach.context import local_today
from app.coach.schemas import ChatIntent
from app.coach.service import CoachMessage, Status
from app.db.models import (
    Goal,
    GoalStatus,
    Job,
    JobKind,
    JobStatus,
    MessageRole,
    OnboardingState,
    Plan,
    PlanStatus,
    Profile,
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
STEP_GOAL = "goal"
STEP_PLAN_CHANGE = "plan_change"
EDIT_PREFIX = "edit:"
# Documents sent before the OpenAI key exists wait for it (released by `activate`); if the
# key never comes, they run after this delay and fail with a "connect key" notice.
DEFERRED_DOCUMENT_DELAY = timedelta(days=30)


def _lang(user: User) -> str:
    return str(user.language)


def from_coach(message: CoachMessage) -> Reply:
    return Reply(message.text, message.buttons)


def is_new(user: User) -> bool:
    return user.onboarding_state is S.NEW


# --- key / state ---------------------------------------------------------------------------


def connect_key_button(lang: str) -> Button | None:
    return mini_app_button(t("bot.app.connect_key", lang), "connect")


def needs_key_reply(user: User) -> Reply:
    """Free text (or a coach action) without a valid OpenAI key."""
    lang = _lang(user)
    button = connect_key_button(lang)
    text = t("bot.connect.needed", lang)
    if button is None:
        text += "\n\n" + t("bot.app.missing", lang)
    return Reply(text, with_rows(None, [button]))


def intro_reply(user: User, *, has_key: bool) -> Reply:
    """`/start`: three short lines (who, not a doctor, what I do), no questions."""
    lang = _lang(user)
    last = t("bot.start.can_do_chat" if has_key else "bot.start.can_do_key", lang)
    text = "\n".join([t("bot.start.who", lang), t("bot.start.disclaimer", lang), last])
    if has_key:
        return Reply(text)
    button = connect_key_button(lang)
    if button is None:
        text += "\n\n" + t("bot.app.missing", lang)
    return Reply(text, with_rows(None, [button]))


async def activate(session: AsyncSession, user: User) -> bool:
    """`new` → `chatting` once a valid OpenAI key exists. Enqueues constraint extraction
    from stored health text and releases documents that waited for the key.

    Returns False when not advanced (not `new`, or no key). Locks the user row, so the
    `onboarding_advance` job and a bot message can't both advance.
    """
    await session.flush()
    await session.refresh(user, with_for_update=True)
    if user.onboarding_state is not S.NEW:
        return False
    if not await users_domain.openai_ready(session, user.id):
        return False
    user.onboarding_state = S.CHATTING
    profile = await session.get(Profile, user.id)
    if profile_domain.has_health_text(profile):
        await queue.enqueue_unique(
            session, JobKind.CONSTRAINTS_EXTRACT, user_id=user.id, payload={"source": "profile"}
        )
    await release_deferred_documents(session, user.id)
    await session.flush()
    return True


async def _key_ready(session: AsyncSession, user: User) -> bool:
    """A valid OpenAI key exists (moving `new` → `chatting` on the way)."""
    if not await users_domain.openai_ready(session, user.id):
        return False
    if user.onboarding_state is S.NEW:
        await activate(session, user)
    return True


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


def deferred_until(now: datetime | None = None) -> datetime:
    return (now or datetime.now(UTC)) + DEFERRED_DOCUMENT_DELAY


async def start(session: AsyncSession, user: User) -> list[Reply]:
    """`/start`: the intro; clears whatever the bot was waiting for."""
    user.onboarding_step = None
    return [intro_reply(user, has_key=await _key_ready(session, user))]


# --- goal ----------------------------------------------------------------------------------


def _cancel_button(lang: str) -> Button:
    return Button(t("common.buttons.cancel", lang), callback_data="ob:px")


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
    """Assess `text` as a goal; offer Accept (adjusted) / Keep mine / Rephrase."""
    user.onboarding_step = None
    outcome = await service.assess_goal(session, user, text, now=now)
    if outcome.goal is None:
        return [from_coach(outcome.message)]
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
    if goal is None or goal.user_id != user.id or goal.status is not GoalStatus.PROPOSED:
        return [Reply(t("bot.outdated", lang))]
    goal = await goals_domain.accept(session, user.id, goal_id, use_adjusted=use_adjusted)
    replies = [Reply(t("bot.goal.accepted", lang, description=goal.description))]
    return replies + await plan_flow(session, user, now=now)


async def goal_command(session: AsyncSession, user: User) -> list[Reply]:
    """`/goal`: the next message is the new goal."""
    if not await _key_ready(session, user):
        return [needs_key_reply(user)]
    lang = _lang(user)
    user.onboarding_step = STEP_GOAL
    return [Reply(t("bot.goal.ask", lang), [[_cancel_button(lang)]])]


# --- plan ----------------------------------------------------------------------------------


def _health_note(profile: Profile) -> str | None:
    status = profile_domain.health_status(profile)
    if status == "known":
        return None
    return prompts.HEALTH_NONE_NOTE if status == "none" else prompts.HEALTH_UNKNOWN_NOTE


async def _ask_once(session: AsyncSession, user: User, text: str) -> list[Reply]:
    """An app-level question, added to the chat history so the coach sees it was asked."""
    await service.remember(session, user, MessageRole.ASSISTANT, text)
    return [Reply(text)]


async def plan_flow(
    session: AsyncSession, user: User, *, now: datetime | None = None
) -> list[Reply]:
    """The athlete wants a plan: goal (asked once), health (asked once), then the plan."""
    lang = _lang(user)
    if user.training_hold:
        return [from_coach(service.hold_reminder(lang))]
    profile = await profile_domain.load(session, user.id)
    if await goals_domain.active_goal(session, user.id) is None:
        proposed = await _latest_proposed_goal(session, user)
        if proposed is not None:
            text = t("bot.goal.pending", lang, description=proposed.description)
            return [Reply(text, _goal_buttons(proposed, lang))]
        if not profile_domain.was_asked(profile, profile_domain.TOPIC_GOAL):
            profile_domain.mark_asked(profile, profile_domain.TOPIC_GOAL, now)
            return await _ask_once(session, user, t("bot.goal.ask_short", lang))
    if profile_domain.health_status(profile) == "unknown" and not profile_domain.was_asked(
        profile, profile_domain.TOPIC_HEALTH
    ):
        profile_domain.mark_asked(profile, profile_domain.TOPIC_HEALTH, now)
        profile_domain.set_pending(profile, profile_domain.PENDING_PLAN)
        return await _ask_once(session, user, t("bot.health.ask", lang))
    return await propose_plan(session, user, now=now)


def _plan_reply(user: User, plan: Plan, text: str, buttons: list[list[Button]] | None) -> Reply:
    lang = _lang(user)
    actions = [
        Button(t("common.buttons.accept", lang), callback_data=f"ob:pa:{plan.id}"),
        Button(t("common.buttons.change", lang), callback_data="ob:pc"),
    ]
    return Reply(f"{text}\n\n{t('bot.plan.accept_hint', lang)}", [actions, *(buttons or [])])


async def _proposed_plan_reply(session: AsyncSession, user: User, plan: Plan) -> Reply:
    body = PlanBody.model_validate(plan.body)
    first = body.weeks[0].sessions if body.weeks else []
    lang = _lang(user)
    return _plan_reply(
        user, plan, render.plan_text(body, lang), render.exercise_buttons(first, lang)
    )


async def propose_plan(
    session: AsyncSession,
    user: User,
    *,
    change_request: str | None = None,
    now: datetime | None = None,
) -> list[Reply]:
    """Generate (or regenerate) a proposed plan; the state changes only on Accept."""
    lang = _lang(user)
    user.onboarding_step = None
    profile = await profile_domain.load(session, user.id)
    profile_domain.set_pending(profile, None)
    outcome = await service.generate_plan(
        session, user, change_request=change_request, health_note=_health_note(profile), now=now
    )
    if outcome.plan is None:
        if outcome.message.status in (Status.SAFETY, Status.HOLD):
            return [from_coach(outcome.message)]
        retry = [Button(t("bot.plan.retry", lang), callback_data="ob:pr")]
        return [Reply(outcome.message.text, with_rows(outcome.message.buttons, retry))]
    return [_plan_reply(user, outcome.plan, outcome.message.text, outcome.message.buttons)]


async def accept_plan(session: AsyncSession, user: User, plan_id: int) -> list[Reply]:
    lang = _lang(user)
    plan = await session.get(Plan, plan_id)
    if plan is None or plan.user_id != user.id or plan.status is not PlanStatus.PROPOSED:
        return [Reply(t("bot.plan.outdated", lang))]
    await plans_service.accept(session, user.id, plan_id)
    user.onboarding_state = S.ACTIVE
    user.onboarding_step = None
    return [Reply(t("bot.plan.accepted", lang))]


async def request_plan_change(session: AsyncSession, user: User) -> list[Reply]:
    """ "Change…": the next message is the change request."""
    if not await _key_ready(session, user):
        return [needs_key_reply(user)]
    lang = _lang(user)
    user.onboarding_step = STEP_PLAN_CHANGE
    return [Reply(t("bot.plan.change_prompt", lang), [[_cancel_button(lang)]])]


async def cancel_pending(session: AsyncSession, user: User) -> list[Reply]:
    """ "Cancel" on /goal or a plan change."""
    user.onboarding_step = None
    if await plans_service.active_plan(session, user.id) is not None:
        return [Reply(t("bot.plan.kept", _lang(user)))]
    return [Reply(t("bot.cancelled", _lang(user)))]


async def _has_any_plan(session: AsyncSession, user: User) -> bool:
    return (
        await plans_service.active_plan(session, user.id) is not None
        or await plans_service.latest_proposed(session, user.id) is not None
    )


# --- /profile -------------------------------------------------------------------------------


async def profile_command(session: AsyncSession, user: User) -> list[Reply]:
    lang = _lang(user)
    profile = await profile_domain.load(session, user.id)
    view = profile_domain.view_text(profile, lang)
    return [
        Reply(
            f"{view}\n\n{t('bot.profile.tap_to_edit', lang)}",
            with_rows(
                profile_domain.edit_keyboard(lang),
                [mini_app_button(t("bot.app.profile", lang), "profile")],
            ),
        )
    ]


async def question_reply(session: AsyncSession, user: User, q: Question) -> Reply:
    lang = _lang(user)
    profile = await profile_domain.load(session, user.id)
    current = profile_domain.format_value(q, profile_domain.get_value(profile, q), lang)
    text = profile_domain.ask_text(q, lang) + "\n" + t("bot.profile.current", lang, value=current)
    return Reply(text, profile_domain.keyboard(q, profile, lang, editing=True))


async def start_edit(session: AsyncSession, user: User, key: str) -> list[Reply]:
    q = profile_domain.question(key)
    if q is None:
        return [Reply(t("bot.outdated", _lang(user)))]
    user.onboarding_step = EDIT_PREFIX + key
    return [await question_reply(session, user, q)]


def pending_question(user: User) -> Question | None:
    """The field a `/profile` edit is waiting for."""
    step = user.onboarding_step or ""
    if step.startswith(EDIT_PREFIX):
        return profile_domain.question(step.removeprefix(EDIT_PREFIX))
    return None


async def _after_edit(
    session: AsyncSession,
    user: User,
    q: Question,
    *,
    red_flags: tuple[str, ...] = (),
    health_changed: bool = False,
) -> list[Reply]:
    lang = _lang(user)
    replies: list[Reply] = []
    if red_flags:
        replies.append(from_coach(service.safety_reply(lang, red_flags)))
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


async def answer_text(session: AsyncSession, user: User, q: Question, text: str) -> list[Reply]:
    lang = _lang(user)
    profile = await profile_domain.load(session, user.id)
    try:
        value = profile_domain.parse_answer(q, text, lang)
    except profile_domain.InvalidAnswer:
        return [
            Reply(
                profile_domain.hint(q, lang),
                profile_domain.keyboard(q, profile, lang, editing=True),
            )
        ]
    answered = await profile_domain.store_answer(session, user, profile, q, value)
    return await _after_edit(
        session, user, q, red_flags=answered.red_flags, health_changed=answered.health_changed
    )


async def _question_callback(session: AsyncSession, user: User, data: str) -> list[Reply]:
    parts = data.split(":")
    op, key = ":".join(parts[:2]), parts[2] if len(parts) > 2 else ""
    option = parts[3] if len(parts) > 3 else None
    q = pending_question(user)
    lang = _lang(user)
    if q is None or q.key != key:
        return [Reply(t("bot.outdated", lang))]
    profile = await profile_domain.load(session, user.id)
    if op == CB_CANCEL:
        user.onboarding_step = None
        return [Reply(t("bot.profile.unchanged", lang))]
    if op == CB_SKIP:
        removed = await profile_domain.skip(session, profile, q)
        return await _after_edit(session, user, q, health_changed=removed)
    if op == CB_TOGGLE and option is not None:
        try:
            await profile_domain.toggle(session, profile, q, option)
        except profile_domain.InvalidAnswer:
            return [Reply(t("bot.outdated", lang))]
        return [Reply("", profile_domain.keyboard(q, profile, lang, editing=True), edit=True)]
    if op == CB_DONE:
        if not profile_domain.get_value(profile, q):
            removed = await profile_domain.skip(session, profile, q)
            return await _after_edit(session, user, q, health_changed=removed)
        return await _after_edit(session, user, q)
    if op == CB_CHOICE and option is not None:
        try:
            value = profile_domain.option_value(q, option)
        except profile_domain.InvalidAnswer:
            return [Reply(t("bot.outdated", lang))]
        answered = await profile_domain.store_answer(session, user, profile, q, value)
        return await _after_edit(session, user, q, health_changed=answered.health_changed)
    return [Reply(t("bot.outdated", lang))]


# --- free text -----------------------------------------------------------------------------


async def _after_health_question(
    session: AsyncSession, user: User, profile: Profile, text: str, now: datetime | None
) -> list[Reply]:
    """The message right after the one-time health question (`meta.pending == "plan"`)."""
    kind = profile_domain.health_reply_kind(text)
    if kind is not None:  # a bare "none" / "skip": no LLM needed, go on to the plan
        profile_domain.set_pending(profile, None)
        await profile_domain.record_health_reply(session, profile, kind)
        await service.remember(session, user, MessageRole.USER, text)
        return await plan_flow(session, user, now=now)
    outcome = await service.chat_reply(session, user, text, now=now)
    profile_domain.set_pending(profile, None)  # asked once: never re-asked
    replies = [from_coach(outcome.message)]
    if outcome.message.status is not Status.OK:
        return replies
    if outcome.intent is ChatIntent.SETS_GOAL:
        return replies + await submit_goal(session, user, text, now=now)
    if profile_domain.health_status(profile) != "unknown" or outcome.intent in (
        ChatIntent.WANTS_PLAN,
        ChatIntent.PLAN_CHANGE,
    ):
        return replies + await plan_flow(session, user, now=now)
    return replies


async def on_text(
    session: AsyncSession, user: User, text: str, *, now: datetime | None = None
) -> list[Reply]:
    """Any non-command text message."""
    step = user.onboarding_step
    if step == STEP_CHECKIN:
        user.onboarding_step = None
        outcome = await service.submit_checkin(session, user, text, now=now)
        return [from_coach(outcome.message)]
    q = pending_question(user)
    if q is not None:
        return await answer_text(session, user, q, text)
    if not await _key_ready(session, user):
        return [needs_key_reply(user)]
    if step == STEP_GOAL:
        return await submit_goal(session, user, text, now=now)
    if step == STEP_PLAN_CHANGE:
        return await propose_plan(session, user, change_request=text, now=now)
    user.onboarding_step = None
    profile = await profile_domain.load(session, user.id)
    if profile_domain.pending(profile) == profile_domain.PENDING_PLAN:
        return await _after_health_question(session, user, profile, text, now)

    outcome = await service.chat_reply(session, user, text, now=now)
    replies = [from_coach(outcome.message)]
    if outcome.message.status is not Status.OK:
        return replies
    if outcome.intent is ChatIntent.SETS_GOAL:
        return replies + await submit_goal(session, user, text, now=now)
    if outcome.intent is ChatIntent.WANTS_PLAN:
        return replies + await plan_flow(session, user, now=now)
    if outcome.intent is ChatIntent.PLAN_CHANGE:
        if await _has_any_plan(session, user):
            return replies + await propose_plan(session, user, change_request=text, now=now)
        return replies + await plan_flow(session, user, now=now)
    return replies


# --- buttons -------------------------------------------------------------------------------


async def on_callback(
    session: AsyncSession, user: User, data: str, *, now: datetime | None = None
) -> list[Reply]:
    """Buttons `ob:*`, `q:*`, `pe:*`."""
    if data.startswith("q:"):
        return await _question_callback(session, user, data)
    if data.startswith("pe:"):
        return await start_edit(session, user, data.removeprefix("pe:"))
    action, _, arg = data.removeprefix("ob:").partition(":")
    if action in ("ga", "gk") and arg.isdigit():
        return await accept_goal(session, user, int(arg), use_adjusted=action == "ga", now=now)
    if action == "gr":
        if not await _key_ready(session, user):
            return [needs_key_reply(user)]
        user.onboarding_step = STEP_GOAL
        return [Reply(t("bot.goal.rephrase_prompt", _lang(user)))]
    if action == "pa" and arg.isdigit():
        return await accept_plan(session, user, int(arg))
    if action == "pc":
        return await request_plan_change(session, user)
    if action == "pr":
        if not await _key_ready(session, user):
            return [needs_key_reply(user)]
        return await propose_plan(session, user, now=now)
    if action == "px":
        return await cancel_pending(session, user)
    if action == "cc":  # "I've connected it" on a pre-chat-first message
        return await start(session, user)
    return [Reply(t("bot.outdated", _lang(user)))]


# --- other commands ------------------------------------------------------------------------


async def checkin_command(session: AsyncSession, user: User) -> list[Reply]:
    user.onboarding_step = STEP_CHECKIN
    return [Reply(t("bot.checkin.ask", _lang(user)))]


async def plan_command(
    session: AsyncSession, user: User, *, today: dt.date | None = None
) -> list[Reply]:
    """This week's sessions (Mon–Sun, user's time zone) with "How to" buttons; before a
    plan is accepted, the pending proposal."""
    lang = _lang(user)
    if user.training_hold:
        return [from_coach(service.hold_reminder(lang))]
    if await plans_service.active_plan(session, user.id) is None:
        proposed = await plans_service.latest_proposed(session, user.id)
        if proposed is not None:
            return [await _proposed_plan_reply(session, user, proposed)]
        return [Reply(t("bot.plan.none", lang))]
    day = today or local_today(user)
    start_day = day - dt.timedelta(days=day.weekday())
    end = start_day + dt.timedelta(days=6)
    rows = await plans_service.sessions_between(session, user.id, start_day, end)
    bodies = [plans_service.session_body(r) for r in rows]
    header = t(
        "bot.plan.week_header", lang, start=start_day.strftime("%d.%m"), end=end.strftime("%d.%m")
    )
    if not bodies:
        text = f"{header}\n{t('bot.plan.week_empty', lang)}"
    else:
        text = "\n\n".join(
            [header, *(render.session_text(b, lang, with_date=True) for b in bodies)]
        )
    change = Button(t("bot.plan.change_button", lang), callback_data="ob:pc")
    return [Reply(text, with_rows(render.exercise_buttons(bodies, lang), [change]))]
