"""i18n catalogs vs the code that uses them: no missing keys at runtime, RU really is Russian."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.i18n import LANGS, NAMESPACES, catalog

SRC = Path(__file__).resolve().parents[2] / "src" / "app"
LOCALES = SRC / "i18n" / "locales"
CYRILLIC = re.compile(r"[а-яёА-ЯЁ]")
LATIN_WORD = re.compile(r"[A-Za-z]{4,}")
# Strings that legitimately are the same (or Latin) in both languages.
SAME_OK = re.compile(r"^[\W\d_]*([A-Z]{2,5}|OpenAI|Garmin|Telegram|Mini App)?[\W\d_]*$")


BRAND_TERMS = {"coaching.readiness.factor.body_battery"}  # Garmin's product name


def _t_calls() -> list[tuple[Path, int, str | None, str | None]]:
    """(file, line, literal key, f-string prefix) for every `t(...)` / `i18n.t(...)` call."""
    found: list[tuple[Path, int, str | None, str | None]] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            fn = node.func
            name = fn.id if isinstance(fn, ast.Name) else getattr(fn, "attr", None)
            if name != "t":
                continue
            arg = node.args[0]
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((path, node.lineno, arg.value, None))
            elif isinstance(arg, ast.JoinedStr) and arg.values:
                head = arg.values[0]
                if isinstance(head, ast.Constant) and isinstance(head.value, str):
                    found.append((path, node.lineno, None, head.value))
    return found


def test_the_scan_finds_calls() -> None:
    assert len(_t_calls()) > 50  # guards against the scan silently matching nothing


def test_every_key_used_in_code_exists_in_every_language() -> None:
    missing: list[str] = []
    for path, line, key, prefix in _t_calls():
        for lang in LANGS:
            keys = catalog(lang)
            if key is not None and key not in keys:
                missing.append(f"{path.name}:{line} {lang} {key}")
            if prefix is not None and not any(k.startswith(prefix) for k in keys):
                missing.append(f"{path.name}:{line} {lang} {prefix}*")
    assert missing == []


def test_namespace_files_are_identical_across_languages() -> None:
    names = {lang: {p.stem for p in (LOCALES / lang).glob("*.json")} for lang in LANGS}
    assert names["en"] == names["ru"] == set(NAMESPACES)


@pytest.mark.parametrize("lang", ["ru"])
def test_russian_values_are_translated(lang: str) -> None:
    """A RU value with real English words and no Cyrillic is an untranslated copy."""
    en = catalog("en")
    untranslated = [
        key
        for key, value in catalog(lang).items()
        if not key.startswith("common.languages.")  # language names are endonyms
        and key not in BRAND_TERMS
        and not CYRILLIC.search(value)
        and LATIN_WORD.search(re.sub(r"\{[^}]*\}", "", value))  # ignore {placeholders}
        and not SAME_OK.match(value)
        and value == en[key]
    ]
    assert untranslated == []


def test_english_values_have_no_cyrillic() -> None:
    leaked = [
        k
        for k, v in catalog("en").items()
        if CYRILLIC.search(v) and not k.startswith("common.languages.")
    ]
    assert leaked == []


def test_bot_callback_data_fits_the_telegram_limit() -> None:
    """Static callback data in code (`callback_data="..."`) must be <= 64 bytes."""
    too_long: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg == "callback_data":
                value = node.value
                if (
                    isinstance(value, ast.Constant)
                    and isinstance(value.value, str)
                    and len(value.value.encode()) > 64
                ):
                    too_long.append(f"{path.name}:{node.value.lineno}")
    assert too_long == []
