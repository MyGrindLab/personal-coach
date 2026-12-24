"""RU/EN user-facing strings.

`t("namespace.key", lang, **kw)` looks up `locales/<lang>/<namespace>.json`
(nested objects are flattened with dots) and formats it with `str.format(**kw)`.
Every key must exist in both languages; `tests/unit/test_i18n.py` enforces it.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Final, Literal, get_args

Lang = Literal["en", "ru"]
LANGS: Final[tuple[Lang, ...]] = get_args(Lang)
DEFAULT_LANG: Final[Lang] = "en"
_LOCALES_DIR = Path(__file__).parent / "locales"
# Every `locales/en/<namespace>.json` is a namespace, so a new file needs no code change.
# The parity test fails if a namespace file is missing in another language.
NAMESPACES: Final[tuple[str, ...]] = tuple(
    sorted(path.stem for path in (_LOCALES_DIR / DEFAULT_LANG).glob("*.json"))
)


class MissingTranslationError(KeyError):
    pass


def _flatten(prefix: str, node: Any, out: dict[str, str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            _flatten(f"{prefix}.{key}", value, out)
    elif isinstance(node, str):
        out[prefix] = node
    else:
        raise TypeError(f"i18n value at {prefix!r} must be a string or object")


@lru_cache(maxsize=len(LANGS))
def catalog(lang: Lang) -> dict[str, str]:
    """All keys for `lang`, flattened: {"common.help": "...", ...}."""
    out: dict[str, str] = {}
    for namespace in NAMESPACES:
        path = _LOCALES_DIR / lang / f"{namespace}.json"
        _flatten(namespace, json.loads(path.read_text(encoding="utf-8")), out)
    return out


def normalize_lang(code: str | None) -> Lang:
    """Map a Telegram `language_code` (e.g. `ru`, `ru-RU`, `en-GB`) to a supported language."""
    if code and code.lower().split("-")[0] == "ru":
        return "ru"
    return DEFAULT_LANG


def t(key: str, lang: str | None, **kwargs: Any) -> str:
    """Translate `key` into `lang` (unknown languages fall back to English)."""
    resolved = normalize_lang(lang)
    try:
        template = catalog(resolved)[key]
    except KeyError:
        raise MissingTranslationError(f"{key} ({resolved})") from None
    return template.format(**kwargs) if kwargs else template
