# SPDX-License-Identifier: GPL-3.0-or-later
"""Updates: your routine (run step by step), what there is to update with the package card next to it,
and a simulation of 'zypper dup' with its options in its own window.

Before a real 'zypper dup' the window asks with the numbers of a simulation:
the usual question; "a big update: shall we do it now?" when it is big or Tumbleweed came out
today; and "update in parts?" when it does not fit on the disk with room to spare (diskspace.py). Before that
question every part is simulated (heaps.review): what needs a decision goes to the full update at the end, and
the parts are made again with their real sizes. The routine asks too, before it runs, when the disk is clearly
too full for a big update downloaded at once.

On Leap (distro.py) there is no dup: the routine installs the patches and updates the rest ('zypper update'), the
window simulates 'zypper update' and its run installs the patches first, and an update in parts ends with 'zypper
update'. When a newer Leap is out, a band under the routine says so, and its button explains the move and asks
(move_question). Slowroll is updated as Tumbleweed; only the words change."""

import datetime as dt
import html
import inspect
import math
import os
import re
import time

from PySide6.QtCore import (QDateTime, QEvent, QLocale, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFocusFrame, QFrame,
                               QGridLayout, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QPushButton,
                               QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from ..wheelguard import guard as wheel_guard
from .. import (adminsession, appicons, asking, backend, contextmenu, diskspace, distro, firmware, flatpak, forecast,
                heaps, host, mirrors, problemgroups, question, repostate, retired, routine, unanswered, unneeded,
                updatejob, webkeep, websources, zyppconf)
from .. import settings as settings_mod
from ..i18n import _, dots, ngettext, pgettext
from ..txqueue import Action
from ..runner import PKEXEC_CANCELLED, Step, helper_version
from ..simulation import (CATEGORIES, disk_text, human_size, parse_dry_run, problems_key, summary_lines,
                          why_not_simulated)
from ..style import (BLUE, GREEN, GREEN_FILL, GREY, ICON_GREEN, ORANGE, RED, as_icon, ink, pill_fill, row_hover,
                     row_selected, title_grey)
from ..tasks import run_async
from ..ui import Card, FlowLayout, PAGE_MARGINS, Page, RoomSplitter, announce, app_link, button, heading, icon, \
    mono, muted, tip_text
from .markbar import amp, paint_check
from . import sources_data
from .pkgdetails import PackageDetails, table
from .programlist import first_last, keyboard_link, speak
from .twnews import TumbleweedBand
from . import workstrip

FIRMWARE_COLOR = "#16a085"
ROW_ROLE = Qt.ItemDataRole.UserRole
ROW_HEIGHT = 54  # a row of the list (UpdateDelegate)
LIST_MIN_ROWS = 3  # the list always has room for these, also with the terminal open (huma M6)
# a warning inside the card: a tint of orange, readable in the light and the dark theme
WARN_HTML = ("<table width='100%' cellpadding='7' cellspacing='0' style='margin-top:8px;"
             "background-color:rgba(246,116,0,0.16)'><tr><td>⚠ {text}</td></tr></table>")


def is_checked(value):
    """A check state as PySide hands it back (the enum, or its number)."""
    return getattr(value, "value", value) == Qt.CheckState.Checked.value


def row_key(row):
    """What a row of the list is, to keep its tick when the list fills again: a Flatpak app can be in both
    installations (for every user and only for you), each with its own row."""
    return row["kind"], row["name"], (row.get("data") or {}).get("installation") or ""


# ------------------------------------------------------------------ the question before a real dup
# "A big update": this many packages changed, or this much to download
BIG_CHANGES = 300
BIG_DOWNLOAD = int(1.5 * diskspace.GiB)
# a Tumbleweed version younger than this is "less than a day old": its problems may not be known yet
FRESH_TW_HOURS = 24
# a simulation of the dup is used for the question when it is younger than this and for the same options
SIM_FRESH_S = 15 * 60
WORTH_TESTING = 50 << 20  # updating a few packages tests the servers first only when it downloads this much
# the time it takes is only a rough guess: the speed of the connection is not known
ASSUMED_MBIT = 50
SECONDS_PER_PACKAGE = 0.5
REMIND_HOUR = 9
POWER_SUPPLY = "/sys/class/power_supply"
# well-known programs, to say what an update brings in words ("Firefox, KDE Plasma and the Linux kernel")
FRIENDLY = (("plasma6-workspace", "KDE Plasma"), ("plasma5-workspace", "KDE Plasma"), ("gnome-shell", "GNOME"),
            ("MozillaFirefox", "Firefox"), ("libreoffice", "LibreOffice"), ("MozillaThunderbird", "Thunderbird"),
            ("chromium", "Chromium"), ("gimp", "GIMP"), ("vlc", "VLC"))
KERNEL_RE = re.compile(r"^kernel-(default|longterm|rt|kvmsmall|vanilla|preempt|64kb|pae)$")


def _n(n):
    """A number as the user writes it (2.143 in Catalan)."""
    return QLocale().toString(int(n))


def flow_texts(system=None):
    """The words of the whole update that change with the openSUSE (distro.py): Tumbleweed and Slowroll are updated
    with 'zypper dup', Leap with its patches and 'zypper update' (never dup). On any other system, Tumbleweed's."""
    system = distro.kind() if system is None else system
    if system == distro.LEAP:
        return dict(
            source="zypper update",
            sim=_("Simulation of zypper update"), now=_("zypper patch and zypper update"),
            download=_("zypper update, only download"),
            parts=lambda n: ngettext("zypper update, in {n} part", "zypper update, in {n} parts", n).format(n=n),
            finish=_("Finish: update the rest (update)"), at_end=_("At the end: a normal update (update)"),
            finished=_("zypper update finished."),
            failed=_("zypper update stopped with errors: look at the terminal."),
            heading=_("What would 'zypper update' do?"),
            no_final=_("Your routine has no “zypper update” that installs, so there is nothing to split into parts. "
                       "Edit the routine to add one."),
            resolve_note=_("The update is only simulated: what you choose here runs at once (with the password), and "
                           "then the update is simulated again."),
            sim_tip=_("Opens a window that simulates updating the whole system (zypper update --dry-run): what would "
                      "be installed, updated or removed. Nothing changes."),
            vendor_tip=_("Let a package move to another vendor, for example from openSUSE to Packman. It starts as "
                         "zypp.conf says (solver.allowVendorChange): the command gets an option only when you choose "
                         "otherwise."))
    texts = dict(
        source="zypper dup",
        sim=_("Simulation of zypper dup"), now=_("zypper dup"), download=_("zypper dup, only download"),
        parts=lambda n: ngettext("zypper dup, in {n} part", "zypper dup, in {n} parts", n).format(n=n),
        finish=_("Finish: update the rest (dup)"), at_end=_("At the end: a normal update (dup)"),
        finished=_("zypper dup finished."), failed=_("zypper dup stopped with errors: look at the terminal."),
        heading=_("What would 'zypper dup' do?"),
        no_final=_("Your routine has no “zypper dup” that installs, so there is nothing to split into parts. Edit "
                   "the routine to add one."),
        resolve_note=_("The dup is only simulated: what you choose here runs at once (with the password), and then "
                       "the dup is simulated again."),
        sim_tip=_("Opens a window that simulates updating the whole system (zypper dup --dry-run): what would be "
                  "installed, updated or removed. Nothing changes."),
        vendor_tip=_("Let a package move to another vendor, for example from openSUSE to Packman. It starts as "
                     "zypp.conf says (solver.dupAllowVendorChange): the command gets an option only when you choose "
                     "otherwise."))
    return texts


POWER_FILES = ("type", "online", "scope", "capacity", "status")


def power_state(base=POWER_SUPPLY):
    """('mains', battery %), ('battery', battery %) or (None, None) when there is no battery (a desktop) or it
    cannot be read. The batteries of a mouse or a keyboard (scope Device) do not count. Of the computer the window
    looks after (host.py): its files are read in one go."""
    try:
        names = host.listdir(base)
        files = host.read_many([os.path.join(base, n, f) for n in names for f in POWER_FILES])
    except OSError:
        return None, None

    def _read(path):  # the text without the line end, '' when it cannot be read
        data = files.get(path)
        return "" if data is None else data.decode("utf-8", "replace").strip()
    mains, battery, pct = False, False, None
    for name in names:
        d = os.path.join(base, name)
        kind = _read(os.path.join(d, "type"))
        if kind in ("Mains", "USB"):
            mains = mains or _read(os.path.join(d, "online")) == "1"
        elif kind == "Battery" and _read(os.path.join(d, "scope")).lower() != "device":
            battery = True
            cap = _read(os.path.join(d, "capacity"))
            if cap.isdigit() and pct is None:
                pct = int(cap)
            if _read(os.path.join(d, "status")) == "Charging":
                mains = True
    if mains:
        return "mains", pct
    if battery:
        return "battery", pct
    return None, None


def can_remind():
    """Whether "Remind me tomorrow" can be offered: the tray icon of this computer reminds, so not in a window that
    looks after another one (host.py)."""
    return not host.is_remote()


def tomorrow_morning(now=None):
    """Unix time of tomorrow at REMIND_HOUR, local time ("Remind me tomorrow")."""
    day = dt.date.fromtimestamp(now or time.time()) + dt.timedelta(days=1)
    return int(dt.datetime.combine(day, dt.time(REMIND_HOUR, 0)).timestamp())


def dup_facts(res, repos=None):
    """What the question needs besides the simulation (in a thread: rpm, statvfs, files): dict(space
    (diskspace.assess, or None), plan (heaps.plan when it does not fit, else None), power (power_state()),
    tw_hours (how old the Tumbleweed version is, or None; on Slowroll the Slowroll version, on Leap always None),
    snapshots (snapper takes a snapshot before the update), system (distro.kind()))."""
    facts = dict(space=None, plan=None, power=(None, None), tw_hours=None, snapshots=False, system=distro.kind())
    try:
        facts["space"] = diskspace.assess(res)
        facts["snapshots"] = facts["space"]["snapshots"]
        if not facts["space"]["fits"]:
            facts["plan"] = heaps.plan(res, facts["space"])  # in parts that fit, one after another
    except Exception:  # the question still comes, without the disk
        try:
            facts["snapshots"] = diskspace.snapshots_in_use()
        except Exception:
            pass
    try:
        facts["power"] = power_state()
    except Exception:
        pass
    try:
        facts["tw_hours"] = repostate.hours_since(repostate.tumbleweed_published(repos))
    except Exception:
        pass
    return facts


def _changes(res):
    return sum(len(v) for v in res.get("groups", {}).values())


def _download(res):
    try:
        return max(0, int(float(res.get("download") or 0)))
    except (TypeError, ValueError):
        return 0


def has_new_kernel(res):
    g = res.get("groups", {})
    return any(KERNEL_RE.match(it["name"]) for key in ("to-install", "to-upgrade") for it in g.get(key, []))


def highlights(items, limit=4):
    """The well-known programs among these packages, in words."""
    names = {it["name"] for it in items}
    out = []
    for pkg, shown in FRIENDLY:
        if pkg in names and shown not in out:
            out.append(shown)
    if any(KERNEL_RE.match(n) for n in names):
        out.append(_("the Linux kernel"))
    return out[:limit]


def _round_minutes(m):
    m = max(1.0, m)
    return int(math.ceil(m)) if m < 8 else int(5 * math.ceil(m / 5))


def minutes(res):
    """(download, whole update) in minutes: a rough guess at ASSUMED_MBIT and SECONDS_PER_PACKAGE."""
    dl = _download(res) * 8 / (ASSUMED_MBIT * 1e6) / 60
    install = _changes(res) * SECONDS_PER_PACKAGE / 60 + 2  # + the initrd and the boot loader at the end
    return _round_minutes(dl), _round_minutes(dl + install)


def restart_text(res):
    if has_new_kernel(res):
        return _("At the end you will need to restart: there is a new Linux kernel.")
    return _("At the end a restart may be needed.")


def _line(it):
    if it.get("old"):
        return f"{it['name']}  {it['old']} → {it['edition']}"
    return f"{it['name']}  {it['edition']}"


def change_items(res, short=False):
    """The changes of a simulation by kind, as question items (icon, title, detail, names). short: the usual
    question ("Among them Firefox…"); else "Firefox, … and 2,139 more"."""
    g = res.get("groups", {})
    out = []
    up = g.get("to-upgrade", [])
    if up:
        hl = highlights(up)
        rest = len(up) - len(hl)
        if not hl:
            detail = ""
        elif short:
            detail = _("Among them {names}.").format(names=", ".join(hl))
        elif rest > 0:
            detail = ngettext("{names} and {n} more.", "{names} and {n} more.", rest).format(
                names=", ".join(hl), n=_n(rest))
        else:
            detail = ", ".join(hl) + "."
        out.append(("system-software-update", ngettext("Update {n} program", "Update {n} programs", len(up)).format(
            n=_n(len(up))), detail, [_line(it) for it in up]))
    kinds = [
        ("to-install", "list-add", lambda n: ngettext("Install {n} new package", "Install {n} new packages", n),
         _("The update brings them in.")),
        ("to-remove", "list-remove", lambda n: ngettext("Remove {n} old package", "Remove {n} old packages", n),
         _("The update takes them out, usually because newer ones replace them.")),
        ("to-downgrade", "go-down|arrow-down", lambda n: ngettext("Go back to an older version of {n} package",
                                                                  "Go back to an older version of {n} packages", n),
         _("A repository only has an older version of them.")),
        ("to-change-vendor", "view-refresh", lambda n: ngettext("Change where {n} package comes from",
                                                                 "Change where {n} packages come from", n),
         _("They move to another vendor, for example from openSUSE to Packman.")),
        ("to-change-arch", "cpu|computer", lambda n: ngettext("Change the architecture of {n} package",
                                                              "Change the architecture of {n} packages", n), ""),
        ("to-reinstall", "view-refresh", lambda n: ngettext("Reinstall {n} package", "Reinstall {n} packages", n), ""),
    ]
    for key, ic, title, detail in kinds:
        items = g.get(key, [])
        if items:
            out.append((ic, title(len(items)).format(n=_n(len(items))), detail, [_line(it) for it in items]))
    return out


def change_summary(res):
    """Every change of a simulation in one item ("2,143 updates · 37 new packages · 12 to remove"), with all the
    names under '▸ Show them': the question about the room on the disk puts its reason first, and the changes
    must not push it below the fold."""
    g = res.get("groups", {})
    up = g.get("to-upgrade", [])
    counts = []
    if up:
        counts.append(ngettext("{n} update", "{n} updates", len(up)).format(n=_n(len(up))))
    n_in, n_rm = len(g.get("to-install", [])), len(g.get("to-remove", []))
    if n_in:
        counts.append(ngettext("{n} new package", "{n} new packages", n_in).format(n=_n(n_in)))
    if n_rm:
        counts.append(ngettext("{n} package to remove", "{n} packages to remove", n_rm).format(n=_n(n_rm)))
    other = sum(len(g.get(k, [])) for k in ("to-downgrade", "to-change-vendor", "to-change-arch", "to-reinstall"))
    if other:
        counts.append(ngettext("{n} other change", "{n} other changes", other).format(n=_n(other)))
    mark = {"to-install": "+ ", "to-remove": "− "}
    lines = [mark.get(key, "") + _line(it) for key, _label in CATEGORIES for it in g.get(key, [])]
    hl = highlights(up)
    detail = _("Among them {names}.").format(names=", ".join(hl)) if hl else ""
    return question.item("system-software-update", " · ".join(counts), detail, more=lines)


def download_item(res, detail=None):
    size = _download(res)
    if size < diskspace.MiB:
        return ("folder-download", _("Nothing to download"), _("Everything it needs is already downloaded."))
    return ("folder-download", _("Download {size}").format(size=human_size(size)),
            detail or _("From your repositories."))


def _copy(st):
    """A new Step with the same command (a Step keeps its state and output: each run gets its own). The title and
    the short command of the routine band (band_title, band_cmd) go with it, and whether it is done after the
    routine because it is ticked (extra: a dashed box), and its piece of the bar of the "working" band (phase).
    Also whether it is not the job itself (optional, notice_name: the notice at the end, finished.py)."""
    if getattr(st, "mirrors_test", False):  # the servers' test: a new one, tested when its turn comes
        new = mirrors.step(getattr(st, "mirrors_only", None), getattr(st, "mirrors_why", ""), cond=st.cond)
        if hasattr(st, "phase"):
            new.phase = st.phase
        return new
    new = Step(st.program, list(st.args), cond=st.cond, root=st.root, lang=st.lang, capture=st.capture,
               strict=st.strict, shown=st.shown)
    for attr in ("band_title", "band_cmd", "extra", "phase", "trust", "optional", "notice_name", "part", "web_keep", "holds",
                 "releases", "option", "with_next", "idle", "cond_alone", "keep_auto"):
        if hasattr(st, attr):
            setattr(new, attr, getattr(st, attr))
    return new


def _dry_run(args):
    """The simulation of these zypper arguments (a dup, or an update of packages by name)."""
    args = list(args)
    i = args.index("--") if "--" in args else len(args)
    return Step("zypper", ["--xmlout", "-n", *args[:i], "--dry-run", *args[i:]], lang="C", capture=True)


def _more(n):
    return _("… and {n} more").format(n=_n(n))


def problem_text(res, n=3):
    """What stopped a simulation (parse_dry_run)."""
    said = "\n".join(res["problems"][:n])
    return said if res.get("refused") else _("zypper found a problem:") + "\n" + said


def left_for_later():
    """You closed the window with the solutions of a problem."""
    return _("You left it for later: nothing has been installed. Wait a few days, because it often solves itself, or press "
             "“Update everything…” again and choose the recommended solution.")


def join_list(items):
    """'a, b and c' (a list in a sentence)."""
    items = list(items)
    if len(items) <= 1:
        return "".join(items)
    return _("{list} and {last}").format(list=", ".join(items[:-1]), last=items[-1])


def extras_item(what):
    """The questions' line for what "Update everything" also does after the routine, in the same run, because it
    is ticked and the routine does not update it (UpdatesPage.extra_plan). what: ["2 Flatpak apps", …]."""
    return question.item("checkbox|emblem-checked|dialog-ok",
                         _("Then, in the same run, the rest of what you ticked"),
                         join_list(what) + ".")


def part_steps(plan, opts):
    """The commands of the parts of a heaps.plan(): 'zypper -n -v update --download-in-advance … -- names',
    each one only if the one before worked. On screen the list of names is shortened; the command has them
    all. The routine band shows "Part 1 of 3 · 1,041 packages" and the command without the names."""
    out = []
    n = len(plan["parts"])
    for i, part in enumerate(plan["parts"], 1):
        args = ["-n", "-v", *(opts.get("globals") or ()), *heaps.part_args(part["names"], opts)]
        head = args[:args.index("--") + 1]
        st = Step("zypper", args, shown=heaps.shown(["zypper", *head], part["names"], _more))
        count = len(part["names"])
        st.band_title = ngettext("Part {i} of {n} · {count} package", "Part {i} of {n} · {count} packages",
                                 count).format(i=i, n=n, count=_n(count))
        st.band_cmd = " ".join(["zypper", *head, "…"])
        st.phase, st.part = workstrip.part_phase(i, n), (i, n)
        st.keep_auto = True  # (named one by one: what came in as a dependency stays so)
        out.append(st)
    return out


def final_step(now, system=None):
    """The full update after the parts: only if every part worked (a routine's ';' before
    its dup must not run the whole download-at-once update after a part failed). On Leap it is 'zypper update'."""
    st = _copy(now)
    st.cond = "success"
    st.band_title = flow_texts(system)["finish"]
    st.phase = workstrip.final_phase(st)
    return st


def moved_text(names):
    """The packages that heaps.review() left to the full update at the end, in a sentence."""
    n = len(names)
    shown = ", ".join(names[:3]) + ("…" if n > 3 else "")
    return ngettext("{names} is left to the full update at the end: its update needs a decision that only a "
                    "full update makes.",
                    "{n} packages are left to the full update at the end ({names}): their update needs a "
                    "decision that only a full update makes, or goes with a package that does.", n).format(
        n=_n(n), names=shown)


def free_steps(free):
    """The cleaning commands for a diskspace.freeable() dict: the package cache only ('zypper clean' without -m,
    -M or -a keeps the repository metadata) and old kernels."""
    out = []
    if "clean" in free["steps"]:
        out.append(Step("zypper", ["-n", "clean"], cond="always"))
    if "purge-kernels" in free["steps"]:
        out.append(Step("zypper", ["-n", "purge-kernels"], cond="always"))
    return out


def free_card(free, after):
    """'First, free up space': what can go, and a button. (widget, button); the button is never the default."""
    parts = []
    if "clean" in free["steps"]:
        parts.append(_("Packages downloaded before: {size}").format(size=human_size(free["cache"]["bytes"])))
    k = free["kernels"]
    if k["items"]:
        n = k["count"] or len(k["items"])
        parts.append(ngettext("Old kernels: {n} ({size})", "Old kernels: {n} ({size})", n).format(
            n=n, size=human_size(k["bytes"])))
    lines = [" · ".join(parts)]
    planned = free["cache"]["planned_bytes"] if "clean" in free["steps"] else 0
    if planned:
        lines.append(_("{size} of those packages are for this update: they will be downloaded again.").format(
            size=human_size(planned)))
    lines.append(after)
    btn = QPushButton(_("Free {size}").format(size=human_size(free["bytes"])))
    btn.setAutoDefault(False)  # Enter never runs a change as root
    btn.setDefault(False)
    btn.setToolTip(_("Frees the space now, with the administrator password; then you are asked again.") + "\n"
                   + "\n".join(st.display() for st in free_steps(free)))
    return question.item("edit-clear|edit-delete", _("First, free up space"), "\n".join(lines), right=btn), btn


def _space_box(title, root, extra, caption, rows, tip=None):
    """A box of reasons with the disk bar and its caption under the title (question.reasons + question.Bar)."""
    box = question.reasons(title, rows, tip)
    lay = box.layout()
    lay.insertWidget(1, question.Bar(root["total"] - root["free"], extra, root["total"]))
    lay.insertWidget(2, question.label(caption, small=True, muted=True))
    return box


def wait_reasons(res, facts, big, tip=True):
    """'Is it worth waiting?': the size and a rough time, how old Tumbleweed is, the charger, and a tip."""
    rows = []
    _dl, total = minutes(res)
    took = ngettext("It will take roughly {n} minute.", "It will take roughly {n} minutes.", total).format(n=total)
    if big:
        rows.append((ORANGE, _("It is a big update"), took + " " + restart_text(res)))
    else:
        rows.append((GREEN, _("It is not a big update"), took + " " + restart_text(res)))
    tw = facts.get("tw_hours")  # how old the Tumbleweed (or Slowroll) version is; None on Leap (repostate)
    slowroll = (facts.get("system") or distro.kind()) == distro.SLOWROLL
    if tw is not None:
        if tw < FRESH_TW_HOURS:
            h = max(1, int(tw))
            text = ngettext("It came out {n} hour ago. If it has problems, they are usually known and fixed within "
                            "a day or two.",
                            "It came out {n} hours ago. If it has problems, they are usually known and fixed "
                            "within a day or two.", h).format(n=h)
            if tw < repostate.MIRROR_SETTLE_HOURS:
                text += " " + _("The mirrors may still be copying it, so some downloads can fail for a few hours.")
            rows.append((ORANGE, _("This Slowroll version is less than a day old") if slowroll else
                         _("This Tumbleweed version is less than a day old"), text))
        else:
            d = int(tw // 24)
            rows.append((GREEN, ngettext("This Slowroll version came out {n} day ago",
                                         "This Slowroll version came out {n} days ago", d).format(n=d) if slowroll else
                         ngettext("This Tumbleweed version came out {n} day ago",
                                  "This Tumbleweed version came out {n} days ago", d).format(n=d),
                         _("If it had a serious problem, it would usually be known by now.")))
    kind, pct = facts.get("power") or (None, None)
    if kind == "mains":
        rows.append((GREEN, _("The charger is plugged in"),
                     _("Good: the battery will not run out halfway through the update.")))
    elif kind == "battery":
        rows.append((RED if pct is not None and pct < 30 else ORANGE,
                     _("The computer is on battery ({pct}%)").format(pct=pct) if pct is not None
                     else _("The computer is on battery"),
                     _("Plug in the charger first: if the battery runs out halfway, the system can be left half "
                       "updated.")))
    hint = (_("Tip: if you are not in a hurry, download it now and install it when you finish working. "
              "Installing it later is much quicker.") if tip else None)
    return question.reasons(_("Is it worth waiting?"), rows, hint)


def dup_question(parent, res, steps, facts):
    """The question before a real 'zypper dup'. steps: dict(now, download, parts=[Step…] (the parts and the final
    dup), free=[Step…], after=[Step…] (what runs after the update when it is the routine's: the rest of the
    routine and what is ticked that it does not update), what=[str] (those ticked ones in words), before=[Step…]
    (what "now" runs first: on Leap the patches), hold=[names] (locked while the dup runs: retired.py), stale=[names]
    (the locks that an update cut short left behind), stays=[names]
    (of those, what it would have taken away), safe=[names] (the same, of the apps you protected)): the commands each answer runs; facts: dup_facts() (with the plan
    that heaps.review() checked). Returns a question.Question
    whose exec() gives 'now', 'download', 'parts', 'free', 'remind', 'history', 'no' or None; its .kind is 'D' (the usual one), 'G' (big, or a brand-new Tumbleweed) or 'H' (it
    does not fit on the disk with room to spare: in parts, or not at all)."""
    space = facts.get("space")
    download = _download(res)
    after = [st.display() for st in steps.get("after") or []]
    hold, stale = steps.get("hold") or [], steps.get("stale") or []
    now = [st.display() for st in list(steps.get("before") or [])  # "Update everything now"
           + retired.hold([_copy(steps["now"])], hold, stale=stale)]
    then = [extras_item(steps["what"])] if steps.get("what") else []
    if steps.get("stays"):
        from .plan import stays_words
        title, text = stays_words(steps["stays"])
        then.append(question.box("info", text, title))
    if steps.get("safe"):
        from .plan import _names
        then.append(question.box("info", ngettext("You protected {names}: it stays.", "You protected {names}: they stay.",
                                                  len(steps["safe"])).format(names=_names(steps["safe"]))))
    big = _changes(res) >= BIG_CHANGES or download >= BIG_DOWNLOAD
    tw = facts.get("tw_hours")
    fresh = tw is not None and tw < FRESH_TW_HOURS
    low = space is not None and not space["fits"]
    free_btn = None
    if low:
        kind = "H"
        root = space["root"]
        hs = human_size
        caption = _("Used {used} · free {free} · this update needs {download} to download and {growth} more once "
                    "installed").format(used=hs(root["used"]), free=hs(root["free"]), download=hs(space["download"]),
                                        growth=hs(space["growth"]))
        if not space["same"]:
            caption += "\n" + _("The downloads go to {folder}, on another disk: {free} free there.").format(
                folder=space["cache"]["mount"], free=hs(space["cache"]["free"]))
        if space["snapshots"]:
            caption += "\n" + _("The snapshot taken before the update keeps the old files, so the new ones take "
                                "their whole size.")
        plan = facts.get("plan") or dict(parts=[], feasible=False, reason="none", need=0, short=0)
        feasible = plan["feasible"] and bool(steps.get("parts"))
        # a small update on a nearly full disk: it fits, only not with the room to spare
        tight = not feasible and bool(space.get("fits_tight")) and steps.get("now") is not None
        rows = [] if tight else [(ORANGE, _("There is not enough room to download it all at once"),
                                  _("If the disk fills up halfway, the system can be left half updated."))]
        if tight:
            need = space["need_all"]
            rows.append((ORANGE, _("The update itself fits"),
                         _("It needs about {need} and there are {free} free, so about {left} would be left: less "
                           "than the {margin} that Zypp Desk keeps free as room to spare.").format(
                             need=hs(need), free=hs(root["free"]), left=hs(max(0, root["free"] - need)),
                             margin=hs(space["margin"]))))
            rows.append((RED, _("The disk is nearly full"),
                         _("Free up space soon, for example the old snapshots: History says how to delete one.")
                         if space["snapshots"] else _("Free up space soon: other programs need room too.")))
        elif feasible:
            n = len(plan["parts"])
            text = _("Each part is downloaded completely before it is installed, so if a download fails nothing of "
                     "that part is installed, and the system stays as the previous part left it. Then a normal "
                     "update finishes what is left.")
            if space["snapshots"]:
                text += " " + _("Each part makes its own pair of snapshots.")
            if plan.get("moved"):
                text += " " + moved_text(plan["moved"])
            rows.append((GREEN, ngettext("It can be done in {n} part", "It can be done in {n} parts", n).format(n=n),
                         text))
        else:
            reason = plan.get("reason")
            if reason == "none":
                text = _("Its changes cannot be split into parts.")
            elif reason == "many":
                text = _("It would need more than {n} parts.").format(n=heaps.MAX_PARTS)
            elif reason == "rounds":
                text = _("zypper kept finding problems in the parts, so Zypp Desk could not find parts that work.")
            else:
                text = _("Even split into parts, at least {short} more free space is needed, counting the {margin} "
                         "that Zypp Desk keeps free as room to spare.").format(
                    short=hs(plan.get("short") or space["short"]), margin=hs(space["margin"]))
            if space["snapshots"]:
                text += " " + _("Free up space first, for example the old snapshots: History says how to delete one.")
            elif not steps.get("free"):
                text += " " + _("Free up space first.")
            rows.append((RED, _("Even in parts there is not enough room"), text))
        extra = [_space_box(_("There is little room on the system disk"), root,
                            space["need_all"] if space["same"] else space["growth"], caption, rows),
                 change_summary(res)] + then
        cmds = []
        if feasible:
            cmds.append((_("Yes, update in parts:"), [
                st.display() for st in retired.hold([_copy(st) for st in steps["parts"]], hold, stale=stale)] + after))
        if tight:
            cmds.append((_("Update everything anyway:"), now + after))
        if steps.get("free"):
            card, free_btn = free_card(space["free"], _("After that it should fit all at once. The update is "
                                                         "simulated again and you are asked again.")
                                       if space["fits_after_free"] else
                                       _("Then the update is simulated again and you are asked again."))
            extra.append(card)
            cmds.append((_("First, free up space:"), [st.display() for st in steps["free"]]))
        buttons = [("no", _("Not yet"), False)]
        if feasible:
            if big or fresh:
                extra.append(wait_reasons(res, facts, big, tip=False))
                if can_remind():
                    buttons.append(("remind", _("Remind me tomorrow"), False))
            buttons.append(("parts", _("Yes, update in parts"), True))
            title = _("Update in parts?")
        else:
            # nothing to say yes to: what can be done is freeing space, or updating anyway
            if space["snapshots"]:
                buttons.append(("history", _("Open History"), False))
            if tight:
                buttons.append(("now", _("Update everything anyway"), False))
            title = (_("Very little room on the disk: update anyway?") if tight else
                     _("There is not enough room for this update"))
        dlg = question.Question(parent, title, icon_name="drive-harddisk|computer", extra=extra,
                                commands_=cmds or None, buttons=buttons, width=740, help_topic="update",
                                password=feasible or tight or bool(steps.get("free")))
    elif big or fresh:
        kind = "G"
        dl_min, _total = minutes(res)
        items = change_items(res) + [download_item(res, ngettext(
            "About {n} minute at {speed} Mbit/s.", "About {n} minutes at {speed} Mbit/s.", dl_min).format(
            n=dl_min, speed=ASSUMED_MBIT))]
        items += then
        downloaded = download < diskspace.MiB
        # always a plain way out that changes nothing, and Enter takes it
        if downloaded:
            cmds = now + after
            buttons = [("no", _("Not yet"), False), ("remind", _("Remind me tomorrow"), False),
                       ("now", _("Update everything now"), True)]
        else:
            cmds = [(_("Only download the update:"), [steps["download"].display()]),
                    (_("Update everything now:"), now + after)]
            buttons = [("no", _("Not yet"), False), ("remind", _("Remind me tomorrow"), False),
                       ("download", _("Only download the update"), False), ("now", _("Update everything now"), True)]
        if not can_remind():
            buttons = [b for b in buttons if b[0] != "remind"]
        title = (_("A big update: shall we do it now?") if big else _("A brand-new Slowroll: update now?")
                 if (facts.get("system") or distro.kind()) == distro.SLOWROLL else
                 _("A brand-new Tumbleweed: update now?"))
        dlg = question.Question(parent, title, items=items, extra=[wait_reasons(res, facts, big, tip=not downloaded)],
                                commands_=cmds, buttons=buttons, width=760, help_topic="update")
    else:
        kind = "D"
        means = [_("it will take a few minutes and you can keep working."), restart_text(res)]
        if facts.get("snapshots"):
            means.append(_("If something goes wrong, the snapshot from before lets you go back."))
        warning = _("Do not turn the computer off while it updates.")
        if (facts.get("power") or (None,))[0] == "battery":
            warning += " " + _("It is on battery: plug in the charger first.")
        dlg = question.Question(parent, _("Update the whole system now?"),
                                items=change_items(res, short=True) + [download_item(res)] + then,
                                means=" ".join(means), warning=warning, commands_=now + after,
                                buttons=[("no", _("Not yet"), False), ("now", _("Yes, update everything"), True)],
                                width=680, help_topic="update")
    if free_btn is not None:
        free_btn.clicked.connect(lambda: dlg.press("free"))
    dlg.kind = kind
    return dlg


def routine_question(parent, info, usual, parts, cleaning, system=None):
    """Before the routine, when the disk is clearly too full for a big update downloaded at once (there is no
    simulation, so the threshold is a conservative guess and the question says so). info: diskspace.
    routine_space(); usual: the steps as saved; parts: the commands that run first when it goes in parts (the
    refresh and the simulation); cleaning: free_steps(). exec() gives 'parts', 'usual', 'free', 'no' or None."""
    root = info["root"]
    hs = human_size
    caption = _("Used {used} · free {free}").format(used=hs(root["used"]), free=hs(root["free"]))
    if not info["same"]:
        caption += "\n" + _("The downloads go to {folder}, on another disk: {free} free there.").format(
            folder=info["cache"]["mount"], free=hs(info["cache"]["free"]))
    system = distro.kind() if system is None else system
    if system == distro.LEAP:
        size_text = _("Without a simulation it is not known how big this update is, but a big update can need "
                      "{size} or more at once, and there are {free} free.")
    elif system == distro.SLOWROLL:
        size_text = _("Without a simulation it is not known how big this update is, but a big Slowroll update can "
                      "need {size} or more at once, and there are {free} free.")
    else:
        size_text = _("Without a simulation it is not known how big this update is, but a big Tumbleweed update can "
                      "need {size} or more at once, and there are {free} free.")
    rows = [(ORANGE, _("The whole update is downloaded first"),
             size_text.format(size=hs(info["threshold"]), free=hs(info["free_now"]))),
            (GREEN, _("This time it can go in parts"),
             _("First the repositories are refreshed. Then the update is simulated and split into parts that fit, "
               "and you are asked before anything is installed."))]
    tip = _("To know exactly how much room it needs, simulate it first with “Simulate the update…”.")
    extra = [_space_box(_("There is little room on the system disk"), root, 0, caption, rows, tip)]
    cmds = [(_("Yes, update in parts:"), list(parts)), (_("All at once:"), [st.display() for st in usual])]
    free_btn = None
    if cleaning:
        card, free_btn = free_card(info["free"], _("Then the free space is checked again, and the update runs."))
        extra.append(card)
        cmds.append((_("First, free up space:"), [st.display() for st in cleaning]))
    dlg = question.Question(parent, _("Little room on the disk: update in parts?"),
                            icon_name="drive-harddisk|computer", extra=extra, commands_=cmds,
                            buttons=[("no", _("Not yet"), False), ("usual", _("Update all at once"), False),
                                     ("parts", _("Yes, update in parts"), True)], width=740, help_topic="update")
    if free_btn is not None:
        free_btn.clicked.connect(lambda: dlg.press("free"))
    return dlg


# ------------------------------------------------------------------ a new Leap version
def move_facts(found, settings=None):
    """What the question about moving to a new Leap needs (in a thread: files, rpm, statvfs): dict(fixed
    (distro.repos_fixed_to: repositories that would stay on the old version), missing (distro.repos_missing_in:
    repositories that do not exist for the new version, and that the move disables first), helper (the installed helper's
    version), power (power_state()), snapshots (snapper takes one before), keep (retired.installed_risk: programs of
    yours that openSUSE has retired by name, looked at again with the lists of the new version))."""
    facts = dict(fixed=[], missing=[], helper=None, power=(None, None), snapshots=False, keep=[])
    for key, fn in (("fixed", lambda: distro.repos_fixed_to(found["current"])),
                    ("missing", lambda: distro.repos_missing_in(found["version"])), ("helper", helper_version),
                    ("power", power_state), ("snapshots", diskspace.snapshots_in_use),
                    ("keep", lambda: retired.installed_risk(settings))):
        try:
            facts[key] = fn()
        except Exception:  # the question still comes, without that line
            pass
    return facts


def move_question(parent, found, facts):
    """"Move to Leap 16.1?": what it is, a copy of your files first, how it is done (zypper --releasever), and the
    repositories whose address does not follow the version. found: distro.check_new_leap(); facts: move_facts().
    exec() gives 'move' or 'no' (Enter) or None. The yes button stays disabled while the installed helper does not
    let zypper run with --releasever (distro.helper_takes_releasever)."""
    new, old = found["version"], found["current"]
    missing = facts.get("missing") or []
    steps = distro.move_steps(new, [alias for alias, _name, _url in missing])
    items = [
        question.item("distributor-logo-opensuse|system-software-update",
                      _("openSUSE Leap {version}, a new version of Leap").format(version=new),
                      _("New versions of the programs, of the kernel and of the desktop. Almost every package is "
                        "replaced, so it is a big update: it takes a while, and the computer must be restarted at "
                        "the end.")),
        question.item("document-save|drive-harddisk",
                      _("Make a copy of your files first"),
                      _("If something goes wrong halfway, the system can be left half updated. Copy your documents "
                        "to another disk before you start.")
                      + (" " + _("A snapshot of the system is also taken before, and you can go back to it from "
                                 "History.") if facts.get("snapshots") else "")),
        question.item("utilities-terminal|system-run",
                      _("How it is done"),
                      _("First zypper reads the repositories of Leap {new} (refresh with --releasever={new}); then "
                        "it moves every package to them (dup with --releasever={new}). It downloads everything "
                        "before it installs anything. Your Leap {old} does not change until then.").format(
                          new=new, old=old)),
    ]
    items.append(question.item(
        "object-locked|security-high", _("Your own programs stay"),
        (ngettext("{names} did not come from openSUSE, which has retired a package of the same name: zypper would take it "
                  "away.", "{names} did not come from openSUSE, which has retired packages of the same names: zypper would "
                  "take them away.", len(facts["keep"])).format(names=join_list([x[0] for x in facts["keep"]])) + " "
         if facts.get("keep") else "")
        + _("What did not come from openSUSE is locked during the move, when only its name would take it away.")))
    fixed = facts.get("fixed") or []
    if fixed:
        names = [f"{name} ({url})" for _alias, name, url in fixed]
        items.append(question.item(
            "dialog-warning",
            ngettext("{n} repository has {old} written in its address", "{n} repositories have {old} written in "
                     "their address", len(fixed)).format(n=_n(len(fixed)), old=old),
            ngettext("zypper only changes $releasever in an address, so it would stay on Leap {old}. Change its "
                     "address to use $releasever, or disable it, before you move.",
                     "zypper only changes $releasever in an address, so they would stay on Leap {old}. Change "
                     "their addresses to use $releasever, or disable them, before you move.", len(fixed)).format(
                old=old), more=names))
    if missing:
        items.append(question.item(
            "dialog-warning",
            ngettext("{n} repository does not exist for Leap {new}", "{n} repositories do not exist for Leap {new}",
                     len(missing)).format(n=_n(len(missing)), new=new),
            ngettext("With it enabled, zypper would stop before changing anything, so the move disables it first "
                     "(the first command below). What it gave may be in the other repositories of Leap {new}, or "
                     "come later: look at Sources afterwards.",
                     "With them enabled, zypper would stop before changing anything, so the move disables them first "
                     "(the first command below). What they gave may be in the other repositories of Leap {new}, or "
                     "come later: look at Sources afterwards.", len(missing)).format(new=new),
            more=[f"{name} ({url})" for _alias, name, url in missing]))
    if not fixed and not missing:
        items.append(question.item(
            "dialog-ok|checkbox", _("Your repositories follow the version"),
            _("Their addresses use $releasever (or no version at all), so zypper moves them to Leap {new} "
              "too.").format(new=new)))
    extra = []
    if found.get("major"):
        extra.append(question.box("warn", _("From Leap {old} to Leap {new} a lot changes. Read openSUSE's release "
                                            "notes first. openSUSE also has its own tool for this move, "
                                            "opensuse-migration-tool.").format(old=old, new=new)))
    ready = distro.helper_takes_releasever(facts.get("helper"))
    if not ready:
        extra.append(question.box("info", _("Zypp Desk cannot do the move yet: the part of Zypp Desk that runs as "
                                            "administrator (version {version}) does not let zypper use "
                                            "--releasever. Update Zypp Desk, or run these two commands as "
                                            "administrator in a terminal.").format(
            version=facts.get("helper") or "?")))
    warning = _("Do not turn the computer off while it updates.")
    if (facts.get("power") or (None,))[0] == "battery":
        warning += " " + _("It is on battery: plug in the charger first.")
    cmds = [st.display() for st in steps]
    yes_tip = (_("Moves this computer to Leap {version} now, with the administrator password:").format(version=new)
               + "\n" + "\n".join(cmds)) if ready else _("Not yet possible: look at the blue note above.")
    dlg = question.Question(parent, _("Move to Leap {version}?").format(version=new),
                            icon_name="distributor-logo-opensuse|system-software-update", items=items, extra=extra,
                            warning=warning, commands_=cmds,
                            buttons=[("no", _("Not now"), False),
                                     ("move", _("Yes, move to Leap {version}").format(version=new), True, yes_tip)],
                            width=720, help_topic="update", password=ready)
    dlg.buttons["move"].setEnabled(ready)
    return dlg


# ------------------------------------------------------------------ what the buttons under the list act on
# a longer name makes the label too long (about 30 characters in English): the label says "the ticked one"
LIST_WAIT_MS = 8000  # pressed while the list loads: how long its window waits for the Flatpak apps and the web
NAME_MAX = 18


def look_answer(before, rows, unknown=(), problem=False):
    """What "Look for new updates" has found, in words. before: the keys (look_key) of the rows there were; rows: the
    ones there are now; unknown: the kinds of rows that had not answered then, so nobody can say what is new of them;
    problem: some part could not be looked at (the page says which), and "nothing new" would not be true."""
    new = [r for r in rows if r["kind"] not in unknown and look_key(r) not in before]
    if new:
        return ngettext("{n} new update: {names}.", "{n} new updates: {names}.", len(new)).format(
            n=_n(len(new)), names=names_text(new))
    if any(r["kind"] in unknown for r in rows):
        return ngettext("{n} update waiting.", "{n} updates waiting.", len(rows)).format(n=_n(len(rows)))
    return "" if problem else _("Nothing new.")


def look_key(row):
    """One update waiting: the row and its new version (a newer one of the same package is something new)."""
    return row_key(row), row.get("version") or ""


def names_text(rows, limit=4):
    """'digikam, showfoto and kdenlive', or 'digikam, showfoto, kdenlive, gimp and 3 more'."""
    names = [r["name"] for r in rows]
    if len(names) <= limit:
        return join_list(names)
    rest = len(names) - limit
    return ngettext("{names} and {n} more", "{names} and {n} more", rest).format(names=", ".join(names[:limit]),
                                                                                n=_n(rest))


class UpdateDelegate(QStyledItemDelegate):
    """A row of the list: tick, icon, name in bold, 'old → new' below, where it comes from on the right.
    Group titles are small grey capitals."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def sizeHint(self, option, index):
        row = index.data(ROW_ROLE)
        return QSize(200, 30 if row and row.get("header") else ROW_HEIGHT)

    @staticmethod
    def check_rect(r):
        return QRect(r.left() + 10, r.center().y() - 8, 16, 16)

    def paint(self, p, option, index):
        row = index.data(ROW_ROLE)
        if not row:
            return super().paint(p, option, index)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(4, 2, -4, -2)
        pal = option.palette
        if row.get("header"):
            f = QFont(option.font)
            f.setPointSizeF(option.font.pointSizeF() * 0.85)
            f.setBold(True)
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
            p.setFont(f)
            p.setPen(title_grey(pal))
            p.drawText(r.adjusted(8, 0, 0, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, row["header"])
            p.restore()
            return
        if option.state & QStyle.StateFlag.State_Selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(row_selected())
            p.drawRoundedRect(r, 10, 10)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(row_hover())
            p.drawRoundedRect(r, 10, 10)
        x = r.left()
        if not row.get("error"):
            cr = QRectF(self.check_rect(r))
            if is_checked(index.data(Qt.ItemDataRole.CheckStateRole)):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(ICON_GREEN))
                p.drawRoundedRect(cr, 4, 4)
                pen = QPen(QColor("white"), 2)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                p.drawPolyline([QPointF(cr.left() + 4, cr.center().y()), QPointF(cr.left() + 7, cr.bottom() - 4),
                                QPointF(cr.right() - 3.5, cr.top() + 4.5)])
            else:
                p.setPen(QPen(pal.placeholderText().color(), 1.4))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(cr.adjusted(0.7, 0.7, -0.7, -0.7), 4, 4)
        self.page.row_icon(row).paint(p, QRect(x + 36, r.center().y() - 16, 32, 32))
        tx = x + 78
        # the pill on the right
        small = QFont(option.font)
        small.setPointSizeF(option.font.pointSizeF() * 0.85)
        sfm = QFontMetrics(small)
        pill = row["where"] if not row.get("error") else self.page.why_not(row)
        pill = sfm.elidedText(pill, Qt.TextElideMode.ElideMiddle, 230)
        pw = sfm.horizontalAdvance(pill) + 18
        # where it comes from, in the colours of every page (sources_data.origin_color); firmware has its own
        color = ink(GREY if row.get("error") else row.get("color") or (
            FIRMWARE_COLOR if row["kind"] == "firmware" else sources_data.origin_color(row["kind"])))
        # what is prepared for it, under the pill, as Programs shows it ("● Prepared: to be updated")
        state = "" if row.get("error") else self.page.prepared_state(row)
        sw = min(sfm.horizontalAdvance("● " + state) + 2, int(r.width() * 0.4)) if state else 0
        if state:
            pr = QRect(r.right() - 8 - pw, r.top() + 5, pw, 20)
            p.setFont(small)
            p.setPen(QColor(BLUE))
            sr = QRect(r.right() - 8 - sw, r.bottom() - 4 - sfm.height(), sw, sfm.height())
            p.drawText(sr, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                       sfm.elidedText("● " + state, Qt.TextElideMode.ElideRight, sw))
        else:
            pr = QRect(r.right() - 8 - pw, r.center().y() - 11, pw, 22)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pill_fill(color))
        p.drawRoundedRect(pr, pr.height() // 2, pr.height() // 2)
        p.setPen(QColor(color))
        p.setFont(small)
        p.drawText(pr, Qt.AlignmentFlag.AlignCenter, pill)
        # name and versions
        room = pr.left() - tx - 10
        low = min(pr.left(), r.right() - 8 - sw) - tx - 10 if state else room  # the versions, left of the state
        bold = QFont(option.font)
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(pal.text().color())
        p.drawText(QRect(tx, r.top() + 6, room, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(bold).elidedText(row["name"], Qt.TextElideMode.ElideRight, room))
        # the versions in the normal letters, as the line under the name of the other lists
        p.setFont(option.font)
        p.setPen(pal.placeholderText().color())
        p.drawText(QRect(tx, r.top() + 26, low, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   option.fontMetrics.elidedText(row["version"], Qt.TextElideMode.ElideRight, low))
        p.restore()

    def editorEvent(self, event, model, option, index):
        row = index.data(ROW_ROLE)
        if not row or row.get("header") or row.get("error"):
            return False
        toggle = False
        # only the left button ticks: the right one opens the row's menu (UpdatesPage.row_menu)
        if event.type() == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton \
                and self.check_rect(option.rect.adjusted(4, 2, -4, -2)).adjusted(-4, -4, 4, 4) \
                .contains(event.position().toPoint()):
            toggle = True
        elif event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Select):
            toggle = True
        if toggle:
            on = is_checked(index.data(Qt.ItemDataRole.CheckStateRole))
            if event.type() == QEvent.Type.MouseButtonRelease and self.page.tick_to_here(
                    index.row(), not on, bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
                return True
            model.setData(index, Qt.CheckState.Unchecked if on else Qt.CheckState.Checked,
                          Qt.ItemDataRole.CheckStateRole)
            return True
        return False

class NoteBand(QFrame):
    """A note in a thin coloured frame: an icon, the text and a button, at its right; under the text, at the right,
    when the frame is narrow (a narrow window), so that the text keeps enough room to read."""

    NARROW = 620  # below this width the button goes under the text

    def __init__(self, ic, btn, color, parent=None):
        super().__init__(parent)
        self.setObjectName("noteband")
        color = as_icon(color)
        c = QColor(color)
        self.setStyleSheet(f"QFrame#noteband {{ border: 1px solid {color}; border-radius: 6px; "
                           f"background: rgba({c.red()}, {c.green()}, {c.blue()}, 0.08); }}")
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(10, 7, 10, 7)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(6)
        pic = QLabel(self)
        pic.setPixmap(ic.pixmap(16, 16))
        self.grid.addWidget(pic, 0, 0, Qt.AlignmentFlag.AlignTop)
        self.text = QLabel("", self)
        self.text.setWordWrap(True)
        self.text.setTextFormat(Qt.TextFormat.PlainText)
        self.grid.addWidget(self.text, 0, 1)
        self.grid.setColumnStretch(1, 1)
        self.btn = btn
        self._narrow = None
        self._place(False)

    def _place(self, narrow):
        if narrow == self._narrow:
            return
        self._narrow = narrow
        self.grid.removeWidget(self.btn)
        if narrow:
            self.grid.addWidget(self.btn, 1, 1, Qt.AlignmentFlag.AlignRight)
        else:
            self.grid.addWidget(self.btn, 0, 2, Qt.AlignmentFlag.AlignVCenter)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._place(ev.size().width() < self.NARROW)


class AllTicksBox(QCheckBox):
    """Over the list of updates, in the column of the rows' boxes: "All (3 of 4 ticked)". A click ticks every
    row, or none when they all are; a dash when only some are. It draws the rows' own green box, not the style's
    check box, and takes the whole line to be clicked. The page sets its state and text (_update_tick_buttons)."""

    # UpdateDelegate: a row is drawn 4 px in from the edge of the list, and its box 10 px further in
    BOX_X = 14

    def __init__(self, list_widget, parent=None):
        super().__init__(parent)
        self.list = list_widget
        self.setTristate(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def focusInEvent(self, ev):
        super().focusInEvent(ev)
        QTimer.singleShot(0, self, self._only_my_frame)

    def _only_my_frame(self):
        """Breeze draws its own frame where a check box of its own would be: this one draws it around its box."""
        for f in self.window().findChildren(QFocusFrame):
            if f.widget() is self:
                f.hide()

    def nextCheckState(self):
        # a click goes to every row, or to none when they all are ticked: never to "some"
        self.setCheckState(Qt.CheckState.Unchecked if self.checkState() == Qt.CheckState.Checked
                           else Qt.CheckState.Checked)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def _box_x(self):
        """The column of the rows' boxes, wherever the list sits next to this line."""
        vp = self.list.viewport()
        return self.mapFromGlobal(vp.mapToGlobal(QPoint(0, 0))).x() + self.BOX_X

    def sizeHint(self):
        fm = self.fontMetrics()
        return QSize(self.BOX_X + 26 + fm.horizontalAdvance(self.text()) + 8, max(30, fm.height() + 12))

    def minimumSizeHint(self):
        # a narrow card cuts the text ("All (3 of…"), never the box
        return QSize(self.BOX_X + 26 + self.fontMetrics().horizontalAdvance("…") + 8, self.sizeHint().height())

    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        pal = self.palette()
        if self.isEnabled() and self.underMouse():  # as a row of the list under the mouse
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(row_hover())
            p.drawRoundedRect(QRectF(self.rect()).adjusted(self._box_x() - 10, 1, -4, -2), 8, 8)
        x = self._box_x()
        box = QRect(x, self.height() // 2 - 8, 16, 16)
        state = self.checkState()
        if not self.isEnabled():
            p.setOpacity(0.45)
        paint_check(p, box, state == Qt.CheckState.Checked, pal, some=state == Qt.CheckState.PartiallyChecked)
        if self.hasFocus():  # the keyboard is here (Space ticks or unticks them all)
            p.setPen(QPen(pal.highlight().color(), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(box).adjusted(-3, -3, 3, 3), 6, 6)
        fm = self.fontMetrics()
        text_rect = QRect(x + 26, 0, max(0, self.width() - x - 26), self.height())
        p.setPen(pal.text().color())
        p.drawText(text_rect, int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                   fm.elidedText(self.text(), Qt.TextElideMode.ElideRight, text_rect.width()))
        p.setOpacity(1.0)
        # a thin line under it, as under the title of a list
        p.setPen(QPen(QColor(127, 140, 141, 60), 1))
        p.drawLine(0, self.height() - 1, self.width(), self.height() - 1)
        p.end()


class _RowMenu(QObject):
    """The right button on a row of the list, and the Menu key or Shift+F10 on the current row: the row's menu
    (UpdatesPage.row_menu)."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def eventFilter(self, obj, ev):
        t = ev.type()
        lst = self.page.up_list
        if t == QEvent.Type.ContextMenu:
            if obj is lst.viewport() and ev.reason() == ev.Reason.Mouse:
                self.page.row_menu(lst.itemAt(ev.pos()), ev.pos())
            else:  # from the keyboard: on the current row
                self.page.row_menu()
            return True
        if t == QEvent.Type.KeyPress and obj is lst and ev.key() in (Qt.Key.Key_Home, Qt.Key.Key_End) \
                and not ev.modifiers() & ~Qt.KeyboardModifier.KeypadModifier:
            it = first_last(lst, ev.key() == Qt.Key.Key_End)  # (Qt's Home stops on the title of the group)
            if it is not None:
                lst.setCurrentItem(it)
                if ev.key() == Qt.Key.Key_Home:
                    lst.scrollToTop()
            return True
        if t == QEvent.Type.KeyPress and obj is lst and (
                ev.key() == Qt.Key.Key_Menu
                or (ev.key() == Qt.Key.Key_F10 and ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            self.page.row_menu()
            return True
        return False


class UpdatesPage(Page):
    key = "updates"
    title = _("Updates")
    icon_name = "system-software-update"
    # what the list found, each time it fills: {"total", "repo", "flatpak", "web", "firmware", "busy",
    # "pending" (parts still looking), "errors", "flatpak_ids", "run" (how many of them "Update everything" updates,
    # again when the ticks change it)}; the Home page shows the same numbers
    counted = Signal(object)

    _unlocking = False  # the lock put for an update that did not run is being taken away

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)

        # The routine does not show here while nothing runs: its steps are in Settings › The routine, and what runs is
        # in the band at the top of the window (workstrip), for any job and on every page.
        self.run_steps = []  # the steps of the run in progress (or the last one)
        self._job = None  # the updatejob.UpdateJob that runs
        self._running = self._cleaning = self._webbing = self._working_out = self._stopped_between = False
        self._holding = False  # the window is held between two runs (_hold_window)
        self._list_at = None  # where the list was before it is filled again
        self._run_web, self._job_ok, self._job_stopped, self._reboot_needed = [], True, False, False
        self._missed = []  # what the job was asked to update and could not (names): said at the end
        self._forget_went()
        self._open_when_ready = None  # what another page asked for ("Update everything…") while the list loads
        self.up_pending = set()  # the parts of the list that have not answered yet
        self._waiting_list = None  # the green button pressed while the list loads: its window opens in a moment
        self._ticks_moved = False  # something was ticked or unticked while the figures were worked out
        self._simulating = False  # from "Simulate…" until its result is there: the band and the page say it

        # ------------------------------------------------ the header: when the lists of the repositories are from, and
        # the button that asks them for what is new. Always in the same place, with something to update or without.
        self.looked_lbl = muted("", wrap=False)
        self.look_btn = button(_("Look for new updates"), "view-refresh", self.look_for_new)
        self.look_btn.setMinimumWidth(self.look_btn.sizeHint().width())  # "Looking…" does not move what is beside it
        self._asking = False  # the repositories are being asked
        self._progress = None  # asking.Progress, while "Look for new updates" looks: how many answered, since when
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(1000)
        self._progress_timer.timeout.connect(self._say_progress)
        self._look = None  # what there was when it was pressed (dict), until its answer is told
        self._look_said = ""  # its answer: it goes when anything runs or the page is opened again

        # ------------------------------------------------ Tumbleweed only: what the new version brings, how it goes:
        # a line under the list (tw_link), which the band's own reading fills
        self.tw_band = TumbleweedBand(ctx, self)
        self.tw_band.hide()
        self.tw_band.changed.connect(self._tw_words)

        # ------------------------------------------------ Leap only: a newer Leap is out (distro.check_new_leap)
        self.leap_band = QFrame(self)
        self.leap_band.setObjectName("leapband")
        g = QColor(GREEN)
        self.leap_band.setStyleSheet(f"QFrame#leapband {{ background: rgba({g.red()}, {g.green()}, {g.blue()}, 0.08); "
                                     f"border: 1px solid rgba({g.red()}, {g.green()}, {g.blue()}, 0.40); "
                                     "border-radius: 10px; }")
        lb = QHBoxLayout(self.leap_band)
        lb.setContentsMargins(14, 10, 14, 10)
        lb.setSpacing(12)
        pic = QLabel(self.leap_band)
        pic.setPixmap(icon("distributor-logo-opensuse", "system-software-update").pixmap(32, 32))
        lb.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        lt = QVBoxLayout()
        lt.setSpacing(2)
        self.leap_title = QLabel("", self.leap_band)
        self.leap_title.setTextFormat(Qt.TextFormat.PlainText)
        self.leap_title.setWordWrap(True)
        f = self.leap_title.font()
        f.setBold(True)
        self.leap_title.setFont(f)
        self.leap_text = muted("", self.leap_band)
        self.leap_text.setTextFormat(Qt.TextFormat.PlainText)
        lt.addWidget(self.leap_title)
        lt.addWidget(self.leap_text)
        lb.addLayout(lt, 1)
        # it asks first (move_question): not the green one
        self.leap_btn = button("", "system-software-update", self.ask_move_leap)
        lb.addWidget(self.leap_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.leap_band.hide()
        self._new_leap_found = None
        lay.addWidget(self.leap_band)

        # ------------------------------------------------ below: the list | the package card
        lc = Card(None, self)
        lc.lay.setContentsMargins(12, 10, 12, 10)
        lh = QHBoxLayout()
        # the title and its number, in line with the first line of buttons (they may go on to a second line)
        title = QWidget(self)
        th = QHBoxLayout(title)
        th.setContentsMargins(0, 0, 0, 0)
        th.addWidget(heading(_("What there is to update"), 1.05, self))
        self.up_count = QLabel("", self)
        self.up_count.setStyleSheet(f"background: {GREEN_FILL}; color: white; border-radius: 9px; padding: 1px 8px;"
                                    " font-weight: bold;")
        self.up_count.hide()
        th.addWidget(self.up_count)
        lh.addWidget(title, 0, Qt.AlignmentFlag.AlignTop)
        # (2.1) two buttons, and no more: the green one updates what is ticked, the other one simulates it. Both open
        # the same window, which says what will happen (pages/plan.py). Their words follow the ticks (_plan_labels).
        self.run_btn = button(_("Update everything…"), "system-software-update", lambda: self.open_plan(),
                              primary=True)
        self.sim_btn = button(_("Simulate the update…"), "media-playback-start",
                              lambda: self.open_plan(simulated=True))
        looks = QWidget(self)
        lf = FlowLayout(looks, spacing=6, right=True)
        lf.addWidget(self.sim_btn)
        lf.addWidget(self.run_btn)
        lh.addWidget(looks, 1)
        title.setMinimumHeight(self.run_btn.sizeHint().height())
        lc.lay.addLayout(lh)
        # what the green button does, in one sentence that follows the ticks
        self.say_plan = QLabel("", self)
        self.say_plan.setTextFormat(Qt.TextFormat.PlainText)
        self.say_plan.setWordWrap(True)
        lc.lay.addWidget(self.say_plan)
        # how the last update went, or why it could not start
        self.result_lbl = QLabel("", self)
        self.result_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.result_lbl.setWordWrap(True)
        self.result_lbl.hide()
        lc.lay.addWidget(self.result_lbl)
        # beside it when zypper refused the signing key of a repository: it only opens a window
        self.key_btn = button(_("Look at the key…"), "security-low", lambda: self.ctx.look_at_key(self._key_of), parent=self)
        self.key_btn.hide()
        self._key_of = ""
        lc.lay.addWidget(self.key_btn, 0, Qt.AlignmentFlag.AlignLeft)
        self.up_lbl = muted(_("Looking…"), self)
        lc.lay.addWidget(self.up_lbl)
        # the packages that stay at their versions because of locks Zypp Desk made to leave a problem as it was
        # (problemgroups.held_back_note): such a lock is easy to forget. Locks made by hand are not in it.
        self.held_btn = button(_("See them in Locks"), "object-locked", lambda: self.ctx.go("locks"))
        self.held_btn.setToolTip(_("Opens Locks, where each lock says why it is there and can be unlocked. Nothing "
                                   "changes."))
        self.held_band = NoteBand(icon("object-locked", "lock"), self.held_btn, ORANGE, self)
        self.held_text = self.held_band.text
        self.held_band.hide()
        lc.lay.addWidget(self.held_band)
        self.up_list = QListWidget(self)
        # tick or untick every row at once (updating only one package meant unticking every other row by hand):
        # one box over the list, in the column of the rows' boxes, as in a mail program
        self.all_box = AllTicksBox(self.up_list, self)
        self.all_box.setToolTip(_("Tick every row of the list, or untick them all when they all are. Nothing is "
                                  "prepared or run."))
        self.all_box.clicked.connect(lambda: self.set_all_ticked(self.all_box.checkState() == Qt.CheckState.Checked))
        self.all_box.hide()  # until there is something to tick
        lc.lay.addWidget(self.all_box)
        self.up_list.setFrameShape(QFrame.Shape.NoFrame)
        self.up_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)  # (the wheel jumped three rows)
        self.up_list.setItemDelegate(UpdateDelegate(self))
        self.up_list.setMouseTracking(True)
        self.up_list.setStyleSheet("QListWidget { background: transparent; }")
        # (2.0.1, huma M6) always room for a few rows, also with the terminal open: the page scrolls before the
        # list shrinks under them (it had one row left, or none in a narrow window)
        self.up_list.setMinimumHeight(LIST_MIN_ROWS * ROW_HEIGHT + 4)
        # (2.0.1, ratoli 20) the right button on a row: the buttons of its card, in a menu (contextmenu.py); the
        # Menu key and Shift+F10 open it on the current row
        self._row_menu_filter = _RowMenu(self)
        self.up_list.viewport().installEventFilter(self._row_menu_filter)
        self.up_list.installEventFilter(self._row_menu_filter)
        # the card is filled only when the selection stops moving: every row asks zypper and rpm several things,
        # and going through 95 rows (ticking them off) froze the whole computer
        self._row_timer = QTimer(self)
        self._row_timer.setSingleShot(True)
        self._row_timer.setInterval(300)
        self._row_timer.timeout.connect(lambda: self._show_row_now(self.up_list.currentItem()))
        self.up_list.currentItemChanged.connect(lambda cur, _p: self._row_timer.start())
        self.up_list.itemDoubleClicked.connect(self._up_double)
        self._ticked_last = None  # the row whose box was clicked last (tick_to_here)
        # the two buttons say what they act on, as the ticks change
        self.up_list.itemChanged.connect(lambda _it: self._ticks_changed())
        lc.lay.addWidget(self.up_list, 1)
        self.up_list.setAccessibleName(_("What there is to update"))
        self._list_focus = self.up_list.focusPolicy()
        self._look_focus = None  # where the keyboard waits while "Look for new updates" looks, if it was there
        self.setTabOrder(self.held_btn, self.all_box)  # "All" is over the list: before it with Tab too
        self.tw_link = QLabel("", self)
        self.tw_link.setTextFormat(Qt.TextFormat.RichText)
        self.tw_link.setWordWrap(True)
        self.tw_link.linkActivated.connect(lambda h: self.tw_band.open_bugs() if h == "bugs" else
                                           self.tw_band.open_brings())
        keyboard_link(self.tw_link, _("What the new Tumbleweed brings"))
        self.tw_link.hide()
        lc.lay.addWidget(self.tw_link)
        self._total = 0

        dc = Card(None, self)
        dc.lay.setContentsMargins(10, 12, 12, 10)
        self.updates = {}
        self.locked_names = set()
        self.details = PackageDetails(self, ctx, dc)
        self.details.compact = "more"  # updating is the ticks and the green button; the rest is in "More ▾"
        dc.lay.addWidget(self.details)
        split = RoomSplitter(Qt.Orientation.Horizontal, self)
        split.addWidget(lc)
        split.addWidget(dc)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([620, 440])
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)
        ctx.queue.changed.connect(self.details.refresh)
        ctx.queue.changed.connect(lambda: (self.up_list.viewport().update(), self._respeak()))  # "Prepared…"

        # ------------------------------------------------ the whole dup, in its own window
        self.dup_dialog = self._build_dup_dialog()

        self.steps = []  # the saved routine's
        self._system_shown = distro.kind()  # what the words and the dup window say now ('' until known)
        self.show_routine()
        ctx.runner.step_finished.connect(self._step_finished)
        ctx.runner.step_started.connect(self._forget_no)
        ctx.runner.step_started.connect(self._step_started)
        if hasattr(ctx.runner, "command_started"):
            ctx.runner.command_started.connect(lambda i: self._step_started(i, prepared=True))
        ctx.runner.finished.connect(self._any_run_finished)
        # which openSUSE: on another computer it is read over ssh, in a thread; then the words, the routine and,
        # on Leap, whether a newer Leap is out
        run_async(distro.current, on_done=self._distro_read)

    def header_actions(self):
        return [self.looked_lbl, self.look_btn]

    def focus_first(self):
        """Where the keyboard starts: with nothing to update, on the only thing there is to do (False: the first
        control of the page)."""
        if self.up_list.count() or self.look_btn.parentWidget() is None or not self.look_btn.isEnabled():
            return False
        self.look_btn.show()  # (just put in the header: Qt shows it a moment later, and until then it takes no focus)
        self.look_btn.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return True

    # ------------------------------------------------ the openSUSE (distro.py)
    def routine_text(self):
        """The routine as it runs: the saved one; on Leap the usual one is Leap's (routine.effective)."""
        return routine.effective(settings_mod.routine_here(self.ctx.settings))

    def _distro_read(self, info, err):
        if err or not info:
            return
        if distro.kind() != self._system_shown:
            self._apply_system()
        if distro.kind() == distro.LEAP:
            self._check_new_leap()

    def _apply_system(self):
        """The words and the dup window again for the openSUSE now known (another computer: read after the page
        was made)."""
        self._system_shown = distro.kind()
        t = flow_texts()
        self.dup_heading.setText(t["heading"])
        self.o_vendor.setToolTip(t["vendor_tip"])
        self.o_from_row.setVisible(self._system_shown != distro.LEAP)
        if not self.dup_dialog.isVisible():
            self._vendor_conf = self._read_vendor_conf()
            self.o_vendor.setChecked(self._vendor_conf or self._routine_has("vendor-change"))
            self.o_down.blockSignals(True)  # not saved: only what it starts with on this openSUSE
            self.o_down.setChecked(self.ctx.settings["dup_allow_downgrade"] and self._system_shown != distro.LEAP)
            self.o_down.blockSignals(False)
        self._last_sim = None
        self._show_dup_cmd()
        self.show_routine()

    def _check_new_leap(self):
        """Once per window (distro.check_new_leap keeps the answer some hours): is a newer Leap out?"""
        if getattr(self, "_leap_asked", False):
            return
        self._leap_asked = True
        run_async(distro.check_new_leap, on_done=self._new_leap)

    def _new_leap(self, found, err):
        """The band: "openSUSE Leap 16.1 is out", and "Move to 16.1…". Nothing when there is none, or the network
        did not answer."""
        if err or not found or distro.kind() != distro.LEAP:
            self._new_leap_found = None
            self.leap_band.hide()
            return
        self._new_leap_found = found
        new, old = found["version"], found["current"]
        self.leap_title.setText(_("openSUSE Leap {version} is out").format(version=new))
        text = _("You have Leap {old}. Moving to the new version is a big update: Zypp Desk explains it and asks "
                 "before anything changes.").format(old=old)
        if found.get("eol"):
            text = _("Leap {old} no longer gets updates.").format(old=old) + " " + text
        self.leap_text.setText(text)
        self.leap_btn.setText(_("Move to {version}…").format(version=new))
        self.leap_btn.setToolTip(_("Explains what moving to Leap {version} means and asks first. Nothing changes "
                                   "until you say yes.").format(version=new))
        self.leap_band.show()

    def ask_move_leap(self):
        """The band's button: what the move needs (in a thread), then move_question."""
        found = self._new_leap_found
        if not found:
            return
        if self.ctx.runner.busy or self._flow_busy():
            self._routine_say(_("Wait until the current command finishes."))
            return
        self.leap_btn.setEnabled(False)  # one question at a time
        run_async(move_facts, found, dict(self.ctx.settings), on_done=lambda facts, err: self._move_asked(found, facts or {}))

    def _move_asked(self, found, facts):
        self.leap_btn.setEnabled(True)
        dlg = move_question(self, found, facts)
        key = dlg.exec()
        dlg.deleteLater()
        if key != "move" or not distro.helper_takes_releasever(facts.get("helper")):
            self._routine_say(_("Nothing has been changed."))
            return
        if self.ctx.runner.busy:
            self._routine_say(_("Wait until the current command finishes."))
            return
        new = found["version"]
        self._routine_say("")
        # a dup too: what is yours stays when the new Leap has retired its name
        disabled = [alias for alias, _name, _url in facts.get("missing") or []]
        steps = distro.move_steps(new, disabled)
        steps = self._with_lock(steps, None, [x[0] for x in facts.get("keep") or []], steps[-1].args)
        self.ctx.run(steps, _("Move to Leap {version}").format(version=new),
                     on_done=lambda ok: self._moved(new, ok, disabled))

    def _moved(self, new, ok, disabled=()):
        if ok:
            self._routine_say(_("The move to Leap {version} finished. Restart the computer to start it.").format(
                version=new))
        else:
            text = _("The move to Leap {version} stopped: look at the terminal. If it stopped after the "
                     "first command, refresh the repositories before you update as usual.").format(version=new)
            if disabled:
                text += " " + ngettext(
                    "If you stay on the Leap you have, enable {names} again in Sources: the move had disabled it.",
                    "If you stay on the Leap you have, enable {names} again in Sources: the move had disabled them.",
                    len(disabled)).format(names=join_list(list(disabled)))
            self._routine_say(text)
        QTimer.singleShot(0, self._unlock_left if ok else lambda: self._unlock_kept(unneeded.held(self.ctx.settings)))
        distro.reset()  # /etc/os-release says the new version now
        self._leap_asked = False
        self._new_leap_found = None
        self.leap_band.hide()
        self._after_change()
        run_async(distro.current, on_done=self._distro_read)

    def show_routine(self):
        """The saved routine again (Settings changed it, or the openSUSE is known now). A run that goes on keeps its
        own steps."""
        try:
            self.steps = routine.parse(self.routine_text())
        except routine.RoutineError as e:
            self.steps = []
            self._routine_say(str(e))

    def _routine_say(self, text, problem=False, key=""):
        """How the update goes or went, or why it could not start, under the two buttons. problem: in orange. key: the
        repository whose signing key zypper refused (as zypper names it): "Look at the key…" goes with the words."""
        self.result_lbl.setStyleSheet(f"color: {ORANGE};" if problem else "")
        self.result_lbl.setText(text)
        self.result_lbl.setVisible(bool(text))
        self._key_of = key if text else ""
        self.key_btn.setToolTip(tip_text(_("Shows the key of {name} with its fingerprint, in Sources. Nothing is imported "
                                  "yet.").format(name=key) if key else ""))
        self.key_btn.setVisible(bool(self._key_of))

    def _forget_no(self, _i):
        """“Nothing has been changed” was the answer to a “Not yet”: it goes when anything runs, here or elsewhere. So
        does what "Look for new updates" found, or its answer when it is still to come."""
        if self.result_lbl.text() == _("Nothing has been changed."):
            self._routine_say("")
        if not self._asking:  # (with a password, asking them is what runs)
            self._forget_look()

    def _clean_wanted(self):
        return bool(self.ctx.settings.get("clean_unneeded", True))

    # ------------------------------------------------ the two buttons: what they do with what is ticked
    def _ticks_changed(self):
        """The box over the list and the words of the two buttons follow the ticks."""
        tickable = self._tick_rows()
        n, total = sum(1 for _r, on in tickable if on), len(tickable)
        self.all_box.setVisible(bool(total))  # nothing to tick: everything is up to date
        self.all_box.setCheckState(Qt.CheckState.Checked if total and n == total else
                                   Qt.CheckState.PartiallyChecked if n else Qt.CheckState.Unchecked)
        self.all_box.setText(ngettext("All ({n} of {total} ticked)", "All ({n} of {total} ticked)", total)
                             .format(n=_n(n), total=_n(total)))
        self.all_box.updateGeometry()
        self._ticks_moved = True
        self._plan_labels()

    def _plan_labels(self):
        """The words of the two buttons, and of the sentence under them that says what the green one does."""
        rows = self._tick_rows()
        on = [r for r, t in rows if t]
        n, total = len(on), len(rows)
        repo = [r for r in on if r["kind"] == "repo"]
        if n == total:
            run = _("Update everything ({n})…").format(n=_n(n)) if n else _("Update everything…")
            sim = _("Simulate the update…")
            say = _("It brings the whole computer up to date and, at the end, removes what nothing needs any more. "
                    "Before it changes anything, it tells you what will happen.") if self._clean_wanted() else \
                _("It brings the whole computer up to date. Before it changes anything, it tells you what will "
                  "happen.")
        elif n == 1 and len(on[0]["name"]) <= NAME_MAX:
            run = _("Update only {name}…").format(name=on[0]["name"])
            sim = _("Simulate the update of {name}…").format(name=on[0]["name"])
            # (how many stay is said in the window: here it is not known yet what it needs)
            say = _("It updates only {name} and what it needs. The rest stays as it is.").format(name=on[0]["name"])
        elif n:
            run = ngettext("Update only the ticked one…", "Update only the {n} ticked…", n).format(n=_n(n))
            sim = ngettext("Simulate the update of the ticked one…", "Simulate the update of the {n} ticked…",
                           n).format(n=_n(n))
            say = _("It updates only what is ticked and what it needs. The rest stays as it is.")
        else:
            run, sim, say = _("Update everything…"), _("Simulate the update…"), _("Tick what you want to update.")
        # (while the repositories are asked, zypper is taken: nothing else can start)
        busy = self.ctx.runner.busy or self._running or self._flow_busy() or self._asking or self._simulating
        self.look_btn.setText(_("Looking…") if self._look is not None else _("Look for new updates"))
        self.look_btn.setEnabled(self._look is None and not busy and not self._working_out)
        if self._running or self._cleaning or self._webbing:
            say = _("Updating. The steps are at the top; “Stop now”, at the bottom, stops it safely.")
        elif self._simulating:
            say = _("Simulating: nothing is changed. The result opens in a window.")
        elif self._working_out:
            say = _("Looking at what will happen…")
        show = bool(total) and not (self._running or self._cleaning or self._webbing)
        if not show or busy:
            self._park_focus(self.run_btn, self.sim_btn)
        for b, text, can in ((self.run_btn, run, n > 0), (self.sim_btn, sim, bool(repo))):
            b.setText(text)
            b.setVisible(show)
            b.setEnabled(can and not busy)
        self.say_plan.setText(say if total or self._running else "")
        self.say_plan.setVisible(bool(self.say_plan.text()))
        self.run_btn.setToolTip(_("Opens a window that says what will happen, step by step, and asks you. Nothing "
                                  "changes until you say yes."))
        self.sim_btn.setToolTip(
            _("zypper works out exactly what this update would do (with the administrator password), and a window "
              "shows it. Nothing changes.") if repo or not n else
            _("Flatpak apps, firmware and programs from the web cannot be simulated: only the packages of the "
              "repositories can."))

    def make_job(self, everything=False):
        """The updatejob.UpdateJob for what is ticked (everything: for every row)."""
        rows = [r for r, _on in self._tick_rows()]
        ticked = rows if everything else [r for r, on in self._tick_rows() if on]

        def extra(which):
            from ..txqueue import TxQueue
            q = TxQueue(getattr(self.ctx.queue, "settings", None) or self.ctx.settings)
            with q.batch():
                for a in self._ticked_actions(which):
                    q.add(a)
            return q.steps()
        return updatejob.make(self.steps, rows, ticked, self.routine_kinds(), self._clean_wanted(), extra)

    def update_everything(self):
        """"Update everything…" from another page, the tray icon or the command line: every row is ticked and the
        window that says what will happen opens, once the list has loaded."""
        if not self.loaded or getattr(self, "up_pending", None):
            self._open_when_ready = self.update_everything
            return
        self.set_all_ticked(True)
        self.open_plan()

    def simulate_everything(self):
        """"Simulate the update…" from another page: as update_everything, but zypper only simulates it."""
        if not self.loaded or getattr(self, "up_pending", None):
            self._open_when_ready = self.simulate_everything
            return
        self.set_all_ticked(True)
        self.open_plan(simulated=True)

    def update_only(self, names, parent=None):
        """"Update X…" on the card of a program: the window for these packages alone (the ticks stay as they are).
        parent: over which window."""
        if self._cannot_start(parent):
            return
        self.show_routine()
        rows = [dict(kind="repo", name=n) for n in names]
        job = updatejob.UpdateJob(rows, len(self._tick_rows()), list(names), updatejob.named_steps(self.steps, names),
                                  [], [], self._clean_wanted())
        job.whole = False
        job.listed = {r["name"] for r, _on in self._tick_rows() if r["kind"] == "repo"}
        self._ask_job(job, parent)

    def update_flatpak(self, app, title, installation, parent=None):
        """"Update X…" on the card of a Flatpak app, in Programs: the same window, for this app alone."""
        if self._cannot_start(parent):
            return
        from ..txqueue import TxQueue
        self.show_routine()
        row = dict(kind="flatpak", name=app, title=title, data=dict(installation=installation))
        q = TxQueue(getattr(self.ctx.queue, "settings", None) or self.ctx.settings)
        for a in self._ticked_actions([row]):
            q.add(a)
        job = updatejob.UpdateJob([row], len(self._tick_rows()), [], [], q.steps(), [], False)
        job.whole = False
        self._ask_job(job, parent)

    def _cannot_start(self, parent=None):
        """True when something runs or is being asked already: it says to wait (parent: the card of another page where
        the button is, which says it in a window)."""
        if self._working_out and not self.ctx.runner.busy:
            return True  # pressed twice: its window is on its way ("Looking at what will happen…")
        if self.ctx.runner.busy and parent is None and self.result_lbl.text() == _("Simulating…"):
            return True  # (and it says so)
        if self.ctx.runner.busy or self._flow_busy() or self._running or self._working_out or self._asking:
            if parent is not None:
                from . import donow
                donow.tell_wait(parent)
            else:
                self._routine_say(_("Wait until the current command finishes."))
            return True
        return False

    def open_plan(self, simulated=False, late=None, pick=None):
        """The window that says what the update of what is ticked will do: its steps, and how many packages it adds,
        updates and removes (pages/plan.py). "Yes" does exactly that. simulated: zypper simulates it first. late: the
        list is not whole yet, and it has been waited for (the window says what is missing). pick: in how many parts the
        window starts with (None: what is best for the disk)."""
        if self._cannot_start():
            return
        if self.up_pending and late is None:
            self._wait_for_list(simulated, pick)
            return
        self.show_routine()
        job = self.make_job()
        job.pick = pick
        job.late = [self._part_words()[k] for k in ("flatpak", "web", "firmware") if k in self.up_pending]
        if not job.rows:
            if not self._tick_rows():
                self._routine_say(_("Everything is up to date."))
            return
        self._routine_say("")
        if simulated:
            self._simulate(job)
            return
        self._ask_job(job)

    @staticmethod
    def _part_words():
        return {"flatpak": _("Flatpak apps"), "web": _("Programs from the web"), "firmware": _("Firmware")}

    def _wait_for_list(self, simulated, pick=None):
        """Pressed while the list still loads: "everything" is not known yet. Its window opens as soon as it is, or,
        when the web is slow to answer, after a moment, and then it says what is not in it."""
        self._waiting_list, self._waiting_pick = simulated, pick
        self._set_working_out(True)

        def go():
            if self._waiting_list is None:
                return
            if "repo" in self.up_pending:  # without the packages there is nothing to ask about
                QTimer.singleShot(LIST_WAIT_MS, go)
                return
            self._list_ready()
        QTimer.singleShot(LIST_WAIT_MS, go)

    def _list_ready(self):
        simulated, self._waiting_list = self._waiting_list, None
        self._set_working_out(False)
        self.open_plan(simulated, late=True, pick=self._waiting_pick)

    def _ask_job(self, job, parent=None):
        """The figures of the job (a second or two, in a process of their own), then the window."""
        if not job.zypper:  # only Flatpak apps, firmware or programs from the web: nothing for zypper to say
            self._show_plan(job, parent=parent)
            return
        self._set_working_out(True)
        self._ticks_moved, self._asked_here = False, self.isVisible()
        thinking = getattr(parent, "set_thinking", None)  # the card where it was pressed says it too
        if thinking:
            thinking(True, _("Looking at what will happen…"))

        def ready(found, err):
            if thinking:
                thinking(False)
            facts, job.room = found if found and not err else (None, None)
            self._plan_ready(job, facts, parent)
        self._job_async(self._figures_and_room, job, dict(self.ctx.settings), on_done=ready)

    @staticmethod
    def _figures_and_room(job, settings, sim=None):
        """(the figures, the room on the disk for them or None), in a thread. sim: zypper's own simulation, whose
        figures count. The job also gets what is yours and the update could take away (job.keep)."""
        kind, names, args = job.question()
        try:
            job.snapshots = diskspace.snapshots_in_use()
        except Exception:  # noqa: BLE001 - the window promises nothing
            job.snapshots = None
        try:  # first: the figures count what our own repository has now
            wanted = webkeep.wanted(settings)
        except Exception:  # noqa: BLE001 - next time
            wanted = None
        try:
            facts = forecast.figures(kind, names, args, settings, None, job.clean)
        except Exception:  # noqa: BLE001 - the window comes without them
            facts = None
        job.keep, job.let_go = retired.risk(facts, settings, args) if kind == "dup" else [], set()
        job.stale = unneeded.held(settings)
        if wanted is not None:
            job.keep_web(job.whole and wanted)
        job.lost = webkeep.lost_steps() if kind != "update" else []
        if sim is not None:
            facts = updatejob.from_simulation(sim, facts, job.keep)
        room = None
        if job.whole and job.names is None:
            try:
                room = diskspace.update_room(facts)
            except Exception:  # noqa: BLE001 - the window comes without it
                room = None
        return facts, room

    def _set_working_out(self, on):
        self._working_out = on
        self._plan_labels()

    def _plan_ready(self, job, facts, parent=None):
        self._set_working_out(False)
        if self.ctx.runner.busy:
            self._cannot_start(parent)  # (it says to wait)
            return
        if parent is None and self._asked_here and not self.isVisible():
            return  # you went to another page meanwhile: a window over what you do there is not for now
        if parent is None and self._ticks_moved:  # ticked or unticked meanwhile: the window is about what is ticked now
            self.open_plan(late=True, pick=job.pick)
            return
        job.facts = facts
        if facts and facts.get("stuck"):
            job.leave_out(facts["stuck"])
            if not job.rows:
                self._only_together(facts["stuck"], parent)
                return
        self._show_plan(job, parent=parent)

    def _only_together(self, names, parent=None):
        """Nothing of what was ticked can be updated on its own (its new version needs others that only the whole
        update changes): there is nothing to do with it alone, so the window says it, and the way that works."""
        what = names_text([dict(name=x) for x in names])
        self._dup_asking = True  # nothing else may start while the window is open
        try:
            key = question.ask_change(
                parent or self, ngettext("{names} cannot be updated on its own", "{names} cannot be updated on their own",
                                         len(names)).format(names=what),
                lead=ngettext("Its new version needs other packages to change at the same time, and that is only done "
                              "when everything is updated.",
                              "Their new versions need other packages to change at the same time, and that is only done "
                              "when everything is updated.", len(names)),
                icon_name="system-software-update", password=False,
                buttons=[("no", _("Not yet"), False, _("Nothing changes.")),
                         ("all", _("Update everything…"), True,
                          _("Opens a window that says what will happen, step by step, and asks you. Nothing changes "
                            "until you say yes."))])
        finally:
            self._dup_asking = False
        if parent is None:
            self._routine_say(_("Nothing has been changed."))
        if key == "all":
            self.update_everything()

    def _show_plan(self, job, simulated=False, parent=None):
        from . import plan
        self._dup_asking = True  # nothing else may start while the window is open
        try:
            dlg = plan.PlanDialog(parent or self, plan.update_plan(job, simulated), simulated)
            key, parts = dlg.exec(), dlg.pick
            if not dlg.keep:  # you said that what openSUSE has retired may go, also yours
                job.let_them_go()
            dlg.deleteLater()
        finally:
            self._dup_asking = False
        split = routine.split_for_parts(self.steps) if parts > 1 else None
        if key == "yes" and split is not None:
            self._routine_in_parts(split, job, parts, refreshed=simulated)
        elif key == "yes":
            self.run_job(job, refreshed=simulated)
        else:
            if parent is None:  # (asked on the card of a program: this page has nothing to say about it)
                self._routine_say(_("Nothing has been changed."))
            if simulated:  # it looked for what is new: the list may have more
                self.load_updates()
        self._plan_labels()

    # ------------------------------------------------ "Simulate…": zypper's own answer, in the same window
    def _simulate(self, job, seen=None):
        """zypper looks for what is new and simulates the update of the job, then the window shows it. seen: the
        problems already shown (a problem solved, and simulated again)."""
        sims = job.simulation()
        if not sims:
            return
        title = _("Simulation of the update of the whole computer") if job.names is None else \
            ngettext("Simulation of the update of the ticked one", "Simulation of the update of the {n} ticked",
                     len(job.names)).format(n=_n(len(job.names)))
        if seen is None:
            self._ticks_moved, job.asked = False, not asking.fresh()
        if seen is not None or not job.asked:
            sims = sims[-1:]  # it has just looked for what is new, or "Look for new updates" has: not once more
        strip, names = self._strip(), [st.phase for st in sims] + [pgettext("phase", "Prepare the result")]
        if strip is not None:
            strip.set_plan(names, title=title)  # its last box is Zypp Desk's own work, after zypper has ended
        self._simulating = True
        if self.ctx.run(sims, title, on_done=lambda ok: self._job_simulated(job, sims[-1], seen)):
            self._routine_say(_("Simulating…"))
            self._plan_labels()
        else:
            self._simulation_over()

    def _simulation_over(self):
        """Its result is here, or there will be none: the band goes, and the buttons come back."""
        if not self._simulating:
            return
        self._simulating = False
        strip = self._strip()
        if strip is not None:
            strip.clear_plan()
            if not self.ctx.runner.busy:
                strip.end()
        self._plan_labels()

    def _job_simulated(self, job, st, seen=None):
        why = why_not_simulated([st], stopped=getattr(self.ctx.runner, "stopped", False))
        if why:  # stopped, or no password: zypper's words were cut short, they are not a result
            self._simulation_over()
            self._routine_say(why)
            return
        res = parse_dry_run(st.output, source=flow_texts()["source"], code=st.code)
        if res["problems"]:  # (else when what stays is known: _simulation_ready)
            self._say_summary(res)
        items = self._solvable(res) if res["problems"] else []
        if res["problems"]:
            self._simulation_over()
        if items:
            found = dict(args=tuple(routine.dup_arguments(job.final())[0]), say=self._routine_say,
                         seen=set(seen or ()), end=lambda: None,
                         cancel=lambda: self._routine_say(_("Nothing has been changed.")))
            found["resimulate"] = lambda: self._simulate(job, found["seen"])
            QTimer.singleShot(0, lambda: self._resolve(items, job=found))
            return
        if res["problems"]:
            self._routine_say(problem_text(res), problem=True)
            return
        self._routine_say("")  # (the page says that it still simulates: the result is what the window shows)
        strip = self._strip()
        if strip is not None:
            strip.hold(_("Working out what will change…"), len(strip._plan or [0]) - 1)
        self._set_working_out(True)  # with the new lists: what is left over afterwards, the restart, and the disk
        self._job_async(self._figures_and_room, job, dict(self.ctx.settings), res,
                        on_done=lambda found, err: self._simulation_ready(job, res, found if not err else None))

    def _say_summary(self, res, held=()):
        """zypper's simulation in a few lines, in the terminal. held: the programs of yours that it would have taken away
        and that are kept (retired.py): zypper simulated without the lock."""
        view = getattr(getattr(self.ctx, "terminal", None), "view", None)
        if view is None:
            return
        left = retired.without(res, held)
        for line in summary_lines(left):
            view.note(line, "error" if res["problems"] and line.startswith(_("Problem: {text}").split("{")[0]) else "ok")
        if left is not res:
            gone = {x["name"] for x in res["groups"].get("to-remove") or []}
            view.note(retired.stays_text([n for n in held if n in gone]), "info")

    def _simulation_ready(self, job, res, found):
        self._simulation_over()
        self._set_working_out(False)
        self._say_summary(res, job.held)
        if self._ticks_moved:  # ticked or unticked while it simulated: the window is about what is ticked now
            now = self.make_job()
            if now.rows and now.names != job.names:
                self.ctx.terminal.view.note(_("What is ticked has changed meanwhile: it is simulated again."), "info")
                self.open_plan(simulated=True, late=True, pick=job.pick)
                return
            if now.rows:  # only what zypper does not simulate (a Flatpak app, a program from the web): its answer holds
                now.pick, now.late, now.asked, now.keep = job.pick, job.late, job.asked, job.keep
                job = now
        job.facts, job.room = found or (updatejob.from_simulation(res), None)
        self._show_plan(job, simulated=True)

    # ------------------------------------------------ the run
    def run_routine(self):
        """The whole routine now, without asking (the window has asked, or a question of its own comes)."""
        self.show_routine()
        self.run_job(self.make_job(everything=True))

    def run_job(self, job, refreshed=False):
        """Do what the window said. refreshed: zypper has just looked for what is new (the simulation), so it starts at
        the next step."""
        if self.ctx.runner.busy or self._flow_busy() or self._running:
            self._routine_say(_("Wait until the current command finishes."))
            return
        self._forget_went()
        # The usual routine downloads the whole update first ('dup -d'), so it all must fit at once: when the disk is
        # clearly too full, it asks (statvfs only, at once). Not when the window has just said how much room there is and
        # it was chosen there.
        if job.names is None and not (job.room and job.room["state"] != "over") \
                and routine.split_for_parts(self.steps) is not None:
            try:
                low = diskspace.routine_low()[0]
            except Exception:
                low = False
            if low:
                self._routine_asking = True
                self._routine_say(_("Looking at the free space…"))
                run_async(diskspace.routine_space,
                          on_done=lambda info, err: self._routine_space(job, info, err, refreshed))
                return
        self._start_job(job, refreshed)

    def _routine_space(self, job, info, err, refreshed=False):
        self._routine_asking = False
        self._routine_say("")
        if self.ctx.runner.busy:
            self._routine_say(_("Wait until the current command finishes."))
            return
        if err or not info or not info["low"]:
            self._start_job(job, refreshed)  # the check is a help: when it cannot tell, it runs as always
            return
        split = routine.split_for_parts(self.steps)
        args, _lic = routine.dup_arguments(split["dup"])
        first = [st.display() for st in split["pre"]] + [
            Step("zypper", ["--xmlout", "-n", *args, "--dry-run"], lang="C", capture=True).display()]
        cleaning = free_steps(info["free"])
        dlg = routine_question(self, info, job.steps + job.extra, first, cleaning, distro.kind())
        key = dlg.exec()
        dlg.deleteLater()
        if key == "usual":
            self._start_job(job, refreshed)
        elif key == "parts":
            self._routine_in_parts(split, job)
        elif key == "free":
            self.ctx.run(cleaning, _("Free up space"), on_done=lambda ok: self._routine_freed(cleaning, job))
        else:
            self._routine_say(_("Nothing has been changed."))

    def _job_words(self, job):
        """The job in words, for the band at the top, the terminal and the history."""
        if job is None or job.whole or job.names is None and not job.rows:
            return _("Updating the whole computer")
        n, more = len(job.rows), len(job.with_them)
        if more:  # ("Updating kate and 1 more")
            return ngettext("Updating {name} and {n} more", "Updating {name} and {n} more", more).format(
                name=updatejob.short_name(job.rows[0]["name"]), n=_n(more)) if n == 1 else \
                ngettext("Updating the {m} ticked and {n} more", "Updating the {m} ticked and {n} more", more).format(
                    m=_n(n), n=_n(more))
        if len(job.rows) == 1 and len(job.rows[0]["name"]) <= 24:
            return _("Updating {name}").format(name=job.rows[0]["name"])
        return ngettext("Updating the ticked one", "Updating the {n} ticked", len(job.rows)).format(n=_n(len(job.rows)))

    def _start_job(self, job, refreshed=False):
        steps = job.run_steps(refreshed, hold=False)
        # the servers tested before the first step that downloads (Settings › Downloads), when it downloads enough
        size = (job.facts or {}).get("download")
        if job.names is None or len(job.names) >= mirrors.QUEUE_NAMES or (size or 0) >= WORTH_TESTING:
            steps = mirrors.insert(steps, self.ctx.settings, None, _("before the update"))
        if job.names is None:  # what it has asked about, and you keep: it does not ask again
            retired.remember(self.ctx.settings, [n for n in retired.choice(job.facts, job.keep) if n not in job.let_go])
        gone = {x[0] for x in retired.going(job.facts, job.keep)}
        note = retired.beforehand(steps, [n for n in job.held if n in gone])
        if note:
            self.ctx.terminal.view.note(note, "info")
        self._start_steps(self._with_lock(steps, job), job, self._job_words(job))

    def _with_lock(self, steps, job, held=None, args=None, fresh=False):
        """The steps with the lock that keeps what is yours while the dup runs (retired.hold). job: the UpdateJob, or None
        for the dup window (held and args are its own)."""
        look = None
        if job is None or job.names is None:
            settings = dict(self.ctx.settings)
            args = job.question()[2] if job is not None else [a for a in args or () if a.startswith("-")]
            # On another computer that asks for the password every time, a step prepared when its turn comes would ask
            # once more in the middle of the update: there, only what the window said.
            if not host.is_remote() or getattr(self.ctx.runner, "_session_there", lambda: False)():
                def look():
                    rows = retired.look_again(settings, args, job.let_go if job is not None else ())
                    return rows, retired.locked_by_you(settings, job.held if job is not None else held or [])
        return retired.hold(steps, job.held if job is not None else held, look, unneeded.held(self.ctx.settings), fresh)

    def _start_steps(self, steps, job, title, on_done=None, before=()):
        """Run these steps as the job (the whole update, the ticked ones, an update in parts), with the boxes of the
        band for all of it: its steps, the programs from the web, what is no longer needed. before: the boxes of what the
        job has done already."""
        self._hold_window(False)  # an update in parts held it until here
        self._job, self.run_steps = job, list(steps)
        self._run_web = list(job.web)
        self._reboot_needed = False
        self._missed = []
        self._routine_say("")
        self._running = True  # before ctx.run: the run may end inside it (no helper, no password)
        self._set_phases(self.run_steps, job, before)
        self._plan_labels()
        done = on_done or self._routine_done
        if not steps:  # nothing for zypper to do, only the programs from the web
            QTimer.singleShot(0, lambda: done(True))
        elif not self.ctx.run_as_said(job.facts, job.web, self.run_steps, title, done):
            self._run_web = []
            self._end_job()

    def _strip(self):
        return getattr(self.ctx, "workstrip", None)

    def _set_phases(self, steps, job, before=(), at=None):
        """The boxes of the band for the whole job, also for what comes in runs of their own after its steps. before: those
        of what came before these steps; at: the one in progress (None: the first of these steps)."""
        strip = self._strip()
        if strip is None:
            return
        names = list(before)
        for st in steps:
            name = workstrip.phase_name(st)
            if name is None:
                continue  # it goes with the step before it
            if name not in names:
                names.append(name)
            st.phase = name
        if job.web:
            names.append(updatejob.web_name(job.web))
        if job.clean or unneeded.promised(self.ctx.settings):
            names.append(updatejob.clean_name())
        self._phases = names
        strip.set_plan(names, current=len(before) if at is None else names.index(at), title=self._job_words(job),
                       more=bool(before))

    def _phase(self, name):
        """The index of a box of the band, or None."""
        names = getattr(self, "_phases", None) or []
        return names.index(name) if name in names else None

    def _hold(self, name, text):
        """Between two runs of the job (a download of Zypp Desk's own, a look at what is left over): the band stays at
        the top, at this box, and says what is being done."""
        strip = self._strip()
        if strip is not None and hasattr(strip, "hold"):
            strip.hold(text, self._phase(name))

    def _hold_window(self, on):
        """Between two runs the window still says it works, and "Stop now" stays (MainWindow.hold)."""
        if on and not self._holding:
            self._stopped_between = False
        self._holding = bool(on)
        hold = getattr(self.ctx, "hold", None)
        if hold is not None:
            hold(on)

    def stop_between_runs(self):
        """"Stop now" while nothing of zypper runs: the download of a program from the web ends where it is and nothing
        of it is installed; what is no longer needed stays. The update then ends as any other one you stop."""
        self._stopped_between = self._job_stopped = True
        job = getattr(self.ctx, "_job", None)
        if job is not None:
            job.stopped_between = True  # the notice at the end says it too
        self.ctx.terminal.view.note(_("Stopping: the command ends as soon as it can, and nothing after it runs."), "info")
        if self._webbing:
            self.ctx.pages["websources"].stop_downloads()

    def _end_job(self):
        """The job is over: the buttons come back, and the band goes."""
        self._running = self._cleaning = self._webbing = False
        self._job = None
        self._hold_window(False)
        self._stopped_between = False
        strip = self._strip()
        if strip is not None:
            strip.clear_plan()
            if not self.ctx.runner.busy:
                strip.end()
        self._plan_labels()

    def _step_started(self, i, prepared=False):
        steps = getattr(self.ctx.runner, "steps", None) or []
        if 0 <= i < len(steps) and (prepared or steps[i].prepare is None):
            retired.step_starts(self.ctx.settings, steps[i])

    def _step_finished(self, i, code):
        steps = getattr(self.ctx.runner, "steps", None) or []
        if 0 <= i < len(steps) and steps[i].state != "skipped":  # also of the dup window, whose run is not the routine's
            freed = retired.step_done(self.ctx.settings, steps[i], code)
            if self._job is not None:
                self._job.let_go.update(freed)
            if code == 0 and getattr(steps[i], "holds", None):
                self.ctx.terminal.view.note(retired.said(steps[i]), "info")
        if not self._running or self._cleaning or self._webbing or i >= len(self.run_steps):
            return
        st = self.run_steps[i]
        if st.capture:
            return  # a simulation of the update on its way: nothing of it counts as done
        if code == routine.REBOOT_NEEDED and st.program == "zypper":
            self._reboot_needed = True  # said at the end (a part of an update in parts too)
        self._silent += [n for n in unanswered.in_steps([st]) if n not in self._silent]
        self._scripts += unanswered.scripts_in([st])
        self._info_exit(i, st, code)

    def _forget_went(self):
        """A new update: what did not go well in the one before is not of this one."""
        self._silent, self._scripts = [], []  # the repositories that did not answer, the scripts that failed

    def _info_exit(self, i, st, code):
        """A zypper step of the routine ended with one of the codes of routine.info_exit: zypper did its work, so it counts
        as done and the routine goes on, as '&&' would after a success. With 103 a patch updated zypper itself,
        and zypper asks to run the same command once more to install the rest: Zypp Desk runs it once more, right
        after it. This runs before the runner looks at the next step. True when it was one of them."""
        kind = routine.info_exit(st, code)
        if kind is None or st.state not in ("failed", "done"):  # done: a runner that already counts them as success
            return False
        runner = self.ctx.runner
        st.state = "done"
        runner.last_ok = True
        if kind in ("silent", "script"):  # the runner has said it, with the names
            return True
        view = getattr(getattr(self.ctx, "terminal", None), "view", None)
        if kind == "reboot":
            self._reboot_needed = True
            text = _("Exit code 102 is not an error: zypper did its work and says that the computer must be "
                     "restarted. The update goes on.")
        elif getattr(st, "again", False) or not (0 <= i < len(runner.steps) and runner.steps[i] is st):
            text = _("Exit code 103 is not an error: a patch updated zypper itself again. Update once more later to "
                     "install the rest.")
        else:
            again = _copy(st)
            again.again = True
            again.cond = "success"
            runner.steps.insert(i + 1, again)  # the runner takes its next step from this list
            if self.run_steps is not runner.steps:
                self.run_steps.insert(i + 1, again)
            text = _("Exit code 103 is not an error: a patch updated zypper itself, and zypper asks to run the same "
                     "command once more to install the rest. Zypp Desk runs it again now.")
        if view is not None:
            view.note(text, "info")
        return True

    def _routine_done(self, ok, stage="steps"):
        """The job's steps ended; then, each in its turn: the ticked programs from the web, the removal of what nothing
        needs any more, and the end. stage: what has just ended ("steps", "web", "clean")."""
        if stage == "steps":
            runner_stopped = bool(getattr(self.ctx.runner, "stopped", False))
            self._job_stopped = runner_stopped
            # a dependency problem zypper does not solve alone with -n: the problem window, then the job goes on
            at = None if ok or runner_stopped else self._problem_step()
            if at is not None:
                web, self._run_web = self._run_web, []
                QTimer.singleShot(0, lambda: self._routine_problem(at, web, self._reboot_needed))
                return
            self._job_ok = ok
            # the steps that are not the update itself (a Flatpak app, the firmware) may fail without stopping it
            self._missed = [str(st.phase or st.display()) for st in self.run_steps
                            if getattr(st, "extra", False) and st.state == "failed"]
            web, self._run_web = self._run_web, []
            if web and ok and not runner_stopped:  # after an update that failed, nothing else is started
                # a lock that could not be taken away after the dup would stop the new version of that very program
                self._unlock_left(lambda: self._web_start(web))
                return
        elif stage == "web":
            self._webbing = False
            self._job_stopped = self._job_stopped or bool(getattr(self.ctx.runner, "stopped", False))
        elif self._stopped_between:  # "Stop now" while it looked at what is no longer needed
            self._job_stopped = True
        ok, stopped = self._job_ok, self._job_stopped
        if stage != "clean":
            # after an update that went well, the removal; after one that failed or was stopped, only the packages kept
            # for it are unlocked (a lock must not stay forgotten)
            if ok and not stopped and self._clean_wanted() or unneeded.to_unlock(self.ctx.settings):
                self._clean_start(ok and not stopped, stopped, lambda: self._routine_done(ok, "clean"))
                return
        job = self._job
        self._end_job()
        key_of = []
        if stopped:
            text = _("Stopped: the steps after it did not run.")
        elif not ok and any(st.code in PKEXEC_CANCELLED for st in self.run_steps):
            text = _("Stopped: the administrator password was not given.")
        elif not ok:
            waiting = next((st for st in self.run_steps if st.state == "failed" and unanswered.refused(st)), None)
            text = (unanswered.waits(unanswered.refused(waiting), unanswered.offline_in([waiting])) if waiting is not None
                    else _("The update stopped with errors: look at the terminal."))
            key_of = unanswered.key_refused(unanswered.refused(waiting)) if waiting is not None else []
        else:
            missed = list(self._missed)
            text = (_("Updated, but not everything: {what}. The terminal says why.").format(what=join_list(missed))
                    if missed else _("The whole computer is up to date.") if (job is None or job.whole and not job.late)
                    and not self._silent else _("Finished.") if self._silent and job is not None and job.names is not None
                    else _("Updated."))
            if self._silent:
                text += " " + unanswered.went_on(self._silent)
                key_of = unanswered.key_refused(self._silent)
            if self._scripts:
                text += " " + unanswered.scripts_text(self._scripts)
        said, self._clean_said = getattr(self, "_clean_said", ""), ""
        if said:
            text += " " + said
        if self._reboot_needed:
            text += " " + _("zypper says that the computer must be restarted.")
        self._routine_say(text, problem=not stopped and (not ok or bool(self._missed or self._silent or self._scripts)),
                          key=key_of[0] if key_of else "")
        notice = getattr(self.ctx, "_job", None)
        if notice is not None and job is not None and ok and not stopped:
            notice.rest = job.rest  # what waits in the list, for the notice of a few packages
        after, self._after_clean = getattr(self, "_after_clean", None), None
        if after is not None:
            after()
        if ok and self.ctx.settings["after_routine_check_restart"]:
            run_async(backend.processes_using_deleted_files,
                      on_done=lambda ps, err, said=self.result_lbl.text(): self._ps_done(ps, err, said))
        self._after_change()  # what it updated is not waiting any more: the list (and the tray) look again

    # ------------------------------------------------ the ticked programs from the web
    def _web_start(self, web):
        """Downloaded and checked now, one after the other (a file nobody signed asks first), then installed: the
        window has already said it. Only them: what you had prepared in the bar stays there."""
        self._webbing = True
        self._bar_before = list(self.ctx.queue.actions)
        self._hold_window(True)
        self._hold(updatejob.web_name(web), ngettext("Downloading and checking {names}…",
                                                      "Downloading and checking {names}…", len(web)).format(
            names=join_list(web)))
        self.ctx.pages["websources"].get_new_versions(web, on_finished=lambda: self._web_ready(web))

    def _web_ready(self, web):
        from ..txqueue import Needs, is_file_target
        acts = [a for a in self.ctx.queue.of("install")
                if is_file_target(a.target, a.opts) and a.opts.get("package") in set(web)]
        needs = Needs(self.ctx.queue.actions)  # what goes with them: the key that signs one, its bridge package
        with_them = list({id(k): k for a in acts for k in needs.all_needs(a) if k.kind == "key-import"}.values())
        with_them += [b for b in self.ctx.queue.of("install") if b.opts.get("bridge_for") in set(web)]
        got = {a.opts.get("package") for a in acts}
        why = self.ctx.pages["websources"].lost
        for x in web:  # not accepted, or it could not be downloaded: the notice at the end says it, with the reason
            text, kind = why.get(x, ("", ""))
            if x not in got and kind != "same":
                self._missed.append(x)
                if not self._stopped_between:
                    self.ctx.job_missed(x, text, said=bool(kind))
        self._hold_window(False)
        if self._stopped_between:  # what it had downloaded already does not stay in the bar, as something you prepared
            before = set(map(id, self._bar_before))
            self.ctx.queue.discard_actions([a for a in with_them + acts if id(a) not in before])
        if not acts or self._stopped_between or self.ctx.runner.busy:
            self._missed += sorted(got)
            self._routine_done(False, "web")
            return
        for a in acts:
            a.optional = True  # when only one of these fails, the notice at the end is not red

        def done(ok):
            if not ok:
                self._missed += sorted(got)
            self._routine_done(ok, "web")
        if not self.ctx.apply_only(with_them + acts, self._job_words(self._job), phase=updatejob.web_name(web),
                                   on_done=done):
            done(False)

    # ------------------------------------------------ at the end, remove what is no longer needed (unneeded.py)
    def clean_up(self, then):
        """The same, after other changes that updated something ("Do it now…" of the bar): then() when it ends."""
        if not self._clean_wanted():
            then()
            return
        self._clean_start(True, False, then)

    def _clean_start(self, ok, stopped, then):
        """What is no longer needed now, then its removal, then then(). After an update that failed or was stopped,
        only the packages kept for it are unlocked: what needs them may not have been updated."""
        self._cleaning = True
        self._clean_said, self._clean_then = "", then
        self._plan_labels()
        if not ok:
            p = dict(remove=[], kept=[], unlock=unneeded.to_unlock(self.ctx.settings), how="together")
            QTimer.singleShot(0, lambda: self._clean_planned(ok, p, None))
            return
        self._hold_window(True)
        self._hold(updatejob.clean_name(), _("Looking at what is no longer needed…"))
        run_async(unneeded.plan, dict(self.ctx.settings), not self._clean_wanted(),
                  on_done=lambda p, err: self._clean_planned(ok, p, err))

    def _clean_planned(self, ok, p, err):
        view = self.ctx.terminal.view
        if ok:
            self._hold_window(False)
            if self._stopped_between:  # only what was kept for the update is unlocked, as after a run that was stopped
                ok, err = False, None
                p = dict(remove=[], kept=[], unlock=unneeded.to_unlock(self.ctx.settings), how="together")
                view.note(_("Stopped as you asked: what is no longer needed stays."), "info")
        if err is not None or p is None:
            text = _("Zypp Desk could not look at what is no longer needed: {error}").format(error=err)
            view.note(text, "error")
            self._clean_said = text
            self._clean_finish()
            return
        for k in p.get("kept") or []:
            if k["name"] in set(unneeded.promised(self.ctx.settings)) | set(self.ctx.settings.get("auto_deps") or []):
                view.note(_("{name} stays: {why}.").format(name=k["name"], why=k["why"]), "info")
        steps = unneeded.steps(p)
        if not steps:
            self._clean_finish(looked=ok)
            return
        if not ok and p.get("unlock"):
            view.note(_("The update did not end, so nothing is removed. Zypp Desk only takes away the lock it had "
                        "put on {names} for it: the next update looks at it again.").format(
                names=join_list(p["unlock"])), "info")
        names = [r["name"] for r in p.get("remove") or []]
        if names:
            text = ngettext("No longer needed: {names}.", "No longer needed, {n} packages: {names}.", len(names)).format(
                n=len(names), names=", ".join(names))
            if p.get("how") == "together":
                text += " " + _("Zypp Desk checked that removing them takes nothing else with them; with “!”, zypper "
                                "refuses to remove any of them if a package still needs it.")
            else:
                text += " " + _("Each one has its own command: with “!”, zypper refuses to remove one that a package "
                                "still needs, and only that one stays.")
            view.note(text, "info")
        for st in steps:
            # not the update itself: when only this fails, the notice at the end is not red, and says it by name
            st.optional = True
            st.cleaning = True  # the notice says what went because nothing needed it
            st.notice_name = st.phase = updatejob.clean_name()
        if not self.ctx.run(steps, unneeded.box_title(), on_done=lambda ok2: self._clean_ran(p, steps)):
            if names:
                self._clean_said = _("What was no longer needed was not removed: look at the terminal.")
                view.note(_("It was not removed: something else was running. The next update removes it."), "error")
            self._clean_finish()

    def _clean_ran(self, p, steps):
        removed, unlocked = [], []
        for st in steps:
            if st.state != "done":
                continue
            if "removelock" in st.args:
                unlocked += list(p.get("unlock") or [])
            else:
                removed += unneeded.removed_by(st)
        unneeded.forget(self.ctx.settings, removed, unlocked)
        n = len(removed)
        size = sum(r.get("size") or 0 for r in p.get("remove") or [] if r["name"] in set(removed))
        if n:
            self._clean_said = (ngettext("Removed {n} package that was no longer needed ({size}).",
                                         "Removed {n} packages that were no longer needed ({size}).", n) if size else
                                ngettext("Removed {n} package that was no longer needed.",
                                         "Removed {n} packages that were no longer needed.", n)).format(
                n=n, size=human_size(size))
        elif p.get("remove"):
            self._clean_said = _("What was no longer needed was not removed: look at the terminal.")
        self._clean_finish(looked=bool(n) and n == len(p.get("remove") or []))

    def _clean_finish(self, looked=False):
        """looked: it was looked at, and nothing that is not needed stays (the notice at the end says "clean")."""
        notice = getattr(self.ctx, "_job", None)
        if looked and notice is not None:
            notice.cleaned = True
        self._cleaning = False
        then, self._clean_then = self._clean_then, None
        then()

    # ------------------------------------------------ a step of the routine stopped on a dependency problem
    # The routine runs its update with -n, and zypper stops (exit code 4) on a problem it cannot solve alone: a
    # locked package that a new version needs, for example. Instead of "look at the terminal", the step is
    # simulated to read the problem, and the problem window opens, as in "Update in parts…": what you choose runs
    # at once, the step is simulated again, and the routine goes on from that step with the steps that were left
    # (and what is ticked). Closing the window stops the routine: nothing was installed.
    def _problem_step(self):
        """The index of the routine's step that stopped on what may be a dependency problem: a zypper dup or
        update that ended with exit code 4. None otherwise."""
        for i, st in enumerate(self.run_steps):  # a refresh that failed before it (one repository down) does not matter
            if getattr(st, "state", "") == "failed" and st.program == "zypper" \
                    and routine._sub_args(st)[0] in ("dup", "dist-upgrade", "up", "update") \
                    and st.code == routine.PROBLEM_EXIT and not unanswered.refused(st):
                return i
        return None

    def _routine_problem(self, i, web, reboot):
        st, upd = self.run_steps[i], self._job
        args, _lic = routine.dup_arguments(st)
        rest = [_copy(x) for x in retired.bare(self.run_steps[i:])  # (the lock is put again: _routine_resume)
                if not (hasattr(x, "web_keep") and x.state == "done")]  # (the repository is added once)
        rest[0].cond = "always"  # the first step of the run that goes on
        job = dict(args=tuple(args), say=self._routine_say, rest=rest, web=web, reboot=reboot, resolved=False, upd=upd,
                   apply_label=_("Do it now and carry on with the update"),
                   note=_("The update stopped before installing anything. What you choose here is done at once "
                          "(with the administrator password); then Zypp Desk simulates again and the update goes "
                          "on with the steps that were left."),
                   cancel=lambda: self._routine_say(left_for_later()))
        job["end"] = lambda: self._routine_problem_end(job)
        strip = self._strip()
        if strip is not None:  # what runs until it goes on counts in the box of the step that stopped
            strip.plan_at(self._phase(st.phase) or 0)

        def again():
            self._routine_problem_sim(job, again=True)
        # the chosen solution did not run (no password): the routine ends here (MainWindow._solutions_done)
        again.on_fail = lambda: self._job_end(job, _("The chosen solution did not run: nothing has been installed."))
        job["resimulate"] = again
        self._dup_asking = True  # nothing else may start meanwhile (_flow_busy)
        self._routine_say(_("zypper found a problem it cannot solve on its own. Zypp Desk is reading it: choose a "
                            "solution in the window, it is done at once and the update goes on. Nothing has been "
                            "installed."), problem=True)
        self._routine_problem_sim(job)

    def _routine_resume(self, job):
        """After the chosen solutions, the simulation has no problem: the routine goes on from the step that
        stopped, in a new run; the boxes of the band go on from there."""
        self._dup_asking = False
        self._routine_say(job.get("auto_note") or "")
        self.run_steps = self._with_lock(job["rest"], job["upd"], fresh=True)
        self._run_web = list(job["web"])
        self._reboot_needed = job["reboot"]
        if not self.ctx.run(self.run_steps, self._job_words(job["upd"]), on_done=self._routine_done):
            self._run_web = []
            self._end_job()
            self._routine_say(_("The update stopped with errors: look at the terminal."))

    def _routine_problem_end(self, job):
        """The routine does not go on (the window was closed, the problem has no solution here, no password)."""
        self._dup_asking = False
        said = self.result_lbl.text()
        self._end_job()
        self._routine_say(said, problem=not job.get("other"))
        QTimer.singleShot(0, lambda: self._unlock_kept(unneeded.to_unlock(self.ctx.settings)))  # put for the dup
        self._after_change()  # the refresh before it, and maybe a chosen solution, changed what there is

    # ------------------------------------------------ in parts
    def update_in_parts(self):
        """"Update in parts…" in "What do you want to do?": the window of the whole update, with "In 2 parts"
        chosen."""
        if self._cannot_start():
            return
        if not self.loaded or getattr(self, "up_pending", None):
            self._open_when_ready = self.update_in_parts
            return
        self.show_routine()
        split = routine.split_for_parts(self.steps) if self.steps else None
        if split is None:
            self._routine_say(flow_texts()["no_final"])  # (on Leap, “zypper update”)
            return
        self.set_all_ticked(True)
        self.open_plan(pick=2)

    @staticmethod
    def _extras_words(rows):
        """["2 Flatpak apps", "1 program from the web"]: what is updated after the routine, for the questions."""
        out = []
        n = sum(1 for r in rows if r["kind"] == "flatpak")
        if n:
            out.append(ngettext("{n} Flatpak app", "{n} Flatpak apps", n).format(n=n))
        n = sum(1 for r in rows if r["kind"] == "firmware")
        if n:
            out.append(ngettext("{n} firmware update", "{n} firmware updates", n).format(n=n))
        n = sum(1 for r in rows if r["kind"] == "web")
        if n:
            out.append(ngettext("{n} program from the web", "{n} programs from the web", n).format(n=n))
        return out

    def _routine_in_parts(self, split, upd, parts=0, refreshed=False):
        """This run only: the refresh steps of the routine, then the same flow as the dup window with the
        routine's own dup (simulate, plan the parts, check them, ask), then the rest of the routine. parts: how many
        were chosen in the window (it has asked: each part is checked, and they run); 0: as many as the disk needs, and
        it asks. upd: the updatejob.UpdateJob (what comes after the routine). refreshed: zypper has just looked for what
        is new."""
        if refreshed:
            split = dict(split, pre=[st for st in split["pre"] if not updatejob.is_refresh(st)])
        args, lic = routine.dup_arguments(split["dup"])
        dup = split["dup"]
        kinds = self.routine_kinds()
        what = self._extras_words([r for r in upd.rows if r["kind"] not in kinds and r["kind"] != "repo"])
        job = dict(args=tuple(args), now=_copy(dup),
                   download=Step(dup.program, [*dup.args, "--download-only"], cond=dup.cond, strict=dup.strict),
                   opts=heaps.update_options(args, lic), parent=self, say=self._routine_say, post=split["post"],
                   done=self._routine_done, routine=True, end=self._parts_end, upd=upd,
                   cancel=lambda: self._routine_say(_("The repositories were refreshed; nothing else has been "
                                                      "changed.")), parts=parts,
                   extra=[_copy(st) for st in upd.extra], web=list(upd.web), what=what)
        pre = [_copy(st) for st in split["pre"]]
        # one job from here to its end: its boxes at the top, "Stop now", and nothing else starts meanwhile
        job["boxes"] = ([updatejob.refresh_name()] if pre else []) + [updatejob.work_name()]

        def again():
            self._routine_simulate(job)
        # the chosen solution did not run (no password): it ends here (MainWindow._solutions_done)
        again.on_fail = lambda: self._job_end(job, _("The chosen solution did not run: nothing has been installed."))
        job["resimulate"] = again
        self._routine_say("")
        self._running, self._stopped_between = True, False
        self._parts_boxes(job, at=job["boxes"][0])
        self._plan_labels()
        if not pre:
            self._routine_simulate(job)
            return
        for st in pre:
            st.phase = updatejob.refresh_name()
        self.run_steps = pre
        if not self.ctx.run(pre, _("Looking for what is new"),
                            on_done=lambda ok: self._routine_pre_done(job, pre, split["join"], ok)):
            self._end_job()

    def _parts_boxes(self, job, n=None, at=None):
        """The boxes of the band for all of an update in parts, from its start: looking for what is new, working them out,
        each part, the final update and what comes after it. n: how many parts (None: the ones chosen; when none were,
        they are not known before the question, and there are only the first boxes). at: the box in progress."""
        n = n or job.get("parts") or 0
        at = at or updatejob.work_name()
        if not n:
            self._phases = list(job["boxes"])
            strip = self._strip()
            if strip is not None:
                strip.set_plan(self._phases, current=self._phases.index(at), title=self._job_words(job["upd"]), more=True)
            return
        steps = []
        for i in range(1, n + 1):
            st = Step("zypper", ["update"])  # only for its box
            st.phase = workstrip.part_phase(i, n)
            steps.append(st)
        self._set_phases(steps + [final_step(job["now"])] + [_copy(st) for st in self._job_after(job)], job["upd"],
                         job["boxes"], at)

    def _between(self, job, text):
        """An update on its way, between two of its runs (the parts are worked out, the free space is measured): it says
        what it does, the window still works, "Stop now" stays and nothing else starts."""
        job["say"](text)
        if job.get("boxes"):
            self._hold_window(True)
            self._hold(updatejob.work_name(), text)

    def _stopped_meanwhile(self, job):
        """"Stop now" between two runs of an update on its way: it ends here."""
        if not (job.get("boxes") and self._stopped_between):
            return False
        self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was changed."))
        return True

    def _job_run(self, job, steps, title, on_done):
        """A run of an update on its way to its parts (a simulation, a lock): it takes over from the wait between runs.
        False when it could not start; the update ends then, and says it."""
        if job.get("boxes"):
            self.run_steps = list(steps)
            self._hold_window(False)
        if self.ctx.run(steps, title, on_done=on_done):
            return True
        self._job_end(job, _("Wait until the current command finishes."))
        return False

    def _parts_end(self):
        """An update in parts that did not run (the question said no, a problem): the list looks again, as the
        repositories were refreshed."""
        if self._running:
            self._end_job()
        self.load_updates()

    def _routine_pre_done(self, job, pre, join, ok):
        if getattr(self.ctx.runner, "stopped", False) or any(st.code in (126, 127) for st in pre):
            self._job_end(job, _("The update was stopped: the steps after it did not run."))
            return
        if not ok and join == "success":
            self._job_end(job, _("The update stopped with errors: look at the terminal."))
            return
        self._routine_simulate(job)

    def _run_job(self, job, steps, title, parts=0):
        """The chosen steps, then the rest of the routine and what is ticked that it does not update (when it is
        the routine's job: the programs from the web are downloaded when it ends). parts: how many of the steps
        are parts of an update in parts (for the message when one of them stops)."""
        chain = [_copy(st) for st in list(steps) + self._job_after(job)]
        if chain:
            chain[0].cond = "always"  # nothing before it in this run
        part_steps = chain[:parts]
        # the servers tested before the first step that downloads (Settings › Downloads)
        chain = mirrors.insert(chain, self.ctx.settings, None,  # every repository: the list may be old
                               _("before “Update in parts”") if parts else _("before the update"))
        # what is yours stays when openSUSE has retired its name
        chain = self._with_lock(chain, job.get("upd"), self._held(job), job.get("args"))
        job["say"]("")  # "Looking at the free space…" and the like are over: the terminal says what runs

        def done(ok):
            job["done"](ok)
            if parts and not ok:
                if self._cleaning:  # the end waits for the unlock of what was kept: said after it
                    self._after_clean = lambda: self._parts_stopped(job, part_steps)
                else:
                    self._parts_stopped(job, part_steps)

        if job["routine"]:
            self._start_steps(chain, job["upd"], self._job_words(job["upd"]), on_done=done,
                              before=job.get("boxes") or ())
            if self._running and job.get("parts_note"):  # more parts than the window said: not only in the terminal
                self._routine_say(job["parts_note"])
        else:
            self.ctx.run(chain, title, on_done=done)

    @staticmethod
    def _held(job):
        """The names that the dup of this job does not take away: the ones the window said, or the dup window's own."""
        return job["upd"].held if job.get("upd") is not None else [x[0] for x in job.get("keep") or []]

    def edit_routine(self):
        """(2.0) The routine is changed in one place: Settings › The routine."""
        if "settings" in self.ctx.pages and hasattr(self.ctx.pages["settings"], "routine_card"):
            self.ctx.go("settings")
            sp = self.ctx.pages["settings"]
            QTimer.singleShot(0, lambda: sp.show_card(sp.routine_card))
            return
        from .routine_editor import RoutineEditorDialog
        dlg = RoutineEditorDialog(self.routine_text(), self, clean=self._clean_wanted())
        if dlg.exec():
            settings_mod.set_routine_here(self.ctx.settings, dlg.text())
            self.ctx.settings["clean_unneeded"] = dlg.clean_checked()
            self.ctx.settings.save()
            self.show_routine()
        dlg.deleteLater()

    def job_busy(self):
        """The routine (or "Update in parts", or the update of the dup window) is in the middle of its job: between
        its steps, looking at what is no longer needed, on its way to a question (the free space, the parts, a
        problem and its solution), reading something in a thread between two runs. The window waits for it before
        it says the job has ended."""
        return bool(getattr(self, "_running", False) or getattr(self, "_cleaning", False)
                    or getattr(self, "_webbing", False)
                    or getattr(self, "_routine_asking", False) or getattr(self, "_dup_asking", False)
                    or getattr(self, "_job_threads", 0) > 0)

    def _job_async(self, fn, *args, on_done):
        """run_async for a piece of an update on its way (libsolv, rpm, the free space): until it answers, the
        window's job is not over (job_busy)."""
        self._job_threads = getattr(self, "_job_threads", 0) + 1

        def done(result, err):
            self._job_threads = max(0, self._job_threads - 1)
            on_done(result, err)
        run_async(fn, *args, on_done=done)

    def _flow_busy(self):
        """An update is on its way to its question: simulated, and now the free space is measured or the parts
        are checked. Nothing else may start meanwhile: the question would be dropped."""
        return bool(getattr(self, "_dup_asking", False) or getattr(self, "_routine_asking", False))

    # ------------------------------------------------ "Update everything (n)…": the routine, asked first when needed
    def routine_kinds(self):
        """The kinds of rows of the list ('repo', 'flatpak', 'firmware') that the saved routine updates: a zypper
        dup, update or patch that installs updates the packages from the repositories, 'flatpak update' the Flatpak
        apps and 'fwupdmgr update' the firmware. Programs from the web are never updated by the routine."""
        kinds = set()
        for st in self.steps:
            sub = next((a for a in st.args if not a.startswith("-")), "")
            if st.program == "zypper" and sub in ("dup", "dist-upgrade", "up", "update", "patch") \
                    and not routine.is_download_only(st):
                kinds.add("repo")
            elif st.program == "flatpak" and {"update", "upgrade"} & set(st.args):
                kinds.add("flatpak")
            elif st.program == "fwupdmgr" and sub == "update":
                kinds.add("firmware")
        return kinds

    # ------------------------------------------------ the routine in parts: refresh, then the dup's question
    def _routine_simulate(self, job):
        if self.ctx.runner.busy:
            self._job_end(job, _("Wait until the current command finishes."))
            return
        sim = _dry_run(job["args"])
        sim.phase = updatejob.work_name()
        self._sim_step = sim
        self._parts_boxes(job)
        if self._job_run(job, [sim], flow_texts()["sim"], lambda ok: self._routine_simulated(job, sim)):
            self._routine_say(_("Simulating…"))

    def _routine_simulated(self, job, sim):
        if getattr(self.ctx.runner, "stopped", False):  # "Stop now": zypper's output is cut, not a problem
            self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was changed."))
            return
        if sim.code in (126, 127):
            self._job_end(job, _("Not simulated: the administrator password was not given."))
            return
        res = parse_dry_run(sim.output, source=flow_texts()["source"], code=sim.code)
        self._say_summary(res, self._held(job))
        if res["problems"]:
            # the same window as in "Simulate the dup…": choose, and the routine goes on
            items = self._solvable(res)
            if items:
                self._routine_say(problem_text(res))
                QTimer.singleShot(0, lambda: self._resolve(items, job=job))
                return
            self._job_end(job, problem_text(res))
            return
        if not _changes(res):
            self._routine_say(_("Nothing to do: the system is up to date."))
            if job["post"] or job.get("extra") or job.get("web"):
                self._run_job(job, [], "")  # the rest of the routine (Flatpak…) and the ticked extras still run
            else:
                job["end"]()
            return
        self._prepare_question(job, res)

    def _routine_freed(self, cleaning, job):
        if any(s.code in (126, 127) for s in cleaning):
            self._routine_say(_("Nothing was freed: the administrator password was not given."))
            return
        self._after_change()  # old kernels may have gone
        QTimer.singleShot(0, lambda: self.run_job(job))  # it looks at the space again: enough now, and it runs

    def _after_change(self):
        """The system changed (the routine, a dup): the pages look again (the main window knows which)."""
        fn = getattr(self.ctx, "after_change", None)
        if callable(fn):
            fn()
        else:
            from .. import tray
            tray.poke("check")
            self.reload()

    def _routine_problem_sim(self, job, again=False):
        """Simulate the step that stopped (with the same options), to read the problem; again: after the chosen
        solutions."""
        job["resolved"] = job["resolved"] or again
        if self.ctx.runner.busy:
            self._job_end(job, _("Wait until the current command finishes."))
            return
        sim = _dry_run(job["args"])
        self._sim_step = sim
        if not self.ctx.run([sim], flow_texts()["sim"], on_done=lambda ok: self._routine_problem_simulated(job, sim)):
            self._job_end(job, _("The update stopped with errors: look at the terminal."))

    def _routine_problem_simulated(self, job, sim):
        if getattr(self.ctx.runner, "stopped", False):
            self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was installed."))
            return
        if sim.code in (126, 127):
            self._job_end(job, _("Not simulated: the administrator password was not given. Nothing was installed."))
            return
        res = parse_dry_run(sim.output, source=flow_texts()["source"], code=sim.code)
        self._say_summary(res, self._held(job))
        items = self._solvable(res) if res["problems"] else []
        if items:
            QTimer.singleShot(0, lambda: self._resolve(items, job=job))
            return
        if res["problems"]:
            self._job_end(job, problem_text(res))
            return
        if not job["resolved"]:
            # the step did not stop on a dependency problem (the network, a full disk…): as before
            job["other"] = True
            self._job_end(job, _("The update stopped with errors: look at the terminal."))
            return
        self._routine_resume(job)

    def _ps_done(self, ps, err, said):
        """said: what the line said when it was asked: another message since then stays as it is."""
        if err or not ps or self.result_lbl.text() != said:
            return
        if ps["core_updated"]:
            msg = _("Core libraries or services were updated: restarting the computer is recommended.")
        elif ps["processes"]:
            names = sorted({p["command"] for p in ps["processes"]})
            msg = _("No need to restart the computer. These programs still use old files; restart them: "
                    "{names}").format(names=", ".join(names[:12]))
        elif ps.get("partial"):  # asked as the user, zypper does not see the services of the system
            msg = _("None of your programs has to be restarted (the services of the system were not looked at).")
        else:
            msg = _("No need to restart anything.")
        self.result_lbl.setText(self.result_lbl.text() + " " + msg)

    # ------------------------------------------------ what there is to update
    def activated(self):
        self._forget_look(answered=True)
        if getattr(self, "_unspoken", False):
            QTimer.singleShot(0, self._respeak)
        if self.loaded:
            self.load_updates()
        super().activated()

    def load_updates(self):
        self.tw_band.look_again()  # the new Tumbleweed: zypper only when something changed; the network kept a while
        self._say(_("Looking…") if self._progress is None else "")
        # the last answers stay on screen until the new ones arrive
        if not hasattr(self, "up_found"):
            self.up_found = {"repo": None, "flatpak": None, "web": None, "firmware": None}
        self.up_errors = {}
        self._list_at = None
        self.up_pending = {"repo", "flatpak", "web", "firmware"}
        self.up_round = getattr(self, "up_round", 0) + 1
        rnd = self.up_round
        run_async(backend.list_updates, on_done=lambda res, err: self._up_part(rnd, "repo", res, err))
        if flatpak.available():
            run_async(flatpak.updates, on_done=lambda res, err: self._up_part(rnd, "flatpak", res, err))
        else:
            self.up_found["flatpak"] = []
            self.up_pending.discard("flatpak")
        if firmware.available():
            run_async(firmware.updates, on_done=lambda res, err: self._up_part(rnd, "firmware", res, err))
        else:
            self.up_found["firmware"] = []
            self.up_pending.discard("firmware")
        if host.is_remote():
            # the programs from the web are this computer's (Web sources, its own folder): not the other one's
            self.up_found["web"] = []
            self.up_pending.discard("web")
            return
        sources = [x for x in websources.load() if x.get("type") != "manual"]

        def web():
            out = []
            for src in sources:
                try:
                    f = websources.check(src)
                except Exception as e:  # one site that does not answer must not hide the others
                    out.append(dict(name=src["package"], old="", new="", where=str(e), error=True))
                    continue
                if f.get("no_file") and f.get("installed"):  # said, but there is nothing to tick
                    out.append(dict(name=src["package"], old=f["installed"], new=f.get("version") or "",
                                    where=websources.no_file_text(f.get("version")), error=True, no_file=True))
                elif f.get("newer") or (f.get("newer") is None and f.get("changed")):  # = WebSourcesPage.counts_as_new
                    out.append(dict(name=src["package"], old=f.get("installed") or "", new=f.get("version") or "",
                                    where=websources.origin_text(src), changed=f.get("newer") is None))
            return out
        run_async(web, on_done=lambda res, err: self._up_part(rnd, "web", res, err))

    def _say(self, text):
        """The line under the title of the list: only when there is something to say."""
        self.up_lbl.setText(text)
        self.up_lbl.setVisible(bool(text))

    def _show_looked(self):
        """When the lists of the repositories are from, beside the button that asks them again."""
        remote = host.is_remote()
        from ..tray import refreshed_text
        self.looked_lbl.setText("" if remote else refreshed_text(backend.repos_refreshed_at())[0])
        self.look_btn.setToolTip(
            _("Refreshes the lists of every repository, then looks for what is new, also in Flatpak, the programs from "
              "the web and the firmware. Nothing is installed.") + "\n" +
            (_("It asks for the administrator password of the other computer.") if remote else _("No password.")))

    def look_for_new(self):
        """"Look for new updates": the repositories are asked for what is new, without a password (the action of the
        tray icon's button with the same name), then the list looks again, and it says what it has found. Where that is
        not allowed, and on another computer, with the password."""
        if self._look is not None:
            return  # pressed twice
        if self.ctx.runner.busy or self._running or self._flow_busy() or self._working_out:
            self._routine_say(_("Wait until the current command finishes."))
            return
        from .. import tray
        websources.forget()  # the programs from the web are asked again too, not remembered
        self._forget_look()
        self._routine_say("")
        found = getattr(self, "up_found", None) or {}
        self._look = dict(before={look_key(r) for r in self._rows_now()}, state="asked", why="",
                          unknown={k for k in ("repo", "flatpak", "web", "firmware") if found.get(k) is None})
        self._asking = True
        self._look_focus = self if self._park_focus(self.look_btn, self.run_btn, self.sim_btn) else None
        self._plan_labels()
        if host.is_remote():
            self._look_with_password()
        else:
            self._progress = asking.Progress()
            if self._strip() is not None:
                self._strip().look([updatejob.refresh_name(), pgettext("phase", "Make the list")],
                                   _("Looking for updates…"))
            self._progress_timer.start()
            self._say_progress()
            self._say("")  # the band says it
            run_async(tray.refresh_now, on_done=self._looked)

    def _looked(self, res, err):
        """The repositories have answered (tray.Asked)."""
        ok, why = res if isinstance(res, tuple) else (False, str(err))
        state = getattr(res, "state", "asked" if ok else "refused")
        if not ok and state == "refused":
            self._look_with_password()
            return
        self._look_ends(state, "" if ok else why)

    def _look_with_password(self):
        if self.ctx.runner.busy:  # something else started meanwhile
            self._look_ends("failed", _("another command is running"))
            return
        self._progress = None  # zypper's own output says how it goes
        self._say_progress()
        self.ctx.run([Step("zypper", ["-n", "-v", "refresh"])], _("Refresh every repository"), on_done=lambda ok:
                     self._look_ends("asked" if ok else "failed", "" if ok else _("look at the terminal")))

    def _say_progress(self):
        """How far "Look for new updates" is, every second, in the band where any work shows (under the title of the
        page, on every page): something that never changes looks as if it had stopped."""
        band, p = self._strip(), self._progress
        if self._look is None or p is None:
            self._progress_timer.stop()
            self._progress = None
            if band is not None:
                band.look_over()
            if self._asking:  # with a password: what zypper writes says it
                self._say(_("Asking the repositories for what is new…"))
        elif band is not None:
            n = p.count() if self._asking else None
            slow = p.slow() if n is not None else 0
            band.look_at(0 if self._asking else 1, n or 0, p.total if n is not None else 0, "" if not slow else
                         _("No other repository has answered for {time}: one of them is slow. It is still being waited "
                           "for.").format(time=asking.duration(slow)))

    def _look_ends(self, state, why):
        self._asking = False
        if self._look is not None:
            self._look.update(state=state, why=why)
        self._say_progress()
        self.load_updates()  # also when they did not answer: Flatpak and the web are asked now
        self._plan_labels()

    def _tell_look(self, rows):
        """The list is whole again: what "Look for new updates" has found."""
        look, self._look, self._progress = self._look, None, None
        self._say_progress()
        text = look_answer(look["before"], rows, look["unknown"], problem=bool(self.up_errors or look["why"]))
        if look["why"]:
            text = (_("Could not ask the repositories for what is new: {why}. These are the lists from the last refresh.")
                    .format(why=look["why"]) + " " + text).strip()
        elif look["state"] == "recent" and text == _("Nothing new."):
            text += " " + _("The repositories were asked less than ten minutes ago, and they are not asked again so "
                            "soon.")
        self._routine_say(text, problem=bool(look["why"]))
        self._look_said = text
        if text:
            announce(self.result_lbl, text)

    def _forget_look(self, answered=False):
        """What it found is not said any more, nor will it be (answered: only what it has said already)."""
        if self._look_said and self.result_lbl.text() == self._look_said:
            self._routine_say("")
        self._look_said = ""
        if not answered and self._look is not None:
            self._look = self._progress = None
            self._say_progress()
            self._plan_labels()

    def _rows_now(self):
        """Every update of the list."""
        rows = [self.up_list.item(i).data(ROW_ROLE) for i in range(self.up_list.count())]
        return [r for r in rows if r and not r.get("header") and not r.get("error")]

    def _park_focus(self, *going):
        """Before one of these goes or greys: if it has the keyboard, the page itself takes it, where a key pressed twice
        does nothing (Qt would give it to whatever comes next: "Back", "Hide the terminal", a box to tick). True when it
        did. Tab goes on from there, and the list gets it at the end (_place_focus)."""
        if self.window().focusWidget() not in going:
            return False
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def _tw_words(self):
        """The line under the list: what the new Tumbleweed brings, and its bugs when some are serious."""
        band = self.tw_band
        on = bool(band.there) and self._total > 0
        if on:
            line = app_link("brings", _("What the new Tumbleweed brings ({version}) ›").format(
                version=(band.info or {}).get("new") or ""))
            b = band.bug_info
            serious = int((b or {}).get("serious") or 0) + int((b or {}).get("critical") or 0)
            if serious:
                line += " · " + app_link("bugs", ngettext("{n} serious bug reported ›", "{n} serious bugs reported ›",
                                                          serious).format(n=_n(serious)))
            self.tw_link.setText(line)
            self.tw_link.setAccessibleName(html.unescape(re.sub("<[^>]*>", "", line)).replace(" ›", ""))
            self.tw_link.setToolTip("\n".join(x for x in (band.title.text(), band.brings_lbl.text(),
                                                          band.bugs_lbl.text()) if x))
        self.tw_link.setVisible(on)

    def _web_changed(self):
        if self.loaded:
            self.load_updates()

    def _up_part(self, rnd, part, res, err):
        if rnd != self.up_round:
            return  # an older round answered late
        self.up_pending.discard(part)
        self.up_found[part] = res or []
        if part == "web" and not err:
            n = len([u for u in res or [] if not u.get("error")])
            self.ctx.set_badge("websources", str(n) if n else "")
        if err:
            self.up_errors[part] = str(err)
        elif getattr(res, "unanswered", None):  # some Flatpak remotes answered and these did not
            self.up_errors[part] = ", ".join(name for name, _why in res.unanswered)
        self._up_fill()

    def _up_fill(self):
        f = self.up_found
        had = self._look_focus is not None or QApplication.focusWidget() in (
            self, self.up_list, self.run_btn, self.sim_btn, self.all_box, self.look_btn)
        # what you ticked or unticked, and what is selected, stay as they were when the list fills again
        kept, cur_key = {}, None
        for i in range(self.up_list.count()):
            it = self.up_list.item(i)
            row = it.data(ROW_ROLE)
            if row and not row.get("header") and not row.get("error"):  # (a program that could not be checked has none)
                kept[row_key(row)] = it.checkState()
        cur = self.up_list.currentItem()
        if cur and cur.data(ROW_ROLE) and not cur.data(ROW_ROLE).get("header"):
            cur_key = row_key(cur.data(ROW_ROLE))
        # a row that arrives now (the Flatpak apps a moment later, what a refresh has found) is ticked as the rest is:
        # someone who unticked everything to update one program does not want it to join on its own
        on = sum(1 for s in kept.values() if is_checked(s))
        arrives = Qt.CheckState.Unchecked if kept and on * 2 < len(kept) else Qt.CheckState.Checked
        self.up_list.blockSignals(True)
        if self.up_list.count():  # (read now, not when it began to look: you may have scrolled since)
            self._list_at = self.up_list.verticalScrollBar().value()
        self.up_list.clear()
        self.updates = {u["name"]: u for u in (f["repo"] or [])}
        for u in f["repo"] or ():
            # the repository by the name Sources gives it (home:someone, openSUSE (oss)), not its alias
            u["repo_title"] = sources_data.title_of(dict(alias=u["repo"], name=u.get("repo_name") or u["repo"],
                                                         url=u.get("repo_url") or "")) or u["repo"]
        groups = [
            ("repo", _("Packages from the repositories"),
             [dict(kind="repo", name=u["name"], version=f"{u['old']} → {u['edition']}" if u["old"] else u["edition"],
                   where=u["repo_title"], data=u,
                   color=sources_data.origin_color("repo", dict(alias=u["repo"], name=u.get("repo_name") or u["repo"],
                                                                url=u.get("repo_url") or "")))
              for u in (f["repo"] or [])]),
            ("flatpak", _("Flatpak apps"),
             [dict(kind="flatpak", name=u.get("application") or "", version=u.get("version") or u.get("branch") or "",
                   where=u.get("origin") or "", data=u, color=sources_data.origin_color("flatpak"))
              for u in (f["flatpak"] or [])]),
            ("web", _("Programs from the web"),
             [dict(kind="web", name=u["name"], error=bool(u.get("error")), where=u["where"], data=u,
                   color=sources_data.origin_color("web"), no_file=bool(u.get("no_file")),
                   version=(_("could not check") if u.get("error") and not u.get("no_file") else
                            f"{u['old']} → {u['new']}" if u["new"] else _("{old} → file changed").format(old=u["old"])))
              for u in (f["web"] or [])]),
            ("firmware", _("Firmware"),
             [dict(kind="firmware", name=u["name"], version=f"{u['version']} → {u['new_version']}",
                   where=" · ".join(x for x in (u.get("release_vendor") or u.get("vendor"), "LVFS") if x), data=u)
              for u in (f.get("firmware") or [])]),
        ]
        total, select = 0, None
        for key, label, rows in groups:
            if not rows:
                continue
            title = f"{label} · {len(rows)}"  # how many, as the titles of the groups of the other lists
            hdr = QListWidgetItem(title)  # (the text: read by screen readers)
            hdr.setData(ROW_ROLE, {"header": title})
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            self.up_list.addItem(hdr)
            for row in rows:
                it = QListWidgetItem()
                it.setText(row["name"])  # typing on the list finds a row
                it.setData(ROW_ROLE, row)
                speak(it, self._spoken(row))
                # the row elides long names and versions: the tooltip has them whole
                it.setToolTip(tip_text(f"{row['name']}\n{row['where']}" if row.get("error") else
                                       "\n".join(x for x in (row["name"], row["version"], row["where"]) if x)))
                if row.get("error"):
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                else:
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(kept.get(row_key(row), arrives))
                    total += 1
                self.up_list.addItem(it)
                if row_key(row) == cur_key or select is None:
                    select = it if row_key(row) == cur_key or select is None else select
        self.up_list.blockSignals(False)
        if select is not None and self.up_list.currentItem() is None:
            self.up_list.setCurrentItem(select)
        if self._list_at is not None:  # where it was: choosing the row again had scrolled it into sight
            self.up_list.doItemsLayout()
            self.up_list.verticalScrollBar().setValue(self._list_at)
            if not self.up_pending:
                self._list_at = None
        if not hasattr(self, "_desk_icons"):
            self._desk_icons = {}
        names = sorted({r["name"] for _k, _l, rows in groups for r in rows if r["kind"] in ("repo", "web")}
                       - set(self._desk_icons))
        if names:
            run_async(appicons.desktop_icons, names, on_done=self._icons_loaded)
        busy = bool(self.up_pending)
        self.up_count.setText(str(total))
        self.up_count.setVisible(total > 0)
        counts = {key: sum(1 for r in rows if not r.get("error")) for key, _l, rows in groups}
        if not busy:  # the sidebar shows the count too: "Updates (4)"
            self.ctx.set_badge(self.key, str(total) if total else "")
        self._counted_last = dict(counts, total=total, busy=busy, pending=sorted(self.up_pending),
                                  errors=dict(self.up_errors),
                                  flatpak_ids=[u.get("application") for u in (f["flatpak"] or [])], run=None)
        from ..tray import _part_name
        errors = [f"{_part_name(k)}: {v[:120]}" if k != "repo" or len(self.up_errors) > 1 else v[:160]
                  for k, v in self.up_errors.items()]
        unsure = bool(errors) or any(r.get("error") for _k, _l, rows in groups for r in rows)
        if busy:
            text = _("Looking…") if self._progress is None else ""  # (the band says it)
        elif total:
            text = ""  # the green number next to the title says it (a line less: the list keeps its room)
            self.up_count.setToolTip(ngettext("{n} update waiting.", "{n} updates waiting.", total).format(n=total))
        elif unsure:  # nobody knows about the part that could not be asked
            text = _("No updates found.")
            if not self.up_list.count():
                self.details.show_simple(text, _("Not everything could be looked at."), icon("data-warning", "dialog-warning"), "")
        else:
            text = _("Everything is up to date.")
            self.details.show_simple(_("Everything is up to date."), "", icon("checkmark", "dialog-ok"), "")
        if errors:
            text = (text + "  " + _("(could not look: {error})").format(error="; ".join(errors))).strip()
        self._show_looked()
        if self._asking:
            text = _("Asking the repositories for what is new…") if self._progress is None else ""
        self._say(text)
        self._total = total
        self._tw_words()
        self._counted_last["run"] = total  # "Update everything (97)…" on the Home page: every row
        self.counted.emit(dict(self._counted_last))
        self._ticks_changed()
        nothing_new = False
        if not busy and self._look is not None and not self._asking:
            seen = self._look["before"]
            nothing_new = all(look_key(r) in seen for r in self._rows_now())
            self._tell_look(self._rows_now())
            self._plan_labels()
        self._place_focus(had, busy, nothing_new)
        if not busy and self._waiting_list is not None:
            QTimer.singleShot(0, lambda: self._list_ready() if self._waiting_list is not None else None)
        if not busy and self._open_when_ready:
            fn, self._open_when_ready = self._open_when_ready, None
            QTimer.singleShot(0, fn)

    def _place_focus(self, had, busy, nothing_new=False):
        """The keyboard after the list was filled. An empty list shows nothing and does nothing: "Look for new updates",
        the only thing that can be done then, gets it when the list, or a button that is gone now, had it (had). It also
        goes back there when it was pressed and nothing new was found."""
        empty = not self.up_list.count()
        self.up_list.setFocusPolicy(Qt.FocusPolicy.NoFocus if empty else self._list_focus)
        if busy or not had or self._asking:
            return
        moved, self._look_focus = self._look_focus, None
        fw = QApplication.focusWidget()
        if not self.isVisible() or fw is not None and fw is not moved and fw is not self and fw.isVisible() \
                and not self.isAncestorOf(fw):
            return  # somewhere else meanwhile
        if (empty or moved is not None and nothing_new) and self.look_btn.isVisible() and self.look_btn.isEnabled():
            self.look_btn.setFocus(Qt.FocusReason.ShortcutFocusReason)
        elif not empty and (fw is None or fw is self or not fw.isVisible()):
            self.up_list.setFocus(Qt.FocusReason.ShortcutFocusReason)

    # ------------------------------------------------ the ticks and the buttons under the list
    def _tick_rows(self):
        """(row, ticked) for every row that can be ticked."""
        out = []
        for i in range(self.up_list.count()):
            it = self.up_list.item(i)
            row = it.data(ROW_ROLE)
            if row and not row.get("header") and not row.get("error"):
                out.append((row, is_checked(it.checkState())))
        return out

    @staticmethod
    def _ticked_actions(rows):
        """The queue changes for these rows (the programs from the web are downloaded first: not here)."""
        out = []
        for row in rows:
            if row["kind"] == "repo":
                out.append(Action("install", row["name"]))
            elif row["kind"] == "flatpak":
                out.append(Action("flatpak-update", row["name"],
                                  installation=(row.get("data") or {}).get("installation") or "system"))
            elif row["kind"] == "firmware":
                u = row["data"]
                out.append(Action("firmware", u["id"], name=u["name"], version=u["new_version"]))
        return out

    # ------------------------------------------------ the package card
    def pkg_icon(self, d):
        name = self._desk_icons.get(d["name"]) if hasattr(self, "_desk_icons") else None
        if name:
            ic = QIcon(name) if name.startswith("/") else QIcon.fromTheme(name)
            if not ic.isNull():
                return ic
        return self.ctx.pages["packages"].pkg_icon(d)

    def _icons_loaded(self, icons, err):
        if icons:
            self._desk_icons.update(icons)
            self.refresh_icons()

    def refresh_icons(self):
        """The icons of the list and of the card, once there are more (MainWindow._catalog_loaded too)."""
        self.up_list.viewport().update()
        self.details.refresh_icon()

    def prepared_state(self, row):
        """What the prepared changes will do to the package or app of a row, in the words of Programs, or ""."""
        q = self.ctx.queue
        k, name = row["kind"], row["name"]
        if k in ("repo", "web"):
            st = q.state_of(name)
            if st == "install":
                return _("Prepared: to be updated")
            if st == "remove":
                return _("Prepared: to be removed")
            st = q.lock_state(name)
            if st:
                return _("Prepared: to be locked") if st == "lock" else _("Prepared: to be unlocked")
        elif k == "flatpak":
            st = q.flatpak_state(name, (row.get("data") or {}).get("installation") or None)
            if st == "flatpak-update":
                return _("Prepared: to be updated")
            if st == "flatpak-uninstall":
                return _("Prepared: to be removed")
        elif k == "firmware":
            fid = (row.get("data") or {}).get("id")
            if fid and any(a.target == fid for a in q.of("firmware")):
                return _("Prepared: to be updated")
        return ""

    def _respeak(self):
        """The words of every row for a screen reader again, after the prepared changes changed (when the page is seen)."""
        self._unspoken = not self.isVisible()
        if self._unspoken:
            return
        for i in range(self.up_list.count()):
            it = self.up_list.item(i)
            row = it.data(ROW_ROLE)
            if row and not row.get("header"):
                speak(it, self._spoken(row))

    @staticmethod
    def why_not(row):
        """In two words, why a row of the list has no tick."""
        return _("no file yet") if row.get("no_file") else _("could not check")

    def _spoken(self, row):
        """What a screen reader says of a row: the name and the versions in words, then where it comes from and
        what is prepared (the tick is the row's own state)."""
        if not row or row.get("header"):
            return None
        version = row.get("version") or ""
        if " → " in version:
            old, new = version.split(" → ", 1)
            version = _("from {old} to {new}").format(old=old, new=new)
        if row.get("error"):
            return row["name"], self.why_not(row) + (": " + row["where"] if row.get("where") else "")
        said = [_("comes from {where}").format(where=row["where"])] if row.get("where") else []
        state = self.prepared_state(row)
        if state:
            said.append(state)
        return ", ".join(x for x in (row["name"], version) if x), ", ".join(said)

    def row_icon(self, row):
        if row["kind"] == "firmware":
            return icon(*(row["data"].get("icons") or []), "computer", "cpu", "application-x-firmware")
        if row["kind"] == "flatpak":
            ic = QIcon.fromTheme(row["name"])
            if ic.isNull():
                path = appicons.flatpak_icon_file(row["name"])
                ic = QIcon(path) if path else icon("flatpak-discover", "package-x-generic")
            return ic
        return self.pkg_icon({"name": row["name"]})

    def _show_row(self, item):
        """Show this row's card at once (when the program selects it, not the user moving through the list)."""
        self._row_timer.stop()
        self._show_row_now(item)

    def _show_row_now(self, item):
        row = item.data(ROW_ROLE) if item else None
        if not row or row.get("header"):
            return
        self.details.set_custom(None)
        if row.get("error"):
            self._detail_for = None
            self.details.show_simple(row["name"], self.why_not(row), self.row_icon(row), html.escape(row["where"]))
            return
        if row["kind"] == "firmware":
            self._show_firmware(row)
            return
        if row["kind"] == "flatpak":
            self._detail_for = None
            u = row["data"]
            e = html.escape
            rows = [(_("New version"), f"<b>{e(u.get('version') or '')}</b>"), (_("Branch"), e(u.get("branch") or "")),
                    (_("Comes from"), e(u.get("origin") or ""))]
            # an application ID is one long word: it may break after its dots, or the card would not get narrower
            # than it (and the page would get wider than a narrow window)
            self.details.show_simple(row["name"].replace(".", ".\u200b"), _("Flatpak app"), self.row_icon(row),
                                     table(rows))
            return
        name = row["name"]
        if getattr(self, "_detail_for", None) == (row["kind"], name) and self.details.current \
                and self.details.current["name"] == name:
            return  # already shown (the list was only filled again)
        self._detail_for = (row["kind"], name)
        u = row["data"]
        # what is known already shows at once; the search (a few seconds) completes the card later
        old = u.get("old") or ""
        quick = {"name": name, "kind": "package", "summary": "", "versions": [], "best": None,
                 "installed": {"edition": old, "arch": u.get("arch", ""), "repo": "", "status": "installed"}
                 if old else None}
        overrides = {}
        if row["kind"] == "web":
            overrides = {"from": u["where"],
                         "new": u["new"] or _("the file changed: download it to see its version")}
        self.details.load(quick, overrides)
        run_async(backend.search, name, exact=True, on_done=lambda res, err, r=row: self._row_package(r, res, err))

    def _show_firmware(self, row):
        """The firmware card: Information / What changes / All devices."""
        u = row["data"]
        self._detail_for = ("firmware", row["name"])
        esc = html.escape
        rows = [(_("You have"), esc(u["version"])), (_("New version"), f"<b>{esc(u['new_version'])}</b>")]
        if u.get("size"):
            rows.append((_("Size"), esc(human_size(u["size"]))))
        rows.append((_("Comes from"), esc(_("LVFS (fwupd.org), where {vendor} publishes its firmware").format(
            vendor=u.get("release_vendor") or u.get("vendor") or "?"))))
        rows.append((_("Installed"), esc(_("when the computer restarts, before Linux starts") if u.get("needs_reboot")
                                        else _("at once, while you work"))))
        if u.get("urgency") in ("high", "critical"):
            rows.append((_("Urgency"), f"<b style='color:{RED}'>{esc(_('high: install it soon'))}</b>"))
        warn = WARN_HTML.format(text=esc(_("Plug in the charger and do not switch the computer off while it "
                                           "updates.")))
        # the exact command the queue runs (txqueue: firmware), shown whole
        cmd = Step("fwupdmgr", ["update", u["id"], "--assume-yes", "--no-reboot-check", "--no-unreported-check"])
        cmd_html = f"<p style='color:{GREY};font-family:monospace'>{esc(cmd.display())}</p>"
        tabs = []
        what = u.get("description") or u.get("release_summary") or ""
        if what:
            tabs.append((_("What changes"), "<p>" + "<br>".join(esc(x) for x in what.split("\n") if x.strip()) + "</p>"))
        if getattr(self, "_fw_devices", None):
            items = "".join(f"<li>{esc(d['name'])} <span style='color:{GREY}'>{esc(d['version'])}</span></li>"
                            for d in self._fw_devices)
            tabs.append((_("All devices"), f"<p>{esc(_('Every device fwupd knows'))}</p><ul>{items}</ul>"))
        elif firmware.available():
            tabs.append((_("All devices"), f"<i>{esc(_('Loading…'))}</i>"))
            if not getattr(self, "_fw_devices_asked", False):
                self._fw_devices_asked = True
                run_async(firmware.devices, on_done=lambda res, err, r=row: self._fw_devices_loaded(r, res))
        self.details.show_simple(u["name"], u.get("release_summary") or u.get("vendor") or _("Firmware"),
                                 self.row_icon(row), table(rows) + warn + cmd_html, tabs)

    def _fw_devices_loaded(self, row, res):
        self._fw_devices = res or []
        if getattr(self, "_detail_for", None) == ("firmware", row["name"]):
            tab = self.details.tabs.currentIndex()
            self._show_firmware(row)
            self.details.tabs.setCurrentIndex(tab)  # stay on the tab that was open

    def _row_package(self, row, res, err):
        if getattr(self, "_detail_for", None) != (row["kind"], row["name"]):
            return  # another row was selected meanwhile
        d = next((x for x in res or [] if x["name"] == row["name"]), None)
        if d is not None:
            self.details.refine(d)

    def _up_double(self, item):
        row = item.data(ROW_ROLE)
        if row and row.get("kind") == "web":
            self.ctx.go("websources")

    def tick_to_here(self, i, on, shift):
        """A click on the box of row i. With Shift, every row from the last one that was clicked is ticked (or
        unticked) as this one, in one go. False: only this row, which its delegate ticks."""
        lst = self.up_list
        rows = [lst.item(k).data(ROW_ROLE) or {} for k in range(lst.count())]
        last, self._ticked_last = self._ticked_last, row_key(rows[i])
        if not shift or last is None:
            return False
        ticks = [k for k, r in enumerate(rows) if r and not r.get("header") and not r.get("error")]
        start = next((k for k in ticks if row_key(rows[k]) == last), None)
        if start is None or start == i:
            return False
        lst.blockSignals(True)
        try:
            for k in ticks:
                if min(start, i) <= k <= max(start, i):
                    lst.item(k).setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
        finally:
            lst.blockSignals(False)
        lst.viewport().update()
        self._ticks_changed()
        return True

    def set_all_ticked(self, on):
        """Tick (or untick) every row that can be ticked, in one go: one repaint, no card loaded per row."""
        state = Qt.CheckState.Checked if on else Qt.CheckState.Unchecked
        self.up_list.blockSignals(True)
        try:
            for i in range(self.up_list.count()):
                it = self.up_list.item(i)
                row = it.data(ROW_ROLE)
                if row and not row.get("header") and not row.get("error"):
                    it.setCheckState(state)
        finally:
            self.up_list.blockSignals(False)
        self.up_list.viewport().update()
        self._ticks_changed()

    # ------------------------------------------------ (2.0.1, ratoli 20) the right button on a row
    def row_menu(self, item=None, pos=None):
        """The menu of a row: the row is chosen and its card shown at once, and the card's buttons open in a menu
        (contextmenu.from_buttons: the same words, icons and tooltips; never the green ones). item None: the current
        row (the Menu key, Shift+F10); pos: where, in the list's viewport (under the row when None). Nothing on a
        group title or an empty place. Returns the menu, or None."""
        lst = self.up_list
        if item is None:
            item = lst.currentItem()
            pos = None
        row = item.data(ROW_ROLE) if item is not None else None
        if not row or row.get("header"):
            return None
        if lst.currentItem() is not item:
            lst.setCurrentItem(item)
        self._show_row(item)  # at once: the buttons are those of this row
        if pos is None:
            r = lst.visualItemRect(item)
            pos = QPoint(r.left() + 48, r.bottom() - 6)
        menu = self._flatpak_menu(row) if row["kind"] == "flatpak" else \
            contextmenu.from_buttons(self, self.details.offered(), hidden=True)
        return contextmenu.show(menu, lst.viewport(), pos)

    def _flatpak_menu(self, row):
        """The card of a Flatpak app has no buttons here: its menu does what its card in Programs does, and opens it."""
        app = row["name"]
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        a = menu.addAction(icon("system-software-update"), dots(_("Update {name}").format(name=amp(app))),
                           lambda: self.update_flatpak(app, app, (row.get("data") or {}).get("installation"),
                                                       parent=self))
        a.setToolTip(_("Opens a window that says what will happen, step by step, and asks you. Nothing changes until you "
                       "say yes."))
        show = getattr(self.ctx, "show_program", None)
        if show is not None:
            a = menu.addAction(icon("go-next"), _("Show {name} in Programs").format(name=amp(app)), lambda: show(app))
        return menu

    # ------------------------------------------------ dup simulation, in its own window
    def _build_dup_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(_("Simulate updating everything"))  # opened from Settings › The routine
        dlg.resize(820, 560)
        dl = QVBoxLayout(dlg)
        t = flow_texts()  # on Leap the window simulates 'zypper update' (_apply_system when known later)
        self.dup_heading = heading(t["heading"], 1.3, dlg)
        dl.addWidget(self.dup_heading)
        s = self.ctx.settings
        # the same names as the options of the routine editor
        self._vendor_conf = self._read_vendor_conf()
        self.o_vendor = QCheckBox(_("Allow a change of vendor (--allow-vendor-change)"), dlg)
        self.o_vendor.setToolTip(t["vendor_tip"])
        self.o_vendor.setChecked(self._vendor_conf or self._routine_has("vendor-change"))
        self.o_norec = QCheckBox(_("Without recommended packages (--no-recommends)"), dlg)
        self.o_norec.setToolTip(_("Install only what the packages need, not what they suggest (--no-recommends)."))
        self.o_norec.setChecked(s["dup_no_recommends"] or self._routine_has("no-recommends"))
        self.o_down = QCheckBox(_("Allow downgrades (--allow-downgrade)"), dlg)
        self.o_down.setToolTip(_("Let zypper install an older version when a repository only has that one "
                                 "(--allow-downgrade)."))
        # dup allows downgrades unless told otherwise; 'zypper update' (Leap) does not: it starts unticked there
        self.o_down.setChecked(s["dup_allow_downgrade"] and distro.kind() != distro.LEAP)
        self.o_from = wheel_guard(QComboBox(dlg))  # (the wheel that scrolls by does not change where it updates from)
        self.o_from.addItem(_("From every enabled repository"), "")
        self.o_from.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.o_from.setMinimumContentsLength(12)
        opts = QGridLayout()
        opts.setHorizontalSpacing(24)
        opts.addWidget(self.o_vendor, 0, 0)
        opts.addWidget(self.o_norec, 0, 1)
        opts.addWidget(self.o_down, 1, 0)
        # "Only from:" is dup's --from: not on Leap ('zypper update' has no such option)
        self.o_from_row = QWidget(dlg)
        fr = QHBoxLayout(self.o_from_row)
        fr.setContentsMargins(0, 0, 0, 0)
        fr.addWidget(QLabel(_("Only from:"), self.o_from_row))
        fr.addWidget(self.o_from, 1)
        self.o_from_row.setVisible(distro.kind() != distro.LEAP)
        opts.addWidget(self.o_from_row, 1, 1)
        for cb in (self.o_norec, self.o_down):
            cb.toggled.connect(self._save_options)
        for cb in (self.o_vendor, self.o_norec, self.o_down):
            cb.toggled.connect(self._show_dup_cmd)
        self.o_from.currentIndexChanged.connect(self._show_dup_cmd)
        dl.addLayout(opts)
        # the exact commands the two buttons run, as they change with the options
        self.dup_cmd = QLabel(dlg)
        self.dup_cmd.setFont(mono())
        self.dup_cmd.setTextFormat(Qt.TextFormat.PlainText)
        self.dup_cmd.setWordWrap(True)
        self.dup_cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.dup_cmd.setStyleSheet("color: palette(placeholder-text);")
        dl.addWidget(self.dup_cmd)
        self.sim_lbl = muted(_("Programs from the web are not in it.") if adminsession.is_open() else
                             _("It asks for the administrator password. Programs from the web are not in it."), dlg)
        self.sim_lbl.setToolTip(_("zypper needs root even to simulate, and it does not know a program from the web "
                                  "until its file is downloaded."))
        dl.addWidget(self.sim_lbl)
        self.sim_tree = QTreeWidget(dlg)
        self.sim_tree.setHeaderLabels([_("Package"), _("Version"), _("Repository")])
        self.sim_tree.setAlternatingRowColors(True)
        dl.addWidget(self.sim_tree, 1)
        bb = QHBoxLayout()
        bb.addWidget(question.help_button(dlg, "update"))
        bb.addStretch(1)
        # Enter simulates (nothing changes); the real dup needs a click, and then its question answers No to Enter.
        # The green one is the one that changes the system (after its question), as everywhere.
        self.dup_run_btn = button(_("Update everything with these options…"), "system-software-update",
                                  lambda: self.run_dup(), primary=True)
        self.dup_run_btn.setAutoDefault(False)
        self.dup_sim_btn = button(_("Simulate updating everything"), "media-playback-start",
                                  lambda: self.simulate_dup())
        self.dup_sim_btn.setDefault(True)
        close_btn = button(_("Close"), None, dlg.close)
        close_btn.setAutoDefault(False)
        close_btn.setToolTip(_("Closes this window. Nothing changes."))
        # as in the questions: Close, then what it does, the green one at the right end
        for b in (close_btn, self.dup_sim_btn, self.dup_run_btn):
            bb.addWidget(b)
        dl.addLayout(bb)
        self._show_dup_cmd()
        return dlg

    @staticmethod
    def _read_vendor_conf():
        """solver.dupAllowVendorChange as libzypp reads it now (zypp.conf and its drop-ins). On Leap, whose window
        runs 'zypper update', solver.allowVendorChange (Zypp Desk does not write it: read as it is)."""
        try:
            if distro.kind() != distro.LEAP:
                return zyppconf.read_effective()["solver.dupAllowVendorChange"]["value"] == "true"
            value = None
            for _path, values in zyppconf.Snapshot().files():
                if "solver.allowVendorChange" in values:
                    value = values["solver.allowVendorChange"]
            return str(value).strip().lower() in ("true", "yes", "1", "on")
        except Exception:  # an unreadable file: libzypp's own default
            return False

    def open_dup(self):
        if not self.dup_dialog.isVisible():
            # as the routine does: what zypp.conf says, or the routine's own option (Settings › The routine);
            # the boxes are for this time only
            self._vendor_conf = self._read_vendor_conf()
            self.o_vendor.setChecked(self._vendor_conf or self._routine_has("vendor-change"))
            self.o_norec.setChecked(self.ctx.settings["dup_no_recommends"] or self._routine_has("no-recommends"))
            if distro.kind() != distro.LEAP:
                self.o_down.setChecked(self.ctx.settings["dup_allow_downgrade"])
            self._show_dup_cmd()
        self.dup_dialog.show()
        self.dup_dialog.raise_()
        self.dup_dialog.activateWindow()

    def reload(self):
        run_async(backend.repos, on_done=self._repos_loaded)
        run_async(backend.locks, on_done=self._locks_loaded)
        run_async(self._held_back, self.ctx.settings, on_done=self._held_back_ready)
        self.load_updates()

    @staticmethod
    def _held_back(settings):
        """In a thread: the locks Zypp Desk made to leave a problem as it was that still exist
        (problemgroups.temp_locks); none, without asking zypper, when no such lock was ever made."""
        if not settings.get("temp_locks"):
            return []
        return problemgroups.temp_locks(settings, backend.locks(), backend.repos())

    def _held_back_ready(self, records, err):
        records = [] if err else list(records or [])
        text = problemgroups.held_back_note(records)
        self.held_text.setText(text)
        self.held_btn.setText(ngettext("See it in Locks", "See them in Locks", len(records)))
        self.held_band.setVisible(bool(text))

    def _locks_loaded(self, locks, err):
        if not err:
            self.locked_names = {lk["name"] for lk in locks or []}
            self.details.refresh()

    def _repos_loaded(self, repos, err):
        if err:
            return
        self._repos = repos  # for the question before the dup: how old the Tumbleweed version is
        # "Only from:" keeps what you chose across the reloads, while the repository is
        # still there and enabled
        chosen = self.o_from.currentData()
        self.o_from.blockSignals(True)
        self.o_from.clear()
        self.o_from.addItem(_("From every enabled repository"), "")
        for r in sorted((r for r in repos if r["enabled"]), key=lambda r: r["name"].lower()):
            self.o_from.addItem(r["name"], r["alias"])
        self.o_from.setCurrentIndex(max(0, self.o_from.findData(chosen)) if chosen else 0)
        self.o_from.blockSignals(False)
        self._show_dup_cmd()

    def _save_options(self):
        # (2.0) the boxes of this window are for this time only: each option is kept only in Settings › The routine
        # and Settings › Installing and removing, and the window starts from there (open_dup)
        pass

    def _routine_has(self, opt):
        """Whether the routine has this option of the editor in its dup steps (Settings › The routine)."""
        from .settings_routine import has_option, items_of
        try:
            return has_option(items_of(self.routine_text()), opt)
        except Exception:  # a routine the editor cannot split: as zypp.conf says
            return False

    def dup_args(self):
        leap = distro.kind() == distro.LEAP
        args = ["update" if leap else "dist-upgrade"]  # Leap is never updated with dup
        vendor = self.o_vendor.isChecked()
        if vendor != self._vendor_conf:  # the same as zypp.conf: no option, as in the routine
            args.append("--allow-vendor-change" if vendor else "--no-allow-vendor-change")
        if self.o_norec.isChecked():
            args.append("--no-recommends")
        if not leap:
            args.append("--allow-downgrade" if self.o_down.isChecked() else "--no-allow-downgrade")
        elif self.o_down.isChecked():  # update's own default is no downgrades: an option only when ticked
            args.append("--allow-downgrade")
        if self.o_from.currentData() and not leap:
            args += ["--from", self.o_from.currentData()]
        return args

    def _dup_steps(self, args=None):
        """(simulation, real run): the commands the two buttons run, made in one place so that what the window
        shows is exactly what runs."""
        args = list(self.dup_args() if args is None else args)
        sim = Step("zypper", ["--xmlout", "-n", *args, "--dry-run"], lang="C", capture=True)
        return sim, self._choice_steps(args)["now"]

    def _choice_steps(self, args):
        """The command of each answer of the question before the dup: update now, only download. On Leap "now" is
        the patches first (before), then 'zypper update' even if a patch could not be installed (as in the
        routine's ';')."""
        lic = ["--auto-agree-with-licenses"] if self.ctx.settings["apply_accept_licenses"] else []
        out = dict(now=Step("zypper", ["-n", "-v", *args, *lic]),
                   download=Step("zypper", ["-n", "-v", *args, "--download-only", *lic]), before=[])
        if args and args[0] == "update":
            out["before"] = [Step("zypper", ["-n", "-v", "patch", *lic], cond="always")]
            out["now"].cond = "always"
        return out

    def _show_dup_cmd(self, *_args):
        sim, run = self._dup_steps()
        before = self._choice_steps(list(self.dup_args()))["before"]  # on Leap, the patches first
        shown = " ; ".join(st.display() for st in before + [run])
        self.dup_cmd.setText(_("Simulate: {command}").format(command=sim.display()) + "\n"
                             + _("Run: {command}").format(command=shown))
        # the buttons' tooltips carry the exact commands, as the options change
        if hasattr(self, "dup_run_btn"):
            self.dup_run_btn.setToolTip(_("Updates the whole system with the options above. First it simulates the "
                                          "update (unless it was just simulated with these options), then it asks "
                                          "you with the numbers: how big it is and whether it fits on the disk.")
                                        + "\n" + shown)
            self.dup_sim_btn.setToolTip(_("Shows what updating the whole system with the options above would "
                                          "install, update or remove. Nothing changes.") + "\n" + sim.display())

    def _fresh_sim(self, args):
        """The last simulation of the dup, if it is recent, for these options and nothing has run since."""
        last = getattr(self, "_last_sim", None)
        if last and last[0] == tuple(args) and time.monotonic() - last[1] < SIM_FRESH_S:
            return last[2]
        return None

    def _any_run_finished(self, _ok):
        """Anything that ran (a routine, Apply, maintenance…) may have changed what the dup would do."""
        sim = getattr(self, "_sim_step", None)
        if not any(s is sim for s in self.ctx.runner.steps):
            self._last_sim = None
        QTimer.singleShot(0, self._plan_labels)  # the two buttons come back, however it ended (no password, stopped)

    def simulate_dup(self, args=None, then=None, seen=frozenset()):
        """Simulate the dup. then(result): called after a simulation that can go ahead (the question). seen: the
        problems this flow has already shown in the problem window (_resolve)."""
        if self.ctx.runner.busy or (then is None and self._flow_busy()):
            self.sim_lbl.setText(_("Wait until the current command finishes."))
            return
        args = tuple(self.dup_args() if args is None else args)
        st, _run = self._dup_steps(args)
        self._sim_step = st
        if self.ctx.run([st], flow_texts()["sim"], on_done=lambda ok: self._simulated(st, args, then, seen)):
            self.sim_lbl.setText(_("Simulating…"))

    @staticmethod
    def _solvable(res):
        """The problems of a simulation that the problem window can show: those with a solution, or all of them
        when there are many (with -n zypper gives solutions only for the first one; problemgroups makes a
        "leave it as it is" for each)."""
        all_items = res.get("problem_items") or []
        try:
            from ..problemgroups import MANY
        except ImportError:
            MANY = 4
        if len(all_items) >= MANY:
            return all_items
        return [p for p in all_items if any(x.get("possible") for x in p.get("solutions") or [])]

    def _simulated(self, st, args=None, then=None, seen=frozenset()):
        if getattr(self.ctx.runner, "stopped", False):  # "Stop now": zypper's output is cut, not a problem
            self.sim_lbl.setText(_("Stopped as you asked: nothing more was simulated, and nothing was changed."))
            return
        if st.code in (126, 127):
            self.sim_lbl.setText(_("Not simulated: the administrator password was not given."))
            return
        self.sim_tree.clear()
        res = parse_dry_run(st.output, source=flow_texts()["source"], code=st.code)
        # kept for the question only when there is something to do ("up to date" may change with a refresh)
        self._last_sim = ((tuple(args), time.monotonic(), res) if args is not None and res["ok"] and _changes(res)
                          else None)
        for line in summary_lines(res):
            self.ctx.terminal.view.note(line, "ok")
        self.sim_tree.clear()
        counts = []
        for key, label in CATEGORIES:
            items = res["groups"].get(key, [])
            if not items:
                continue
            counts.append(f"{label}: {len(items)}")
            top = QTreeWidgetItem(self.sim_tree, [f"{label} ({len(items)})"])
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            for it in items:
                ver = f"{it['old']} → {it['edition']}" if it["old"] else it["edition"]
                QTreeWidgetItem(top, [it["name"], ver, it["repo"]])
            top.setExpanded(len(items) <= 50)
        for c in range(3):
            self.sim_tree.resizeColumnToContents(c)
        if res["download"]:
            counts.append(_("Download: {size}").format(size=human_size(res["download"])))
        if res["disk"]:
            counts.append(disk_text(res["disk"]))
        items = self._solvable(res)
        if items:
            self.sim_lbl.setText(problem_text(res))
            QTimer.singleShot(0, lambda: self._resolve(items, args, then, seen=seen))
        elif res["problems"]:
            self.sim_lbl.setText(problem_text(res, 5))
        elif not counts:
            self.sim_lbl.setText(_("Nothing to do: the system is up to date."))
        else:
            self.sim_lbl.setText(_("Nothing has been changed.") + "  " + "  ·  ".join(counts))
            if then is not None:
                QTimer.singleShot(0, lambda: then(res))

    def _resolve(self, items, args=None, then=None, job=None, seen=frozenset()):
        """The dup cannot go on: choose a solution; it runs at once (a lock, a removal), then simulate again.
        job: the routine's job when the routine runs in parts (the window opens over the page, and after the
        solutions the routine's dup is simulated again and goes on). seen: without a job, the problems this flow
        has already shown (a job keeps them itself)."""
        try:
            from .problems import ProblemDialog
        except ImportError:
            return
        if job is not None and (job.get("routine") or "rest" in job) and not job.get("auto_tried") \
                and self._clean_wanted() and "--" not in job["args"]:
            names = unneeded.replaceable(items)
            if names:
                job["auto_tried"] = True  # once: if it comes back, the problem window decides
                self._between(job, _("Looking whether anything will need {names} after the update…").format(
                    names=join_list(names)))
                self._job_async(unneeded.unused_after_update, names, dict(self.ctx.settings), job["args"],
                                self._read_vendor_conf(),
                                on_done=lambda res, err: self._auto_keep(items, job, names, res, err))
                return
        # The same problems again after a solution that ran: the solution changed nothing (zypper may do nothing
        # and end well). Asking again would go round for ever: stop here.
        key = problems_key(items)
        shown = job.setdefault("seen", set()) if job is not None else set(seen)
        if key in shown:
            text = _("The solution you chose did not solve it: zypper still finds the same problem. Zypp Desk "
                     "stops here so as not to ask the same thing again, and the update has not been done. The "
                     "terminal shows what the solution did.")
            self.ctx.terminal.view.note(text, "error")
            if job is None:
                self.sim_lbl.setText(text)
            else:
                self._job_end(job, text)
            return
        shown.add(key)
        if job is None:
            seen = frozenset(shown)
            parent, say, again = self.dup_dialog, self.sim_lbl.setText, (lambda: self.simulate_dup(args, then, seen))
        else:
            parent, say, again = self, job["say"], job["resimulate"]
        # the routine that stopped on a problem says that it carries on (_routine_problem)
        dlg = ProblemDialog(items, parent, apply_label=(job or {}).get("apply_label") or _("Do it now and simulate "
                                                                                          "again"),
                            note=(job or {}).get("note") or flow_texts()["resolve_note"], now=True)
        # (in the middle of a job nobody has just asked for this window: it waits while you write)
        alone = job is not None and isinstance(dlg, QWidget)
        accepted = dlg.exec() if not alone or question.comes_alone(dlg) else 0
        chosen = dlg.chosen()
        wait = getattr(dlg, "wait_requested", False)
        dlg.deleteLater()
        notice = getattr(self.ctx, "_job", None)
        if not accepted and notice is not None:
            notice.left_open = True  # you closed it: the notice at the end does not say that it failed
        if wait:  # on another computer nothing reminds (problems.remind_tomorrow)
            say(_("Zypp Desk will remind you tomorrow morning. Nothing has been changed.") if can_remind() else
                _("Nothing has been changed."))
            if job is not None:
                job["end"]()
            return
        if accepted:
            self._apply_solutions(chosen, again)
        elif job is not None:
            job["cancel"]()
            job["end"]()

    def _auto_keep(self, items, job, names, res, err):
        """unneeded.unused_after_update() answered: nothing will need these packages after the update, so they
        are kept as they are during it (a lock with a comment, remembered with remove_after) and removed at the end
        with what is no longer needed; otherwise the problem window, as always."""
        view = self.ctx.terminal.view
        if self._stopped_meanwhile(job):
            return
        if job.get("boxes"):
            self._hold_window(False)
        if err is not None or not res or not res.get("ok"):
            why = str(err) if err is not None else (res or {}).get("why") or ""
            view.note(_("Zypp Desk does not solve it on its own ({why}): choose a solution.").format(why=why), "info")
            self._resolve(items, job=job)
            return
        n = len(names)
        view.note(ngettext("{names} is in no repository any more, and after the update nothing will need it. No "
                           "need to ask you: it stays as it is while the update runs, and it is removed at the end, "
                           "with what is no longer needed.",
                           "{names} are in no repository any more, and after the update nothing will need them. No "
                           "need to ask you: they stay as they are while the update runs, and they are removed at "
                           "the end, with what is no longer needed.", n).format(names=join_list(names)), "info")
        why = re.sub(r"\s+", " ", (items[0].get("text") if items else "") or "").strip()[:400]
        now = int(time.time())
        problemgroups.remember_temp_locks(self.ctx.settings, [
            dict(spec=x, type="package", repo="", added=now, tw=False, why=why, remove_after=True) for x in names])
        job["auto_note"] = ngettext(
            "The update goes on. {names} will not be needed after the update: Zypp Desk removes it at the end, "
            "without asking you.", "The update goes on. {names} will not be needed after the update: Zypp Desk "
            "removes them at the end, without asking you.", n).format(names=join_list(names))
        job["say"](job["auto_note"])
        end = job["end"]

        def end_unlocking():  # the update will not run (the window closed, no password…): the lock goes now
            end()
            QTimer.singleShot(0, lambda: self._unlock_kept(names))
        job["end"] = end_unlocking
        step = Step("zypper", ["-n", "addlock", "-m", unneeded.lock_comment(now), "--", *names])

        def done(ok):
            if ok:
                job["resimulate"]()
                return
            problemgroups.forget_temp_locks(self.ctx.settings, names)
            self._job_end(job, _("The chosen solution did not run: nothing has been installed."))
        if not self.ctx.run([step], _("Keep it until the update ends"), on_done=done):
            problemgroups.forget_temp_locks(self.ctx.settings, names)
            self._job_end(job, _("Wait until the current command finishes."))

    def _unlock_kept(self, names):
        """The routine ended without its update after _auto_keep locked these packages: the lock goes (it must not
        stay forgotten); they stay installed, and the next update looks at them again. If it cannot run now, the
        band's box shows them and the next routine unlocks them."""
        names = [n for n in names if n in set(unneeded.to_unlock(self.ctx.settings))]
        if not names or self.ctx.runner.busy or self._unlocking:  # (it may be this very unlock, asked twice)
            return
        self.ctx.terminal.view.note(_("The update did not end, so nothing is removed. Zypp Desk only takes away the "
                                      "lock it had put on {names} for it: the next update looks at it again.").format(
            names=join_list(names)), "info")

        def done(ok):
            self._unlocking = False
            if ok:
                unneeded.forget(self.ctx.settings, unlocked=names)
        self._unlocking = self.ctx.run([Step("zypper", ["-n", "removelock", "--", *names])],
                                       _("Take away the lock kept for the update"), on_done=done)

    def _unlock_left(self, then=None):
        """The update ended well but the lock it had put is still there (zypper was busy, no password…): once more."""
        names = unneeded.held(self.ctx.settings)
        if not names or self.ctx.runner.busy:
            if then is not None:
                then()
            return
        free = Step("zypper", ["-n", "removelock", "--", *names])
        free.releases = names  # (retired.step_done: it is not remembered any more)
        if not self.ctx.run([free], _("Take away the lock kept for the update"),
                            on_done=lambda _ok: then and then()) and then is not None:
            then()

    def _apply_solutions(self, chosen, then):
        """MainWindow.apply_solutions for a dup: the problem window was the question, so it does not ask again
        (confirmed, when the main window knows that parameter)."""
        fn = self.ctx.apply_solutions
        kw = dict(then=then, now=True)
        try:
            if "confirmed" in inspect.signature(fn).parameters:
                kw["confirmed"] = True
        except (TypeError, ValueError):
            pass
        fn(chosen, **kw)

    # ------------------------------------------------ the real dup: first the question, with the numbers
    # A "job" is one real upgrade from its simulation to its run: the dup of the dup window, or the routine's dup
    # when the routine goes in parts. dict(args (the simulation's arguments), now, download (Steps), opts (for
    # the parts: heaps.update_options), parent (of the question), say(text), post (steps after the dup: the rest
    # of the routine), done(ok), resimulate(), cancel(), end() (the band goes back to the saved routine), routine
    # (bool)).
    def run_dup(self):
        if self.ctx.runner.busy:
            self.sim_lbl.setText(_("Wait until the current command finishes."))
            return
        if self._flow_busy():
            return  # the question is on its way
        args = tuple(self.dup_args())
        steps = self._choice_steps(list(args))
        job = dict(args=args, now=steps["now"], download=steps["download"], before=steps["before"],
                   opts=heaps.update_options(args, self.ctx.settings["apply_accept_licenses"]), parent=self.dup_dialog,
                   say=self.sim_lbl.setText, post=[], done=self._dup_done, resimulate=self.run_dup, end=lambda: None,
                   cancel=lambda: self.sim_lbl.setText(_("Nothing has been changed.")), routine=False)
        res = self._fresh_sim(args)
        if res is not None:
            self._prepare_question(job, res)
            return
        # the question needs the numbers: simulate first (the same password is remembered for the real run)
        self.simulate_dup(args, then=lambda r: self._prepare_question(job, r))

    def _job_end(self, job, text):
        """The job ends here without running the update: nothing more is on its way."""
        self._dup_asking = False
        job["say"](text)
        job["end"]()

    def _prepare_question(self, job, res):
        self._dup_asking = True
        self._between(job, _("Looking at the free space…"))
        self._job_async(self._question_facts, job, res, getattr(self, "_repos", None), dict(self.ctx.settings),
                        on_done=lambda x, err: self._facts_ready(job, *(x if not err else (res, {}))))

    def _question_facts(self, job, res, repos, settings):
        """(the simulation without what stays, dup_facts() of it), in a thread. zypper simulated without the lock that
        keeps what is yours when openSUSE has retired its name (retired.py): job["stays"], what it would have taken."""
        upd = job.get("upd")
        if retired.is_dup(job["now"]):  # looked at now: the lists have been refreshed since the window
            if upd is None:
                job["keep"] = retired.look_again(settings, [a for a in job["args"] if a.startswith("-")])
            elif upd.names is None:
                have = {x[0] for x in upd.keep}
                upd.keep = upd.keep + [x for x in retired.look_again(settings, upd.question()[2], upd.let_go)
                                       if x[0] not in have]
        names = set(self._held(job))
        gone = [x["name"] for x in (res.get("groups") or {}).get("to-remove") or [] if x["name"] in names]
        shielded = {x[0] for x in (upd.keep if upd is not None else job.get("keep") or []) if x[2] == "protected"}
        job["stays"], job["safe"] = [n for n in gone if n not in shielded], [n for n in gone if n in shielded]
        res = retired.without(res, gone)
        return res, dup_facts(res, repos)

    def _facts_ready(self, job, res, facts):
        kept = [*(job.get("stays") or []), *(job.get("safe") or [])]
        if kept and job.get("upd") is None:  # zypper's simulation, in the terminal, says that they go
            self.ctx.terminal.view.note(retired.stays_text(kept), "info")
        if self._stopped_meanwhile(job):
            return
        if job.get("parts"):
            self._plan_parts(job, res, facts)
            return
        plan = facts.get("plan")
        if plan and plan["feasible"]:
            self._check_parts(job, res, facts, plan, {})  # the question comes once every part is checked
            return
        self._ask(job, res, facts)

    def _ask(self, job, res, facts):
        if job.get("boxes"):
            self._hold_window(False)  # the question waits for you: nothing works meanwhile
        try:
            if self.ctx.runner.busy:
                job["say"](_("Wait until the current command finishes."))
                job["end"]()
                return
            space, plan = facts.get("space"), facts.get("plan")
            cleaning = free_steps(space["free"]) if space else []
            parts = part_steps(plan, job["opts"]) + [final_step(job["now"])] if plan and plan["feasible"] else []
            dlg = dup_question(job["parent"], res, dict(now=job["now"], download=job["download"], parts=parts,
                                                        free=cleaning, after=self._job_after(job),
                                                        what=job.get("what") or [], before=job.get("before") or [],
                                                        hold=self._held(job), stale=unneeded.held(self.ctx.settings),
                                                        **{k: job.get(k) or [] for k in ("stays", "safe")}),
                               facts)
            key = dlg.exec()
            dlg.deleteLater()
        finally:
            self._dup_asking = False
        t = flow_texts()
        if key == "now":
            before = list(job.get("before") or [])  # on Leap, the patches first
            self._run_job(job, before + [job["now"]], t["now"] if before else _("zypper dup"))
        elif key == "parts":
            self._run_parts(job, plan)
        elif key == "download":
            self._other_boxes(job)
            self._job_run(job, mirrors.insert([_copy(job["download"])], self.ctx.settings, None,
                                              _("before the download")), t["download"],
                          lambda ok: self._downloaded(job, ok))
        elif key == "remind":
            self._remind_tomorrow(job)
        elif key == "free":
            self._other_boxes(job)
            self._job_run(job, cleaning, _("Free up space"), lambda ok: self._job_freed(job, cleaning))
        elif key == "history":
            job["cancel"]()
            job["end"]()
            if not job["routine"]:
                self.dup_dialog.hide()  # History is in the main window, under the dup window
            self.ctx.go("history")
            win = self.window()
            win.raise_()
            win.activateWindow()
        else:
            job["cancel"]()
            job["end"]()

    def _other_boxes(self, job):
        """What you chose is not the update: its run shows its own boxes."""
        strip = self._strip()
        if job.get("boxes") and strip is not None:
            strip.clear_plan()

    @staticmethod
    def _job_after(job):
        """The steps after the update: the rest of the routine, then what is ticked that the routine does not
        update (each of those even if the step before failed, as after the routine)."""
        return list(job["post"]) + list(job.get("extra") or [])

    def _parts_stopped(self, job, parts):
        """Which part stopped, and that its downloads stay."""
        n = len(parts)
        i = next((k for k, st in enumerate(parts, 1) if st.state == "failed"), None)
        if i is None:
            return  # stopped before the parts, or after them
        text = _("The update in parts stopped at part {i} of {n}: the parts after it and the full update did not "
                 "run. What it downloaded and did not install stays in the package cache, so the next try does "
                 "not download it again.").format(i=i, n=n)
        self.ctx.terminal.view.note(text, "info")
        label = self.result_lbl if job["routine"] else self.sim_lbl
        job["say"]((label.text() + "\n" + text).strip())

    # ------------------------------------------------ in parts: every part is simulated before the question
    def _part_sim_step(self, names, opts):
        args = heaps.part_args(names, opts)
        i = args.index("--")
        glob = list(opts.get("globals") or ())
        return Step("zypper", ["--xmlout", "-n", *glob, *args[:i], "--dry-run", *args[i:]], lang="C", capture=True,
                    cond="always",
                    shown=heaps.shown(["zypper", "--xmlout", "-n", *glob, *args[:i], "--dry-run", "--"], names, _more))

    def _plan_parts(self, job, res, facts):
        """In the parts chosen in the window: what goes in each one (in a thread: rpm)."""
        space = facts.get("space")
        if not space:
            self._job_end(job, _("The free space could not be read, so the update cannot be split into parts. "
                                 "Nothing has been changed."))
            return
        self._dup_asking = True
        self._between(job, _("Working out the parts…"))
        # (every part is simulated before it runs, so its size is sure: less room to spare is enough)
        space = dict(space, margin=min(space["margin"], diskspace.spare(space["root"]["total"])))
        self._job_async(heaps.plan_in, res, space, job["parts"],
                        on_done=lambda p, err: self._parts_planned(job, res, facts, space, p, err))

    def _parts_planned(self, job, res, facts, space, p, err):
        """Every part is checked with a simulation, then they run. When it cannot be split: all at once if it fits (it was
        asked for in parts, but there is nothing to split), else the question that says why, and what can be done."""
        self._dup_asking = False
        if self._stopped_meanwhile(job):
            return
        if err is not None:
            self._job_end(job, _("The parts could not be worked out: {error}").format(error=err))
            return
        note = self.ctx.terminal.view.note
        if p and p["feasible"] and len(p["parts"]) >= 2:
            space = dict(space, part_cap=p["part_cap"])  # a plan made again by review() keeps the size
            self._check_parts(job, res, dict(facts, space=space, plan=p), p, {})
            return
        if facts["space"]["fits"]:
            note(_("What is new cannot be split into parts, and it fits on the disk: it is done all at once."), "info")
            self._run_job(job, list(job.get("before") or []) + [job["now"]], flow_texts()["now"])
            return
        if p and not p["feasible"] and not (facts.get("plan") or {}).get("feasible") and not facts["space"].get("fits_tight"):
            facts = dict(facts, space=space, plan=p)  # what is missing, with the same room to spare as the first window
        self._ask(job, res, dict(facts, plan=facts.get("plan") or p))

    def _check_parts(self, job, res, facts, p, sims):
        """Simulate every part of plan p that is not simulated yet, all in one run (dry runs: nothing changes, and
        the password given for the simulation of the dup is still remembered). Then heaps.review(): what needs
        a decision goes to the final dup, the plan is made again with the real sizes, and a part that does not
        fit is cut in two; the new parts are simulated in turn. Only then the question."""
        todo = [part for part in p["parts"] if heaps.part_key(part["names"]) not in sims]
        if not todo:
            self._parts_measured(job, res, facts, p, sims, {}, None)
            return
        steps = [self._part_sim_step(part["names"], job["opts"]) for part in todo]
        n = len(steps)
        if job.get("boxes"):
            for st in steps:
                st.phase = updatejob.work_name()
            if job.get("parts"):
                self._how_many_parts(job, len(p["parts"]))
                self._parts_boxes(job, len(p["parts"]))
        if self._job_run(job, steps, ngettext("Simulation of {n} part", "Simulation of {n} parts", n).format(n=n),
                         lambda ok: self._parts_simulated(job, res, facts, p, sims, todo, steps)):
            text = ngettext("Checking the part with a simulation…", "Checking each of the {n} parts with a simulation…",
                            n) if job.get("parts") else \
                ngettext("Checking the part with a simulation before asking…",
                         "Checking each of the {n} parts with a simulation before asking…", n)
            job["say"]("\n".join(x for x in (job.get("parts_note"), text.format(n=n)) if x))

    def _how_many_parts(self, job, n):
        """On a disk with very little room there may be more parts than the ones chosen: said where you look."""
        job["parts_note"] = "" if n == job["parts"] else ngettext(
            "With the room there is on the disk, it goes in {n} part.",
            "With the room there is on the disk, it goes in {n} parts.", n).format(n=_n(n))

    def _parts_simulated(self, job, res, facts, p, sims, todo, steps):
        if getattr(self.ctx.runner, "stopped", False):  # "Stop now" while the parts were checked
            self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was changed."))
            return
        if any(st.code in (126, 127) or st.state == "skipped" for st in steps):
            self._job_end(job, _("Not simulated: the administrator password was not given."))
            return
        new = []
        for part, st in zip(todo, steps):
            r = parse_dry_run(st.output, source="zypper update", code=st.code)
            new.append((heaps.part_key(part["names"]), r))
        self._between(job, _("Working out the parts…"))
        self._job_async(self._measure_parts, new, bool(facts.get("snapshots")),
                        on_done=lambda m, err: self._parts_measured(job, res, facts, p, sims, m, err))

    @staticmethod
    def _measure_parts(new, snapshots):
        """{key: dict(res, download, growth)}: what each simulated part needs (rpm as the user, in a thread)."""
        out = {}
        for key, r in new:
            download, growth = heaps.part_need(r, snapshots) if not r["problems"] else (0, 0)
            out[key] = dict(res=r, download=download, growth=growth)
        return out

    def _parts_measured(self, job, res, facts, p, sims, m, err):
        if self._stopped_meanwhile(job):
            return
        if err or m is None:
            self._job_end(job, _("Nothing has been changed.") + (f" ({err})" if err else ""))
            return
        sims.update(m)
        try:
            out = heaps.review(p, sims, res, facts["space"])
        except Exception as e:  # the check is a help: without it there is no update in parts
            out = dict(action="stop", moved=[], plan=dict(p, feasible=False, reason="error", error=str(e)))
        if out["moved"]:
            self.ctx.terminal.view.note(
                _("Left to the full update at the end (their update needs a decision): {names}").format(
                    names=", ".join(out["moved"])), "info")
        if out["action"] == "again":
            self._check_parts(job, res, facts, out["plan"], sims)
            return
        if out["action"] == "stop" and out["plan"].get("reason") == "error":
            self._job_end(job, _("zypper could not simulate a part of the update, so nothing has been changed:")
                          + "\n" + str(out["plan"].get("error") or "")[:600])
            return
        if job.get("parts"):
            # you already chose the parts: each one is checked, so they run (or it says why they cannot)
            if out["action"] == "run":
                self._run_parts(job, out["plan"])
            else:
                self.ctx.terminal.view.note(_("It cannot be done in these parts: checking them with simulations "
                                              "showed that they do not work on their own. The next question says "
                                              "what can be done."), "info")
                self._ask(job, res, dict(facts, plan=out["plan"]))
            return
        self._ask(job, res, dict(facts, plan=out["plan"]))

    def _run_parts(self, job, plan):
        """The parts (each one only if the one before worked), then the full update (also
        only if they all worked), then the rest of the routine."""
        steps = part_steps(plan, job["opts"]) + [final_step(job["now"])]
        n = len(plan["parts"])
        if job.get("parts"):
            self._how_many_parts(job, n)
            if job["parts_note"]:
                self.ctx.terminal.view.note(job["parts_note"], "info")
        self._run_job(job, steps, flow_texts()["parts"](n), parts=n)

    # ------------------------------------------------ the other answers
    def _remind_tomorrow(self, job):
        """"Remind me tomorrow": the tray icon reminds. It is started when it is not running, or nobody would
        remind; update_reminder_reason tells it what to say."""
        when = tomorrow_morning()
        s = self.ctx.settings
        s["update_reminder_at"] = when
        s["update_reminder_reason"] = "big"
        try:
            s.save()
        except OSError as e:
            self._job_end(job, _("Nothing has been changed. The reminder could not be saved: {error}").format(
                error=e))
            return
        from .. import tray
        try:
            reminds = tray.poke("reload") or tray.start_tray()  # a running tray reads the settings again
        except Exception:
            reminds = False
        at = QLocale().toString(QDateTime.fromSecsSinceEpoch(when).time(), QLocale.FormatType.ShortFormat)
        if reminds:
            self._job_end(job, _("Nothing has been changed. You will be reminded tomorrow at {time}.").format(time=at))
        else:
            self._job_end(job, _("Nothing has been changed. The tray icon, which reminds you, could not be started: "
                                 "look at the update again tomorrow."))

    def _downloaded(self, job, ok):
        self._last_sim = None  # what is left to download is not what it was
        if not job["routine"]:
            self.sim_tree.clear()
        self._job_end(job, _("Downloaded. When you are ready, run the update: it will not download it again.")
                      if ok else _("The download stopped with errors: look at the terminal."))

    def _job_freed(self, job, cleaning):
        self._last_sim = None
        if any(st.code in (126, 127) for st in cleaning):
            self._job_end(job, _("Nothing was freed: the administrator password was not given."))
            return
        self._after_change()  # old kernels may have gone
        job["say"](_("Simulating the update again…"))
        QTimer.singleShot(0, job["resimulate"])  # new numbers, and the question again

    def _dup_done(self, ok):
        # the simulation shown is old now
        self._last_sim = None
        self.sim_tree.clear()
        t = flow_texts()
        self.sim_lbl.setText(t["finished"] if ok else t["failed"])
        # a lock it had put for this update, and that is still there, goes now
        QTimer.singleShot(0, self._unlock_left if ok else lambda: self._unlock_kept(unneeded.held(self.ctx.settings)))
        self._after_change()
