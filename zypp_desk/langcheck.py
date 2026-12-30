# SPDX-License-Identifier: GPL-3.0-or-later
"""Is the language of this computer among zypper's requested languages?

zypper installs the translations of the programs (the -lang packages, dictionaries) only for the languages it was
asked for (/var/lib/zypp/RequestedLocales). A computer set up in a language that zypper was never asked for
shows parts of its programs in English, and nothing says why. Zypp Desk proposes to add it (Home), for whatever
language the computer uses. No Qt; files only, of the computer this window looks after (host.py).
"""

import io
import os
import re

from . import host

REQUESTED = "/var/lib/zypp/RequestedLocales"
LOCALE_CONF = "/etc/locale.conf"


def _code(value):
    """'ca_ES.UTF-8@euro' → 'ca_ES'; None for C, POSIX or nothing."""
    v = (value or "").strip().strip('"').split(".")[0].split("@")[0]
    if not v or v in ("C", "POSIX") or not re.fullmatch(r"[a-z]{2,3}(_[A-Z]{2})?", v):
        return None
    return v


def system_language(conf=LOCALE_CONF):
    """The language of the computer: LANG of /etc/locale.conf, else of this session (not for another computer:
    this window's session says nothing about it, so None)."""
    try:
        for line in io.StringIO(host.read_text(conf, errors="replace")):
            if line.startswith("LANG="):
                code = _code(line.split("=", 1)[1])
                if code:
                    return code
    except OSError:
        pass
    if host.is_remote():
        return None
    return _code(os.environ.get("LANG"))


def requested(path=REQUESTED):
    """The languages zypper was asked for, or None if the file cannot be read."""
    try:
        text = host.read_text(path, errors="replace")
    except OSError:
        return None
    return {line.strip() for line in io.StringIO(text) if line.strip() and not line.startswith("#")}


def missing_system_language(conf=LOCALE_CONF, path=REQUESTED):
    """The code of the computer's language when zypper was not asked for it (so its translations are not
    installed), else None. English needs nothing: the programs are written in it."""
    req = requested(path)
    if req is None:
        return None
    # the computer's language first; then the one of this session, which the desktop's own settings change without
    # touching /etc/locale.conf (not for another computer: this session says nothing about it)
    codes = [system_language(conf)]
    if not host.is_remote():
        codes.append(_code(os.environ.get("LC_MESSAGES") or os.environ.get("LANG")))
    for code in codes:
        if code and code.split("_")[0] != "en" and code not in req and code.split("_")[0] not in req:
            return code
    return None
