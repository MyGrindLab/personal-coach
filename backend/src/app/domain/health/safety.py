"""Deterministic RU/EN red-flag guard (design 5.3). Runs BEFORE any LLM call.

Text is normalized (lowercase, `ё`→`е`, curly apostrophes → `'`, whitespace collapsed) and
matched against curated regex stems. No negation handling: a false positive pauses training
until the user clears the hold, which is the acceptable failure mode.

Only rule ids are ever stored or logged, never the text.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import SafetyEvent, SafetySource, User

_REST = (
    r"(at rest|in rest|resting|lying down|lying in bed|sitting|at night|while sleeping|"
    r"doing nothing|without (any )?(exertion|effort))"
)
_REST_RU = r"(в покое|лежа|сидя|ночью|во сне|без нагрузки|ничего не делая)"


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    patterns: tuple[re.Pattern[str], ...]


def _rule(rule_id: str, *patterns: str) -> Rule:
    return Rule(rule_id, tuple(re.compile(p) for p in patterns))


RULES: tuple[Rule, ...] = (
    _rule(
        "chest_pain",
        r"chest (pain|pressure|tightness|discomfort)",
        r"(pain|pressure|tightness|discomfort|squeezing) in (my |the )?chest",
        r"chest (hurts|is hurting|feels tight|is tight)",
        r"бол\w* в груд",
        r"(давит|давление|сдавлива\w*|жжет|жжение|колет) в груд",
        r"груд\w* (болит|бол\w*|сдавлива\w*|давит|жжет)",
        r"загрудинн\w* бол",
    ),
    _rule(
        "fainting",
        r"\bfaint(ed|ing)?\b",
        r"\bpass(ed|ing)? out\b",
        r"\bblack(ed)? out\b",
        r"(lost|loss of|losing) consciousness",
        r"\bsyncope\b",
        r"обморок",
        r"обморочн",
        r"(потерял\w*|потеря|теряю|терял\w*) сознани",
        r"\bотключил(ся|ась)\b",
    ),
    _rule(
        "breath_at_rest",
        r"(short(ness)? of breath|breathless\w*|hard to breathe|difficulty breathing|"
        r"struggl\w* to breathe|out of breath)\W+(\w+\W+){0,4}?" + _REST,
        _REST + r"\W+(\w+\W+){0,4}?(short(ness)? of breath|breathless\w*|hard to breathe|"
        r"difficulty breathing|out of breath)",
        r"(can'?t|cannot|can not|unable to) (breathe|catch (my|a) breath)",
        r"(одышк\w*|задыха\w*|трудно дышать|тяжело дышать)\W+(\w+\W+){0,4}?" + _REST_RU,
        _REST_RU + r"\W+(\w+\W+){0,4}?(одышк\w*|задыха\w*|трудно дышать|тяжело дышать)",
        r"нечем дышать",
        r"не могу (дышать|вдохнуть|отдышаться)",
    ),
    _rule(
        "palpitations",
        r"palpitation",
        r"irregular (heart ?beat|heart ?rate|pulse|rhythm)",
        r"heart (is )?(racing|pounding|skipping|fluttering|flutters|skips)",
        r"skipped (heart ?)?beats",
        r"arrhythmi",
        r"\bafib\b|atrial fibrillation",
        r"сердцебиени",
        r"перебо\w* в (работе )?сердц",
        r"аритми",
        r"сердце (колотится|выпрыгивает|скачет|замирает|сбивается)",
        r"(пульс|ритм) (скачет|сбивается|неровн\w*)",
        r"(нерегулярн|неровн)\w* (пульс|ритм|сердцебиени)",
        r"мерцательн\w* аритми|фибрилляци",
    ),
    _rule(
        "severe_dizziness",
        r"sever(e|ely) dizz",
        r"(very|extremely|really|so) dizzy",
        r"room (is )?spinning",
        r"\bvertigo\b",
        r"(vision|everything) (went|goes|going) (black|dark)",
        r"сильн\w* головокружени",
        r"(сильно|очень|резко) кружится голова",
        r"голова (сильно|очень|резко) кружится",
        r"(потемнело|темнеет|темнело) в глазах",
        r"вс[её] плывет",
    ),
    _rule(
        "stroke_signs",
        r"numb(ness)? (in|on|of) (one|the left|the right|my left|my right) side",
        r"one[- ]sided (numbness|weakness|paralysis)",
        r"(left|right) side of (my |the )?(face|body) (is |went |feels )?(numb|weak|drooping)",
        r"(face|mouth) (is )?drooping",
        r"slurred speech|slurring (my )?(words|speech)",
        r"(numb|weak)(ness)? (in )?(my )?(left|right) (arm|leg|hand) and",
        r"онемени\w* (одной|левой|правой) (стороны|половины|руки|ноги)",
        r"онемел\w* (половина|одна сторона|левая|правая)",
        r"слабость в (одной|левой|правой) (руке|ноге|стороне|половине)",
        r"перекосило (лицо|рот)",
        r"(невнятн|нечетк|смазанн|спутанн)\w* речь",
        r"заплета\w* язык",
    ),
    _rule(
        "coughing_blood",
        r"cough\w* (up )?blood",
        r"blood in (my |the )?(sputum|phlegm|mucus)",
        r"h(a)?emoptysis",
        r"кашл\w* кровью",
        r"кровь (при кашле|в мокроте)",
        r"кровохаркань",
    ),
    _rule(
        "dark_urine",
        r"(dark|cola|brown|tea)[- ]colou?red (urine|pee)",
        r"(urine|pee) (is |was |looks )?(very )?(dark|brown|cola|black)",
        r"(dark|brown|black) (urine|pee)",
        r"rhabdo",
        r"темн\w* моч",
        r"коричнев\w* моч",
        r"моча (темн\w*|коричнев\w*|бур\w*|цвета (колы|чая))",
        r"рабдомиолиз",
    ),
    _rule(
        "severe_headache",
        r"(sudden|severe|worst|excruciating|thunderclap|unbearable) headache",
        r"worst headache",
        r"(резк|сильн|внезапн|невыносим|острая)\w* головн\w* бол",
        r"голова (резко|сильно|невыносимо) (болит|заболела)",
    ),
)

_WS = re.compile(r"\s+")


def normalize(text: str) -> str:
    lowered = text.lower().replace("ё", "е").replace("’", "'").replace("`", "'")
    return _WS.sub(" ", lowered).strip()


def match_red_flags(text: str) -> tuple[str, ...]:
    """Ids of every rule that matches `text` (empty tuple = no red flag)."""
    normalized = normalize(text)
    if not normalized:
        return ()
    return tuple(rule.id for rule in RULES if any(p.search(normalized) for p in rule.patterns))


async def record_event(
    session: AsyncSession, user_id: int, source: SafetySource, matched: Sequence[str]
) -> SafetyEvent:
    event = SafetyEvent(user_id=user_id, source=source, matched=list(matched))
    session.add(event)
    await session.flush()
    return event


async def apply_hold(
    session: AsyncSession, user: User, source: SafetySource, matched: Sequence[str]
) -> None:
    """Set the training hold and log a safety event (rule ids only)."""
    user.training_hold = True
    user.training_hold_reason = "red_flag:" + ",".join(matched)
    await record_event(session, user.id, source, matched)


async def guard(
    session: AsyncSession, user: User, text: str, source: SafetySource
) -> tuple[str, ...]:
    """Match `text`; on a red flag set the hold + log the event. Returns matched rule ids.

    Callers MUST NOT call the LLM when this returns a non-empty tuple; reply with
    `safety_message(lang)` (+ `hold_buttons(lang)`) instead.
    """
    matched = match_red_flags(text)
    if matched:
        await apply_hold(session, user, source, matched)
    return matched


def clear_hold(user: User) -> bool:
    """Clear the training hold (`/clearhold` or the button). Returns whether one was set."""
    was_set = user.training_hold
    user.training_hold = False
    user.training_hold_reason = None
    return was_set
