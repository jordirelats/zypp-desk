# SPDX-License-Identifier: GPL-3.0-or-later
"""Read the XML of a '--dry-run' and show what would change, without changing anything."""

import re
import xml.etree.ElementTree as ET

from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import QDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from . import unanswered
from .i18n import _, ngettext
from .pages.problems import ProblemDialog
from .problemgroups import MANY as MANY_PROBLEMS
from .runner import SUCCESS
from .txqueue import Action
from .ui import stop_only_if_it_scrolls

PROMPT_CONTINUE, PROMPT_DEP_RESOLVE, PROMPT_LICENSE = 0, 1, 10

CATEGORIES = [
    ("to-install", _("To install")),
    ("to-upgrade", _("To upgrade")),
    ("to-downgrade", _("To downgrade")),
    ("to-reinstall", _("To reinstall")),
    ("to-change-vendor", _("To change vendor")),
    ("to-change-arch", _("To change architecture")),
    ("to-remove", _("To remove")),
]


def human_size(n, precision=None):
    """A size in the user's own format (QLocale): one decimal under 10 of its unit, none from 10 on and none when
    it is a whole number ('1,5 GiB', '31 GiB', '400 MiB', '2 GiB'). precision: a fixed
    number of decimals instead, for two sizes that must not look the same."""
    try:
        n = float(n)
    except (TypeError, ValueError):
        return ""
    sign = "-" if n < 0 else ""
    size = int(round(abs(n)))
    if precision is None:
        scaled = float(size)
        while scaled >= 1024:
            scaled /= 1024
        one = round(scaled, 1)
        precision = 1 if size >= 1024 and one < 10 and one != int(one) else 0
    return sign + QLocale().formattedDataSize(size, precision)


def disk_text(value):
    """What a transaction does to the disk, in words: frees space or uses more."""
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return ""
    if n < 0:
        from . import diskspace
        if diskspace.snapshots_in_use():  # the files stay in the snapshots of the system until those are deleted
            return _("About {size} comes back once the snapshots from before this change are deleted").format(
                size=human_size(-n))
        return _("Frees {size} on disk").format(size=human_size(-n))
    return _("Uses {size} more on disk").format(size=human_size(n))


def cancelled(steps):
    """True when the password was refused or cancelled (pkexec 126/127): there is nothing to show."""
    return any(getattr(s, "code", None) in (126, 127) for s in steps)


LOCKED_EXIT = 7  # zypper: "System management is locked by the application with pid…"
_LOCKED_RX = re.compile(r"System management is locked")


def locked_text():
    return _("Another program is using the package manager now: zypper in a terminal, or Zypp Desk's own search for "
             "updates in the background. Wait a moment and try again. Nothing has changed.")


def locked_out(steps):
    """True when a step did nothing because another program was using the package manager: wait, and try again."""
    return any(getattr(s, "code", None) == LOCKED_EXIT for s in steps)


def why_not_simulated(steps, stopped=False):
    """Why a simulation has nothing to show, or None: "Stop now" was pressed while it ran (stopped: the runner's
    .stopped), the administrator password was not given, or another program was using the package manager. Then say
    this, not what zypper printed: it was cut short, so it is neither a result nor a problem."""
    if stopped:
        return _("Stopped as you asked: the simulation did not finish. Nothing has changed.")
    if cancelled(steps):
        return _("Not simulated: the administrator password was not given.")
    if locked_out(steps):
        return locked_text()
    return None


# Lines of zypper's dependency solver (the dry run runs in English) said in plain words.
_SOLVER = [
    (r"nothing provides '?([^'\s]+)'? needed by the to be installed (\S+)",
     lambda m: _("{pkg} needs {what}, and no repository provides it").format(pkg=m[2], what=m[1])),
    (r"nothing provides '?([^'\s]+)'? needed by the installed (\S+)",
     lambda m: _("the installed {pkg} needs {what}, and no repository provides it").format(pkg=m[2], what=m[1])),
    (r"the to be installed (\S+) conflicts with '?([^'\s]+)'? provided by the installed (\S+)",
     lambda m: _("{new} cannot be installed together with the installed {old}").format(new=m[1], old=m[3])),
    (r"the installed (\S+) conflicts with '?([^'\s]+)'? provided by the to be installed (\S+)",
     lambda m: _("{new} cannot be installed together with the installed {old}").format(new=m[3], old=m[1])),
    (r"the installed (\S+) requires '?(.+?)'?, but this requirement cannot be provided",
     lambda m: _("The installed {pkg} needs {dep}, and after this change nothing would provide it.").format(
         pkg=_who(m[1]), dep=plain_dep(m[2]))),
    (r"the to be installed (\S+) requires '?(.+?)'?, but this requirement cannot be provided",
     lambda m: _("{pkg}, which would be installed, needs {dep}, and nothing that can be installed with it "
                 "provides it.").format(pkg=_who(m[1]), dep=plain_dep(m[2]))),
    (r"(\S+) requires (.+), but this requirement cannot be provided",
     lambda m: _("{pkg} needs {what}, which cannot be installed").format(pkg=m[1], what=m[2])),
    (r"^Following actions will be done:?$", lambda m: _("All of these:")),
    (r"break (\S+) by ignoring some of its dependencies",
     lambda m: _("install {pkg} anyway, ignoring some of its dependencies (it may not work)").format(pkg=m[1])),
    (r"deinstallation of (\S+)", lambda m: _("remove {pkg}").format(pkg=m[1])),
    (r"do not keep (\S+) installed", lambda m: _("remove {pkg}").format(pkg=m[1])),
    (r"do not install (\S+)", lambda m: _("do not install {pkg}").format(pkg=m[1])),
    (r"keep obsolete (\S+)", lambda m: _("keep the old {pkg}").format(pkg=m[1])),
    (r"downgrade of (\S+) to (\S+)", lambda m: _("go back from {old} to {new}").format(old=m[1], new=m[2])),
]
_PROMPT_LINE = re.compile(r"Choose from above solutions|\[\d+(/\d+)*/[a-z?/]+\]\s*\(\w\)", re.I)
_QUESTION = re.compile(_PROMPT_LINE.pattern + r"|Choose the above solution", re.I)


def _words(s):
    """One line of zypper's problem text in plain words: a whole sentence we know (see _explain_problem),
    else zypper's line with the phrases we know replaced."""
    s = s.strip()
    t = _explain_problem(s, [])
    if t != s:
        return t
    for rx, fn in _SOLVER:
        s = re.sub(rx, fn, s)
    return s


def _providers_text(kind, names):
    """A 'deleted providers:' or 'uninstallable providers:' line of zypper, in plain words."""
    n = len(names)
    if kind == "deleted":
        return ngettext("Today it comes from {list}; this change replaces or removes it.",
                        "Today it comes from {list}; this change replaces or removes them.", n).format(
            list=_whos(names))
    return ngettext("{list} would provide it, but it cannot be installed together with the rest of the changes.",
                    "{list} would provide it, but none of them can be installed together with the rest of the "
                    "changes.", n).format(list=_whos(names))


def plain_problem(text):
    """A solver problem with zypper's question removed and its lines said in plain words."""
    out = []
    lines = [x for x in text.splitlines() if not _PROMPT_LINE.search(x)]  # zypper's question cannot be answered
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        s = line.strip()
        if not s:
            continue
        m = re.match(r"^(deleted|not installable|uninstallable) providers:\s*(.*)$", s)
        if m:
            names = m[2].split()
            while i < len(lines) and lines[i][:1].isspace() and lines[i].strip() and " " not in lines[i].strip():
                names.append(lines[i].strip())  # zypper puts each further provider on its own, indented line
                i += 1
            out.append("    " + _providers_text("deleted" if m[1] == "deleted" else "uninstallable", names))
            continue
        if s.startswith("Have you enabled all the required repositories"):
            out.append("    " + _("Maybe a repository that it needs is missing or disabled."))
            continue
        m = _PROBLEM_HEAD.match(s)
        if m:
            head = "" if re.match(r"^Detailed information:?\s*$", m[3]) else _words(m[3])
            n = m[1] or m[2]
            s = (_("Problem {n}: {text}").format(n=n, text=head) if n else
                 _("Problem: {text}").format(text=head)).rstrip()
        elif (m := _SOLUTION_HEAD.match(s)):
            s = "  " + _("Possible solution {n}: {text}").format(n=m[1], text=_words(m[2]))
        elif s.startswith("- "):
            s = "    - " + _words(s[2:])  # zypper -v: every rule of the problem, one per line
        else:
            s = ("    " if line[:1].isspace() and out else "") + _words(s)
        out.append(s)
    return "\n".join(out)


# ------------------------------------------------------------------ solver problems, one by one
# A dry run runs in English (LC_ALL=C), so these are libzypp's own sentences (zypp/solver/detail/SATResolver.cc
# and ProblemSolution*.cc; the msgids are in /usr/share/locale/*/LC_MESSAGES/zypp.mo), plus a few of libsolv's.
# zypper lists them as:
#   Problem: 1: the installed vlc-codecs-3.0.21-1699.10.pm.x86_64 requires 'vlc = 3.0.21', but this …
#   deleted providers: vlc-3.0.21-2.1.x86_64
#    Solution 1: deinstallation of vlc-codecs-3.0.21-1699.10.pm.x86_64
#    Solution 2: keep obsolete vlc-3.0.21-2.1.x86_64
# With -n zypper answers 'cancel' to the first problem, so only that one comes with its solutions; when there are
# several, the others are only listed (one line each) before it.

ARCHES = frozenset((
    "noarch", "x86_64", "x86_64_v2", "x86_64_v3", "x86_64_v4", "i386", "i486", "i586", "i686", "athlon", "pentium4",
    "aarch64", "aarch64_ilp32", "armv5tel", "armv6hl", "armv6l", "armv7hl", "armv7l", "armv8l", "ppc", "ppc64",
    "ppc64le", "ppc64p7", "s390", "s390x", "riscv64", "loongarch64", "ia64", "sparc64", "mips64", "src", "nosrc"))
_KINDS = ("pattern", "patch", "product", "srcpackage", "application")
_PROBLEM_HEAD = re.compile(r"^Problem(?::\s*(\d+)\s*:|\s+(\d+)\s*:|:)\s*(.*)$")
_SOLUTION_HEAD = re.compile(r"^Solution\s+(\d+)\s*:\s*(.*)$")
_DETAIL = re.compile(r"^(deleted providers:|not installable providers:|uninstallable providers:|"
                     r"Have you enabled all the required repositories\?|- )")
_CAP = re.compile(r"^(\S+?)\s*(<=|>=|=|<|>)\s*(\S+)$")
_LIB = re.compile(r"^([^\s()]+\.so[^\s()]*)(?:\(([^)]*)\))?(?:\(64bit\))?$")
_STATE = r"(installed|to be installed)"


def split_solvable(text):
    """'vlc-codecs-3.0.21-1699.10.pm.x86_64' → dict(name='vlc-codecs', edition='3.0.21-1699.10.pm',
    version='3.0.21', arch='x86_64', kind='package').

    Names contain dashes; the edition is the last two dash-separated parts (version-release, the version maybe
    with an epoch 'E:'), and the arch follows the last dot. A bare name ('vlc', as in 'keep vlc') has no edition.
    'pattern:kde-…' gives kind 'pattern' and name 'kde'; a repository alias at the end ('…x86_64[packman]', as
    libzypp writes packages that are not installed) goes to 'repo'."""
    s = text.strip().strip("'\"")
    repo = ""
    m = re.match(r"^(.+)\[([^\[\]]*)\]$", s)
    if m:
        s, repo = m[1], m[2]
    kind = "package"
    head, colon, rest = s.partition(":")
    if colon and head in _KINDS and rest:
        kind, s = head, rest
    arch = ""
    base, dot, tail = s.rpartition(".")
    if dot and base and tail in ARCHES:
        s, arch = base, tail
    name, edition = s, ""
    parts = s.rsplit("-", 2)
    if len(parts) == 3 and all(parts) and (
            arch or (re.match(r"^(\d+:)?\d", parts[1]) and re.search(r"\d", parts[2]))):
        name, edition = parts[0], f"{parts[1]}-{parts[2]}"
    version = edition.split("-")[0].split(":", 1)[-1] if edition else ""
    return dict(name=name, edition=edition, version=version, arch=arch, kind=kind, repo=repo)


def _who(text):
    """A package said in plain words: 'vlc-codecs 3.0.21'."""
    sv = split_solvable(text)
    name = sv["name"] if sv["kind"] == "package" else f"{sv['kind']}:{sv['name']}"
    who = f"{name} {sv['version']}" if sv["version"] else name
    return _("{pkg} from {repo}").format(pkg=who, repo=sv["repo"]) if sv["repo"] else who


def _whos(items):
    return ", ".join(_who(x) for x in items if x.strip())


def plain_dep(dep):
    """What a package needs, in plain words: 'vlc = 3.0.21' → 'vlc 3.0.21'; a library → 'the library libfoo.so.1'."""
    d = dep.strip().strip("'")
    m = _CAP.match(d)
    if m:
        forms = {"=": _("{name} {version}"), ">=": _("{name} {version} or newer"),
                 "<=": _("{name} {version} or older"), ">": _("{name} newer than {version}"),
                 "<": _("{name} older than {version}")}
        return forms[m[2]].format(name=m[1], version=m[3])
    m = _LIB.match(d)
    if m:
        lib = m[1] + (f" ({m[2]})" if m[2] else "")
        return _("the library {lib}").format(lib=lib)
    if d.startswith("/"):
        return _("the file {path}").format(path=d)
    return d


def _dep_name(dep):
    """The package name a capability asks for ('vlc = 3.0.21' → 'vlc')."""
    d = dep.strip().strip("'")
    m = _CAP.match(d)
    return m[1] if m else d


def _target(sv):
    """The name the queue (and zypper install/remove) uses for a solvable."""
    return sv["name"] if sv["kind"] == "package" else f"{sv['kind']}:{sv['name']}"


def _explain_problem(head, details):
    """A solver problem (its first line and its detail lines) in plain words."""
    h = re.sub(r"\s+", " ", head.strip())
    providers = {"deleted": [], "uninstallable": []}
    extra = []
    key = None
    details = [d.strip() for d in details if d.strip()]
    for d in details:
        m = re.match(r"^(deleted|not installable|uninstallable) providers:\s*(.*)$", d)
        if m:
            key = "deleted" if m[1] == "deleted" else "uninstallable"
            providers[key] += m[2].split()
        elif key and re.match(r"^\S+$", d):
            providers[key].append(d)  # zypper puts each further provider on its own, indented line
        elif d.startswith("Have you enabled all the required repositories"):
            extra.append(_("Maybe a repository that it needs is missing or disabled."))
            key = None
        else:
            key = None
    out = None
    m = re.match(rf"^the {_STATE} (\S+) requires '?(.+?)'?, but this requirement cannot be provided$", h) or \
        re.match(r"^(?:package )?()(\S+) requires (.+?), but (?:this requirement cannot be provided|"
                 r"none of the providers can be installed)$", h)
    if m:
        pkg, dep = _who(m[2]), plain_dep(m[3])
        if providers["deleted"] or providers["uninstallable"]:  # the detail lines below say why
            out = {"to be installed": _("{pkg}, which would be installed, needs {dep}."),
                   "installed": _("The installed {pkg} needs {dep}.")}.get(m[1], _("{pkg} needs {dep}."))
        else:
            out = {"to be installed": _("{pkg}, which would be installed, needs {dep}, and nothing that can be "
                                        "installed with it provides it."),
                   "installed": _("The installed {pkg} needs {dep}, and after this change nothing would provide "
                                  "it.")}.get(m[1], _("{pkg} needs {dep}, and nothing that can be installed "
                                                     "provides it."))
        out = out.format(pkg=pkg, dep=dep)
        for kind in ("deleted", "uninstallable"):
            if providers[kind]:
                out += " " + _providers_text(kind, providers[kind])
    elif (m := re.match(rf"^nothing provides '?(.+?)'? needed by the {_STATE} (\S+)$", h) or
          re.match(r"^nothing provides (.+?) needed by (?:package )?()(\S+)$", h)):
        pkg, dep = _who(m[3]), plain_dep(m[1])
        if m[2] == "installed":
            out = _("The installed {pkg} needs {dep}, and no enabled repository has it any more.").format(
                pkg=pkg, dep=dep)
        else:
            out = _("{pkg} needs {dep}, and no enabled repository has it. Maybe a repository is missing, or the "
                    "package is broken.").format(pkg=pkg, dep=dep)
    elif (m := re.match(r"^nothing provides the requested '(.+)'$", h)):
        out = _("You asked for {dep}, but no enabled repository has it.").format(dep=plain_dep(m[1]))
    elif (m := re.match(r"^the requested package (\S+) does not exist$", h)):
        out = _("The package {pkg} that you asked for is not in any enabled repository.").format(pkg=m[1])
    elif (m := re.match(rf"^the {_STATE} (\S+) conflicts with '(.+)' provided by itself$", h)):
        out = _("{pkg} conflicts with itself ({dep}): the package is broken.").format(pkg=_who(m[2]),
                                                                                      dep=plain_dep(m[3]))
    elif (m := re.match(rf"^the {_STATE} (\S+) (conflicts with|obsoletes) '(.+)' provided by the {_STATE} (\S+)$",
                        h)):
        state = {"installed": _("installed"), "to be installed": _("would be installed")}
        out = _("These two cannot be on the system together: {a} ({a_state}) and {b} ({b_state}).").format(
            a=_who(m[2]), a_state=state[m[1]], b=_who(m[6]), b_state=state[m[5]])
        if m[3] == "conflicts with":
            out += " " + _("{a} conflicts with {dep}, which {b} provides.").format(
                a=split_solvable(m[2])["name"], dep=plain_dep(m[4]), b=split_solvable(m[6])["name"])
        else:
            out += " " + _("{a} replaces {dep}, which {b} provides.").format(
                a=split_solvable(m[2])["name"], dep=plain_dep(m[4]), b=split_solvable(m[6])["name"])
    elif (m := re.match(r"^(?:package )?(\S+) (conflicts with|obsoletes) (.+) provided by (\S+)$", h)):
        out = _("These two cannot be on the system together: {a} and {b}.").format(a=_who(m[1]), b=_who(m[4]))
    elif (m := re.match(r"^cannot install both (\S+) and (\S+)$", h)):
        out = _("{a} and {b} cannot be installed at the same time.").format(a=_who(m[1]), b=_who(m[2]))
    elif (m := re.match(rf"^problem with the {_STATE} (\S+)$", h)):
        out = (_("The installed {pkg} can neither stay as it is nor be updated.") if m[1] == "installed"
               else _("There is a problem with {pkg}, which would be installed.")).format(pkg=_who(m[2]))
    elif (m := re.match(r"^the installed (\S+) does not belong to a distupgrade repository and must be replaced$",
                        h)):
        out = _("The installed {pkg} is not in any of your repositories any more, so the upgrade has to replace "
                "it.").format(pkg=_who(m[1]))
    elif (m := re.match(r"^(?:the to be installed |package )(\S+) does not belong to a distupgrade repository$", h)):
        out = _("{pkg} comes from a repository that this upgrade does not use.").format(pkg=_who(m[1]))
    elif (m := re.match(r"^(?:the (?:installed |to be installed )|package )(\S+) has inferior architecture$", h)):
        out = _("{pkg} is built for an older type of processor than the other versions available.").format(
            pkg=_who(m[1]))
    elif (m := re.match(r"^(?:the (?:installed |to be installed )|package )?(\S+) is not installable$", h)):
        out = _("{pkg} cannot be installed on this computer.").format(pkg=_who(m[1]))
    elif (m := re.match(r"^'(.+)' is provided by the system and cannot be erased$", h)):
        out = _("{dep} is part of the system and cannot be removed.").format(dep=plain_dep(m[1]))
    elif h == "conflicting requests":
        out = _("The changes asked for contradict each other.")
    elif h == "some dependency problem":
        out = _("There is a dependency problem.")
    elif h == "unsupported request":
        out = _("zypper cannot do what was asked.")
    elif h == "This request will break your system!":
        out = _("This change would break your system.")
    if out is None:  # a sentence we do not know: zypper's own words are better than a guess
        out = "\n".join([head.strip()] + details)
        extra = []
    return " ".join([out] + extra)


def _part(desc):
    """One action of a solution, from zypper's words: dict(text, detail, detail_now, actions, possible).

    detail says what the solution means when it goes to the queue (the queue is simulated again before anything
    changes); detail_now, when the solution runs at once (the dup, which has no queue: see
    pages.problems.solution_plan)."""
    d = re.sub(r"\s+", " ", desc.strip())

    def ok(text, detail, *actions, who="", now=None):
        return dict(text=text, detail=detail, detail_now=now or detail, actions=list(actions), possible=True,
                    raw=desc.strip(), who=who)

    def no(text, detail=None):
        detail = detail or _("This cannot be done safely from here.")
        return dict(text=text, detail=detail, detail_now=detail, actions=[], possible=False, raw=desc.strip(),
                    who="")

    if (m := re.match(r"^(?:deinstallation of|do not keep) (\S+?)(?: installed)?$", d)):
        sv = split_solvable(m[1])
        # at once it runs as 'zypper install -- !name': zypper refuses, instead of removing whatever needs it too
        return ok(_("Remove {name}").format(name=_target(sv)),
                  _("{pkg} is uninstalled: whatever uses it may lose some functions. The next simulation shows "
                    "if anything else would go too.").format(pkg=_who(m[1])),
                  Action("remove", _target(sv)), who=_target(sv),
                  now=_("{pkg} is uninstalled now, but only if nothing else needs it: otherwise zypper refuses "
                        "and nothing changes. Whatever uses it may lose some functions.").format(pkg=_who(m[1])))
    if (m := re.match(r"^(keep obsolete|do not install most recent version of|do not ask to update) (\S+)$", d)) \
            or (m := re.match(r"^(keep) (\S+) (despite the inferior architecture)$", d)):
        sv = split_solvable(m[2])
        lock = Action("lock", sv["name"], **({} if sv["kind"] == "package" else {"type": sv["kind"]}))
        if m[1].startswith("keep"):
            text = _("Keep {pkg} as it is").format(pkg=_who(m[2]))
        else:
            text = _("Do not update {name}").format(name=_target(sv))
        detail = (_("The rest goes ahead. {name} stays at version {version} and is locked: it will not change "
                    "until you unlock it.").format(name=_target(sv), version=sv["version"]) if sv["version"] else
                  _("The rest goes ahead. {name} stays as it is and is locked: it will not change until you unlock "
                    "it.").format(name=_target(sv)))
        return ok(text, detail, lock, who=_who(m[2]))
    if (m := re.match(r"^do not install (\S+)$", d)) or \
            (m := re.match(r"^do not ask to install a solvable providing (.+)$", d)):
        name = _target(split_solvable(m[1])) if "providing" not in d else _dep_name(m[1])
        return ok(_("Do not install {name}").format(name=name),
                  _("{name} leaves the prepared changes; the rest goes ahead.").format(name=name),
                  dict(kind="discard", target=name, of="install"),
                  now=_("{name} is locked, so the upgrade leaves it out: it will not be installed or changed until "
                        "you unlock it.").format(name=name))
    if (m := re.match(r"^keep (\S+)$", d)) or \
            (m := re.match(r"^do not ask to delete all solvables providing (.+)$", d)):
        name = _target(split_solvable(m[1])) if "providing" not in d else _dep_name(m[1])
        return ok(_("Do not remove {name}").format(name=name),
                  _("{name} stays installed and its removal leaves the prepared changes; the rest goes ahead.").format(
                      name=name),
                  dict(kind="discard", target=name, of="remove"),
                  now=_("{name} stays installed and is locked, so the upgrade cannot remove it until you unlock "
                        "it.").format(name=name))
    if (m := re.match(r"^remove lock to allow (removal|installation) of (\S+)$", d)):
        sv = split_solvable(m[2])
        unlock = Action("unlock", sv["name"], **({} if sv["kind"] == "package" else {"type": sv["kind"]}))
        detail = (_("{name} is locked. Without the lock, zypper can remove it.") if m[1] == "removal" else
                  _("{name} is locked. Without the lock, zypper can install it.")).format(name=_target(sv))
        return ok(_("Unlock {name}").format(name=_target(sv)), detail, unlock)
    if (m := re.match(r"^downgrade of (\S+) to (\S+)$", d)):
        old, new = split_solvable(m[1]), split_solvable(m[2])
        if new["edition"]:
            return ok(_("Go back to {pkg}").format(pkg=_who(m[2])),
                      _("{name} goes back from version {old} to the older {new}, so that everything fits.").format(
                          name=_target(new), old=old["version"] or "?", new=new["version"]),
                      Action("install", f"{_target(new)}={new['edition']}", oldpackage=True))
    if (m := re.match(r"^install (\S+) \(with vendor change\) (.+?) --> (.+)$", d)) or \
            (m := re.match(r"^install (\S+) from vendor (.+?) replacing (\S+) from vendor (.+)$", d)):
        sv = split_solvable(m[1])
        if len(m.groups()) == 3:
            old_vendor, new_vendor = m[2].strip(), m[3].strip()
        else:
            new_vendor, old_vendor = m[2].strip(), m[4].strip()
        if sv["edition"]:
            # often an older release (a project on OBS counts its builds higher than openSUSE): without
            # --oldpackage zypper install leaves the newer one, does nothing and ends well, and the same problem
            # comes back
            return ok(_("Switch {name} to the package from {vendor}").format(name=_target(sv), vendor=new_vendor),
                      _("{pkg} from {vendor} replaces the one from {old_vendor}. This changes the vendor: from now "
                        "on {name} is updated from {vendor}.").format(pkg=_who(m[1]), vendor=new_vendor,
                                                                     old_vendor=old_vendor, name=_target(sv)),
                      Action("install", f"{_target(sv)}={sv['edition']}", oldpackage=True, vendor=new_vendor))
    if (m := re.match(r"^replacement of (\S+) with (\S+)$", d)):
        new = split_solvable(m[2])
        if new["edition"]:
            return ok(_("Replace {old} with {new}").format(old=_who(m[1]), new=_who(m[2])),
                      _("{new} is installed in place of {old}.").format(new=_who(m[2]), old=_who(m[1])),
                      Action("install", f"{_target(new)}={new['edition']}"))
    if (m := re.match(r"^install (\S+) from excluded repository$", d)):
        sv = split_solvable(m[1])
        if sv["edition"]:
            return ok(_("Install {pkg} anyway").format(pkg=_who(m[1])),
                      _("It comes from a repository that this upgrade leaves out, but it is taken from there "
                        "anyway."), Action("install", f"{_target(sv)}={sv['edition']}", oldpackage=True))
    # the ones that cannot be chosen here: they need options that Zypp Desk does not use on purpose
    if (m := re.match(r"^break (\S+) by ignoring some of its dependencies$", d)):
        return no(_("Install {name} anyway, ignoring some of its dependencies").format(
            name=split_solvable(m[1])["name"]),
            _("This cannot be done safely from here: {name} might not work.").format(
                name=split_solvable(m[1])["name"]))
    if (m := re.match(r"^architecture change of (\S+) to (\S+)$", d)):
        return no(_("Change {name} to another architecture").format(name=split_solvable(m[1])["name"]))
    if (m := re.match(r"^install (\S+) despite the inferior architecture$", d)):
        return no(_("Install {pkg}, built for an older type of processor").format(pkg=_who(m[1])))
    if (m := re.match(r"^install (\S+) although it has been retracted$", d)):
        return no(_("Install {pkg}, although its vendor withdrew it").format(pkg=_who(m[1])))
    if (m := re.match(r"^install (\S+) although it is blacklisted$", d)):
        return no(_("Install {pkg}, although it is blocked").format(pkg=_who(m[1])))
    if (m := re.match(r"^allow installing the PTF (\S+)$", d)):
        return no(_("Install the temporary fix (PTF) {pkg}").format(pkg=_who(m[1])))
    if d.startswith("ignore the warning of a broken system"):
        return no(_("Ignore the warning that the system would break"))
    if d == "generally ignore of some dependencies":
        return no(_("Ignore some dependencies"))
    return no(desc.strip(), _("Zypp Desk does not know this solution, so it cannot be chosen here."))


def _solution(number, head, more, raw):
    """A solution: one action, or several after 'Following actions will be done:'."""
    if head.startswith("Following actions will be done"):
        parts = []
        for line in more:
            s = line.strip()
            if not s:
                continue
            if parts and (s.startswith("replacing ") or "-->" in s):
                parts[-1] += "\n" + s  # the second line of a vendor change
            else:
                parts.append(s)
    else:
        parts = ["\n".join([head] + [x.strip() for x in more if x.strip()])]
    subs = [_part(p) for p in parts] or [_part(head)]
    actions = {}  # one action per change: a downgrade that also changes vendor is a single install
    for sub in subs:
        for a in sub["actions"]:
            key = ("discard", a["target"], a["of"]) if isinstance(a, dict) else (a.kind, a.target)
            if key not in actions:
                actions[key] = a
            elif not isinstance(a, dict):
                actions[key].opts.update({k: v for k, v in a.opts.items() if v})
    actions = list(actions.values())
    possible = all(s["possible"] for s in subs)
    if len(subs) == 1:
        text, detail, detail_now = subs[0]["text"], subs[0]["detail"], subs[0]["detail_now"]
    elif possible and len(actions) == 1 and not isinstance(actions[0], dict) and actions[0].kind == "unlock":
        # "remove lock to allow removal of X" and "… installation of X": one unlock, said once (removing the old
        # version and installing the new one is an update)
        text = subs[0]["text"]
        detail = detail_now = _("{name} is locked. Without the lock, zypper can update it.").format(
            name=actions[0].target)
    elif possible and len(actions) == 1:  # several lines for one change (a downgrade that also changes vendor)
        text = subs[0]["text"]
        detail = " ".join(dict.fromkeys(s["detail"] for s in subs))
        detail_now = " ".join(dict.fromkeys(s["detail_now"] for s in subs))
    else:
        kinds = {(a["kind"] if isinstance(a, dict) else a.kind) for a in actions}
        if possible and kinds == {"lock"}:
            text = _("Keep {list} as they are").format(list=", ".join(s["who"] for s in subs))
            detail = detail_now = _("The rest goes ahead. They stay at their versions and are locked: they will "
                                    "not change until you unlock them.")
        elif possible and kinds == {"remove"}:
            text = _("Remove {list}").format(list=", ".join(s["who"] for s in subs))
            detail = _("They are uninstalled: whatever uses them may lose some functions. The next simulation "
                       "shows if anything else would go too.")
            detail_now = _("They are uninstalled now, but only if nothing else needs them: otherwise zypper "
                           "refuses and nothing changes. Whatever uses them may lose some functions.")
        else:
            text = "; ".join(s["text"] for s in subs)
            detail = " ".join(s["detail"] for s in subs if s["possible"] == possible)
            detail_now = " ".join(s["detail_now"] for s in subs if s["possible"] == possible)
    return dict(number=number, text=text, detail=detail, detail_now=detail_now, raw="\n".join(raw),
                actions=actions if possible else [], possible=possible, recommended=False)


def _problem_blocks(text, strict=False):
    """zypper's problem text split into problems: dict(number, head, details, solutions, raw).

    strict: the text is a series of messages, so after a problem only its known detail lines count."""
    out, cur, sol, in_detail = [], None, None, False
    for line in text.splitlines():
        if _QUESTION.search(line):
            cur, sol = None, None  # zypper's question ends the problem
            continue
        s = line.strip()
        m = _PROBLEM_HEAD.match(s)
        if m:
            cur = dict(number=int(m[1] or m[2] or 0) or None, head=m[3].strip(), details=[], solutions=[],
                       raw=[line.rstrip()])
            out.append(cur)
            sol, in_detail = None, False
            continue
        if cur is None:
            continue
        m = _SOLUTION_HEAD.match(s)
        if m:
            sol = dict(number=int(m[1]), head=m[2].strip(), more=[], raw=[line.rstrip()])
            cur["solutions"].append(sol)
            cur["raw"].append(line.rstrip())
            continue
        if not s:
            cur["raw"].append("")
            continue
        if sol is not None:
            sol["more"].append(line)
            sol["raw"].append(line.rstrip())
            cur["raw"].append(line.rstrip())
            continue
        if strict and not (_DETAIL.match(s) or (in_detail and line[:1].isspace() and " " not in s)):
            cur, in_detail = None, False  # another message: the problem is over
            continue
        cur["details"].append(s)
        cur["raw"].append(line.rstrip())
        in_detail = True
    for p in out:
        while p["raw"] and not p["raw"][-1]:
            p["raw"].pop()
    return out


def problems_key(items):
    """The problems of problem_items() as one value to compare: the same problems give the same key (to see that a
    chosen solution changed nothing)."""
    return frozenset(re.sub(r"\s+", " ", it.get("raw") or it.get("text") or "").strip() for it in items)


def problem_items(texts, message_text="", source=""):
    """The solver problems of a dry run with the solutions zypper offers, in plain words.

    texts: problem blocks with their solutions (the <description> of zypper's prompt); message_text: zypper's
    messages, where it lists every problem (one line each) when there are several."""
    found = {}
    order = []
    for strict, block in [(True, message_text)] + [(False, t) for t in texts]:
        for p in _problem_blocks(block or "", strict=strict):
            key = p["number"] or re.sub(r"\s+", " ", p["head"])
            if key in found and not p["solutions"] and found[key]["solutions"]:
                continue
            if key not in found:
                order.append(key)
            found[key] = p
    items = []
    for key in order:
        p = found[key]
        head, details = p["head"], list(p["details"])
        if re.match(r"^Detailed information:?\s*$", head):  # zypper -v: every rule of the problem, one per line
            infos = [d[2:] for d in details if d.startswith("- ")]
            details = [d for d in details if not d.startswith("- ")]
            head = infos[0] if infos else head
        sols = [_solution(s["number"], s["head"], s["more"], s["raw"]) for s in p["solutions"]]
        good = [s for s in sols if s["possible"]]
        best = next((s for s in good if all(
            isinstance(a, dict) or a.kind == "lock" for a in s["actions"])), good[0] if good else None)
        if best is not None:
            best["recommended"] = True
        items.append(dict(number=p["number"], text=_explain_problem(head, details), raw="\n".join(p["raw"]),
                          solutions=sols, source=source))
    return items


def parse_dry_run(text, source="", code=None):
    """Return dict(groups, download, disk, messages, problems, problem_items, ok).

    problem_items: the solver problems, each with the solutions zypper offers in plain words and the queue
    actions that carry them out (see problem_items()). source: what was simulated ('zypper dup'), for the
    window that shows them. code: how zypper ended; unanswered: the repositories that did not answer (it was worked
    out without them)."""
    m = re.search(r"<stream>.*</stream>", text, re.S)
    res = dict(groups={}, download=None, disk=None, messages=[], problems=[], problem_items=[], ok=False, raw=text,
               unanswered=[])
    if _LOCKED_RX.search(text):  # (a dry run answers in English)
        res["problems"].append(locked_text())
        return res
    if not m:
        res["problems"].append(text.strip()[-3000:] or _("zypper returned no output."))
        return res
    try:
        root = ET.fromstring(m.group(0))
    except ET.ParseError as e:
        res["problems"].append(str(e))
        return res
    for msg in root.iter("message"):
        kind, t = msg.get("type", "info"), (msg.text or "").strip()
        if t:
            res["messages"].append((kind, t))
    # a repository that did not answer: with the summary of what it would do, zypper goes on without it (a notice);
    # without one (dup), that is why it does nothing (unanswered.py)
    res["unanswered"], rest = unanswered.without_xml(res["messages"])
    res["problems"] += [t for kind, t in rest if kind == "error"]
    if res["unanswered"] and not res["problems"] and next(root.iter("install-summary"), None) is None \
            and any(unanswered.dup_refused(t, "C") for _kind, t in rest):
        res["problems"].append(unanswered.waits(res["unanswered"], unanswered.offline(text)))
        res["refused"] = True  # (the text says everything: it is not "a problem zypper found")
    # Prompt ids come from 'zypper --promptids'. 0 is the ordinary "Continue?" before committing,
    # which a dry run always shows: it is not a problem.
    blocks = []  # zypper's problem texts with their solutions
    for p in root.iter("prompt"):
        try:
            pid = int(p.get("id", "-1"))
        except ValueError:
            pid = -1
        if pid == PROMPT_CONTINUE:
            continue
        # zypper puts the problem and its numbered solutions in <description>; <text> is only the question
        question = " ".join((x.text or "").strip() for x in p.iter("text")) or (p.text or "").strip()
        description = (p.findtext("description") or "").strip()
        desc = "\n".join(x for x in (description, question) if x)
        opts = [o.get("desc") or o.get("value") or "" for o in p.iter("option")]
        if pid == PROMPT_DEP_RESOLVE:
            blocks.append(description)
            detail = [t for k, t in res["messages"] if re.match(r"^\s*(Problem|Solution|\d+:)", t)]
            res["problems"].append(plain_problem("\n".join(detail + [description]).strip() or desc))
        elif pid == PROMPT_LICENSE:
            res["problems"].append(_("A license must be accepted. Turn on “Accept licenses without asking” in "
                                     "Settings, or install it from a terminal.") + "\n" + desc)
        elif desc:
            res["problems"].append(desc + (("\n  " + "\n  ".join(o for o in opts if o)) if opts else ""))
    for s in root.iter("solverproblem") if hasattr(root, "iter") else []:
        res["problems"].append(ET.tostring(s, encoding="unicode", method="text").strip())
        blocks.append(res["problems"][-1])
    res["problem_items"] = problem_items(blocks, "\n".join(t for k, t in res["messages"]), source)
    summ = next(root.iter("install-summary"), None)
    if summ is not None:
        res["download"] = summ.get("download-size")
        res["disk"] = summ.get("space-usage-diff")
        for child in summ:
            items = []
            for s in child.iter("solvable"):
                items.append(dict(name=s.get("name", ""), edition=s.get("edition", ""),
                                  old=s.get("edition-old", ""), arch=s.get("arch", ""),
                                  repo=s.get("repository", ""), kind=s.get("type", "package"),
                                  vendor=s.get("vendor", ""), old_vendor=s.get("vendor-old", "")))
            if items:
                res["groups"].setdefault(child.tag, []).extend(items)
        res["ok"] = not res["problems"]
    elif not res["problems"]:
        res["ok"] = True  # nothing to do
    if res["ok"] and code is not None and code not in SUCCESS:
        # an error that zypper did not explain: never "It can be done"
        res["ok"] = False
        res["problems"].append(_("zypper ended with an error and did not say why (code {code}).").format(code=code))
    return res


def merge_results(results):
    """One result for several dry runs of the same queue (removals and installs run as separate steps)."""
    if len(results) == 1:
        return results[0]
    out = dict(groups={}, download=None, disk=None, messages=[], problems=[], problem_items=[], ok=True,
               raw="\n".join(r["raw"] for r in results),
               unanswered=list(dict.fromkeys(n for r in results for n in r.get("unanswered", []))))

    def add(a, b):
        try:
            return str(int(a or 0) + int(b or 0))
        except ValueError:
            return a or b
    for r in results:
        for k, items in r["groups"].items():
            out["groups"].setdefault(k, []).extend(items)
        out["messages"] += r["messages"]
        out["problems"] += r["problems"]
        out["problem_items"] += r.get("problem_items", [])
        out["ok"] = out["ok"] and r["ok"]
        if r["download"] is not None:
            out["download"] = add(out["download"], r["download"])
        if r["disk"] is not None:
            out["disk"] = add(out["disk"], r["disk"])
    return out


def step_text(step):
    """A command as the window shows it: a runner.Step (its exact command) or a plain string."""
    return step.display() if hasattr(step, "display") else str(step)


def summary_lines(result):
    """A plain-text summary of a dry run, for the terminal panel."""
    lines = []
    for key, label in CATEGORIES:
        items = result["groups"].get(key, [])
        if items:
            names = ", ".join(f"{i['name']} {i['edition']}" for i in items[:40])
            more = "" if len(items) <= 40 else " …"
            lines.append(f"{label} ({len(items)}): {names}{more}")
    if result["download"]:
        lines.append(_("Download: {size}").format(size=human_size(result["download"])))
    if result["disk"]:
        lines.append(disk_text(result["disk"]))
    if result.get("unanswered") and result["ok"]:
        lines.append(unanswered.left_out(result["unanswered"]))
    for p in result["problems"]:
        lines.append(_("Problem: {text}").format(text=p))
    if not lines:
        lines.append(_("Nothing to do."))
    return lines


class SimulationDialog(QDialog):
    """What a dry-run says would happen. "Do it now" runs the real command.

    When zypper found a problem and offers solutions, "Choose a solution…" opens ProblemDialog; if a solution is
    chosen, the dialog closes with RESOLVE and self.chosen holds the chosen solutions (see problem_items()).
    problem_label and problem_note are passed to ProblemDialog as apply_label and note, and now says whether
    the chosen solutions run at once (True) or go to the queue (False: the queue's simulation, the default).
    extra_steps: the commands of the queue that could not be simulated (runner.Step or strings).
    unasked: the packages it would remove that are not in the queue (zypper takes away what needs a package you
    remove). Then a red box says so, they are marked in the list, and Apply asks first; cleaning: some of them may
    be what only the removed packages needed, which was asked for ("also remove what only it needed").
    protected: the protected apps (protect.py) it would remove. zypper does not know about the protection, so a
    red box says so and the queue cannot be applied from here: take out what removes them, or unprotect them."""

    RESOLVE = 2
    TAKE_OUT = 3  # "Take the removals out"

    def __init__(self, result, command, *, can_apply=True, extra_steps=(), parent=None, problem_label=None,
                 problem_note=None, now=False, unasked=(), cleaning=False, queue_count=None, not_simulated=0,
                 protected=()):
        super().__init__(parent)
        self.unasked = list(unasked)
        self.protected = list(protected)
        self.sim_result = result  # not 'result': that would hide QDialog.result()
        self.chosen = []
        self.problem_label, self.problem_note, self.now = problem_label, problem_note, now
        solvable = [it for it in result.get("problem_items", []) if any(s["possible"] for s in it["solutions"])]
        if len(result.get("problem_items", [])) >= MANY_PROBLEMS:
            # many problems: the problem window groups them by cause and offers to wait, or to leave them as they
            # are, even when zypper gave no solution that can be chosen here
            solvable = solvable or list(result["problem_items"])
        self.setWindowTitle(_("Simulation"))
        self.resize(900, 640)
        lay = QVBoxLayout(self)

        # as a question (B7): an icon and the title at the top, the changes in words, the packages under
        # "Show them", the commands small and grey; the body scrolls
        from . import question
        ok = result["ok"]
        head = QHBoxLayout()
        head.setSpacing(14)
        pic = QLabel(self)
        pic.setPixmap(question._qicon("system-software-update" if ok else "dialog-warning").pixmap(44, 44))
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        hv = QVBoxLayout()
        hv.setSpacing(2)
        title = question.label(_("It can be done. Nothing has been changed.") if ok
                               else _("zypper found a problem. Nothing has been changed."), bold=True)
        f = title.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        title.setFont(f)
        hv.addWidget(title)
        if queue_count:  # what was simulated is every prepared change, not only what was ticked last
            if not_simulated:
                # two sentences: each word agrees with its own number
                text = ngettext("Simulated: {done} of the {n} prepared changes.",
                                "Simulated: {done} of the {n} prepared changes.", queue_count).format(
                    done=queue_count - not_simulated, n=queue_count) + " " + ngettext(
                    "The other {left} cannot be simulated (repositories, signing keys, locks, languages, zypp.conf, "
                    "Flatpak, firmware): it is listed below.",
                    "The other {left} cannot be simulated (repositories, signing keys, locks, languages, zypp.conf, "
                    "Flatpak, firmware): they are listed below.", not_simulated).format(left=not_simulated)
            else:
                text = ngettext("Simulated: the prepared change.",
                                "Simulated: all {n} prepared changes.", queue_count).format(n=queue_count)
            hv.addWidget(question.label(text, muted=True))
        head.addLayout(hv, 1)
        lay.addLayout(head)

        body = QWidget(self)
        bv = QVBoxLayout(body)
        bv.setContentsMargins(0, 0, 0, 0)
        bv.setSpacing(10)
        if self.protected:
            n = len(self.protected)
            text = ngettext("You protected {names} in Programs, but zypper would remove it with the prepared "
                            "changes: it needs a package that goes, or a change replaces it. Nothing has been "
                            "removed. Take out of the prepared changes what removes it, or first stop protecting it.",
                            "You protected {names} in Programs, but zypper would remove them with the prepared "
                            "changes: they need a package that goes, or a change replaces them. Nothing has been "
                            "removed. Take out of the prepared changes what removes them, or first stop protecting "
                            "them.",
                            n).format(names=", ".join(self.protected[:15]) + (" …" if n > 15 else ""))
            bv.addWidget(question.box("error", text, ngettext("{n} protected app would be removed",
                                                               "{n} protected apps would be removed", n).format(n=n)))
        if self.unasked:
            n = len(self.unasked)
            shown = ", ".join(self.unasked[:15]) + (" …" if n > 15 else "")
            text = _("They need a package that the prepared changes remove, so zypper would take them away with it: "
                     "{names}. Nothing has been removed. Usually the right thing is to take that package out of the "
                     "prepared changes: something you use still needs it.").format(names=shown)
            if cleaning:
                text += " " + _("Some of them may be what only the removed packages needed, which you asked to "
                                "remove too.")
            bv.addWidget(question.box("error", text, ngettext("{n} package you did not choose would be removed too",
                                                               "{n} packages you did not choose would be removed too",
                                                               n).format(n=n)))
        if result["problems"]:
            hint = (_("Choose one of the solutions that zypper offers, or adjust the prepared changes yourself (for "
                      "example, lock or remove a package) and simulate again.") if solvable else
                    _("Adjust the prepared changes (for example, lock or remove a package) and simulate again."))
            bv.addWidget(question.box("warn", "\n\n".join(result["problems"][:3]) + "\n\n" + hint, _("Problems")))
        elif result.get("unanswered"):
            bv.addWidget(question.box("warn", unanswered.left_out(result["unanswered"])))
        # the prepared changes in neutral words (the words of a system update, "old packages", do not fit
        # what you chose to remove)
        from .pages.updates import _line
        words = {"to-install": ("list-add", lambda n: ngettext("Install {n} package", "Install {n} packages", n)),
                 "to-remove": ("list-remove", lambda n: ngettext("Remove {n} package", "Remove {n} packages", n)),
                 "to-upgrade": ("system-software-update",
                                lambda n: ngettext("Update {n} package", "Update {n} packages", n)),
                 "to-reinstall": ("view-refresh",
                                  lambda n: ngettext("Reinstall {n} package", "Reinstall {n} packages", n))}
        for key, label in CATEGORIES + [(k, k) for k in result["groups"] if k not in dict(CATEGORIES)]:
            items = result["groups"].get(key) or []
            if not items:
                continue
            ic, title = words.get(key, ("package-x-generic", None))
            t = title(len(items)).format(n=len(items)) if title else f"{label}: {len(items)}"
            names = [it["name"] for it in items]
            shown = ", ".join(names[:4])
            detail = (ngettext("{names} and {n} more.", "{names} and {n} more.", len(names) - 4).format(
                names=shown, n=len(names) - 4) if len(names) > 4 else shown + ".")
            lines = [_("{name}  (protected)").format(name=_line(it))
                     if key == "to-remove" and it["name"] in self.protected else
                     _("{name}  (not prepared)").format(name=_line(it))
                     if key == "to-remove" and it["name"] in self.unasked else _line(it) for it in items]
            bv.addWidget(question.item(ic, t, detail, more=lines))
        sizes = []
        if result["download"]:
            sizes.append(_("Download: {size}").format(size=human_size(result["download"])))
        if result["disk"]:
            sizes.append(disk_text(result["disk"]))
        if sizes:
            bv.addWidget(question.label("  ·  ".join(sizes), muted=True))
        if not result["groups"] and ok:
            bv.addWidget(question.label(_("Nothing to do.")))
        extra = [step_text(s) for s in extra_steps if step_text(s)]
        bv.addWidget(question.commands([command], _("The command it will use:")))
        if extra:
            bv.addWidget(question.commands(extra, _("These commands are also prepared, but they cannot be "
                                                    "simulated:")))
        bv.addStretch(1)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        stop_only_if_it_scrolls(scroll)
        lay.addWidget(scroll, 1)

        # as in the questions: Help on the left; on the right "Close" (Enter: it changes nothing), then the action.
        # Enter on another button would press "Close": it says that Space chooses it instead (question.enter_never)
        from .question import enter_never, enter_presses, help_button
        row = QHBoxLayout()
        row.addWidget(help_button(self, "queue"))
        row.addStretch(1)
        close = QPushButton(_("Close (the prepared changes stay)"), self)
        close.setToolTip(_("Nothing changes, and every change stays prepared: “Do it now…” does it later."))
        close.clicked.connect(self.reject)
        row.addWidget(close)
        if self.unasked or self.protected:
            # not going ahead must really take them out: closing leaves the prepared changes as they are
            out = QPushButton(_("Take the removals out"), self)
            out.setAutoDefault(False)
            out.setToolTip(_("Takes every removal out of the prepared changes, so that nothing is removed when you "
                             "press “Do it now…”. The rest stays prepared."))
            out.clicked.connect(lambda: self.done(self.TAKE_OUT))
            enter_never(out)
            row.addWidget(out)
        if self.unasked:
            # never one click: a question first, with "Not yet" on Enter; the button is not green
            self.apply_btn = QPushButton(ngettext("Remove this one too…", "Remove these {n} too…",
                                                  len(self.unasked)).format(n=len(self.unasked)), self)
            self.apply_btn.setToolTip(_("Asks first: zypper would also remove these packages, which you did not "
                                        "prepare."))
            self.apply_btn.clicked.connect(self._confirm_unasked)
            enter_presses(self.apply_btn)  # it opens a question
        else:
            # it applies at once, what this window shows (no other question): no "…"
            self.apply_btn = QPushButton(_("Do it now"), self)
            self.apply_btn.setProperty("primary", not self.protected)  # green only when it can be pressed
            self.apply_btn.setToolTip(_("Makes the changes this window shows, now (with the administrator "
                                        "password)."))
            self.apply_btn.clicked.connect(self.accept)
            enter_never(self.apply_btn)
        self.apply_btn.setAutoDefault(False)  # Enter never applies anything
        self.apply_btn.setEnabled(can_apply and ok and not self.protected)
        if self.protected:
            self.apply_btn.setToolTip(_("It cannot be done from here: it would remove an app you protected."))
        row.addWidget(self.apply_btn)
        self.resolve_btn = None
        if solvable:
            # it only opens the solutions, a window of its own: Enter may open it
            self.resolve_btn = QPushButton(_("Choose a solution…"), self)
            self.resolve_btn.setProperty("primary", True)
            self.resolve_btn.setToolTip(_("Opens the solutions zypper offers, explained. Nothing changes until you "
                                          "choose one."))
            self.resolve_btn.clicked.connect(self.choose_solution)
            row.addWidget(self.resolve_btn)
        first = self.resolve_btn or close
        first.setDefault(True)
        first.setFocus(Qt.FocusReason.OtherFocusReason)  # where it shows, as in the questions
        lay.addLayout(row)

    def _confirm_unasked(self):
        from . import question
        n = len(self.unasked)
        if question.confirm(
                self, ngettext("Also remove {n} package you did not choose?",
                               "Also remove {n} packages you did not choose?", n).format(n=n),
                ngettext("Yes, remove it too", "Yes, remove these {n} too", n).format(n=n),
                window_title=_("Simulation"), icon_name="dialog-warning",
                items=[("dialog-warning", name, _("not prepared")) for name in self.unasked[:60]]
                + ([("dialog-warning", _("… and {n} more").format(n=n - 60), "")] if n > 60 else []),
                warning=_("They need a package that the prepared changes remove. Removing them may take away "
                          "programs you use."),
                means=_("zypper removes the packages of the prepared changes and these ones with them, now."),
                help_topic="queue"):
            self.accept()

    def choose_solution(self):
        dlg = ProblemDialog(self.sim_result.get("problem_items", []), parent=self, apply_label=self.problem_label,
                            note=self.problem_note, now=self.now)
        accepted = dlg.exec() == QDialog.DialogCode.Accepted
        chosen = dlg.chosen() if accepted else []
        wait = getattr(dlg, "wait_requested", False)
        dlg.deleteLater()  # it has a parent: without this it would live as long as the window
        if accepted:
            self.chosen = chosen
            self.done(self.RESOLVE)
        elif wait:  # "Wait and try again tomorrow": nothing changes, the reminder is set
            self.reject()
