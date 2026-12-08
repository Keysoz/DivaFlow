"""Arabic-first message catalogue for the bot and its alerts (TASK-PUB-03).

Every user-facing string lives in ``locales/ar.json`` and ``locales/en.json``;
nothing is hard-coded. Arabic is primary, English is the fallback only when the
caller asks for it. A missing key raises ``KeyError`` instead of showing a blank
message, and the translation test keeps both files in step.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

LOCALES_DIR = Path(__file__).parent / "locales"
LANGUAGES = ("ar", "en")
DEFAULT_LANGUAGE = "ar"


@lru_cache
def _catalog(language: str) -> dict[str, str]:
    path = LOCALES_DIR / f"{language}.json"
    data: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    return data


def language_for(telegram_code: str | None) -> str:
    """Pick a message language from Telegram's ``language_code``.

    Arabic is the default: a missing or unfamiliar code gets Arabic, and an
    explicit English code gets English.
    """
    if telegram_code and telegram_code.lower().startswith("en"):
        return "en"
    return DEFAULT_LANGUAGE


def t(key: str, language: str = DEFAULT_LANGUAGE, /, **params: object) -> str:
    """Return one translated string, formatted with ``params``."""
    lang = language if language in LANGUAGES else DEFAULT_LANGUAGE
    text = _catalog(lang).get(key) or _catalog(DEFAULT_LANGUAGE).get(key)
    if text is None:
        raise KeyError(f"missing translation key: {key}")
    return text.format(**params) if params else text


def keys(language: str) -> set[str]:
    """Keys present in one catalogue (used by the parity test)."""
    return set(_catalog(language))
