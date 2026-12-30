# SPDX-License-Identifier: GPL-3.0-or-later
"""A report of a problem with Zypp Desk, for its authors: what it says and where it goes. (Its window: pages/report.py.)

Zypp Desk sends nothing. It writes the text (what the person says, the versions, the last command and the last lines of
the terminal), shows all of it, and opens the page of GitHub for a new report with the text in it; the person sends it
from there, or copies it.

A report is public, so what says who or where you are is covered before it is shown (privacy.py). The person's own words
stay as they are.
"""

import os
import re
import sys
import threading
import time
import traceback
from urllib.parse import quote

from PySide6.QtCore import QLocale

from . import APP_NAME, VERSION, backend, host, i18n
from .i18n import _, pgettext
from .privacy import cover, covered_words, people

NEW_REPORT = "https://github.com/jordirelats/zypp-desk/issues/new"
# where a report goes by e-mail, for who has no account on GitHub; empty: the window only offers to copy it
MAIL = "appsdejordi@gmail.com"
# GitHub refuses a longer address (8 KB), and somebody who has to sign in first loses the text of one of more than about
# 5,000 characters (measured in December 2026)
MAX_URL = 4800
MAX_LINES = 25          # of the terminal
LINES_ROOM = 2200       # what they may take of the address, once written for it ("·" takes six characters)
ERROR_ROOM = 900
LINE_LENGTH = 220
COMMAND_LENGTH = 300
HELP_LINES = 60         # of the terminal, in what is copied to ask for help (for_help): no address has to hold it

# ------------------------------------------------------------------ errors of the program itself
_last_error = None  # (its text, when: "15:12")


def watch_errors():
    """From now on, remember the last error of the program itself that nothing caught (it is written to the journal, as
    always): a report without it says little."""
    before, before_thread = sys.excepthook, threading.excepthook

    def note(kind, value, tb):
        global _last_error
        try:
            if value is not None and not isinstance(value, (KeyboardInterrupt, SystemExit)):
                _last_error = "".join(traceback.format_exception(kind, value, tb)), time.strftime("%H:%M")
        except Exception:  # an error that cannot even be written: the hook must not add another one
            pass

    def hook(kind, value, tb):
        note(kind, value, tb)
        before(kind, value, tb)

    def thread_hook(args):
        note(args.exc_type, args.exc_value, args.exc_traceback)
        before_thread(args)

    sys.excepthook, threading.excepthook = hook, thread_hook


def last_error():
    """(its text, the time) of the last one, or None."""
    return _last_error


def forget_error():
    """It is in a report: the next one does not say it again."""
    global _last_error
    _last_error = None


# ------------------------------------------------------------------ what the report says
def _versions_of(names, run):
    try:
        r = run(["rpm", "-q", "--qf", "%{NAME} %{VERSION}\n", *names], capture_output=True, text=True, errors="replace", timeout=6)
        found = (line.split(" ") for line in r.stdout.splitlines())
        return {f[0]: f[1] for f in found if len(f) == 2 and f[0] in names}
    except Exception:  # no rpm, no answer: the report goes without them
        return {}


def desktop():
    name = os.environ.get("XDG_CURRENT_DESKTOP", "").split(":")[-1].strip()
    if name.upper() != "KDE":
        return name
    import subprocess
    version = _versions_of(["plasma6-workspace"], subprocess.run).get("plasma6-workspace")
    return f"Plasma {version}" if version else "Plasma"


def language():
    code = i18n.used_lang()
    return "English" if code.startswith("en") else QLocale(code).nativeLanguageName() or code


def versions(quick=False):
    """[Zypp Desk, the system, zypper, the desktop, the language]: the first line of every report."""
    from . import distro
    if quick:
        return [f"{APP_NAME} {VERSION}", language()] + ([_("another computer, over SSH")] if host.is_remote() else [])
    out = [f"{APP_NAME} {VERSION}"]
    try:
        system = distro.current()
    except Exception:
        system = {"name": "", "version": ""}
    name, number = system["name"], system["version"]
    out.append(name if number in name else f"{name} {number}")
    zypper = _versions_of(["zypper"], host.run).get("zypper")
    if zypper:
        out.append(f"zypper {zypper}")
    out += [desktop(), language()]
    if host.is_remote():
        out.append(_("another computer, over SSH"))
    return [x for x in out if x]


def last_step(steps):
    """The command the report is about: the one that failed, or the last one that ran."""
    ran = [s for s in steps if s.state in ("running", "done", "failed")]
    return next((s for s in reversed(ran) if s.state == "failed"), ran[-1] if ran else None)


def _room(text):
    return len(quote(text, safe=""))


def _tail(lines, most, room):
    """The last lines that fit."""
    out = []
    for line in reversed(lines):
        if not line.strip():
            continue
        line = line.rstrip()
        line = line if len(line) <= LINE_LENGTH else line[:LINE_LENGTH] + "…"
        while not out and _room(line + "\n") > room and len(line) > 20:  # the end always says something
            line = line[:len(line) * 3 // 4].rstrip("…") + "…"
        room -= _room(line + "\n")
        if room < 0 or len(out) >= most:
            break
        out.insert(0, line)
    return out


def gather(lines, command=None, code=None, error=None, quick=False):
    """Everything the report says apart from the person's words, already covered. In a thread: it asks rpm, and the
    other computer (quick: it asks nobody). lines: the end of the terminal; command, code: of the last step; error:
    last_error()."""
    who = people()
    kinds = set()

    def clean(text):
        text, k = cover(text, who)
        kinds.update(k)
        return text

    data = {"versions": " · ".join(versions(quick)), "command": "", "code": code, "error": [], "error_time": "",
            "lines": []}
    if command:
        c = clean("$ " + " ".join(command.split()))[2:]
        data["command"] = c if len(c) <= COMMAND_LENGTH else c[:COMMAND_LENGTH] + "…"
    if error:
        error, data["error_time"] = error
        data["error"] = _tail(clean(error).splitlines(), 12, ERROR_ROOM)
    data["lines"] = _tail(clean("\n".join(lines)).splitlines(), MAX_LINES, LINES_ROOM)
    data["covered"] = covered_words(kinds)
    return data


def for_help(lines, command=None, code=None):
    """The text to paste where somebody asks for help (a forum, a chat, a friend): what they always ask first. In a
    thread: it asks rpm and reads the repositories. Covered as a report is; its headings in English."""
    who = people()

    def clean(text):
        return cover(text, who)[0]

    out = [" · ".join(versions())]
    try:
        repos = [r for r in backend.repos() if r.get("enabled")]
    except Exception:  # noqa: BLE001 - without them the rest is still of use
        repos = []
    if repos:
        out.append("Repositories (priority, name, address):\n" + "\n".join(
            clean(f"  {r.get('priority', 99)}  {r.get('name') or r['alias']}  {r.get('url') or ''}") for r in repos))
    if command:
        out.append("$ " + clean("$ " + " ".join(command.split()))[2:]
                   + (f"\n(exit code {code})" if code is not None else ""))
    said = [ln.rstrip() for ln in clean("\n".join(lines)).splitlines() if ln.strip()][-HELP_LINES:]
    if said:
        out.append("\n".join(said))
    return "\n\n".join(out) + "\n"


def _block(lines):
    """Lines as they are, whatever they say (a longer fence than any in them)."""
    text = "\n".join(lines)
    fence = "`" * max([3] + [len(m) + 1 for m in re.findall(r"`+", text)])
    return f"{fence}\n{text}\n{fence}"


def compose(words, data, parts=("versions", "command", "error", "lines")):
    """The text of the report (Markdown; its headings in English, the language of the project)."""
    out = [words.strip() or _("(Write here what you wanted to do, and what happened.)")]
    if "versions" in parts and data["versions"]:
        out.append("**Versions:** " + data["versions"])
    if "command" in parts and data["command"]:
        c, tick = data["command"], "`"
        while tick in c:
            tick += "`"
        space = " " if "`" in c else ""
        out.append(f"**Last command:** {tick}{space}{c}{space}{tick}"
                   + (f" (exit code {data['code']})" if data["code"] is not None else ""))
    if "error" in parts and data["error"]:
        out.append(f"**Error inside Zypp Desk ({data['error_time']}):**\n" + _block(data["error"]))
    if "lines" in parts and data["lines"]:
        out.append(f"**Terminal, last lines ({len(data['lines'])}):**\n" + _block(data["lines"]))
    return "\n\n".join(out) + "\n"


def subject(words, data=None):
    """The title of the report: the first sentence of what the person says, or else the command (data: gather())."""
    first = next((x.strip() for x in words.splitlines() if x.strip()), "")
    if not first and data and data["command"]:
        first = data["command"] + (f" (exit code {data['code']})" if data["code"] is not None else "")
    if not first and data and data["error"]:
        first = data["error"][-1].strip()
    first = re.split(r"(?<=[.!?])\s", first)[0].rstrip(".")
    if len(first) > 80:
        first = first[:80].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return first or f"{APP_NAME} {VERSION}"


def address(title, body, mail=False):
    """(the address of GitHub's page for a new report with the text in it, whether all of it fits). mail: the address
    that opens a new message to MAIL in the mail program (or in the web page that does its work: the same limit)."""
    title, body = (x.encode("utf-8", "replace").decode("utf-8") for x in (title, body))  # (a name of a file, pasted)
    if mail:
        title = f"[{APP_NAME}] {title}"  # the address may be for several programs
        url = f"mailto:{MAIL}?subject={quote(title, safe='')}&body="
        body = body.replace("\n", "\r\n")  # as the lines of a message are written (RFC 6068)
    else:
        url = f"{NEW_REPORT}?title={quote(title, safe='')}&body="
    whole = url + quote(body, safe="")
    if len(whole) <= MAX_URL:
        return whole, True
    # TRANSLATORS: in the web page of the report or in the message, where the text (already copied) has to be pasted
    return url + quote(pgettext("report", "(Paste here the text that Zypp Desk has copied: Ctrl+V.)"), safe=""), False
