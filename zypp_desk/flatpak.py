# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only queries to the flatpak command, run as the user.

Changes (install, uninstall, update) go through the queue (txqueue.flatpak_steps). Those of the system
installation run as root through the helper ("flatpak-system"), with the same password as zypper: openSUSE asks
for the administrator password for them, and with --noninteractive flatpak cannot ask it itself ("Flatpak system
operation Deploy not allowed for user"). Those of the user's own installation run as the user: they need none.
As root, flatpak still sees the user's own installation when it works out what nothing uses (the helper sets
FLATPAK_USER_DIR): an app installed only for the user may run on a runtime of the system installation.

flatpak runs on the computer the window looks after (host.py): there, the user's own installation is the one of the
user the window logs in as.
"""

import os
import re

from . import host
from .backend import check_answered

# Names and descriptions in the user's language, but numbers with a dot, so sizes can be read.
ENV = dict(os.environ, LC_NUMERIC="C")
# 'flatpak info' with English field names, which are read by name; the app shows its own labels.
ENV_C = dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE="C")
APP_ID_RE = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}")


def available():
    return host.which("flatpak") is not None


def _run(args, timeout=120, env=None):
    return host.run(["flatpak", *args], capture_output=True, text=True, errors="replace", env=env or ENV, timeout=timeout)


class FlatpakError(Exception):
    """flatpak could not do what it was asked, in its own words."""


def _table(args, cols, timeout=120, names=(), env=None, check=False):
    """A flatpak table. names go after '--', so a name can never be read as an option. check: raise FlatpakError when
    flatpak says that it could not (else its table is only empty)."""
    p = _run([*args, "--columns=" + ",".join(cols), *(["--", *names] if names else [])], timeout=timeout, env=env)
    if check and p.returncode:
        check_answered(p)  # another computer that cannot be reached: host.Unreachable
        said = [ln.strip() for ln in (p.stderr or "").splitlines() if ln.strip()]
        raise FlatpakError(re.sub(r"^error: ", "", said[-1]) if said else f"flatpak: {p.returncode}")
    rows = []
    for line in p.stdout.splitlines():
        if not line.strip():
            continue
        vals = line.split("\t")
        rows.append({c: (vals[i].strip() if i < len(vals) else "") for i, c in enumerate(cols)})
    return rows


def parse_size(text):
    """'142.1 MB' (flatpak counts in powers of 1000) → bytes, or None."""
    m = re.search(r"([\d.,]+)\s*([kKMGT]?)i?B\b", text or "")
    if not m:
        return None
    try:
        value = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    power = {"": 0, "k": 1, "K": 1, "M": 2, "G": 3, "T": 4}[m.group(2)]
    return int(value * 1000 ** power)


def installed(runtimes=False):
    kind = "--runtime" if runtimes else "--app"
    rows = _table(["list", kind], ["application", "name", "version", "branch", "origin", "installation", "size"])
    # the sizes apart, in English: in other languages the unit changes too ("142,1 Mo")
    key = ("application", "branch", "installation")
    sizes = {tuple(r[k] for k in key): r["size"] for r in _table(["list", kind], [*key, "size"], env=ENV_C)} if rows else {}
    for r in rows:
        r["size"] = sizes.get(tuple(r[k] for k in key)) or r["size"]
        r["bytes"] = parse_size(r["size"])
    return rows


def installed_from(remote, installation):
    """Apps and runtimes of one installation ('system' or 'user') that came from this remote, each with
    "kind": "app" or "runtime"."""
    out = []
    for kind in ("app", "runtime"):
        for r in _table(["list", f"--{installation}", f"--{kind}"], ["application", "name", "origin"]):
            if r["origin"] == remote and r["application"]:
                out.append(dict(r, kind=kind))
    return out


class Updates(list):
    """The rows of updates(), and the remotes that did not answer: unanswered, [(remote, why)]."""

    def __init__(self, rows=(), unanswered=()):
        super().__init__(rows)
        self.unanswered = list(unanswered)


def updates():
    """Apps and runtimes with an update waiting, in every installation, each with its "installation" ('system' or
    'user'): the system's are updated as root, through the helper, and the user's as the user. A runtime with several
    branches waiting (25.08 and 26.08) is one entry, with both: 'flatpak update ID' updates every branch there is.

    A remote that does not answer: flatpak then gives nothing at all, not even of the others, so they are asked one by
    one. What came is an Updates (its unanswered says which ones did not); when none answered, FlatpakError (or
    host.Unreachable, when the other computer does not)."""
    out, seen, dead, there = [], {}, {}, None
    for inst in ("system", "user"):
        args = ["remote-ls", "--updates", f"--{inst}"]
        cols = ["application", "version", "branch", "origin"]
        try:
            rows = _table(args, cols, timeout=180, check=True)
        except FlatpakError as e:
            if there is None:
                there = {(r["installation"], r["name"]) for r in remotes() if r["enabled"]}
            rows, names = [], sorted(n for i, n in there if i == inst) or [""]
            for name in names:
                try:
                    if len(names) == 1:  # it has just been asked
                        raise e
                    rows += _table(args, cols, timeout=180, names=[name], check=True)
                except FlatpakError as e2:
                    dead[inst, name] = str(e2)
        for r in rows:
            first = seen.get((inst, r["application"]))
            if first is None:
                seen[inst, r["application"]] = first = dict(r, installation=inst)
                out.append(first)
                continue
            for k in ("version", "branch", "origin"):
                if r.get(k) and r[k] not in (first.get(k) or "").split(", "):
                    first[k] = ", ".join(x for x in (first.get(k), r[k]) if x)
    if dead and not out and not there - set(dead):
        raise FlatpakError(next(iter(dead.values())))
    if host.is_remote() and out:
        _copy_icons(r["application"] for r in out)
    return Updates(out, [(name or inst, why) for (inst, name), why in dead.items()])


def _copy_icons(app_ids):
    """On another computer, the catalogue icons of these apps are copied here, where the window shows them
    (appicons.flatpak_icon_file finds them then). An icon that cannot be copied is only left out."""
    try:
        from . import appicons
        appicons.fetch_flatpak_icons(list(app_ids))
    except Exception:  # an icon is never worth a failure
        pass


def search(term):
    rows = _table(["search"], ["application", "name", "version", "branch", "remotes", "description"],
                  timeout=180, names=[term])
    # "No matches found" is printed on stdout with exit code 0: keep only real app IDs (reverse DNS)
    return [r for r in rows if APP_ID_RE.fullmatch(r["application"])]


def remotes():
    out = []
    for r in _table(["remotes", "--show-disabled"], ["name", "title", "url", "options"]):
        opts = set(r["options"].split(","))
        r["installation"] = "user" if "user" in opts else "system"
        r["enabled"] = "disabled" not in opts
        out.append(r)
    return out


def _parse_info(text):
    """'flatpak info' / 'remote-info' (in English): the title line and the 'Key: value' fields."""
    title, fields = "", {}
    for line in text.splitlines():
        m = re.match(r"^\s*([A-Z][A-Za-z -]*?):\s(.*)$", line)
        if m:
            fields[m.group(1).strip()] = m.group(2).strip()
        elif line.strip() and not fields and not title:
            title = line.strip()
    return {"title": title, "fields": fields}


def eol_of(fields):
    """(message, replacement app) when the app is no longer maintained, else None."""
    if "End-of-life" in fields or "End-of-life-rebase" in fields:
        return fields.get("End-of-life", ""), fields.get("End-of-life-rebase", "")
    return None


def details(app, installation=None):
    """An installed app: dict(title, fields, eol, perms)."""
    inst = [f"--{installation}"] if installation in ("system", "user") else []
    info = _parse_info(_run(["info", *inst, "--", app], env=ENV_C).stdout)
    info["eol"] = eol_of(info["fields"])
    info["perms"] = _run(["info", "--show-permissions", *inst, "--", app]).stdout.strip()
    return info


def remote_details(remote, app):
    """An app in a remote, not installed: dict(title, fields, eol, perms='')."""
    info = _parse_info(_run(["remote-info", "--", remote, app], timeout=180, env=ENV_C).stdout)
    info["eol"] = eol_of(info["fields"])
    info["perms"] = ""
    return info


def eol_apps(apps):
    """{app ID: (message, replacement)} for the installed apps that are no longer maintained.
    apps: rows from installed(). One 'flatpak info' per app: call it in a thread."""
    out = {}
    for r in apps:
        if not APP_ID_RE.fullmatch(r.get("application", "")):
            continue
        p = _run(["info", f"--{r.get('installation') or 'system'}", "--", r["application"]], env=ENV_C, timeout=30)
        eol = eol_of(_parse_info(p.stdout)["fields"])
        if eol:
            out[r["application"]] = eol
    return out
