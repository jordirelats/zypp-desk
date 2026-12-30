# SPDX-License-Identifier: GPL-3.0-or-later
"""Translations (gettext). Source strings are English; po/ holds the translations."""

import gettext
import json
import locale
import os
from pathlib import Path

DOMAIN = "zypp-desk"
_LOCALE_DIRS = (
    Path(__file__).resolve().parent.parent / "locale",  # running from the source tree
    Path("/usr/local/share/locale"),
    Path("/usr/share/locale"),
)


# the country of each language, where its own code does not say it ("ca" is ca_ES), for the programs it starts
_COUNTRY = {"ca": "ES", "en": "US"}


def available():
    """The languages the window speaks, English among them: their codes."""
    found = {p.parent.parent.name for d in _LOCALE_DIRS for p in d.glob(f"*/LC_MESSAGES/{DOMAIN}.mo")}
    return sorted(found | {"en"})


def _chosen():
    """The language chosen in Settings, or "" (the computer's). Read here, before anything else is: every text of the
    window is translated as its module loads. The same file as settings.py."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    try:
        code = json.loads((base / "zypp-desk" / "settings.json").read_text(encoding="utf-8")).get("language")
    except (OSError, ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) and code in available() else ""


CHOSEN = _chosen()


def _load():
    if CHOSEN == "en":
        return gettext.NullTranslations()
    for d in _LOCALE_DIRS:
        if gettext.find(DOMAIN, str(d), [CHOSEN] if CHOSEN else None):
            return gettext.translation(DOMAIN, str(d), [CHOSEN] if CHOSEN else None)
    return gettext.NullTranslations()


_t = _load()
_ = _t.gettext
ngettext = _t.ngettext
# a context for the same English words used in two roles ("Remove {name}" as a button and as a change in a list:
# Catalan says "Treu" for the first and "Treure" for the second)
pgettext = _t.pgettext


def dots(text) -> str:
    """The text of a button that asks before it does anything ("Install VLC…"), or of something still going on."""
    # TRANSLATORS: the dots after the text of a button, with a space before them where the language wants one
    return _("{text}…").format(text=text)


def used_lang() -> str:
    """The language the window speaks: the one of the translation that was found, or English."""
    return _t.info().get("language") or "en"


def user_lang() -> str:
    """The locale of the messages, passed to zypper so the terminal speaks the language of the window: the computer's,
    or that of the language chosen in Settings."""
    return _CHOSEN_LOCALE or _computer_lang()


def message_env() -> dict:
    """The environment of a program that must speak that language. LANGUAGE goes before the locale in gettext, so the
    computer's must not stay in it when another language was chosen."""
    lang = user_lang()
    return {"LANG": lang, "LC_ALL": lang, **({"LANGUAGE": CHOSEN} if CHOSEN else {})}


def computer_language():
    """The language of the window when none is chosen: a code of available()."""
    for part in [*(os.environ.get("LANGUAGE") or "").split(":"), _computer_lang()]:
        code = part.split(".")[0].split("@")[0].split("_")[0]
        if code in available():
            return code
    return "en"


def _locale_of(code):
    """The locale of the chosen language; the computer's when it is of that language already, or when the system does not
    have the other one (a small installation: a program would speak English with it)."""
    mine = _computer_lang()
    if not code or mine.split(".")[0].split("_")[0] == code:
        return ""
    name, before = f"{code}_{_COUNTRY.get(code, code.upper())}.UTF-8", locale.setlocale(locale.LC_CTYPE)
    try:
        locale.setlocale(locale.LC_CTYPE, name)
        locale.setlocale(locale.LC_CTYPE, before)
    except locale.Error:
        return ""
    return name


def _computer_lang():
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(var)
        if v:
            return v
    return "C"


_CHOSEN_LOCALE = _locale_of(CHOSEN)
