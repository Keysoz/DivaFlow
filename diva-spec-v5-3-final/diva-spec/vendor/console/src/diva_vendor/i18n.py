"""Arabic/English strings for the vendor console (VEN-01).

Arabic is the default and the page is RTL, matching the store. The console is
internal, but keeping both languages means the same screens work for a partner
or an accountant who does not read Arabic. Arabic copy still needs a native
review before it is shown to a customer-facing audience.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

I18N_DIR = Path(__file__).resolve().parent / "i18n"
LANGUAGES = ("ar", "en")
DEFAULT_LANGUAGE = "ar"


@lru_cache(maxsize=len(LANGUAGES))
def catalog(language: str) -> dict[str, str]:
    code = language if language in LANGUAGES else DEFAULT_LANGUAGE
    path = I18N_DIR / f"{code}.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return {key: str(value) for key, value in data.items()}


def translate(key: str, language: str = DEFAULT_LANGUAGE, **values: Any) -> str:
    text = catalog(language).get(key) or catalog(DEFAULT_LANGUAGE).get(key) or key
    if values:
        try:
            return text.format(**values)
        except (KeyError, IndexError):
            return text
    return text


def direction(language: str) -> str:
    return "rtl" if language == DEFAULT_LANGUAGE else "ltr"
