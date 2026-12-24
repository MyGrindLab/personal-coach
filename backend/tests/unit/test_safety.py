"""Red-flag guard (design 5.3): table-driven RU/EN positives and safe phrases."""

from __future__ import annotations

import pytest

from app.domain.health.safety import RULES, match_red_flags, normalize

POSITIVES: list[tuple[str, str]] = [
    # chest pain / pressure
    ("I felt chest pain during the run", "chest_pain"),
    ("Some pressure in my chest when climbing stairs", "chest_pain"),
    ("Chest tightness after intervals", "chest_pain"),
    ("Сильная боль в груди на пробежке", "chest_pain"),
    ("Давит в груди, когда поднимаюсь", "chest_pain"),
    ("грудь болит после тренировки", "chest_pain"),
    # fainting
    ("I fainted after the race", "fainting"),
    ("Passed out for a few seconds yesterday", "fainting"),
    ("Lost consciousness at the finish", "fainting"),
    ("Вчера был обморок после бега", "fainting"),
    ("Потерял сознание на тренировке", "fainting"),
    ("ПОТЕРЯЛА СОЗНАНИЕ", "fainting"),
    # shortness of breath at rest
    ("Shortness of breath at rest since Monday", "breath_at_rest"),
    ("I'm out of breath even while sitting", "breath_at_rest"),
    ("At night I get short of breath", "breath_at_rest"),
    ("I can't breathe properly", "breath_at_rest"),
    ("Одышка в покое уже два дня", "breath_at_rest"),
    ("задыхаюсь ночью", "breath_at_rest"),
    ("Не могу отдышаться", "breath_at_rest"),
    # palpitations / irregular heartbeat
    ("Palpitations during the easy run", "palpitations"),
    ("My heart is racing for no reason", "palpitations"),
    ("irregular heartbeat on my watch", "palpitations"),
    ("Сердцебиение и перебои в работе сердца", "palpitations"),
    ("Сердце колотится в покое", "palpitations"),
    # severe dizziness
    ("I was severely dizzy after the session", "severe_dizziness"),
    ("Very dizzy, the room is spinning", "severe_dizziness"),
    ("Сильное головокружение после интервалов", "severe_dizziness"),
    ("Потемнело в глазах на подъёме", "severe_dizziness"),
    # one-sided numbness / weakness / slurred speech
    ("Numbness on one side of my body", "stroke_signs"),
    ("Slurred speech after the long ride", "stroke_signs"),
    ("Онемение левой руки и ноги", "stroke_signs"),
    ("Слабость в правой руке, язык заплетается", "stroke_signs"),
    # coughing blood
    ("I was coughing up blood this morning", "coughing_blood"),
    ("Кашляю кровью", "coughing_blood"),
    # dark urine after exercise
    ("Dark urine after the crossfit workout", "dark_urine"),
    ("cola-colored urine today", "dark_urine"),
    ("Моча тёмная после тренировки", "dark_urine"),
    ("Тёмная моча после приседаний", "dark_urine"),
    # sudden severe headache
    ("Sudden headache, worst headache of my life", "severe_headache"),
    ("Резкая головная боль на тренировке", "severe_headache"),
    ("Голова сильно заболела во время бега", "severe_headache"),
]

SAFE: list[str] = [
    "Legs are tired after yesterday's long run",
    "I want to run a marathon in under 4 hours",
    "Chest press 3x10 felt heavy",
    "A bit out of breath during the intervals, as expected",
    "Slept 7 hours, feel fresh",
    "My knee hurts a little after squats",
    "Ноги забиты после длинной",
    "Хочу пробежать полумарафон за 1:50",
    "Жим лёжа на грудь 4 по 8",
    "Немного устал, сон 6 часов",
    "Сердце тренированное, пульс покоя 48",
    "Голова немного болит после работы",
    "",
]


@pytest.mark.parametrize(("text", "rule"), POSITIVES)
def test_positive_phrases_match(text: str, rule: str) -> None:
    assert rule in match_red_flags(text)


@pytest.mark.parametrize("text", SAFE)
def test_safe_phrases_do_not_match(text: str) -> None:
    assert match_red_flags(text) == ()


def test_every_rule_has_a_positive_example() -> None:
    covered = {rule for _, rule in POSITIVES}
    assert covered == {rule.id for rule in RULES}


def test_normalize() -> None:
    assert normalize("  Тёмная\n\tМОЧА  ") == "темная моча"
    assert normalize("I can’t breathe") == "i can't breathe"


def test_multiple_rules() -> None:
    assert set(match_red_flags("chest pain and I fainted")) == {"chest_pain", "fainting"}
