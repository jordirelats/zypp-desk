# SPDX-License-Identifier: GPL-3.0-or-later
"""A report of a problem with Zypp Desk, for its authors: what it says and where it goes. (Its window: pages/report.py.)

Zypp Desk sends nothing. It writes the text (what the person says, the versions, the last command and the last lines of
the terminal), shows all of it, and opens the page of GitHub for a new report with the text in it; the person sends it
from there, or copies it.

A report is public, so what says who or where you are is covered before it is shown: the user's name, the home folder and
the folders in it, the name of the computer, e-mail addresses, the addresses of the home network, and the passwords and
keys that an address carries. The person's own words stay as they are.
"""

import os
import pwd
import re
import sys
import threading
import traceback
from urllib.parse import quote

from PySide6.QtCore import QLocale

from . import APP_NAME, VERSION, host, i18n
from .i18n import _, pgettext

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

# ------------------------------------------------------------------ errors of the program itself
_last_error = None


def watch_errors():
    """From now on, remember the last error of the program itself that nothing caught (it is written to the journal, as
    always): a report without it says little."""
    before, before_thread = sys.excepthook, threading.excepthook

    def note(kind, value, tb):
        global _last_error
        try:
            if value is not None and not isinstance(value, (KeyboardInterrupt, SystemExit)):
                _last_error = "".join(traceback.format_exception(kind, value, tb))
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
    return _last_error


# ------------------------------------------------------------------ what is covered
# the name of a computer or a user that is nobody's: covering it would only spoil the text
_COMMON_HOSTS = {"localhost", "linux", "opensuse", "tumbleweed", "suse", "leap"}
_COMMON_NAMES = {"root", "user", "guest", "admin", "linux", "opensuse", "suse"}
_NOT_MAIL = {"service", "socket", "timer", "target", "mount", "automount", "path", "slice", "scope", "device", "swap"}
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.([A-Za-z][\w-]+)")
_LOGIN = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/@'\"]+@", re.I)
_QUERY = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^\s?'\"]+\?)[^\s'\"]+", re.I)
_HOME_NET = re.compile(r"(?<![\w.-])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\w-]|\.\d)")
_QUOTED_FOLDER = re.compile(r"(['\"])~/([^'\"\n]+)\1")
# (folders with spaces too: from "~/" to the last "/" that can be of the same path)
_FOLDER = re.compile(r"(?<![\w'\"])~/((?:[^/\n'\"~:]*[^/\n'\"~:\s]/)*[^\s'\":,;()/]+)")


def people():
    """Who and where: {"names", "homes", "computers"} of this computer and of the one the window looks after."""
    me = pwd.getpwuid(os.getuid())
    names, homes, computers = {me.pw_name}, {me.pw_dir, os.path.expanduser("~")}, {os.uname().nodename}
    full = (me.pw_gecos or "").split(",")[0].strip()
    if len(full) > 3:
        names.add(full)
    if host.is_remote():
        there = host.target()
        user, at, address = there["dest"].rpartition("@")
        if at:
            names.add(user)
        computers |= {address, there["name"]}
        try:
            info = host.info()
            homes.add(info["home"])
            computers.add(info["node"])
        except Exception:  # it does not answer: what is known from here is covered all the same
            pass
    computers |= {c.split(".")[0] for c in computers if c and not c.replace(".", "").isdigit()}
    return {"names": {n for n in names if n and n.lower() not in _COMMON_NAMES},
            "homes": {h.rstrip("/") for h in homes if h and h.rstrip("/") not in ("", "/root")},
            "computers": {c for c in computers if c and len(c) > 1 and c.lower() not in _COMMON_HOSTS}}


def _short_folder(path):
    """~/Documents/Taxes/x.rpm → ~/…/x.rpm. A hidden folder (settings, cache) says nothing about anybody."""
    parts = path.split("/")
    return "~/" + (path if parts[0].startswith(".") or len(parts) < 2 or not parts[1] else "…/" + parts[-1])


def cover(text, who):
    """(the text without what says who or where you are, the set of kinds of things covered)."""
    hidden, kinds = _("‹hidden›"), set()

    def swap(kind, pattern, new, s, flags=0):
        def once(m):
            out = new(m) if callable(new) else new
            if out != m.group(0):
                kinds.add(kind)
            return out
        return re.sub(pattern, once, s, flags=flags)

    text = swap("keys", _LOGIN, lambda m: m.group(1) + hidden + "@", text)
    text = swap("keys", _QUERY, lambda m: m.group(1) + hidden, text)
    text = swap("mail", _MAIL, lambda m: m.group(0) if m.group(1).lower() in _NOT_MAIL else hidden, text)
    for h in sorted(who["homes"], key=len, reverse=True):
        text = swap("home", re.escape(h) + r"(?![\w.-])", "~", text)
    text = swap("home", _QUOTED_FOLDER, lambda m: m.group(1) + _short_folder(m.group(2)) + m.group(1), text)
    text = swap("home", _FOLDER, lambda m: _short_folder(m.group(1)), text)
    # the longest first: "Ann Smith" before "ann"
    for n in sorted(who["computers"], key=len, reverse=True):
        text = swap("computer", r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", hidden, text, re.I)
    for n in sorted(who["names"], key=len, reverse=True):
        text = swap("user", r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", hidden, text)
    text = swap("network", _HOME_NET, hidden, text)
    return text, kinds


def covered_words(kinds):
    """What was covered, in words, for the window."""
    words = (("user", _("your user name")), ("home", _("your folders")), ("computer", _("the computer's name")),
             ("mail", _("e-mail addresses")), ("network", _("addresses of your network")),
             ("keys", _("passwords and keys in addresses")))
    return [w for k, w in words if k in kinds]


# ------------------------------------------------------------------ what the report says
def _versions_of(names, run):
    try:
        r = run(["rpm", "-q", "--qf", "%{NAME} %{VERSION}\n", *names], capture_output=True, text=True, timeout=6)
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


def versions():
    """[Zypp Desk, the system, zypper, the desktop, the language]: the first line of every report."""
    from . import distro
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
        room -= _room(line + "\n")
        if room < 0 or len(out) >= most:
            break
        out.insert(0, line)
    return out


def gather(lines, command=None, code=None, error=None):
    """Everything the report says apart from the person's words, already covered. In a thread: it asks rpm, and the
    other computer. lines: the end of the terminal; command, code: of the last step; error: last_error()."""
    who = people()
    kinds = set()

    def clean(text):
        text, k = cover(text, who)
        kinds.update(k)
        return text

    data = {"versions": " · ".join(versions()), "command": "", "code": code, "error": [], "lines": []}
    if command:
        c = clean(" ".join(command.split()))
        data["command"] = c if len(c) <= COMMAND_LENGTH else c[:COMMAND_LENGTH] + "…"
    if error:
        data["error"] = _tail(clean(error).splitlines(), 12, ERROR_ROOM)
    data["lines"] = _tail(clean("\n".join(lines)).splitlines(), MAX_LINES, LINES_ROOM)
    data["covered"] = covered_words(kinds)
    return data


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
        out.append("**Error inside Zypp Desk:**\n" + _block(data["error"]))
    if "lines" in parts and data["lines"]:
        out.append(f"**Terminal, last lines ({len(data['lines'])}):**\n" + _block(data["lines"]))
    return "\n\n".join(out) + "\n"


def subject(words):
    """The title of the report: the first sentence of what the person says."""
    first = next((x.strip() for x in words.splitlines() if x.strip()), "")
    first = re.split(r"(?<=[.!?])\s", first)[0].rstrip(".")
    if len(first) > 80:
        first = first[:80].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return first


def address(title, body, mail=False):
    """(the address of GitHub's page for a new report with the text in it, whether all of it fits). mail: the address
    that opens a new message to MAIL in the mail program (or in the web page that does its work: the same limit)."""
    if mail:
        title = f"[{APP_NAME}] {title or VERSION}"  # the address may be for several programs
        url = f"mailto:{MAIL}?subject={quote(title, safe='')}&body="
        body = body.replace("\n", "\r\n")  # as the lines of a message are written (RFC 6068)
    else:
        url = f"{NEW_REPORT}?title={quote(title, safe='')}&body="
    whole = url + quote(body, safe="")
    if len(whole) <= MAX_URL:
        return whole, True
    # TRANSLATORS: in the web page of the report or in the message, where the text (already copied) has to be pasted
    return url + quote(pgettext("report", "(Paste here the text that Zypp Desk has copied: Ctrl+V.)"), safe=""), False
