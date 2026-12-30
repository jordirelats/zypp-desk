# SPDX-License-Identifier: GPL-3.0-or-later
"""The band of "working": at the top of the window while Zypp Desk runs commands, on every page, whatever button
started them. It is the only place that shows the steps of what is being done; while nothing runs, it is not there.

What it does in plain words ("Downloading the packages: 494 of 500"), a bar cut in as many phases as the run has (the
queue: packages | Flatpak; the routine: its steps; an update in parts: its parts and the full update), the step and
how long it has been working. The counts come from zypper's own lines, in whatever language zypper speaks: only the
shape of the line is read, never its words ("…(494/500), 14.2 MiB" downloads; "(120/500) …" installs). When zypper
gives no count, the phase in progress keeps moving, so that it never looks stuck.

The box that runs says what it is doing right now, and at which one it is ("downloading 12 of 25", "preloading 12 of
25", "looking for conflicts…", "installing 1 of 25"): one step of zypper counts its packages more than once, and a count
alone does not say what it counts. The phases without a count are known by zypper's own translations.

When the command writes nothing for a while, the band says so, whether it is still using the processor (read from
/proc for the process and everything under it: no new process), and the last thing it wrote. When it has not used
the processor for a long while either, it says so in orange and points at "Stop now". On another computer (host.py)
the processor cannot be read: then only the time and the last line.

The window's title and the task bar of Plasma show the progress too (com.canonical.Unity.LauncherEntry, as Dolphin
does when it copies files).

A page that runs a job of several runs (or one run whose steps are parts of a bigger job) gives its own phases:
set_plan(names), plan_at(index), clear_plan(); a step whose .phase is one of the names fills that phase. Between two
of its runs, hold(text) keeps the band.
"""

import os
import re
import time

from PySide6.QtCore import QLocale, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPalette
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget

from .. import APP_ID, adminsession, backend, host, retired, routine, timeleft, updatejob
from ..asking import duration  # noqa: F401 - also for finished.py
from ..i18n import _, dots, ngettext, pgettext
from ..runner import Step, zypper_subcommand
from ..style import BLUE, BLUE_FILL, GREEN, GREEN_FILL, ICON_GREEN, ICON_RED, ORANGE, RED, RED_FILL, contrast
from ..ui import icon

STYLE = "#workstrip { background: palette(window); border-bottom: 1px solid palette(mid); }"
TRACK = QColor(127, 140, 141, 64)  # rgba(127,140,141,0.25)
SHOW_AFTER_MS = 500  # a run that ends sooner never shows the band (no flicker for quick reads)
GAP_MS = 2500  # between two runs of one job the band stays; if none comes in this time, it goes
PART_BOXES = 4  # the parts of an update with a box each (the ones you can choose); more share one
CLOCK_MS = 1000  # the time, the processor and the window's title: once a second, never more
ANIM_MS = 50  # the turning icon and the moving bar
QUIET_S = 15  # after this long without output, the band says so
SAMPLE_FROM_S = 10  # the processor is read only when the command has been quiet this long (and once a second)
CPU_WINDOW_S = 5  # "it is using the processor": at least CPU_MIN_TICKS in the last CPU_WINDOW_S seconds
CPU_MIN_TICKS = 3
IDLE_WARN_S = 30  # quiet, and no processor for this long: orange, and "Stop now"
LINE_CAP = 160  # the last line is quoted at most this long

# The shape of zypper's lines (any language): a package being downloaded ends with "(n/N), size" ("Retrieving:
# x (repo) (3/500),  14.2 MiB", "In cache x.rpm (3/500), 380.8 KiB", "Obtenint …"); a package being installed or
# removed starts with "(n/N) " ("( 3/500) Installing: x [..done]"); a phase with no count is a line whose
# progress bracket is still open ("Checking for file conflicts: [....."), or one that ends with "..." ("Loading
# repository data...").
DOWNLOAD_RE = re.compile(r"\(\s*(\d+)/(\d+)\),\s+\d[\d.,]*\s?[^\s\d]{0,4}B\b")
INSTALL_RE = re.compile(r"^\s*\(\s*(\d+)/(\d+)\)\s")
OPEN_RE = re.compile(r"^(\S.*?)[\s:]*\[[.\s]*$")
ELLIPSIS_RE = re.compile(r"^(\S.*?)\s*(?:\.\.\.|…)\s*$")
BRACKET_RE = re.compile(r"\s*\[[^\]]*\]?\s*$")  # a progress bracket at the end, open or closed
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
# The preload (libzypp 17.37 and later): every package is downloaded before the first "(n/N)" line, which then only
# takes it from the cache. Without a terminal zypper writes only dots meanwhile, and one line for each file it has
# ("Preloading: x.rpm [done]", "Precarregant x.rpm [fet]", "Préchargement : x.rpm [déjà en cache]"): a file name
# that ends with ".rpm" and a closed bracket.
PRELOAD_FILE_RE = re.compile(r"^\.*\S.*?\s\S+\.rpm\s*\[[^\[\]]*\]\s*$")

# zypper's summary before it asks: "500 packages to upgrade, 7 new, 3 to remove." (zypper writes the number, a
# space, the words, and ", " between them; the words come from its own translation). (downloads, singular, plural)
_SUMMARY_KINDS = (
    (True, "package to upgrade", "packages to upgrade"),
    (True, "to downgrade", "to downgrade"),
    (True, "package to downgrade", "packages to downgrade"),
    (True, "new", "new"),
    (True, "new package to install", "new packages to install"),
    (True, "to reinstall", "to reinstall"),
    (True, "package to reinstall", "packages to reinstall"),
    (True, "source package", "source packages"),
    (True, "source package to install", "source packages to install"),
    (False, "to remove", "to remove"),
    (False, "package to remove", "packages to remove"),
    (False, "to change vendor", " to change vendor"),
    (False, "package will change vendor", "packages will change vendor"),
    (False, "to change arch", "to change arch"),
    (False, "package will change arch", "packages will change arch"),
)
_SUMMARY_PIECE_RE = re.compile(r"^(\d+) (\S.*)$")
_CATALOGS = {}


def _zypper_catalog(lang, domain="zypper"):
    """zypper's own translation for a language ("ca_ES.UTF-8"), as zypper finds it; English when there is none. domain
    "zypp": libzypp's, which writes some of the lines."""
    import gettext
    key = (domain, lang or "")
    if key not in _CATALOGS:
        if not lang or lang.split(".")[0] in ("C", "POSIX"):
            _CATALOGS[key] = gettext.NullTranslations()
        else:
            try:
                _CATALOGS[key] = gettext.translation(domain, languages=[lang], fallback=True)
            except (OSError, ValueError):  # a broken catalog: English, as zypper would fall back to
                _CATALOGS[key] = gettext.NullTranslations()
    return _CATALOGS[key]


def summary_downloads(line, lang=None):
    """How many packages zypper is going to download, read from its summary line ("500 packages to upgrade, 7 new,
    3 to remove." gives 507), in the language the step runs in or in English. None for any other line."""
    s = " ".join(ANSI_RE.sub("", line).split())
    if not s[:1].isdigit() or not s.endswith("."):
        return None
    cat = _zypper_catalog(lang)
    total = 0
    for piece in s[:-1].split(", "):
        m = _SUMMARY_PIECE_RE.match(piece)
        if not m:
            return None
        n, words = int(m.group(1)), m.group(2)
        for downloads, one, many in _SUMMARY_KINDS:
            if words in (" ".join(cat.ngettext(one, many, n).split()), " ".join((one if n == 1 else many).split())):
                total += n if downloads else 0
                break
        else:
            return None
    return total



_SIZE_RE = re.compile(r"^\s*(-?[\d.,\u00a0\u202f]+)\s*([KMGT]i?)?B\b")


def size_line(line):
    """The bytes of a line of zypper's sizes ("  1,2 GiB  |  …"): the first column, what is really downloaded once what
    is in the cache already is taken away. None when it has none."""
    m = _SIZE_RE.match(line)
    if not m:
        return None
    try:
        value = float(re.sub(r"[\u00a0\u202f]", "", m.group(1)).replace(",", "."))
    except ValueError:
        return None
    return int(value * 1024 ** " KMGT".index((m.group(2) or " ")[0]))


# What zypper does when it gives no count, by its own words (the English ones; the step's language from its catalogs)
_MOMENTS = {
    "read": ("Initializing Target", "Loading repository data...", "Reading installed packages..."),
    "work out": ("Computing upgrade...", "Computing distribution upgrade...", "Resolving dependencies...",
                 "Resolving package dependencies...", "Verifying dependencies..."),
    "preload": ("Preloading Packages", "Preloading Packages:"),
    "conflicts": ("Checking for file conflicts:",),
    "scripts": ("Running post-transaction scripts",),
    "finish": ("Checking for running processes using deleted libraries...",),
}
_MOMENT_WORDS = {}
ALREADY = "already in cache"  # zypper's and libzypp's, with their translations: not a text of this window


def _bare(text):
    return clean_line(text).rstrip(" .…:\u00a0\u202f")


def moment(text, lang=None):
    """Which of _MOMENTS a line of zypper is, in the language the step runs in or in English; "" for any other."""
    key = lang or ""
    if key not in _MOMENT_WORDS:
        words = {}
        for name, lines in _MOMENTS.items():
            for line in lines:
                words[_bare(line)] = name
                for domain in ("zypper", "zypp"):
                    words[_bare(_zypper_catalog(lang, domain).gettext(line))] = name
        _MOMENT_WORDS[key] = words
    return _MOMENT_WORDS[key].get(_bare(text), "")


def says_cached(line, lang=None):
    """True when a line of the preload says that the file was already here ("Preloading: x.rpm [already in cache]")."""
    inside = line[line.rfind("[") + 1:line.rfind("]")].strip()
    return inside == ALREADY or inside in [_zypper_catalog(lang, d).gettext(ALREADY) for d in ("zypper", "zypp")]


_REFRESH = {"refresh", "ref", "refresh-services", "refs"}
_REPOS = {"addrepo", "ar", "removerepo", "rr", "renamerepo", "nr", "modifyrepo", "mr", "addservice", "as",
          "modifyservice", "ms", "removeservice", "rs"}
_LOCKS = {"addlock", "al", "removelock", "rl", "cleanlocks", "cl"}
_LOCALES = {"addlocale", "aloc", "removelocale", "rloc"}
_INSTALL = {"install", "in", "source-install", "si", "install-new-recommends", "inr"}
_REMOVE = {"remove", "rm"}


def _remote():
    """True when the commands run on another computer (host.py): its processor cannot be read from here."""
    return host.is_remote()


def program_of(step):
    """The program a step runs, by name ("zypper", "flatpak"…): the system Flatpak goes through the helper."""
    prog = os.path.basename(step.program or "")
    return "flatpak" if prog == "flatpak-system" else prog


def _sub(step):
    return zypper_subcommand(step.args) if program_of(step) == "zypper" else ""


# a repository's name between quotes, as zypper writes it in each language ('x', «x», „x“, “x”, "x")
QUOTED_RE = re.compile(r"['«„“\"‘]([^'»“”\"’\n]{1,200})['»“”\"’]")


REPOS_D = "/etc/zypp/repos.d"


def enabled_repos(repos_d=None):
    """{name or alias: alias} of the enabled repositories of this computer (a refresh names each one)."""
    return backend.enabled_repos(repos_d or REPOS_D)


def _dry(step):
    return "--dry-run" in step.args


def _download_only(step):
    """'zypper dup -d' and the like (routine.is_download_only, by the program's name)."""
    if program_of(step) != "zypper":
        return False
    probe = Step("zypper", list(step.args), root=False)
    return routine.is_download_only(probe)


def only_removes(step):
    """True for a command that only removes packages: 'zypper rm', and 'zypper install -- !a !b' (the tidying)."""
    sub = _sub(step)
    if sub in _REMOVE:
        return True
    if sub not in _INSTALL or "--" not in step.args:
        return False
    names = list(step.args)[list(step.args).index("--") + 1:]
    return bool(names) and all(n[:1] in ("!", "-") for n in names)


def phase_name(step):
    """The short name of the phase a step belongs to: its .phase when the page gave one, else what it does
    ("Refresh", "Download", "Update (dup)", "Packages", "Flatpak"…). None: it goes with the step before it (the
    data folder deleted after a Flatpak app)."""
    given = getattr(step, "phase", None)
    if given:
        return given
    prog = program_of(step)
    if prog == "zypper":
        sub = _sub(step)
        if _dry(step):
            return pgettext("phase", "Simulation")
        if sub in _REFRESH:
            return updatejob.refresh_name()
        if _download_only(step):
            return updatejob.download_name()
        if sub in ("dup", "dist-upgrade", "up", "update"):
            return updatejob.update_name()
        if sub == "patch":
            return pgettext("phase", "Patches")
        if sub in _INSTALL | _REMOVE:
            return pgettext("phase", "Packages")
        if sub in _REPOS:
            return pgettext("phase", "Repositories")
        if sub in _LOCKS:
            return pgettext("phase", "Locks")
        if sub in _LOCALES:
            return pgettext("phase", "Languages")
        return f"zypper {sub}".strip()
    if prog == "flatpak":
        return pgettext("phase", "Flatpak")
    if prog == "rm":
        return None
    if prog == "fwupdmgr":
        return pgettext("phase", "Firmware")
    if prog in ("rpm-import", "key-remove"):
        return pgettext("phase", "Keys")
    if prog.startswith("snapper-"):
        return pgettext("phase", "Snapshots")
    if prog in ("zypp-conf", "download-ahead"):
        return pgettext("phase", "Settings")
    if prog == "mirrors-drop":
        return updatejob.PhaseName(pgettext("phase", "Test the servers"), pgettext("phase-short", "Servers"))
    return prog


def part_phase(i, n=1):
    """The phase of part i of an update in n parts (set it as the step's .phase). With many parts (a disk with very little
    room), one box for all of them, which counts them: a row of boxes would not fit."""
    if n > PART_BOXES:
        return ngettext("Update in {n} part", "Update in {n} parts", n).format(n=number(n))
    return pgettext("phase", "Part {i}").format(i=i)


def final_phase(step):
    """The phase of the full update after the parts (set it as the step's .phase)."""
    sub = _sub(step)
    if sub in ("dup", "dist-upgrade"):
        return updatejob.PhaseName(pgettext("phase", "Final (dup)"), pgettext("phase", "Final"))
    if sub in ("up", "update"):
        return updatejob.PhaseName(pgettext("phase", "Final (update)"), pgettext("phase", "Final"))
    return pgettext("phase", "Final")


def activity(step):
    """What a step does, in plain words, when zypper gives nothing more precise."""
    prog = program_of(step)
    a = step.args
    if prog == "zypper":
        sub = _sub(step)
        if _dry(step):
            return _("Simulating the changes")
        if sub in _REFRESH:
            return _("Refreshing the repositories")
        if _download_only(step):
            return _("Downloading the updates")
        if sub in ("dup", "dist-upgrade"):
            return _("Updating the system")
        if sub in ("up", "update"):
            return _("Updating the packages")
        if sub == "patch":
            return _("Installing the patches")
        if only_removes(step):
            return _("Removing the packages")
        if sub in _INSTALL:
            return _("Installing the packages")
        if sub in _REPOS:
            return _("Changing the repositories")
        if sub in _LOCKS:
            return _("Changing the locks")
        if sub in _LOCALES:
            return _("Changing the languages")
        return _("Running {command}").format(command=f"zypper {sub}".strip())
    if prog == "flatpak":
        if "install" in a:
            return _("Installing Flatpak apps")
        if "uninstall" in a:
            return _("Removing Flatpak apps")
        if "update" in a:
            return _("Updating Flatpak")
        return _("Running {command}").format(command="flatpak")
    if prog == "fwupdmgr":
        return _("Updating the firmware") if "update" in a else _("Looking for new firmware")
    if prog == "rpm-import":
        return _("Importing a signing key")
    if prog == "key-remove":
        return _("Removing a signing key")
    if prog.startswith("snapper-"):
        return _("Working with the snapshots")
    if prog == "zypp-conf":
        return _("Changing zypper's settings")
    if prog == "history":
        return _("Reading the history")
    if prog == "mirrors-drop":
        return _("Testing the servers")
    return _("Running {command}").format(command=prog)


def doing(step):
    """What a step does, for its box, while nothing more precise is known: one or two words."""
    prog, a = program_of(step), step.args
    if prog == "zypper":
        sub = _sub(step)
        if _dry(step):
            return pgettext("phase box", "simulating…")
        if sub in _REFRESH:
            return pgettext("phase box", "refreshing…")
    elif prog == "flatpak":
        if "install" in a:
            return pgettext("phase box", "installing…")
        if "uninstall" in a:
            return pgettext("phase box", "removing…")
        if "update" in a:
            return pgettext("phase box", "updating…")
    elif prog == "fwupdmgr" and "update" in a:
        return pgettext("phase box", "updating…")
    return _("running…")


def number(n):
    return QLocale().toString(int(n))


def clean_line(line):
    """A line of zypper as it is quoted: without its progress bracket, colours and extra spaces, and not too long."""
    s = ANSI_RE.sub("", line)
    s = BRACKET_RE.sub("", s).rstrip(" :")
    s = " ".join(s.split())
    if len(s) > LINE_CAP:
        s = s[:LINE_CAP - 1].rstrip() + "…"
    return s


def _shown_part(line):
    """What a line shows after carriage returns: the last piece that is not empty (a "\r" at the end only moves
    back to the start of the line)."""
    pieces = [p for p in line.split("\r") if p.strip()]
    return pieces[-1] if pieces else ""


def _words(text):
    return any(c.isalpha() for c in text or "")


# ------------------------------------------------------------------ the output of one step
class Meter:
    """Reads the output of one step, line by line, and keeps what it is doing: the count of the packages it
    downloads or installs, or the phase zypper names without a count, and its last line. fetched: a step before this one
    has downloaded the packages already."""

    def __init__(self, step=None, fetched=False):
        self.step = step
        self.fetched = fetched
        # "download"; "cached" (the preload finds them downloaded already); "check" (the preload has them, and zypper
        # goes through them, with their signatures); "install"; "test", "refresh"; None: no count
        self.kind = None
        self.n = self.total = 0
        self.downloaded = False  # this step downloaded packages (then installing is the second half)
        self.phase_text = ""  # zypper's own words for a phase without a count
        self.moment = ""  # which one it is (_MOMENTS), when it is known
        self.last_line = ""
        self._partial = ""
        self._repos = None  # a refresh: {name or alias: alias} of the repositories it goes through
        self._refreshed = set()
        self._to_download = None  # how many packages zypper's summary says it downloads (summary_downloads)
        self.to_fetch = None  # and how many bytes (size_line)
        self._sizes = False  # inside that part of the summary
        self._preloaded = 0  # the files the preload has (PRELOAD_FILE_RE)
        self._cached_only = True  # … and all of them were here already
        self._counted = False  # zypper has given its own "(n/N)" count in this step

    def set_count(self, n, total, title=""):
        """A count the step gives without zypper (runner.Runner.counted: the servers tested before a download)."""
        self.kind, self.n, self.total = ("test" if total > 0 else None), int(n), int(total)
        self.test_title = title
        self.phase_text = ""

    def feed(self, text):
        text = (self._partial + text).replace("\r\n", "\n")
        lines = text.split("\n")
        self._partial = lines.pop()
        for line in lines:
            self._line(_shown_part(line), complete=True)
        if self._partial:
            self._line(_shown_part(self._partial), complete=False)

    def _line(self, line, complete):
        line = ANSI_RE.sub("", line)
        if complete:
            self._size(line)
        if not line.strip():
            return
        shown = clean_line(line)
        if _words(shown):
            self.last_line = shown
        m = DOWNLOAD_RE.search(line)
        if m and int(m.group(2)) > 0:
            self.n, self.total = int(m.group(1)), int(m.group(2))
            # after the preload these lines only take them from the cache, and check them
            self.kind = "check" if self._preloaded else "cached" if self.fetched else "download"
            self.downloaded = self._counted = True
            self.phase_text = ""
            return
        m = INSTALL_RE.match(line)
        if m and int(m.group(2)) > 0:
            self.kind, self.n, self.total = "install", int(m.group(1)), int(m.group(2))
            self._counted = True
            self.phase_text = ""
            return
        if not self._counted and self._preload_line(line, complete):
            return
        if complete and self.step is not None and _sub(self.step) in ("refresh", "ref") and not _remote():
            if self._repos is None:
                self._repos = enabled_repos()
            for name in QUOTED_RE.findall(line):  # each repository it names counts once
                if name in self._repos:
                    self._refreshed.add(self._repos[name])
            total = len(set(self._repos.values()))
            if self._refreshed and total:
                self.kind, self.n, self.total = "refresh", min(len(self._refreshed), total), total
                self.phase_text = ""
                return
        if line[:1].isspace():
            return  # details under a line (signatures, a package's own messages)
        m = OPEN_RE.match(line) or ELLIPSIS_RE.match(line)
        if m:
            text = clean_line(m.group(1))
            # words, not the dots of a progress bar that goes on on its own line, nor a question ("Continue? [y/n…")
            if _words(text) and not text.endswith(("?", ")")):
                self.kind, self.phase_text = None, text
                self.moment = moment(text, getattr(self.step, "lang", None))

    def _size(self, line):
        """“Package download size:” and the lines under it, up to an empty one."""
        text = line.strip()
        if self._sizes:
            size = size_line(line) if text else None
            self._sizes = bool(text)
            if size is not None:
                self.to_fetch = max(0, size)
        elif text.endswith(":") and self.to_fetch is None:
            head = "Package download size:"
            self._sizes = text in (head, _zypper_catalog(getattr(self.step, "lang", None)).gettext(head).strip())

    def _preload_line(self, line, complete):
        """The summary before zypper asks (how many packages it downloads), and each file of the preload, counted
        against it: True when the line was one of them. Before the first "(n/N)" line only: afterwards a line with
        ".rpm […]" is the end of a download of the old kind ("Retrieving: x.rpm [done]"), already counted."""
        if not complete:
            return False
        if self._to_download is None and line[:1].isdigit():
            total = summary_downloads(line, getattr(self.step, "lang", None))
            if total is not None:
                self._to_download = total
                return True
        if not PRELOAD_FILE_RE.match(line):
            return False
        self._preloaded += 1
        if not says_cached(ANSI_RE.sub("", line), getattr(self.step, "lang", None)):
            self._cached_only = False
        if self._to_download:
            self.kind = "cached" if self._cached_only else "download"
            self.n, self.total = min(self._preloaded, self._to_download), self._to_download
            self.downloaded = True
            self.phase_text = ""
        return True

    @property
    def removing(self):
        return self.step is not None and only_removes(self.step)

    def shown_fraction(self):
        """How far the count goes now (0–1), as the bar shows it next to "494 of 500": the download, then the
        installation, each from the start (while it checks what it downloaded, it stays full). None when zypper gives
        no count now."""
        if not self.kind or not self.total:
            return None
        if self.kind == "check":
            return 1.0
        return min(1.0, self.n / self.total)

    def fraction(self):
        """How far this step is (0–1) by zypper's counts, or None when it has none now: downloading is the first
        half of a step that also installs (the task bar never goes back)."""
        if not self.kind or not self.total:
            return None
        part = min(1.0, self.n / self.total)
        if self.kind in ("test", "refresh"):
            return part
        installs = (self.step is not None and program_of(self.step) == "zypper" and not _download_only(self.step)
                    and not _dry(self.step))
        if self.kind in ("download", "cached"):
            return part / 2 if installs else part
        if self.kind == "check":  # they are all here
            return 0.5 if installs else 1.0
        return 0.5 + part / 2 if self.downloaded else part

    def title(self, with_count=True):
        """What it does now, in words: 'Downloading the packages: 494 of 500', zypper's own phase, or the step's."""
        if self.kind == "download":
            if with_count:
                return _("Downloading the packages: {n} of {total}").format(n=number(self.n),
                                                                            total=number(self.total))
            return _("Downloading the packages")
        if self.kind == "cached":
            if with_count:
                return _("Preloading the packages: {n} of {total}").format(n=number(self.n), total=number(self.total))
            return _("Preloading the packages")
        if self.kind == "check":
            if with_count:
                return _("Checking the downloaded packages: {n} of {total}").format(n=number(self.n),
                                                                                     total=number(self.total))
            return _("Checking the downloaded packages")
        if self.kind == "install":
            if self.removing:
                if with_count:
                    return _("Removing the packages: {n} of {total}").format(n=number(self.n),
                                                                             total=number(self.total))
                return _("Removing the packages")
            if with_count:
                return _("Installing the packages: {n} of {total}").format(n=number(self.n), total=number(self.total))
            return _("Installing the packages")
        if self.kind == "test":
            if with_count and getattr(self, "test_title", ""):
                return self.test_title
            return activity(self.step) if self.step is not None else _("Testing the servers")
        if self.kind == "refresh":
            if with_count:
                return _("Refreshing the repositories: {n} of {total}").format(n=number(self.n),
                                                                              total=number(self.total))
            return _("Refreshing the repositories")
        if self.phase_text:
            return dots(self.phase_text)
        return activity(self.step) if self.step is not None else ""

    def short(self):
        """The same for the window's title, short: 'downloading 494 of 500'."""
        if self.kind == "download":
            return _("downloading {n} of {total}").format(n=number(self.n), total=number(self.total))
        if self.kind == "cached":
            return _("preloading {n} of {total}").format(n=number(self.n), total=number(self.total))
        if self.kind == "check":
            return _("checking {n} of {total}").format(n=number(self.n), total=number(self.total))
        if self.kind == "install":
            if self.removing:
                return _("removing {n} of {total}").format(n=number(self.n), total=number(self.total))
            return _("installing {n} of {total}").format(n=number(self.n), total=number(self.total))
        if self.kind == "test":
            return _("testing the servers {n} of {total}").format(n=number(self.n), total=number(self.total))
        if self.kind == "refresh":
            return _("refreshing {n} of {total}").format(n=number(self.n), total=number(self.total))
        return self.title()

    def doing(self):
        """What it does now, for its box: 'downloading 494 of 500', 'looking for conflicts…'; zypper's own words for
        a phase that is not known."""
        if self.kind == "test" and self.total:
            return _("testing {n} of {total}").format(n=number(self.n), total=number(self.total))
        if self.kind and self.total:
            return self.short()
        if self.phase_text:
            # the preload, before its first file: what comes is a download, unless a step has done it already
            known = {"read": pgettext("phase box", "reading the packages…"),
                     "work out": pgettext("phase box", "working out the changes…"),
                     "preload": pgettext("phase box", "preloading…") if self.fetched else
                     pgettext("phase box", "downloading…"),
                     "conflicts": pgettext("phase box", "looking for conflicts…"),
                     "scripts": pgettext("phase box", "last scripts…"),
                     "finish": pgettext("phase box", "finishing…")}
            return known.get(self.moment) or dots(self.phase_text)
        return doing(self.step) if self.step is not None else ""

    def widest(self):
        """doing() at its longest: its box does not change its width with every package."""
        if not (self.kind and self.total):
            return self.doing() if self.moment or not self.phase_text else ""
        n, self.n = self.n, self.total
        try:
            return self.doing()
        finally:
            self.n = n

    def count(self):
        """'494 of 500' while zypper counts, else ''."""
        if self.kind and self.total:
            return _("{n} of {total}").format(n=number(self.n), total=number(self.total))
        return ""


# ------------------------------------------------------------------ the processor, from /proc (no new process)
def _stat(pid):
    """(name, CPU ticks of the process and of its children that ended) from /proc/<pid>/stat, or None."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            data = f.read()
    except OSError:
        return None
    try:
        name = data[data.index(b"(") + 1:data.rindex(b")")].decode("utf-8", "replace")
        rest = data[data.rindex(b")") + 2:].split()
        return name, sum(int(x) for x in rest[11:15])  # utime, stime, cutime, cstime
    except (ValueError, IndexError):
        return None


def _children(pid):
    """The processes started by pid (every thread of it), from /proc/<pid>/task/*/children; None when the
    kernel does not keep that list."""
    out = []
    try:
        tasks = os.listdir(f"/proc/{pid}/task")
    except OSError:
        return []
    found = False
    for t in tasks:
        try:
            with open(f"/proc/{pid}/task/{t}/children") as f:
                out += [int(x) for x in f.read().split()]
            found = True
        except (OSError, ValueError):
            continue
    return out if found else None


def _parents():
    """{pid: its parent} of every process, read once (for a kernel without the children lists)."""
    out = {}
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for n in names:
        if not n.isdigit():
            continue
        try:
            with open(f"/proc/{n}/stat", "rb") as f:
                data = f.read()
            out[int(n)] = int(data[data.rindex(b")") + 2:].split()[1])
        except (OSError, ValueError, IndexError):
            continue
    return out


def tree_cpu(pid):
    """The CPU ticks used by a process and every process under it (zypper under the helper under pkexec, rpm and
    its scripts under zypper), or None when it cannot be read."""
    top = _stat(pid)
    if top is None:
        return None
    total, todo, seen, parents = 0, [pid], set(), None
    while todo and len(seen) < 512:
        p = todo.pop()
        if p in seen:
            continue
        seen.add(p)
        st = top if p == pid else _stat(p)
        if st is None:
            continue
        total += st[1]
        kids = _children(p)
        if kids is None:
            if parents is None:
                parents = _parents()
            kids = [c for c, parent in parents.items() if parent == p]
        todo += kids
    return total


def password_words():
    """What the band says while the password is asked: yours when that is known, else the administrator's."""
    return (_("Waiting for your password…") if not _remote() and adminsession.own_password() else
            _("Waiting for the administrator password…"))


def process_name(pid):
    st = _stat(pid)
    return st[0] if st else ""


# ------------------------------------------------------------------ the task bar of Plasma
class TaskbarProgress:
    """The progress on Zypp Desk's button in the task bar (Plasma, and docks that read the same signal). Says
    nothing when there is no session bus, or when the window is not on a real screen (offscreen tests)."""

    PATH = "/io/github/jordirelats/ZyppDesk/progress"

    def __init__(self, app_id=APP_ID):
        self.uri = f"application://{app_id}.desktop"
        self.enabled = QApplication.platformName() not in ("offscreen", "minimal")
        self._last = None

    def set(self, fraction, visible=True):
        key = (round(max(0.0, min(1.0, fraction)), 3), bool(visible))
        if not self.enabled or key == self._last:
            return
        self._last = key
        try:
            from PySide6.QtDBus import QDBusConnection, QDBusMessage
            bus = QDBusConnection.sessionBus()
            if not bus.isConnected():
                return
            msg = QDBusMessage.createSignal(self.PATH, "com.canonical.Unity.LauncherEntry", "Update")
            msg.setArguments([self.uri, {"progress": float(key[0]), "progress-visible": key[1]}])
            bus.send(msg)
        except Exception:  # no D-Bus here: the band and the title still say it
            pass

    def hide(self):
        if self._last is not None and self._last[1]:
            self.set(self._last[0], False)
        self._last = None


# ------------------------------------------------------------------ the pieces of the band
class _Elided(QLabel):
    """One line that asks for its whole text but gives way with "…" (a long text never widens the window)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._full = ""
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_full_text(self, text):
        text = text or ""
        if text == self._full:
            return
        self._full = text
        self.setToolTip(text)
        self.updateGeometry()
        self._elide()

    def full_text(self):
        return self._full

    def sizeHint(self):
        w = self.fontMetrics().horizontalAdvance(self._full) + 4
        return QSize(w, super().sizeHint().height())

    def minimumSizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance("……"), super().minimumSizeHint().height())

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._elide()

    def _elide(self):
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, max(0, self.width() - 2))
        if shown != self.text():
            super().setText(shown)


class Spinner(QWidget):
    """The view-refresh icon, turning while the band shows."""

    SIZE = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(self.SIZE + 2, self.SIZE + 2)
        self.icon = icon("view-refresh", "process-working")
        self.angle = 0.0

    def paintEvent(self, ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(self.width() / 2, self.height() / 2)
        p.rotate(self.angle)
        s = self.SIZE
        if not self.icon.isNull():
            pm = self.icon.pixmap(QSize(s, s), self.devicePixelRatioF())
            p.drawPixmap(QRectF(-s / 2, -s / 2, s, s), pm, QRectF(pm.rect()))
        else:
            pen = p.pen()
            pen.setWidthF(2.2)
            pen.setColor(self.palette().color(QPalette.ColorRole.WindowText))
            p.setPen(pen)
            p.drawArc(QRectF(-s / 2 + 2, -s / 2 + 2, s - 4, s - 4), 30 * 16, 300 * 16)
        p.end()


class Phase:
    """One piece of the bar: its name, its state (pending, running, done, failed) and, while it runs, how far the
    bar goes (frac, with the count; None: it moves), how far the whole phase is (overall, for the task bar), zypper's
    count ('494 of 500') and what it is doing ('downloading 494 of 500'; widest: the same at its longest)."""

    def __init__(self, name):
        self.name = name
        self.state = "pending"
        self.frac = None
        self.overall = None
        self.count = self.doing = self.widest = ""


class PhaseBar(QWidget):
    """The bar cut in phases, each with its name under it (labels=False: the bar alone, for a run of one phase).
    Done: green and full, with ✓; in progress: its name in bold, green as far as the count goes, or a piece that
    keeps moving; still to come: grey. Painted, and every name shortened with "…" to its piece: it never widens
    the window."""

    BAR_H = 8
    GAP = 6

    def __init__(self, parent=None, labels=True):
        super().__init__(parent)
        self.labels = labels
        self.phases = []
        self.t = 0.0  # the time of the moving piece
        f = QFont(self.font())
        f.setPointSizeF(f.pointSizeF() * 0.9)
        self.small = f
        self.bold = QFont(f)
        self.bold.setBold(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _height(self):
        if not self.labels:
            return self.BAR_H + 2
        return self.BAR_H + 3 + QFontMetrics(self.bold).height() + 1

    def sizeHint(self):
        return QSize(200, self._height())

    def minimumSizeHint(self):
        return QSize(40, self._height())

    def moving(self):
        return any(p.state == "running" and p.frac is None for p in self.phases)

    def paintEvent(self, ev):
        n = len(self.phases)
        if not n:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W = self.width()
        gap = self.GAP if n > 1 else 0
        seg = (W - gap * (n - 1)) / n
        y = 1 if not self.labels else 0
        r = self.BAR_H / 2
        pal = self.palette()
        grey = pal.color(QPalette.ColorRole.PlaceholderText)
        text = pal.color(QPalette.ColorRole.WindowText)
        for i, ph in enumerate(self.phases):
            x = i * (seg + gap)
            rect = QRectF(x, y, seg, self.BAR_H)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(TRACK)
            p.drawRoundedRect(rect, r, r)
            fill = None
            if ph.state == "done":
                fill = (rect, QColor(ICON_GREEN))
            elif ph.state == "failed":
                fill = (rect, QColor(ICON_RED))
            elif ph.state == "running" and ph.frac is not None:
                fill = (QRectF(x, y, max(self.BAR_H, seg * ph.frac), self.BAR_H), QColor(ICON_GREEN))
            elif ph.state == "running":
                # no count: a piece that goes back and forth, so that it never looks stuck
                w = max(self.BAR_H * 2, seg * 0.3)
                k = (self.t % 1.6) / 0.8
                k = k if k <= 1 else 2 - k
                fill = (QRectF(x + (seg - w) * k, y, w, self.BAR_H), QColor(ICON_GREEN))
            if fill is not None:
                path = QPainterPath()
                path.addRoundedRect(rect, r, r)
                p.save()
                p.setClipPath(path)
                p.setBrush(fill[1])
                p.drawRoundedRect(fill[0], r, r)
                p.restore()
            if not self.labels:
                continue
            if ph.state == "done":
                label, color, font = "✓ " + ph.name, QColor(GREEN), self.small
            elif ph.state == "failed":
                label, color, font = "✗ " + ph.name, QColor(RED), self.small
            elif ph.state == "running":
                label = ph.name + (" · " + ph.count if ph.count else "")
                color, font = text, self.bold
            else:
                label, color, font = ph.name, grey, self.small
            p.setFont(font)
            p.setPen(color)
            fm = QFontMetrics(font)
            shown = fm.elidedText(label, Qt.TextElideMode.ElideRight, int(seg))
            p.drawText(QRectF(x, self.BAR_H + 3, seg, fm.height() + 1),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), shown)
        p.end()


def waiting_edge(pal):
    """The border of a step that waits: the theme's own line, or, where it is lost in the window (dark themes), the grey
    of its words, faint."""
    mid, grey = pal.color(QPalette.ColorRole.Mid), pal.color(QPalette.ColorRole.PlaceholderText)
    if contrast(mid.name(), pal.color(QPalette.ColorRole.Window).name()) < 1.3:
        grey.setAlphaF(0.45)
        return grey
    return mid


class PhaseBoxes(PhaseBar):
    """The phases as boxes like the routine's on Updates (StepBox): a number, ✓ when done, "…" while it runs; the
    box that runs fills with blue as far as its count goes, and says under its name what it is doing ("installing 1 of
    25"); when that does not fit in its part of the row, it takes what it needs from the others. Painted, every text
    shortened with "…": it never widens the window."""

    BOX_GAP = 8
    PAD = 8  # at the sides of a box; above and below its two lines, half: the band takes no more than it needs
    PAD_V = 4
    BADGE = 20
    STYLES = {"pending": (None, None), "running": (QColor(61, 174, 233), QColor(61, 174, 233, 36)),
              "done": (QColor(39, 174, 96), QColor(39, 174, 96, 20)),
              "failed": (QColor(218, 68, 83), QColor(218, 68, 83, 20))}
    CIRCLES = {"done": GREEN_FILL, "failed": RED_FILL}  # the others, blue; the mark or the number in them is white

    def __init__(self, parent=None):
        super().__init__(parent, labels=True)
        self.number = QFont(self.font())
        self.number.setBold(True)
        self.number.setPointSizeF(self.number.pointSizeF() * 0.85)
        self.name = QFont(self.font())
        self.name.setBold(True)
        self._wide = (None, 0)  # (the phase that runs, the most its words have needed): its box only grows

    @staticmethod
    def _fits(name, fm, width):
        """The name of a box, or its short one when the whole one does not fit (updatejob.PhaseName)."""
        short = getattr(name, "short", "")
        return name if not short or fm.horizontalAdvance(name) <= width else short

    def _running(self):
        return next((i for i, ph in enumerate(self.phases) if ph.state == "running"), None)

    def _split(self, need):
        """(the width of a box, the width of the one that runs, whether they have their circles) when the words of the
        one that runs need this much; the circles go when they are what keeps a name from being whole."""
        n = max(1, len(self.phases))
        free, fm, run = self.width() - self.BOX_GAP * (n - 1), QFontMetrics(self.name), self._running()
        for badge in (self.BADGE + 8, 0):
            seg = wide = free / n
            if run is not None and n > 1 and need + 2 * self.PAD + badge > seg:
                wide = min(need + 2 * self.PAD + badge, free / 2)
                seg = (free - wide) / (n - 1)
            whole = all(fm.horizontalAdvance(self._fits(ph.name, fm, room)) <= room for i, ph in enumerate(self.phases)
                        for room in ((wide if i == run else seg) - 2 * self.PAD - badge,))
            if whole:
                break
        return seg, wide, badge > 0, whole

    def layout_now(self):
        """(the width of a box, of the one that runs, whether they have their circles, whether the one that runs has
        room for what it is doing). When giving it room would cut the name of another, it only says its count."""
        run = self._running()
        need = 0
        if run is not None:
            fm = QFontMetrics(self.small)
            need = max(fm.horizontalAdvance(t) + 2 for t in (self.phases[run].widest, self.phases[run].doing
                                                             if self.phases[run].widest else ""))
            which = (run, str(self.phases[run].name))
            if self._wide[0] == which:
                need = max(need, self._wide[1])
            self._wide = (which, need)
        seg, wide, circle, whole = self._split(need)
        fits = wide - 2 * self.PAD - (self.BADGE + 8 if circle else 0) >= need
        if not (whole and fits):
            even = self._split(0)
            if even[3] or not fits:
                return (*even[:3], False)
        return seg, wide, circle, True

    def room(self):
        """(the width of a box that does not run, the width of its words, whether it has its circle)."""
        seg, _wide, circle, _all = self.layout_now()
        return seg, max(10, seg - 2 * self.PAD - (self.BADGE + 8 if circle else 0)), circle

    def _height(self):
        return self.PAD_V * 2 + QFontMetrics(self.name).height() + 1 + QFontMetrics(self.small).height()

    def sizeHint(self):
        return QSize(300, self._height())

    def minimumSizeHint(self):
        return QSize(80, self._height())

    def paintEvent(self, ev):
        n = len(self.phases)
        if not n:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        grey = pal.color(QPalette.ColorRole.PlaceholderText)
        mid = waiting_edge(pal)
        text = pal.color(QPalette.ColorRole.WindowText)
        H = self.height() - 1
        seg, wide, circle, all_words = self.layout_now()
        run = self._running()
        fm_name, fm_small = QFontMetrics(self.name), QFontMetrics(self.small)
        x = -self.BOX_GAP
        for i, ph in enumerate(self.phases):
            x += self.BOX_GAP
            w_box = wide if i == run else seg
            tw = max(10, w_box - 2 * self.PAD - (self.BADGE + 8 if circle else 0))
            rect = QRectF(x + 0.5, 0.5, w_box - 1, H - 1)
            border, bg = self.STYLES.get(ph.state, (None, None))
            path = QPainterPath()
            path.addRoundedRect(rect, 5, 5)
            if bg is not None:
                p.fillPath(path, bg)
            if ph.state == "running":
                p.save()
                p.setClipPath(path)
                if ph.frac is not None:
                    p.fillRect(QRectF(rect.x(), rect.y(), rect.width() * max(0.0, min(1.0, ph.frac)),
                                      rect.height()), QColor(61, 174, 233, 87))
                else:  # no count: a piece that goes back and forth, so that it never looks stuck
                    w = rect.width() * 0.3
                    k = (self.t % 1.6) / 0.8
                    k = k if k <= 1 else 2 - k
                    p.fillRect(QRectF(rect.x() + (rect.width() - w) * k, rect.y(), w, rect.height()),
                               QColor(61, 174, 233, 60))
                p.restore()
            p.setPen(border if border is not None else mid)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            # the badge: ✓, ✕, … or the number
            tx = x + self.PAD
            x += w_box
            if circle:
                b = QRectF(tx, self.PAD_V, self.BADGE, self.BADGE)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(self.CIRCLES.get(ph.state, BLUE_FILL)))
                p.drawEllipse(b)
                p.setPen(QColor("white"))
                p.setFont(self.number)
                mark = {"done": "✓", "failed": "✕", "running": "…"}.get(ph.state, str(i + 1))
                p.drawText(b, int(Qt.AlignmentFlag.AlignCenter), mark)
                tx += self.BADGE + 8
            p.setFont(self.name)
            p.setPen(text if ph.state != "pending" else grey)
            p.drawText(QRectF(tx, self.PAD_V, tw, fm_name.height()),
                       int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                       fm_name.elidedText(self._fits(ph.name, fm_name, tw), Qt.TextElideMode.ElideRight, int(tw)))
            if ph.state == "running":
                line = (ph.doing if all_words or not ph.count else ph.count) or _("running…")
            elif ph.state == "done":
                line = pgettext("phase box", "done")
            elif ph.state == "failed":
                line = pgettext("phase box", "failed")
            else:
                line = ""
            if line:
                p.setFont(self.small)
                p.setPen(grey if ph.state != "running" else text)
                p.drawText(QRectF(tx, self.PAD_V + fm_name.height(), tw, fm_small.height()),
                           int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                           fm_small.elidedText(line, Qt.TextElideMode.ElideRight, int(tw)))
        p.end()


# ------------------------------------------------------------------ the band
class WorkStrip(QFrame):
    """The band. MainWindow calls begin(steps) when a run starts and end() when it ends; the runner's signals do
    the rest. progress(window_text, status_text, fraction) is sent at most once a second (and when the phase
    changes): the window's title, the line under the sidebar and the task bar."""

    progress = Signal(str, str, float)

    def __init__(self, runner, parent=None):
        super().__init__(parent)
        self.runner = runner
        self.setObjectName("workstrip")
        self.setStyleSheet(STYLE)
        self.taskbar = TaskbarProgress()
        self.active = False
        self.steps = []
        self.job = ""  # the job in words, when the page gives them ("Updating the 3 ticked"): set_plan
        self.run_title = ""  # the title of the run ("Removing VLC"): what was asked for, when there is no job
        self.meter = Meter()
        self.phases = []
        self.waiting = ""  # before the first step: what it waits for (the list of installed packages)
        self._plan = None  # [names] given by a page (set_plan)
        self._plan_at = 0
        self._plan_t0 = None
        self._look = None  # something looked for outside the runner: dict(n, total, note), see look()
        self._map = []  # the phase of each step of the run (None: the plan's phase in progress when it starts)
        self._t0 = 0.0
        self._last_out = 0.0
        self._step_t0 = 0.0
        self._out_in_step = False
        self._samples = []  # (time, ticks) while quiet
        self._cpu_active_at = None
        self._cpu_known = False
        self._last_frac = {}
        self._phase_key = None
        self._shown = False  # the band has shown for this run: from then on, the title and the task bar follow it
        self._warn = False  # the line about the silence is orange

        v = QVBoxLayout(self)
        v.setContentsMargins(12, 4, 12, 6)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(10)
        self.spinner = Spinner(self)
        top.addWidget(self.spinner)
        self.title = _Elided(self)
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        top.addWidget(self.title, 1)
        self.inline_bar = PhaseBar(self, labels=False)  # one phase: the bar on the same line (rutina-v1-D)
        top.addWidget(self.inline_bar, 1)
        self.left = QLabel(self)  # how long the download still takes (timeleft.py)
        self.left.setTextFormat(Qt.TextFormat.PlainText)
        lf = self.left.font()
        lf.setBold(True)
        self.left.setFont(lf)
        self.left.setStyleSheet(f"color: {BLUE};")
        self.left.hide()
        top.addWidget(self.left)
        self._time_left = self._left_of = None
        self.right = QLabel(self)
        self.right.setTextFormat(Qt.TextFormat.PlainText)
        self.right.setStyleSheet("color: palette(placeholder-text);")
        top.addWidget(self.right)
        self._top = top
        v.addLayout(top)
        self.bar = PhaseBoxes(self)  # several phases: boxes under it, like the routine's (treballant-v2-G)
        v.addWidget(self.bar)
        self.quiet = QLabel(self)
        self.quiet.setTextFormat(Qt.TextFormat.PlainText)
        self.quiet.setWordWrap(True)
        pol = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        pol.setHeightForWidth(True)
        self.quiet.setSizePolicy(pol)  # a long line of zypper wraps or is cut: it never widens the window
        v.addWidget(self.quiet)
        self.quiet.hide()
        self.hide()

        self._clock = QTimer(self)
        self._clock.setInterval(CLOCK_MS)
        self._clock.timeout.connect(self._tick)
        self._anim = QTimer(self)
        self._anim.setInterval(ANIM_MS)
        self._anim.timeout.connect(self._animate)
        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.timeout.connect(self._show_now)
        self._gap_timer = QTimer(self)
        self._gap_timer.setSingleShot(True)
        self._gap_timer.timeout.connect(self._gone)
        self._dirty = QTimer(self)  # texts change with every line of zypper: drawn at most every 150 ms
        self._dirty.setSingleShot(True)
        self._dirty.setInterval(150)
        self._dirty.timeout.connect(self._refresh)

        runner.step_started.connect(self._step_started)
        runner.step_finished.connect(lambda _i, _c: self._changed(now=True))
        if hasattr(runner, "activity"):
            runner.activity.connect(self._output)
        if hasattr(runner, "counted"):
            runner.counted.connect(self._counted)
        if hasattr(runner, "command_started"):
            runner.command_started.connect(self._command_started)
        self._meter_i = -1

    # ------------------------------------------------ the API for pages: a job of several runs
    def set_plan(self, names, current=0, title="", more=False):
        """The phases of a job, by name, in order: they show in every run until clear_plan(). A step whose .phase is
        one of the names fills that phase and makes it the one in progress; any other step counts in the phase in
        progress (plan_at). title: the job in words, over the boxes. more: it is the same job, whose boxes are known
        better now (how many parts): its time goes on."""
        self._look = None  # a job takes the band
        more = more and self._plan is not None and self._plan_t0 is not None
        self._plan = list(names) or None  # (updatejob.PhaseName: with a short name for a narrow window)
        self.job = title
        self._plan_at = max(0, min(int(current), len(names) - 1)) if names else 0
        if not more:
            self._plan_t0 = time.monotonic()
        self._last_frac = {}
        if self.active:
            self._remap()
            self._changed(now=True)

    def plan_at(self, index):
        """The phase of the plan in progress now (the next run counts in it)."""
        if self._plan:
            self._plan_at = max(0, min(int(index), len(self._plan) - 1))
            if self.active:
                self._changed(now=True)

    def clear_plan(self):
        """The job is over: the next runs show their own phases."""
        self._plan = None
        self.job = ""
        self._plan_at = 0
        self._plan_t0 = None
        if self.active:
            self._remap()
            self._changed(now=True)
        else:
            self._gone()

    # ------------------------------------------------ something that is not a run
    def look(self, names, title):
        """Something that a service does, not the runner ("Look for new updates"): the same band, with these boxes.
        look_at() says how far it is and look_over() ends it. False while something runs, which has the band."""
        if self.active:
            return False
        self.set_plan(names, title=title)
        self.begin([])
        self._look = dict(n=0, total=0, note="")
        self._changed(now=True)
        return True

    def look_at(self, index, n=0, total=0, note=""):
        """At this box; n of total in it (0: not known); note: the line under the boxes, in orange."""
        if self._look is not None:
            self._look = dict(n=n, total=total, note=note)
            self._set_quiet(note, True)
            self.plan_at(index)

    def look_over(self):
        if self._look is not None:
            self._look = None
            self.active = False
            for t in (self._clock, self._anim, self._show_timer, self._dirty):
                t.stop()
            self.clear_plan()

    # ------------------------------------------------ MainWindow
    def begin(self, steps, title=""):
        """A run starts (it shows after SHOW_AFTER_MS, if it is still running). When it is the next run of a job whose
        band is there, it stays there: the page under it does not jump."""
        if self._look is not None:  # what was being looked for goes on without the band
            self.look_over()
        stays = self._plan is not None and self._shown and not self.isHidden()
        self._gap_timer.stop()
        self.active = True
        self.steps = list(steps)
        self.run_title = title or ""
        self.meter = Meter()
        self.waiting = ""
        self._meter_i = -1  # the step the meter reads
        self._t0 = self._last_out = self._step_t0 = time.monotonic()
        self._out_in_step = False
        self._samples, self._cpu_active_at, self._cpu_known = [], None, False
        self._last_frac = {} if self._plan is None else self._last_frac
        self._phase_key = None
        self._shown = stays
        self._remap()
        self._refresh()
        self._clock.start()
        if stays:
            self._anim.start()
        else:
            self._show_timer.start(SHOW_AFTER_MS)

    def set_waiting(self, text):
        """Before the first step starts: what it waits for, in words."""
        self.waiting = text or ""
        self._changed(now=True)

    def end(self):
        """A run ended. In the middle of a job with a plan the band stays a moment for the next run."""
        stays = self._plan is not None and self._shown
        self.left.hide()
        self.active = False
        self.waiting = ""
        for t in (self._clock, self._anim, self._show_timer, self._dirty):
            t.stop()
        if stays:
            self._gap_timer.start(GAP_MS)
        else:
            self._gone()

    def _gone(self):
        """Nothing runs, and nothing comes after it: the band goes."""
        self._gap_timer.stop()
        if self.active:
            return
        self._shown = False
        self.hide()
        self._set_quiet("")
        self.taskbar.hide()

    def hold(self, text, index=None):
        """Between two runs of a job with a plan (a download of Zypp Desk's own, a look at what is left over): the
        band stays, at this phase of the plan, and says what is being done. The next run takes it over; when none
        comes, end()."""
        self.begin([])
        if index is not None:
            self.plan_at(index)
        self.set_waiting(text)

    def _show_now(self):
        if self.active:
            self._shown = True
            self._refresh(emit=True)
            self.show()
            self._anim.start()

    # ------------------------------------------------ what the run is doing
    def _run_steps(self):
        return list(self.runner.steps) if self.runner.busy and self.runner.steps else self.steps

    def _remap(self):
        steps = self._run_steps()
        if self._plan:
            self._map = [self._plan.index(getattr(st, "phase", None)) if getattr(st, "phase", None) in self._plan
                         else None for st in steps]
            self.phases = [Phase(n) for n in self._plan]
            return
        self._map, self.phases, last = [], [], None
        for st in steps:
            name = phase_name(st)
            if name is None and self.phases:
                self._map.append(len(self.phases) - 1)
                continue
            name = name or program_of(st)
            if name != last:
                self.phases.append(Phase(name))
                last = name
            self._map.append(len(self.phases) - 1)

    def _current_index(self):
        i = self.runner.index if self.runner.busy else -1
        steps = self._run_steps()
        return i if 0 <= i < len(steps) else -1

    def _step_started(self, i):
        if not self.active:
            return
        steps = self._run_steps()
        if len(steps) != len(self._map):
            self._remap()
        st = steps[i] if 0 <= i < len(steps) else None
        self.meter = Meter(st, fetched=any(_download_only(x) for x in steps[:max(0, i)]))
        self._meter_i = i if st is not None else -1
        self.waiting = ""
        now = time.monotonic()
        self._last_out = self._step_t0 = now
        self._out_in_step = False
        self._samples, self._cpu_active_at = [], None
        if self._plan and 0 <= i < len(self._map):
            if self._map[i] is None:
                self._map[i] = self._plan_at
            else:
                self._plan_at = self._map[i]
        self._changed(now=True)

    def _command_started(self, i):
        """A prepared step (the servers' test) has finished preparing and starts its command, which may wait for the
        password: the silence is counted from now, and the band says when pkexec waits (review of 1.2.0)."""
        if not self.active:
            return
        self._last_out = time.monotonic()
        self._out_in_step = False
        self._samples, self._cpu_active_at = [], None
        if self.quiet.text():
            self._set_quiet("")
        self._changed(now=True)

    def _output(self, text):
        if not self.active:
            return
        self._last_out = time.monotonic()
        self._out_in_step = True
        self._samples, self._cpu_active_at = [], None
        if self.quiet.text():  # it writes again: the line about the silence goes at once
            self._set_quiet("")
        # the step the meter reads: the runner is no longer busy with a step when its last lines arrive, as the
        # command ends (the end of a short refresh, the last files of a download that come all at once)
        i = self._current_index()
        i = i if i >= 0 else self._meter_i
        steps = self._run_steps()
        if 0 <= i < len(steps) and i == self._meter_i and not steps[i].capture:  # captured: kept for the window
            self.meter.feed(text)                                            # (XML), it only says it is alive
        if not self._dirty.isActive():
            self._dirty.start()

    def _counted(self, n, total, title):
        if not self.active:
            return
        self._last_out = time.monotonic()
        self._out_in_step = True
        self._samples, self._cpu_active_at = [], None
        if self.quiet.text():
            self._set_quiet("")
        self.meter.set_count(n, total, title)
        self._changed()

    def _changed(self, now=False):
        if now:
            self._dirty.stop()
            self._refresh()
        elif not self._dirty.isActive():
            self._dirty.start()

    def _phase_states(self):
        """Each phase's state, how far the one in progress is, and its index."""
        steps = self._run_steps()
        if len(steps) != len(self._map):
            self._remap()
        cur = self._current_index()
        by_phase = {}
        for k, st in enumerate(steps):
            ph = self._map[k] if k < len(self._map) else None
            if ph is None and self._plan:
                ph = self._plan_at if st.state != "pending" else None
            if ph is not None:
                by_phase.setdefault(ph, []).append(k)
        running = None
        for j, ph in enumerate(self.phases):
            ks = by_phase.get(j, [])
            states = [steps[k].state for k in ks]
            ph.count, ph.frac, ph.overall = "", None, None
            ph.doing = ph.widest = ""
            if "running" in states or (any(s in ("done", "failed") for s in states) and "pending" in states):
                ph.state = "running"
            elif "failed" in states:
                ph.state = "failed"
            elif states and all(s in ("done", "skipped") for s in states) and "done" in states:
                # (updatejob.work_name: a box of several runs is not done when one of them ends)
                ph.state = "running" if getattr(ph.name, "lasting", False) and self._plan and j == self._plan_at \
                    else "done"
            elif self._plan and not any(s != "pending" for s in states):
                ph.state = "done" if j < self._plan_at else "running" if j == self._plan_at else "pending"
            else:
                ph.state = "pending"
            if ph.state == "running" and running is None:
                running = j
                if self._look is not None:
                    n, total = self._look["n"], self._look["total"]
                    if total:
                        ph.frac = ph.overall = self._last_frac[j] = min(1.0, n / total)
                        ph.count = _("{n} of {total}").format(n=number(n), total=number(total))
                        ph.doing, ph.widest = (_("refreshing {n} of {total}").format(n=number(x), total=number(total))
                                               for x in (n, total))
                    else:
                        ph.doing = ph.widest = pgettext("phase box", "looking…")
                elif ks and cur in ks:
                    # the lock around the dup (retired.py) is not a piece of its own: it is over in a moment
                    lock = retired.is_ours(steps[cur])
                    ks = [k for k in ks if not retired.is_ours(steps[k])] or [cur]
                    pos = sum(1 for k in ks if k < cur)
                    f, shown = (0.0, 0.0) if lock else (self.meter.fraction(), self.meter.shown_fraction())
                    if shown is not None:
                        ph.frac = (pos + shown) / len(ks)
                    if f is not None:
                        ph.overall = (pos + f) / len(ks)
                        self._last_frac[j] = max(ph.overall, self._last_frac.get(j, 0.0))
                    ph.count = "" if lock else self.meter.count()
                    if self._waits_for_password(cur):
                        ph.doing = ph.widest = pgettext("phase box", "waiting…")
                    elif not lock:
                        ph.doing, ph.widest = self.meter.doing(), self.meter.widest()
                    part = getattr(steps[cur], "part", None)  # one box for many parts: which one it is at
                    if part and len(ks) > 1:
                        ph.count = _("{n} of {total}").format(n=number(part[0]), total=number(part[1]))
                        ph.doing = " · ".join(x for x in (ph.count, ph.doing) if x)
                        ph.widest = " · ".join(x for x in (ph.count, ph.widest) if x)
            elif ph.state == "running":  # only one piece is "in progress": the first
                ph.state = "pending"
        if running is None and self.active:
            # between steps, or before the first one: the first phase that is not over
            running = next((j for j, ph in enumerate(self.phases) if ph.state == "pending"), None)
            if running is not None:
                self.phases[running].state = "running"
        return running

    def _activity_text(self, with_count):
        if self.waiting:
            return self.waiting
        if self._look is not None:
            return self.job
        cur = self._current_index()
        if cur < 0:
            return _("Getting ready…")
        if self._waits_for_password(cur):
            return password_words()
        if self.job and len(self.phases) > 1:  # what was asked for: zypper says "installing" also when it updates
            return self.job
        if self.run_title and len(self.phases) <= 1:  # one box: the job is the run, "Removing VLC"; the count is in the box
            return self.run_title
        return self.meter.title(with_count=with_count)

    def _waits_for_password(self, cur):
        st = self._run_steps()[cur]
        if not st.root or self._out_in_step:
            return False
        if getattr(self.runner, "waiting_password", False):
            return True
        if _remote():
            return False
        pid = self._pid()
        return bool(pid) and process_name(pid) == "pkexec"

    def _pid(self):
        proc = getattr(self.runner, "proc", None)
        try:
            return int(proc.processId()) if proc is not None else 0
        except (RuntimeError, AttributeError):
            return 0

    def _elapsed(self):
        t0 = self._plan_t0 if self._plan and self._plan_t0 else self._t0
        return time.monotonic() - t0

    def _refresh(self, emit=False):
        """The texts and the bar, from what is known now. emit: also the window's title and the task bar (they
        change at most once a second, or when the phase or the step changes)."""
        if not self.active:
            return
        running = self._phase_states()
        n = len(self.phases)
        multi = n > 1
        boxes = n >= 1  # 2.2.0: one job, one look: boxes also for a run of one phase (a removal, a refresh)
        self.inline_bar.setVisible(not boxes)
        self.bar.setVisible(boxes)
        self.inline_bar.phases = self.phases
        self.bar.phases = self.phases
        self._top.setStretchFactor(self.title, 1 if boxes else 0)
        title = self._activity_text(with_count=not boxes)
        if boxes and running is not None and title == self.job and self.bar.isVisible() \
                and not self.bar.layout_now()[3]:
            # a narrow window with many boxes: what it is doing goes beside the job (before the band shows, its width is
            # not known yet)
            title = " · ".join(x for x in (title, self.phases[running].doing) if x)
        self.title.set_full_text(title)
        took = duration(self._elapsed())
        if multi and running is not None:
            self.right.setText(_("step {i} of {n} · {time}").format(i=running + 1, n=n, time=took))
        else:  # (a language may say "for 4 min 05 s")
            self.right.setText(pgettext("working for", "{time}").format(time=took))
        self.inline_bar.update()
        self.bar.update()
        key = (running, tuple(ph.state for ph in self.phases), self._current_index(), bool(self.waiting))
        if emit or key != self._phase_key:  # a new phase or step: the title and the task bar at once
            self._phase_key = key
            self.bar.setAccessibleName(self._spoken(n) if boxes else "")
            self._emit(running)

    def _spoken(self, n):
        """The steps in words: the boxes are painted, and a screen reader only has this."""
        state = {"done": pgettext("phase box", "done"), "failed": pgettext("phase box", "failed"),
                 "running": pgettext("phase box", "in progress"), "pending": pgettext("phase box", "not started")}
        return "; ".join(_("step {i} of {n}: {what}").format(i=i + 1, n=n, what=str(ph.name).split("|")[0] + ", "
                                                             + state.get(ph.state, "")) for i, ph in
                         enumerate(self.phases))

    def _emit(self, running):
        if not self._shown:  # a run that ends at once changes neither the title nor the task bar
            return
        n = len(self.phases)
        done = sum(1 for ph in self.phases if ph.state in ("done", "failed"))
        frac = 0.0
        if running is not None:
            ph = self.phases[running]
            frac = self._last_frac.get(running, 0.0)
        overall = (done + frac) / n if n else 0.0
        if self.waiting or self._look is not None:
            what = self.waiting or self.job
        elif self._current_index() < 0:
            what = _("Getting ready…")
        elif self._waits_for_password(self._current_index()):
            what = password_words()
        elif self.job:
            what = " · ".join(x for x in (self.job, self.meter.doing() if self.meter.count() else "") if x)
        else:
            what = self.meter.short()
        if n > 1 and running is not None:
            what = _("step {i} of {n}: {what}").format(i=running + 1, n=n, what=what)
        status = _("Working · {time}").format(time=duration(self._elapsed()))
        self.taskbar.set(overall, True)
        self.progress.emit(what, status, overall)

    # ------------------------------------------------ once a second: the time, the silence, the processor
    def _tick(self):
        if not self.active:
            return
        now = time.monotonic()
        quiet_for = now - self._last_out
        cur = self._current_index()
        if self._look is None:
            self._quiet_text(quiet_for, cur, now)
        self._look_at_time(now)
        self._refresh(emit=True)

    def _look_at_time(self, now):
        """“about 4 minutes left”, while it downloads (timeleft.py)."""
        m, text = self.meter, ""
        if m.to_fetch and self._look is None and not _remote() and m.kind != "install":
            if self._left_of is not m:
                have = timeleft.on_disk()
                self._left_of, self._time_left = m, timeleft.TimeLeft(m.to_fetch, have, now) if have is not None else None
            elif self._time_left is not None:
                have = timeleft.on_disk()
                if have is not None:
                    self._time_left.add(have, now)
            downloads = m.kind == "download" or not m.kind and m.moment == "preload"  # (before its first file has come)
            left = self._time_left.left() if self._time_left is not None and downloads else None
            if left is not None:
                text = _("less than a minute left") if not left else ngettext(
                    "about {n} minute left", "about {n} minutes left", left).format(n=number(left))
        self.left.setText(text)
        self.left.setVisible(bool(text))

    def _quiet_text(self, quiet_for, cur, now):
        if cur < 0 or quiet_for < SAMPLE_FROM_S or self._waits_for_password(cur):
            self._samples, self._cpu_active_at = [], None
            self._set_quiet("")
            return
        st = self._run_steps()[cur]
        local = not _remote()
        ticks = tree_cpu(self._pid()) if local and self._pid() else None
        if ticks is not None:
            if not self._samples:
                self._cpu_active_at = now  # nothing known before: counted from here
            self._samples.append((now, ticks))
            self._samples = [s for s in self._samples if now - s[0] <= 60]
            old = [s for s in self._samples if now - s[0] >= CPU_WINDOW_S]
            if old and ticks - old[-1][1] >= CPU_MIN_TICKS:
                self._cpu_active_at = now
        if quiet_for < QUIET_S:
            self._set_quiet("")
            return
        prog = program_of(st)
        who = prog if prog in ("zypper", "flatpak", "fwupdmgr") else _("The command")
        warn = False
        enough = ticks is not None and any(now - s[0] >= CPU_WINDOW_S for s in self._samples)
        idle_for = now - self._cpu_active_at if self._cpu_active_at is not None else 0
        if enough and idle_for < 2:
            first = _("{program} has written nothing for {time}, but it is still working: it is using the "
                      "processor.").format(program=who, time=duration(quiet_for))
        elif enough and idle_for >= IDLE_WARN_S:
            warn = True
            first = _("{program} has written nothing for {time} and has not used the processor for {idle}: it may be "
                      "waiting for something, such as a server that does not answer.").format(
                program=who, time=duration(quiet_for), idle=duration(idle_for))
        else:
            first = _("{program} has written nothing for {time}.").format(program=who, time=duration(quiet_for))
        parts = [first]
        if self.meter.last_line and not st.capture:
            parts.append(_("The last thing it wrote: “{line}”.").format(line=self.meter.last_line))
        if warn and not getattr(self.runner, "stop_requested", False):
            parts.append(_("If it stays like this, “Stop now” stops it safely."))
        self._set_quiet(" ".join(parts), warn)

    def _set_quiet(self, text, warn=False):
        if not text:
            if self.quiet.isVisible():
                self.quiet.hide()
            self.quiet.setText("")
            self._warn = False
            return
        self._warn = warn
        css = f"color: {ORANGE};" if warn else "color: palette(window-text);"
        if self.quiet.styleSheet() != css:
            self.quiet.setStyleSheet(css)
        if self.quiet.text() != text:
            self.quiet.setText(text)
        if not self.quiet.isVisible() and self.isVisible():
            self.quiet.show()

    def _animate(self):
        if not self.isVisible() or self.window().isMinimized():
            return
        t = time.monotonic()
        self.spinner.angle = (t * 300) % 360
        self.spinner.update()
        bar = self.bar if self.bar.isVisible() else self.inline_bar
        if bar.moving():
            bar.t = t
            bar.update()

    # ------------------------------------------------ for tests and pictures
    def state(self):
        """What the band says now: title, right, quiet, the phases (name, state, count) and whether it shows."""
        return dict(title=self.title.full_text(), right=self.right.text(), quiet=self.quiet.text(),
                    left=self.left.text() if not self.left.isHidden() else "",
                    phases=[(ph.name, ph.state, ph.count) for ph in self.phases], shown=self.isVisible(),
                    doing=next((ph.doing for ph in self.phases if ph.state == "running"), ""),
                    warn=bool(self.quiet.text()) and ORANGE in self.quiet.styleSheet())
