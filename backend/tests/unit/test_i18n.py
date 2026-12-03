from __future__ import annotations

import string

import pytest

from app.i18n import LANGS, MissingTranslationError, catalog, normalize_lang, t


def _placeholders(template: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(template) if name}


def test_every_key_exists_in_every_language() -> None:
    keysets = {lang: set(catalog(lang)) for lang in LANGS}
    reference = keysets["en"]
    for lang, keys in keysets.items():
        assert keys - reference == set(), f"keys only in {lang}"
        assert reference - keys == set(), f"keys missing in {lang}"


def test_placeholders_match_across_languages() -> None:
    en = catalog("en")
    for lang in LANGS:
        for key, template in catalog(lang).items():
            assert _placeholders(template) == _placeholders(en[key]), f"{lang}:{key}"


def test_no_empty_strings() -> None:
    for lang in LANGS:
        for key, template in catalog(lang).items():
            assert template.strip(), f"{lang}:{key} is empty"


def test_translate_and_format() -> None:
    assert t("errors.payload_too_large", "en", max_mb=200) == "The file is too large (max 200 MB)."
    assert "200 МБ" in t("errors.payload_too_large", "ru", max_mb=200)


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("ru", "ru"),
        ("ru-RU", "ru"),
        ("RU", "ru"),
        ("en", "en"),
        ("en-GB", "en"),
        ("de", "en"),
        (None, "en"),
        ("", "en"),
    ],
)
def test_normalize_lang(code: str | None, expected: str) -> None:
    assert normalize_lang(code) == expected


def test_unknown_language_falls_back_to_english() -> None:
    assert t("common.buttons.skip", "de") == t("common.buttons.skip", "en")


def test_missing_key_raises() -> None:
    with pytest.raises(MissingTranslationError):
        t("common.does_not_exist", "en")
