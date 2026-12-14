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

import shiboken6
from PySide6.QtCore import (QDateTime, QEvent, QLocale, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer,
                            Signal)
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QLayout, QListWidget, QListWidgetItem, QMenu, QPushButton, QSizePolicy,
                               QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import (appicons, backend, contextmenu, diskspace, distro, firmware, flatpak, heaps, host, mirrors,
               problemgroups, protect, question, repostate, routine, unneeded, websources, zyppconf)
from ..i18n import _, ngettext, pgettext
from ..txqueue import Action
from ..runner import PKEXEC_CANCELLED, Step, helper_version
from ..simulation import (CATEGORIES, SimulationDialog, disk_text, human_size, merge_results, parse_dry_run,
                          problems_key, summary_lines, why_not_simulated)
from ..style import BLUE, GREEN, ORANGE, PURPLE, RED
from ..tasks import run_async
from ..ui import Card, Chip, ElidedLabel, FlowLayout, Page, RoomSplitter, button, heading, icon, mono, muted
from .markbar import paint_check
from . import sources_data
from .pkgdetails import PackageDetails, table
from .programlist import first_last, keyboard_link, speak
from .twnews import TumbleweedBand
from . import workstrip

FIRMWARE_COLOR = "#16a085"
ORIGIN_COLORS = {"repo": BLUE, "flatpak": PURPLE, "web": ORANGE, "firmware": FIRMWARE_COLOR}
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
    for attr in ("band_title", "band_cmd", "extra", "phase", "trust", "optional", "notice_name"):
        if hasattr(st, attr):
            setattr(new, attr, getattr(st, attr))
    return new


def _more(n):
    return _("… and {n} more").format(n=_n(n))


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
                         _("Then, in the same run, what you ticked that the routine does not update"),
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
        st.phase = workstrip.part_phase(i)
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
    (what "now" runs first: on Leap the patches)): the commands each answer runs; facts: dup_facts() (with the plan
    that heaps.review() checked). Returns a question.Question
    whose exec() gives 'now', 'download', 'parts', 'free', 'remind', 'history', 'no' or None; its .kind is 'D' (the usual one), 'G' (big, or a brand-new Tumbleweed) or 'H' (it
    does not fit on the disk with room to spare: in parts, or not at all)."""
    space = facts.get("space")
    download = _download(res)
    after = [st.display() for st in steps.get("after") or []]
    now = [st.display() for st in steps.get("before") or []] + [steps["now"].display()]  # "Update everything now"
    then = [extras_item(steps["what"])] if steps.get("what") else []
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
                         _("Free up space soon, for example by deleting old snapshots in History.")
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
                text += " " + _("Free up space first, for example by deleting old snapshots in History.")
            elif not steps.get("free"):
                text += " " + _("Free up space first.")
            rows.append((RED, _("Even in parts there is not enough room"), text))
        extra = [_space_box(_("There is little room on the system disk"), root,
                            space["need_all"] if space["same"] else space["growth"], caption, rows),
                 change_summary(res)] + then
        cmds = []
        if feasible:
            cmds.append((_("Yes, update in parts:"), [st.display() for st in steps["parts"]] + after))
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


def _number_icon(n, color=GREEN):
    """A coloured circle with a number in it: the icon of a part ("Part 2 · …")."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(4, 4, 56, 56)
    f = QFont()
    f.setBold(True)
    f.setPixelSize(30)
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(QRect(0, 0, 64, 64), Qt.AlignmentFlag.AlignCenter, _n(n))
    p.end()
    return QIcon(pm)


def _part_names(res, names):
    """'Firefox, LibreOffice and 39 more.' for the packages of a part (as change_items says it)."""
    wanted = set(names)
    hl = highlights([it for it in res.get("groups", {}).get("to-upgrade", []) if it["name"] in wanted])
    if not hl:
        hl = sorted(names)[:3]
    rest = len(names) - len(hl)
    if rest > 0:
        return ngettext("{names} and {n} more.", "{names} and {n} more.", rest).format(names=", ".join(hl), n=_n(rest))
    return ", ".join(hl) + "."


def parts_question(parent, res, facts, choices, opts, now, after=(), what=(), system=None):
    """"Update in parts?" from "Update in parts…": the changes, whether it would fit at once, in how many parts
    (choices: {number of parts: heaps.plan_in() plan}, 2 when it can), what goes in each one, how to do it in two
    goes, and the commands. after: the steps that run after the full update (the rest of the routine, then what is
    ticked that the routine does not update); what: those ticked ones in words. exec() gives 'parts' (yes), 'no'
    or None; .chosen is the number of parts."""
    space = facts["space"]
    hs = human_size
    counts = sorted(choices)
    if space["fits"]:
        need = space["need_all"] if space["same"] else space["growth"]
        rows = [(GREEN, _("There is room to do it all at once"),
                 _("It needs about {need} and there are {free} free: it does not need parts, but you can do it in "
                   "parts anyway.").format(need=hs(need), free=hs(space["root"]["free"])))]
    else:
        rows = [(ORANGE, _("There is not enough room to download it all at once"),
                 ngettext("So it goes in parts: at least {n}.", "So it goes in parts: at least {n}.",
                          counts[0]).format(n=_n(counts[0])))]
    status = question.reasons(None, rows)

    chooser = QWidget()
    ch = QHBoxLayout(chooser)
    ch.setContentsMargins(0, 2, 0, 2)
    ch.setSpacing(8)
    ch.addWidget(question.label(_("In how many parts?"), bold=True, wrap=False))
    group = QButtonGroup(chooser)
    group.setExclusive(True)
    default = 2 if 2 in choices else counts[0]
    chips = {}
    for n in counts:
        c = Chip(_n(n), n == default, chooser)
        c.setToolTip(ngettext("Do it in {n} part", "Do it in {n} parts", n).format(n=_n(n)))
        group.addButton(c)
        ch.addWidget(c)
        chips[n] = c
    ch.addWidget(question.label(_("The more parts, the smaller each one, and the more places to stop."),
                                small=True, muted=True), 1)

    parts_box = QWidget()
    pv = QVBoxLayout(parts_box)
    pv.setContentsMargins(0, 0, 0, 0)
    pv.setSpacing(10)

    dlg = question.Question(
        parent, _("Update in parts?"), icon_name="system-software-update",
        items=change_items(res, short=True), extra=[status, chooser, parts_box],
        means=_("each part is downloaded whole before it is installed: if a download fails, nothing of that part is "
                "installed, and the computer stays as the part before left it. To do it in two goes, press “Stop "
                "after this step” while the first part runs: it stops when that part ends. Do the rest another "
                "day with “Update everything…”. Until then the computer is half updated: better not leave it like "
                "that for many days."),
        commands_=["…"], buttons=[("no", _("Not yet"), False), ("parts", "", True)], width=760,
        help_topic="update")
    dlg.chosen = default

    def show(n):
        dlg.chosen = n
        plan = choices[n]
        while pv.count():
            w = pv.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for i, part in enumerate(plan["parts"], 1):
            names = part["names"]
            pv.addWidget(question.item(
                _number_icon(i),
                ngettext("Part {i} · {count} package · {size} to download",
                         "Part {i} · {count} packages · {size} to download", len(names)).format(
                    i=_n(i), count=_n(len(names)), size=hs(part["download"])),
                _part_names(res, names), more=sorted(names)))
        pv.addWidget(question.item(
            "system-software-update", flow_texts(system)["at_end"],
            _("It finishes what is left: what cannot be updated on its own, and what changed in the meantime.")))
        if what:
            pv.addWidget(extras_item(what))
        steps = part_steps(plan, opts) + [final_step(now, system)] + list(after)
        dlg.set_commands([st.display() for st in steps])
        yes = dlg.buttons["parts"]
        yes.setText(ngettext("Yes, in {n} part", "Yes, in {n} parts", n).format(n=_n(n)))
        yes.setToolTip(_("Each part is checked with a simulation first; then they run one after another, and a "
                         "normal update finishes."))

    for n, c in chips.items():
        c.toggled.connect(lambda on, k=n: on and show(k))
    show(default)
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
    rows = [(ORANGE, _("Your routine downloads the whole update first"),
             size_text.format(size=hs(info["threshold"]), free=hs(info["free_now"]))),
            (GREEN, _("This time it can go in parts"),
             _("First the repositories are refreshed. Then the update is simulated and split into parts that fit, "
               "and you are asked before anything is installed. Your saved routine does not change."))]
    tip = _("To know exactly how much room it needs, simulate it first with “Simulate updating everything…”.")
    extra = [_space_box(_("There is little room on the system disk"), root, 0, caption, rows, tip)]
    cmds = [(_("Yes, update in parts:"), list(parts)), (_("Run the routine as usual:"), [st.display() for st in usual])]
    free_btn = None
    if cleaning:
        card, free_btn = free_card(info["free"], _("Then the free space is checked again, and your routine runs."))
        extra.append(card)
        cmds.append((_("First, free up space:"), [st.display() for st in cleaning]))
    dlg = question.Question(parent, _("Little room on the disk: run the routine in parts?"),
                            icon_name="drive-harddisk|computer", extra=extra, commands_=cmds,
                            buttons=[("no", _("Not yet"), False), ("usual", _("Run the routine as usual"), False),
                                     ("parts", _("Yes, update in parts"), True)], width=740, help_topic="update")
    if free_btn is not None:
        free_btn.clicked.connect(lambda: dlg.press("free"))
    return dlg


# ------------------------------------------------------------------ a new Leap version
def move_facts(found):
    """What the question about moving to a new Leap needs (in a thread: files, rpm, statvfs): dict(fixed
    (distro.repos_fixed_to: repositories that would stay on the old version), helper (the installed helper's
    version), power (power_state()), snapshots (snapper takes one before))."""
    facts = dict(fixed=[], helper=None, power=(None, None), snapshots=False)
    for key, fn in (("fixed", lambda: distro.repos_fixed_to(found["current"])), ("helper", helper_version),
                    ("power", power_state), ("snapshots", diskspace.snapshots_in_use)):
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
    steps = distro.move_steps(new)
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
    else:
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
NAME_MAX = 18


def tick_labels(rows):
    """(simulate, to the queue, only) labels for the ticked rows: "Simulate only digikam", "Prepare digikam",
    "Only digikam"; with several, the count ("Simulate the 3 ticked")."""
    n = len(rows)
    if n == 0:
        return _("Simulate the ticked ones"), _("Prepare the ticked ones"), _("Only the ticked ones")
    if n == 1 and len(rows[0]["name"]) <= NAME_MAX:
        name = rows[0]["name"]
        return (_("Simulate only {name}").format(name=name), _("Prepare {name}").format(name=name),
                _("Only {name}").format(name=name))
    if n == 1:
        return _("Simulate the ticked one"), _("Prepare the ticked one"), _("Only the ticked one")
    return (ngettext("Simulate the {n} ticked", "Simulate the {n} ticked", n).format(n=_n(n)),
            ngettext("Prepare the {n} ticked", "Prepare the {n} ticked", n).format(n=_n(n)),
            ngettext("Only the {n} ticked", "Only the {n} ticked", n).format(n=_n(n)))


def names_text(rows, limit=4):
    """'digikam, showfoto and kdenlive', or 'digikam, showfoto, kdenlive, gimp and 3 more'."""
    names = [r["name"] for r in rows]
    if len(names) <= limit:
        return join_list(names)
    rest = len(names) - limit
    return ngettext("{names} and {n} more", "{names} and {n} more", rest).format(names=", ".join(names[:limit]),
                                                                                n=_n(rest))


def whole_question(parent, ticked, beyond, whole, steps, queue_cmds, extra=(), what=()):
    """Before "Update everything" when some rows are ticked and the routine would also update rows you
    unticked: the routine does not look at the ticks. ticked: the ticked rows; beyond: the unticked rows it
    updates too; whole: how many rows the routine updates; steps: the routine; queue_cmds: the queue's commands
    for the ticked ones; extra: the steps that "Update everything" runs after the routine for what is ticked and
    the routine does not update, and what: all those ticked ones in words (also the programs from the web, which
    are downloaded after it). exec() gives 'no' (Enter), 'only' (the ticked ones go to the queue, then the usual
    Apply question), 'all' or None."""
    n_t, n_b = len(ticked), len(beyond)
    _sim, _queue, only = tick_labels(ticked)
    items = [
        question.item("checkbox|emblem-checked|dialog-ok",
                      ngettext("You ticked {n} update", "You ticked {n} updates", n_t).format(n=_n(n_t)),
                      names_text(ticked), more=[r["name"] for r in ticked] if n_t > 4 else None),
        question.item("system-software-update",
                      ngettext("Your routine updates everything: {n} update",
                               "Your routine updates everything: {n} updates", whole).format(n=_n(whole)),
                      ngettext("The {n} you unticked is updated too: {names}.",
                               "The {n} you unticked are updated too: {names}.", n_b).format(
                          n=_n(n_b), names=names_text(beyond)),
                      more=[r["name"] for r in beyond] if n_b > 4 else None),
    ]
    if what:
        items.append(extras_item(what))
        means = _("“Update everything” runs your routine as it is, which does not look at the ticks, and then, in "
                  "the same run, what you ticked that the routine does not update. To update only what you ticked, "
                  "choose “{only}”: it is prepared, and you are asked before anything changes.").format(
            only=only)
        all_tip = _("Runs your routine now, which updates the whole system, and then what you ticked that it does "
                    "not update:")
    else:
        means = _("“Update everything” runs your routine as it is, and the routine does not look at the ticks. To "
                  "update only what you ticked, choose “{only}”: it is prepared, and you are asked before "
                  "anything changes.").format(only=only)
        all_tip = _("Runs your routine now, which updates the whole system:")
    run = [st.display() for st in list(steps) + list(extra)]
    cmds = [(_("Yes, update everything:"), run)]
    if queue_cmds:
        cmds.append((_("{only}, through the prepared changes:").format(only=only), list(queue_cmds)))
    return question.Question(parent, _("Update the whole system?"), items=items, means=means, commands_=cmds,
                             buttons=[("no", _("Not yet"), False, question.NOT_YET_TIP()),
                                      ("only", only, False,
                                       _("Prepares {names}, then asks you as usual before anything "
                                         "changes.").format(names=names_text(ticked))),
                                      ("all", _("Yes, update everything"), True, all_tip + "\n" + "\n".join(run))],
                             width=680, help_topic="update")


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
            p.setPen(pal.placeholderText().color())
            p.drawText(r.adjusted(8, 0, 0, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom, row["header"])
            p.restore()
            return
        if option.state & QStyle.StateFlag.State_Selected:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(39, 174, 96, 60))
            p.drawRoundedRect(r, 10, 10)
        elif option.state & QStyle.StateFlag.State_MouseOver:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(39, 174, 96, 22))
            p.drawRoundedRect(r, 10, 10)
        x = r.left()
        if not row.get("error"):
            cr = QRectF(self.check_rect(r))
            if is_checked(index.data(Qt.ItemDataRole.CheckStateRole)):
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(GREEN))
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
        pill = row["where"] if not row.get("error") else _("could not check")
        pill = sfm.elidedText(pill, Qt.TextElideMode.ElideMiddle, 230)
        pw = sfm.horizontalAdvance(pill) + 18
        color = QColor("#7f8c8d" if row.get("error") else ORIGIN_COLORS.get(row["kind"], BLUE))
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
        bg = QColor(color)
        bg.setAlpha(40)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(pr, pr.height() // 2, pr.height() // 2)
        p.setPen(color)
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
        p.setFont(mono())
        p.setPen(pal.placeholderText().color())
        p.drawText(QRect(tx, r.top() + 26, low, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(mono()).elidedText(row["version"], Qt.TextElideMode.ElideRight, low))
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
            model.setData(index, Qt.CheckState.Unchecked if on else Qt.CheckState.Checked,
                          Qt.ItemDataRole.CheckStateRole)
            return True
        return False

STATE_STYLE = {
    "pending": ("", "palette(mid)", ""),
    "running": ("…", "palette(highlight)", "rgba(61,174,233,0.14)"),
    "done": ("✓", "#27ae60", "rgba(39,174,96,0.08)"),
    "failed": ("✕", "#da4453", "rgba(218,68,83,0.08)"),
    "skipped": ("–", "palette(mid)", ""),
    # "Stop after this step" was pressed: this step will not run
    "stopping": ("–", ORANGE, "rgba(246,116,0,0.10)"),
    # zypper stopped on a dependency problem: the problem window is open (_routine_problem)
    "problem": ("!", ORANGE, "rgba(246,116,0,0.10)"),
    # an optional step that did not work: nothing is wrong with the run (the servers' test)
    "warning": ("!", ORANGE, "rgba(246,116,0,0.10)"),
}
# "Will stop after this step": the pressed Stop button keeps saying what it set, in orange, until the run ends
STOPPING_CSS = (f"QPushButton:disabled {{ color: {ORANGE}; border: 1px solid {ORANGE}; border-radius: 7px; "
                "background: rgba(246, 116, 0, 0.12); padding: 5px 12px; }")


class StepBox(QFrame):
    def __init__(self, number, step, parent=None, elide=False):
        super().__init__(parent)
        self.setObjectName("step")
        self.number = number
        h = QHBoxLayout(self)
        h.setContentsMargins(10, 6, 10, 6)
        self.badge = QLabel(str(number), self)
        self.badge.setFixedSize(24, 24)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(self.badge, 0, Qt.AlignmentFlag.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(1)
        # a part of an update in parts says which part it is, and its command leaves the names to the tooltip and
        # the terminal
        title = QLabel(getattr(step, "band_title", None) or routine.describe(step), self)
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        title.setWordWrap(True)  # German titles are long: they wrap instead of widening the window
        self.title_lbl = title  # the folded band says the step by its title (UpdatesPage._fold_text)
        if elide:  # one line that ends with "…": long names (org.freedesktop.Platform…) must not widen the band
            cmd = ElidedLabel(getattr(step, "band_cmd", None) or step.display(), self)
        else:
            cmd = QLabel(getattr(step, "band_cmd", None) or step.display(), self)
            cmd.setWordWrap(True)
        cmd.setTextFormat(Qt.TextFormat.PlainText)
        cmd.setFont(mono())
        cmd.setStyleSheet("color: palette(link);")
        cmd.setToolTip(step.display())
        self.cmd_lbl = cmd
        if elide:
            cmd.set_full_text(cmd.full_text())  # the tooltip stays the whole command
            cmd.setToolTip(step.display())
        nb = "\u00a0"  # keep "( ; )" together when the line wraps
        cond = (_("runs even if the previous one failed ( ; )").replace("( ; )", f"({nb};{nb})")
                if step.cond == "always" and number > 1 else
                _("only if the previous one worked ( && )").replace("( && )", f"({nb}&&{nb})")
                if step.cond == "success" else "")
        self.state_lbl = muted(cond, self)
        v.addWidget(title)
        v.addWidget(cmd)
        v.addWidget(self.state_lbl)
        h.addLayout(v, 1)
        self.set_state("pending")

    def set_state(self, state, text=None):
        self.state = state
        self._fill = None
        mark, border, bg = STATE_STYLE.get(state, STATE_STYLE["pending"])
        self.setStyleSheet(f"#step {{ border: 1px solid {border}; border-radius: 5px; background: {bg or 'none'}; }}")
        color = border if state != "pending" else "palette(highlight)"
        self.badge.setText(mark or str(self.number))
        self.badge.setStyleSheet(f"border-radius: 12px; background: {color}; color: white; font-weight: bold;")
        if text:
            self.state_lbl.setText(text)

    def set_fill(self, frac, text=None):
        """The box of the step that runs fills with blue from the left, as far as the step has gone (0–1): the same
        count as the "working" band at the bottom."""
        if self.state != "running":
            return
        a = max(0.0, min(1.0, float(frac)))
        if self._fill is not None and abs(a - self._fill) < 0.002:
            if text:
                self.state_lbl.setText(text)
            return
        self._fill = a
        full, empty = "rgba(61,174,233,0.34)", STATE_STYLE["running"][2]  # the part to go: the running box's own
        if a >= 0.999:  # two stops at 1.0 would make Qt draw a fade: full is one colour
            bg = full
        else:
            b = min(1.0, a + 0.0005)
            bg = (f"qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {full}, stop:{a:.4f} {full}, stop:{b:.4f} "
                  f"{empty}, stop:1 {empty})")
        self.setStyleSheet(f"#step {{ border: 1px solid palette(highlight); border-radius: 5px; background: {bg}; }}")
        if text:
            self.state_lbl.setText(text)


class ExtraStepBox(StepBox):
    """A box after the routine's own: what is ticked in the list and the routine does not update ("Update
    everything" does it after the routine, in the same run). Dashed while it waits; its command on one line."""

    def __init__(self, number, step, parent=None):
        super().__init__(number, step, parent, elide=True)

    def set_state(self, state, text=None):
        super().set_state(state, text)
        if state == "pending":
            self.setStyleSheet("#step { border: 1px dashed palette(highlight); border-radius: 5px; background: none; }")


class NoteBand(QFrame):
    """A note in a thin coloured frame: an icon, the text and a button, at its right; under the text, at the right,
    when the frame is narrow (a narrow window), so that the text keeps enough room to read."""

    NARROW = 620  # below this width the button goes under the text

    def __init__(self, ic, btn, color, parent=None):
        super().__init__(parent)
        self.setObjectName("noteband")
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


class _LaterNote:
    """A box of the band that is not a command: the programs from the web, downloaded and checked after the
    routine, which then go through the usual Apply question."""
    cond = "later"

    def __init__(self, title, cmd):
        self.band_title, self.band_cmd = title, cmd

    def display(self):
        return self.band_cmd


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
            p.setBrush(QColor(39, 174, 96, 22))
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


class BandLayout(QLayout):
    """The boxes of the routine band: one row of boxes that share its width, as a row of the same stretch does.
    When their narrowest widths do not fit in one row (a narrow window, long German words, a big font), they go on
    as a grid of two or more rows with columns of the same width, so that the page never gets wider than the
    window."""

    def __init__(self, parent=None, spacing=8):
        super().__init__(parent)
        self._items = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item):
        self._items.append(item)

    def insertWidget(self, index, widget):
        self.addWidget(widget)  # Qt makes its item, as for the others; then it moves to its place
        item = self._items.pop()
        self._items.insert(max(0, min(index, len(self._items))), item)
        self.invalidate()

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        if not 0 <= i < len(self._items):
            return None
        item = self._items.pop(i)
        self.invalidate()
        return item

    def expandingDirections(self):
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return self._arrange(QRect(0, 0, width, 0), apply=False)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        self._arrange(rect, apply=True)

    def _shown(self):
        return [it for it in self._items if not it.isEmpty()]

    def sizeHint(self):
        shown = self._shown()
        if not shown:
            return QSize(0, 0)
        return QSize(sum(it.sizeHint().width() for it in shown) + self._spacing * (len(shown) - 1),
                     max(it.sizeHint().height() for it in shown))

    def minimumSize(self):
        # one column, at the narrowest: the widest box's own minimum
        size = QSize(0, 0)
        for it in self._shown():
            size = size.expandedTo(it.minimumSize())
        return size

    def _rows(self, width):
        """[[(item, width)…]…]: one row when the minimum widths fit, else a grid with as many columns as fit,
        spread over rows of about the same length (5 boxes: 3 + 2, not 4 + 1)."""
        shown = self._shown()
        n = len(shown)
        if not n:
            return []
        sp = self._spacing
        mins = [it.minimumSize().width() for it in shown]
        if sum(mins) + sp * (n - 1) <= width:
            # one row, as a row of the same stretch: equal widths, but never less than a box's minimum
            fixed, free = {}, list(range(n))
            while True:
                room = width - sp * (n - 1) - sum(fixed.values())
                share = room // len(free) if free else 0
                over = [i for i in free if mins[i] > share]
                if not over:
                    break
                for i in over:
                    fixed[i] = mins[i]
                free = [i for i in free if i not in fixed]
            row, extra = [], room - share * len(free) if free else 0
            for i, it in enumerate(shown):
                w = fixed.get(i, share)
                if i in free and extra > 0:  # the pixels left over by the division
                    w += 1
                    extra -= 1
                row.append((it, w))
            return [row]
        cols = max(1, n - 1)
        while cols > 1 and (width - sp * (cols - 1)) // cols < max(mins):
            cols -= 1
        lines = math.ceil(n / cols)
        cols = math.ceil(n / lines)
        colw = max(max(mins), (width - sp * (cols - 1)) // cols)
        return [[(it, colw) for it in shown[k:k + cols]] for k in range(0, n, cols)]

    def _arrange(self, rect, apply):
        y = rect.y()
        rows = self._rows(rect.width())
        for k, row in enumerate(rows):
            height = max(it.heightForWidth(w) if it.hasHeightForWidth() else it.sizeHint().height()
                         for it, w in row)
            height = max([height] + [it.minimumSize().height() for it, _w in row])
            x = rect.x()
            for it, w in row:
                if apply:
                    it.setGeometry(QRect(QPoint(x, y), QSize(w, height)))
                x += w + self._spacing
            y += height + (self._spacing if k < len(rows) - 1 else 0)
        return y - rect.y()


class _Watch(QObject):
    """Calls fn when a watched widget is shown or hidden by the program (ShowToParent, HideToParent: also while its
    parent is hidden, and never when only the window is minimized or a parent folds)."""

    TYPES = (QEvent.Type.ShowToParent, QEvent.Type.HideToParent)

    def __init__(self, fn, parent):
        super().__init__(parent)
        self.fn = fn

    def eventFilter(self, obj, ev):
        if ev.type() in self.TYPES:
            self.fn()
        return False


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
        if t == QEvent.Type.KeyPress and obj is lst and (
                ev.key() == Qt.Key.Key_Menu
                or (ev.key() == Qt.Key.Key_F10 and ev.modifiers() & Qt.KeyboardModifier.ShiftModifier)):
            self.page.row_menu()
            return True
        return False


class TickedSimulationDialog(SimulationDialog):
    """The simulation of the ticked rows alone (2.0.1, huma M5: "Simulate the 3 ticked" prepared them too, and
    whoever only wanted to look found 121 changes in the bar at the bottom). Nothing is prepared: the window says
    so, closes with "Close", and its "Prepare the 3 ticked" closes with PREPARE. A solution chosen for a problem
    (RESOLVE) prepares them too: its locks run at once and the rest is prepared, as in the queue's simulation."""

    PREPARE = 4

    def __init__(self, result, command, simulated, not_simulated, prepare_label, prepare_tip, parent=None,
                 protected=()):
        super().__init__(result, command, can_apply=False, parent=parent, protected=protected,
                         problem_note=_("Choosing a solution also prepares the ticked updates. A lock or an unlock "
                                        "you choose runs at once (a simulation only knows the locks that exist); "
                                        "the rest is prepared."))
        self.apply_btn.hide()  # nothing is prepared: there is nothing to do from here
        lay = self.layout()
        text = ngettext("Simulated: the ticked update, alone. Nothing was prepared.",
                        "Simulated: the {n} ticked updates, alone. Nothing was prepared.", simulated).format(
            n=_n(simulated))
        if not_simulated:
            text += " " + ngettext("The other one cannot be simulated (a Flatpak app, a firmware update or a "
                                   "program from the web).",
                                   "The other {n} cannot be simulated (Flatpak apps, firmware, programs from the "
                                   "web).", not_simulated).format(n=_n(not_simulated))
        self.scope_lbl = question.label(text, muted=True)
        head = lay.itemAt(0).layout() if lay.count() else None
        col = head.itemAt(1).layout() if head is not None and head.count() > 1 else None
        if col is not None:  # under the title, as the queue's own "Simulated: all 3 prepared changes."
            col.addWidget(self.scope_lbl)
        else:
            lay.insertWidget(1, self.scope_lbl)
        for b in self.findChildren(QPushButton):
            if b.text() == _("Close (the prepared changes stay)"):
                b.setText(_("Close"))
                b.setToolTip(_("Nothing changes and nothing is prepared."))
            elif b.text() == _("Take the removals out"):
                b.hide()  # nothing was prepared: there is nothing to take out
        row = lay.itemAt(lay.count() - 1).layout()
        # it only prepares: never green, and Enter never presses it
        self.prepare_btn = QPushButton(icon("list-add"), prepare_label, self)
        self.prepare_btn.setAutoDefault(False)
        self.prepare_btn.setToolTip(prepare_tip)
        self.prepare_btn.clicked.connect(lambda: self.done(self.PREPARE))
        row.insertWidget(row.indexOf(self.apply_btn), self.prepare_btn)


class UpdatesPage(Page):
    key = "updates"
    title = _("Updates")
    icon_name = "system-software-update"
    # what the list found, each time it fills: {"total", "repo", "flatpak", "web", "firmware", "busy",
    # "pending" (parts still looking), "errors", "flatpak_ids", "run" (how many of them "Update everything" updates,
    # again when the ticks change it)}; the Home page shows the same numbers
    counted = Signal(object)

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)

        # ------------------------------------------------ routine: one band
        rc = Card(None, self)
        rc.lay.setContentsMargins(16, 10, 16, 10)
        head = QHBoxLayout()
        self.routine_lbl = heading(_("Your routine"), 1.05, self)  # the whole routine is in its tooltip
        head.addWidget(self.routine_lbl, 0, Qt.AlignmentFlag.AlignTop)
        info = QLabel(self)
        info.setPixmap(icon("help-about", "dialog-information").pixmap(18, 18))
        info.setToolTip(_("Nobody can answer zypper in the middle of a routine, so it runs with -n: it takes "
                          "its default answers (“yes, continue”) and stops without changing anything when you "
                          "would have to choose, for example in a conflict."))
        head.addWidget(info, 0, Qt.AlignmentFlag.AlignTop)
        self._head_info = info
        # (2.0.1, huma M6) while the terminal shows, the band and the new Tumbleweed fold into this line: a thin bar
        # cut in the routine's steps (done ✓, the one that runs filling as far as it has gone), and "Show it ▾"
        self.fold_lbl = workstrip.PhaseBar(self, labels=True)
        # the colours of the boxes: done green, the one that runs blue (STATE_STYLE, StepBox.set_fill), failed red
        self.fold_lbl.run_fill = QColor(61, 174, 233)
        self.fold_lbl.run_track = QColor(61, 174, 233, 46)
        self.fold_lbl.run_text = QColor(41, 128, 185)
        self.fold_lbl.setAccessibleName(_("Your routine, step by step"))
        self.fold_lbl.hide()
        head.addWidget(self.fold_lbl, 1, Qt.AlignmentFlag.AlignVCenter)
        self.fold_btn = button(_("Show it ▾"), None, self._toggle_fold)
        self.fold_btn.hide()
        head.addWidget(self.fold_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        self.edit_btn = button(_("Edit the routine…"), "document-edit", self.edit_routine)
        self.edit_btn.setToolTip(_("Change the steps of your routine, in a window. Nothing runs."))
        self.stop_btn = button(_("Stop after this step"), "media-playback-pause", self.stop_after_step)
        self.stop_btn.setToolTip(_("The step that runs now finishes; the steps after it do not run."))
        self.stop_btn.hide()  # it takes the place of Run while the routine runs
        # the routine updates the whole system, whatever is ticked in the list below: the label says so, and it
        # asks first when rows are unticked (update_everything)
        self.run_btn = button(_("Update everything…"), "system-software-update", self.update_everything,
                              primary=True)
        # (2.0.1, huma M5) one green button to update everything; its arrow holds the other two ways, which were
        # buttons of their own next to it: the dup window ("Simulate it first…", zypper dup --dry-run) and
        # "Update in parts…" (it asks first, as the green one does)
        self.more_btn = button("▾", None, self._open_more, primary=True)
        self.more_btn.setAccessibleName(_("More ways to update everything"))
        self.more_btn.setToolTip(_("More ways to update everything: simulate it first, or update in parts. Opens a "
                                   "menu; nothing changes."))
        # one button in two halves: square where they meet, a light line between them
        self.run_btn.setStyleSheet("QPushButton { border-top-right-radius: 0px; border-bottom-right-radius: 0px; }")
        self.more_btn.setStyleSheet("QPushButton { border-top-left-radius: 0px; border-bottom-left-radius: 0px; "
                                    "border-left: 1px solid rgba(255, 255, 255, 0.55); padding: 6px 9px; }")
        self.more_menu = QMenu(self)
        self.more_menu.setToolTipsVisible(True)
        # (the entries are asked of the menu each time, never kept: dup_act, parts_act)
        a = self.more_menu.addAction(icon("system-run"), _("Simulate it first…"), self.open_dup)
        a.setToolTip(flow_texts()["sim_tip"])  # zypper dup --dry-run (zypper update on Leap)
        # always there, whatever the free space: the routine's update split into the parts you choose (it asks
        # first)
        a = self.more_menu.addAction(icon("object-columns"), _("Update in parts…"), self.update_in_parts)
        a.setToolTip(_("Refreshes the repositories, simulates the update and lets you choose in how many parts to "
                       "do it. Each part is installed whole before the next one. Nothing changes until you say yes."))
        self.run_split = QWidget(self)
        rs = QHBoxLayout(self.run_split)
        rs.setContentsMargins(0, 0, 0, 0)
        rs.setSpacing(0)
        for b in (self.run_btn, self.more_btn):
            # the same height: the taller one (the icon) sets it for both
            b.setSizePolicy(b.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Preferred)
            rs.addWidget(b)
        self._stop_asked = False
        self._in_pre = False  # the refresh before an update in parts: after it, the update is simulated and asked
        # the buttons keep to the right and go on to a second line when the window is narrow (or in German), so
        # that the page never gets wider than the window
        btns = QWidget(self)
        flow = FlowLayout(btns, spacing=6, right=True)
        for b in (self.stop_btn, self.run_split):
            flow.addWidget(b)
        # (2.0) the routine is changed in one place, Settings › The routine: a link under the boxes says so; the
        # button stays (hidden) for what still calls it
        self.edit_btn.setParent(btns)
        self.edit_btn.hide()
        head.addWidget(btns, 1)
        self._head, self._head_btns = head, btns
        rc.lay.addLayout(head)
        # what folds: the boxes, the link to Settings and the line of the last result
        self.band_body = QWidget(self)
        body = QVBoxLayout(self.band_body)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(rc.lay.spacing())
        # the boxes share the band's width; when they do not fit, they go on to a second row (BandLayout)
        self.strip = BandLayout(spacing=8)
        body.addLayout(self.strip)
        self.edit_link = QLabel(self)
        self.edit_link.setTextFormat(Qt.TextFormat.RichText)
        self.edit_link.setWordWrap(True)
        self.edit_link.setText('<span style="color: palette(placeholder-text)">{}</span>'.format(
            html.escape(_("The steps and their options are changed in {where}.")).format(
                where='<a href="settings">{}</a>'.format(html.escape(_("⚙ Settings › The routine"))))))
        self.edit_link.setToolTip(_("Opens Settings at your routine: its steps, and what runs at the end."))
        self.edit_link.linkActivated.connect(lambda _h: self.edit_routine())
        # the link is a stop of Tab, and Enter opens it (it only opens Settings)
        keyboard_link(self.edit_link, _("⚙ Settings › The routine").replace("⚙", "").replace("›", ":").strip())
        body.addWidget(self.edit_link)
        self.result_lbl = QLabel("", self)
        self.result_lbl.setWordWrap(True)
        self.result_lbl.hide()
        body.addWidget(self.result_lbl)
        rc.lay.addWidget(self.band_body)
        lay.addWidget(rc)

        # ------------------------------------------------ the bands under the routine (they fold with it)
        self.news_host = QWidget(self)
        news = QVBoxLayout(self.news_host)
        news.setContentsMargins(0, 0, 0, 0)
        news.setSpacing(lay.spacing() if lay.spacing() >= 0 else 6)

        # ------------------------------------------------ Tumbleweed only: what the new version brings, how it goes
        self.tw_band = TumbleweedBand(ctx, self.news_host)
        news.addWidget(self.tw_band)

        # ------------------------------------------------ Leap only: a newer Leap is out (distro.check_new_leap)
        self.leap_band = QFrame(self.news_host)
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
        news.addWidget(self.leap_band)
        self.news_host.hide()  # shown when one of its bands is (_fold_apply)
        lay.addWidget(self.news_host)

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
        self.up_count.setStyleSheet(f"background: {GREEN}; color: white; border-radius: 9px; padding: 1px 8px;"
                                    " font-weight: bold;")
        self.up_count.hide()
        th.addWidget(self.up_count)
        lh.addWidget(title, 0, Qt.AlignmentFlag.AlignTop)
        # (2.0.1, huma M5) one button, where there were two ("Look again", which only read what the computer
        # already knew, and "Refresh the repositories"): a version just published shows only after a refresh, and
        # the page looks again by itself each time it is opened
        again = button(_("Refresh"), "view-refresh", self.refresh_and_look)
        again.setToolTip(_("Asks every repository for what is new (with the administrator password), then looks "
                           "for updates again. Nothing is installed.") + "\nzypper -n -v refresh")
        self.again_btn = again
        # to the right; on to a second line when the card is narrow (a big font, German)
        looks = QWidget(self)
        lf = FlowLayout(looks, spacing=6, right=True)
        lf.addWidget(again)
        lh.addWidget(looks, 1)
        title.setMinimumHeight(again.sizeHint().height())
        lc.lay.addLayout(lh)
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
        # the two buttons under the list name what they act on, as the ticks change
        self.up_list.itemChanged.connect(lambda _it: self._update_tick_buttons())
        lc.lay.addWidget(self.up_list, 1)
        # (2.0.1, huma M5) it only simulates: nothing goes to the bar at the bottom (its window can prepare them)
        self.up_sim_btn = button(_("Simulate the ticked ones"), "media-playback-start", self.simulate_ticked)
        # it only prepares: never the green one (the green one changes the system now)
        self.up_queue_btn = button(_("Prepare the ticked ones"), "list-add", lambda: self.queue_ticked())
        # "Prepared ✓" for a moment after a press, then the label that follows the ticks again
        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.setInterval(1600)
        self._flash.timeout.connect(self._update_tick_buttons)
        # under the list, side by side at the right; they name how many are ticked ("the 241 ticked"), and only
        # a card too narrow for both (a big font) puts the second one under the first
        acts = QWidget(self)
        af = FlowLayout(acts, spacing=6, right=True)
        af.addWidget(self.up_sim_btn)
        af.addWidget(self.up_queue_btn)
        lc.lay.addWidget(acts)
        self._total = 0

        dc = Card(None, self)
        dc.lay.setContentsMargins(10, 12, 12, 10)
        self.updates = {}
        self.locked_names = set()
        self.details = PackageDetails(self, ctx, dc)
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
        ctx.queue.changed.connect(self._update_tick_buttons)  # their tooltips say what the queue holds already
        ctx.queue.changed.connect(lambda: (self.up_list.viewport().update(), self._respeak()))  # "Prepared…"

        # ------------------------------------------------ the whole dup, in its own window
        self.dup_dialog = self._build_dup_dialog()

        self.boxes = []
        self.steps = []
        self._system_shown = distro.kind()  # what the words and the dup window say now ('' until known)
        self.show_routine()
        ctx.runner.step_started.connect(self._step_started)
        ctx.runner.step_finished.connect(self._step_finished)
        ctx.runner.finished.connect(self._any_run_finished)
        # (2.0.1, huma M6) the band folds while the terminal shows: the terminal, the bands under the routine and
        # the line of the last result say when they are shown or hidden; while folded, a slow look keeps its short
        # words up to date (what the boxes and the line say changes in many places)
        self._folded = self._unfolded = False
        self._fold_timer = QTimer(self)
        self._fold_timer.setInterval(150)  # (a step without a count: its piece of the bar keeps moving)
        self._fold_timer.timeout.connect(self._fold_text)
        self._watch = _Watch(self._fold_apply, self)
        term = getattr(ctx, "terminal", None)
        for wdg in ((term,) if isinstance(term, QWidget) else ()) + (self.tw_band, self.leap_band, self.result_lbl):
            wdg.installEventFilter(self._watch)
        self._fold_apply()
        # which openSUSE: on another computer it is read over ssh, in a thread; then the words, the routine and,
        # on Leap, whether a newer Leap is out
        run_async(distro.current, on_done=self._distro_read)

    # ------------------------------------------------ the openSUSE (distro.py)
    def routine_text(self):
        """The routine as it runs: the saved one; on Leap the usual one is Leap's (routine.effective)."""
        return routine.effective(self.ctx.settings["routine"])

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
        self.dup_act.setToolTip(t["sim_tip"])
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
        if not getattr(self, "_running", False) and not self._flow_busy():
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
        run_async(move_facts, found, on_done=lambda facts, err: self._move_asked(found, facts or {}))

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
        self.ctx.run(distro.move_steps(new), _("Move to Leap {version}").format(version=new),
                     on_done=lambda ok: self._moved(new, ok))

    def _moved(self, new, ok):
        if ok:
            self._routine_say(_("The move to Leap {version} finished. Restart the computer to start it.").format(
                version=new))
        else:
            self._routine_say(_("The move to Leap {version} stopped: look at the terminal. If it stopped after the "
                                "first command, refresh the repositories before you update as usual.").format(
                version=new))
        distro.reset()  # /etc/os-release says the new version now
        self._leap_asked = False
        self._new_leap_found = None
        self.leap_band.hide()
        self._after_change()
        run_async(distro.current, on_done=self._distro_read)

    # ------------------------------------------------ routine
    def show_routine(self):
        text = self.routine_text()
        self.routine_lbl.setToolTip(text)
        self.run_btn.setToolTip(_("Runs your routine, which updates the whole system, not only the ticked rows. "
                                  "It asks first when you unticked some of them.") + "\n" + text)
        try:
            steps, error = routine.parse(text), None
        except routine.RoutineError as e:
            steps, error = [], str(e)
        if getattr(self, "_running", False):
            # the routine changed while a run goes on (a file of another computer was opened): the band keeps
            # following this run's steps, and shows the new routine when it ends (_restore_band)
            self.steps = steps
            self._band_stale = True
            return
        self.steps = steps
        self._show_steps(steps)
        if error:
            self.strip.addWidget(QLabel(error, self))

    def _show_steps(self, steps, custom=False):
        """The band: one box per step (the saved routine, or this run's steps when it runs in parts: custom). A
        step done after the routine because it is ticked (.extra) gets a dashed box."""
        while self.strip.count():
            w = self.strip.takeAt(0).widget()
            if w:
                w.hide()  # out of sight at once: it is deleted only when the event loop gets to it
                w.deleteLater()
        self.boxes = []
        self._band_custom = custom
        self._band_stale = False
        for i, st in enumerate(steps, 1):
            box = (ExtraStepBox if getattr(st, "extra", False) else StepBox)(i, st, self)
            if getattr(st, "mirrors_test", False):
                self._test_box_look(box)
            self.boxes.append(box)
            self.strip.addWidget(box)
        self.extra_boxes = []
        self._extra_note = None
        self._clean_box = None
        self._clean_last = None  # the band is new: the removal's box waits again
        if not custom:
            self._show_extras()
        self._fold_text()

    def _web_box(self, number, web):
        """The dashed box for the ticked programs from the web, downloaded and checked after the run (the last one
        of the band)."""
        note = _LaterNote(ngettext("Then the ticked program from the web", "Then the {n} ticked programs from "
                                   "the web", len(web)).format(n=len(web)), ", ".join(web))
        box = ExtraStepBox(number, note, self)
        box.state_lbl.setText(_("downloaded and checked first; then the usual “Do it now…” question"))
        self.strip.addWidget(box)
        return box

    # ------------------------------------------------ what "Update everything" does after the routine
    def extra_rows(self):
        """The ticked rows the routine does not update: Flatpak apps when it has no "flatpak update", firmware when
        it has no "fwupdmgr update", and programs from the web, which no routine updates. "Update everything" does
        them after the routine, so that it does what its number says."""
        kinds = self.routine_kinds()
        return [row for row, on in self._tick_rows()
                if on and row["kind"] in ("flatpak", "firmware", "web") and row["kind"] not in kinds]

    def extra_plan(self):
        """(rows, steps, web names): the queue's own steps for the ticked Flatpak apps and firmware the routine does
        not update (each runs even if the step before failed: they do not depend on zypper), and the programs from
        the web, which are downloaded and checked after the routine and then go through the usual Apply question."""
        rows = self.extra_rows()
        acts = self._ticked_actions([r for r in rows if r["kind"] in ("flatpak", "firmware")])
        steps = []
        if acts:
            from ..txqueue import TxQueue
            q = TxQueue(getattr(self.ctx.queue, "settings", None) or self.ctx.settings)
            with q.batch():
                for a in acts:
                    q.add(a)
            steps = list(q.steps())
            for st in steps:
                st.cond = "always"
                # not the update itself: when only one of these fails, the notice at the end is not red
                st.optional = True
        return rows, steps, [r["name"] for r in rows if r["kind"] == "web"]

    def _show_extras(self):
        """The boxes after the routine's: what "Update everything" will also do (the ticked rows it does not
        update), and the green button's label and tooltip that say so. Again whenever the ticks or the list
        change. A run's band (and one made for a run in parts) keeps its boxes: they follow its steps."""
        if getattr(self, "_running", False) or getattr(self, "_band_custom", False):
            return
        for b in getattr(self, "extra_boxes", []) + [getattr(self, "_clean_box", None)]:
            if b is None or not shiboken6.isValid(b):
                continue
            self.strip.removeWidget(b)
            b.hide()
            b.deleteLater()
        self._clean_box = None
        self.boxes = [b for b in getattr(self, "boxes", []) if not isinstance(b, ExtraStepBox)]
        self.extra_boxes, self._extra_steps, self._extra_web, self._extra_what = [], [], [], []
        self._extra_note = None
        if not hasattr(self, "up_list"):
            return
        rows, steps, web = self.extra_plan()
        self._extra_steps, self._extra_web = steps, web
        n = len(self.boxes)
        what = []
        for st in steps:
            st.extra = True  # a dashed box in the band of a run in parts too
            kind = "flatpak" if st.program in ("flatpak", "flatpak-system") else "firmware"
            count = len(getattr(st, "actions", None) or []) or sum(1 for r in rows if r["kind"] == kind)
            if kind == "flatpak":
                st.band_title = ngettext("Then the ticked Flatpak app", "Then the {n} ticked Flatpak apps",
                                         count).format(n=count)
                what.append(ngettext("{n} Flatpak app", "{n} Flatpak apps", count).format(n=count))
            else:
                st.band_title = ngettext("Then the ticked firmware", "Then the {n} ticked firmware updates",
                                         count).format(n=count)
                what.append(ngettext("{n} firmware update", "{n} firmware updates", count).format(n=count))
            args = list(st.args)
            if "--" in args:  # one name and "… and 3 more" (the box stays as low as the routine's; the tooltip
                i = args.index("--")  # has the whole command)
                names = args[i + 1:]
                st.band_cmd = " ".join([st.program, *args[:i + 1], *names[:1]]) + (
                    " " + _more(len(names) - 1) if len(names) > 1 else "")
            n += 1
            box = ExtraStepBox(n, st, self)
            self.extra_boxes.append(box)
            self.strip.addWidget(box)
        if web:
            n += 1
            self._extra_note = self._web_box(n, web)
            self.extra_boxes.append(self._extra_note)
            what.append(ngettext("{n} program from the web", "{n} programs from the web", len(web)).format(
                n=len(web)))
        self._extra_what = what
        if self._clean_due_at_end():
            n += 1
            self._clean_box = self._make_clean_box(n)
            if getattr(self, "_clean_last", None):  # how the last removal went, as the routine's boxes keep theirs
                self._clean_box.set_state(*self._clean_last)
        text = self.routine_text()
        clean = (" " + _("At the end it removes what is no longer needed (Settings › The routine turns it off).")
                 if self._clean_wanted() else "")
        if what:
            self.run_btn.setToolTip(
                _("Runs your routine and then, in the same run, what you ticked that the routine does not update: "
                  "{what}. It asks first when you unticked some rows.").format(what=join_list(what))
                + clean + "\n" + text + "\n" + "\n".join(st.display() for st in steps))
        else:
            self.run_btn.setToolTip(_("Runs your routine, which updates the whole system, not only the ticked rows. "
                                      "It asks first when you unticked some of them.") + clean + "\n" + text)
        self._run_label()

    # ------------------------------------------------ at the end, remove what is no longer needed (unneeded.py)
    def _clean_wanted(self):
        return bool(self.ctx.settings.get("clean_unneeded", True))

    def _clean_due_at_end(self):
        """The band shows the box of the removal: it is on, or a package waits to be removed (it was kept during
        an update that did not end)."""
        return self._clean_wanted() or bool(unneeded.promised(self.ctx.settings))

    def _clean_cmd(self):
        names = [r["name"] for r in (getattr(self, "_clean_plan", None) or {}).get("remove") or []]
        if not names:
            return "zypper packages --unneeded"
        return "zypper -n install -- !" + names[0] + (" " + _more(len(names) - 1) if len(names) > 1 else "")

    def _make_clean_box(self, number):
        """The dashed box after the others: what is no longer needed, looked at again when the update ends."""
        note = _LaterNote(unneeded.box_title(), self._clean_cmd())
        box = ExtraStepBox(number, note, self)
        self._fill_clean_box(box)
        self.strip.addWidget(box)
        return box

    def _fill_clean_box(self, box):
        p = getattr(self, "_clean_plan", None)
        tip = _("When the update has gone well, it removes the packages that came in as a dependency of another one "
                "and that nothing needs any more (zypper packages --unneeded). Never what you installed yourself. "
                "It checks first that they take nothing else with them.")
        if p is None:
            line = (_("looking at what is no longer needed…") if getattr(self, "_clean_looking", False)
                    else _("looked at when the update ends"))
        else:
            line = unneeded.summary(p, human_size)
            names = [f"  {r['name']} {r['edition']}".rstrip() for r in p.get("remove") or []]
            if names:
                tip += "\n" + _("Now:") + "\n" + "\n".join(names)
        if getattr(box, "state", "pending") != "pending":
            return  # it says how the last removal went
        box.state_lbl.setText(line)
        box.setToolTip(tip)
        cmd = self._clean_cmd()
        box.cmd_lbl.set_full_text(cmd) if isinstance(box.cmd_lbl, ElidedLabel) else box.cmd_lbl.setText(cmd)
        box.cmd_lbl.setToolTip(cmd)

    def _clean_mark(self, state, text):
        """How the removal ended: on its box, and kept for the box made again when the list changes."""
        self._clean_last = (state, text)
        box = self._live_clean_box()
        if box is not None:
            box.set_state(state, text)

    def _live_clean_box(self):
        box = getattr(self, "_clean_box", None)
        return box if box is not None and shiboken6.isValid(box) else None

    def _look_unneeded(self):
        """What is no longer needed now (a thread: zypper, then libsolv), for the box; again only when the
        installed packages changed."""
        if not self._clean_due_at_end() or getattr(self, "_clean_looking", False):
            return
        try:
            from .. import operations
            stamp = operations.rpmdb_stamp()
        except Exception:
            stamp = None
        if stamp is not None and stamp == getattr(self, "_clean_stamp", None) and \
                getattr(self, "_clean_plan", None) is not None:
            return
        self._clean_looking = True
        box = self._live_clean_box()
        if box is not None and not getattr(self, "_running", False):
            self._fill_clean_box(box)
        run_async(unneeded.plan, dict(self.ctx.settings), not self._clean_wanted(),
                  on_done=lambda p, err, st=stamp: self._unneeded_seen(p, err, st))

    def _unneeded_seen(self, p, err, stamp):
        self._clean_looking = False
        self._clean_plan = None if err else p
        self._clean_stamp = None if err else stamp
        box = self._live_clean_box()
        if box is not None and not getattr(self, "_running", False):
            self._fill_clean_box(box)

    def _clean_start(self, ok, stopped=False):
        """The routine ended (its last step, or "Update in parts"): what is no longer needed now, then its removal,
        then the rest of the end of the routine (_routine_done with cleaned). After an update that failed or was
        stopped, only the packages kept for it are unlocked: what needs them may not have been updated."""
        self._cleaning = True
        self._clean_said = ""
        self._clean_why_not = (_("did not run: you stopped the routine") if stopped else
                               _("did not run: the update did not end well")) if not ok else ""
        box = self._live_clean_box()
        if not ok:
            p = dict(remove=[], kept=[], unlock=list(dict.fromkeys(unneeded.promised(self.ctx.settings))),
                     how="together")
            QTimer.singleShot(0, lambda: self._clean_planned(ok, p, None))
            return
        if box is not None:
            box.set_state("running", _("looking at what is no longer needed…"))
        self._routine_say(_("Looking at what is no longer needed…"))
        run_async(unneeded.plan, dict(self.ctx.settings), not self._clean_wanted(),
                  on_done=lambda p, err: self._clean_planned(ok, p, err))

    def _clean_planned(self, ok, p, err):
        view = self.ctx.terminal.view
        if err is not None or p is None:
            text = _("Zypp Desk could not look at what is no longer needed: {error}").format(error=err)
            view.note(text, "error")
            self._clean_mark("failed", _("could not look: nothing was removed"))
            self._clean_said = text
            self._clean_finish(ok)
            return
        for k in p.get("kept") or []:
            if k["name"] in set(unneeded.promised(self.ctx.settings)) | set(self.ctx.settings.get("auto_deps") or []):
                view.note(_("{name} stays: {why}.").format(name=k["name"], why=k["why"]), "info")
        steps = unneeded.steps(p)
        if not steps:
            why_not = getattr(self, "_clean_why_not", "")
            self._clean_mark(*(("skipped", why_not) if why_not else ("done", _("nothing was left over"))))
            self._clean_finish(ok)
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
            st.notice_name = unneeded.phase()
        if not self.ctx.run(steps, unneeded.box_title(), on_done=lambda ok2: self._clean_ran(ok, p, steps)):
            self._clean_mark("failed", _("did not run"))
            self._clean_finish(ok)

    def _clean_ran(self, ok, p, steps):
        removed, unlocked = [], []
        for st in steps:
            if st.state != "done":
                continue
            if "removelock" in st.args:
                unlocked += list(p.get("unlock") or [])
            else:
                removed += unneeded.removed_by(st)
        unneeded.forget(self.ctx.settings, removed, unlocked)
        self._clean_plan = None
        n = len(removed)
        size = sum(r.get("size") or 0 for r in p.get("remove") or [] if r["name"] in set(removed))
        if n:
            words = (ngettext("removed {n} package that was no longer needed ({size})",
                              "removed {n} packages that were no longer needed ({size})", n) if size else
                     ngettext("removed {n} package that was no longer needed",
                              "removed {n} packages that were no longer needed", n)).format(n=n, size=human_size(size))
            self._clean_mark("done", _("done: {what}").format(what=words))
            self._clean_said = (ngettext("Removed {n} package that was no longer needed ({size}).",
                                         "Removed {n} packages that were no longer needed ({size}).", n) if size else
                                ngettext("Removed {n} package that was no longer needed.",
                                         "Removed {n} packages that were no longer needed.", n)).format(
                n=n, size=human_size(size))
        elif p.get("remove"):
            self._clean_mark("failed", _("zypper did not remove them: look at the terminal"))
            self._clean_said = _("What was no longer needed was not removed: look at the terminal.")
        else:
            why_not = getattr(self, "_clean_why_not", "")
            self._clean_mark(*(("skipped", why_not) if why_not else ("done", _("nothing was left over"))))
        self._clean_finish(ok)

    def _clean_finish(self, ok):
        self._cleaning = False
        self._routine_done(ok, cleaned=True)

    def _run_label(self, emit=True):
        """"Update everything (4)…": how many rows of the list it updates. The routine updates every row of the
        kinds it knows, ticked or not; after it, the ticked rows it does not update (extra_rows). When the number
        changes, the Home page hears it (counted), unless emit is False (the list is filling: it says it then)."""
        if not hasattr(self, "up_list"):
            return
        kinds = self.routine_kinds()
        n = sum(1 for row, on in self._tick_rows()
                if row["kind"] in kinds or (on and row["kind"] in ("flatpak", "firmware", "web")))
        self.run_btn.setText(_("Update everything ({n})…").format(n=_n(n)) if n else _("Update everything…"))
        last = getattr(self, "_counted_last", None)
        if last is not None and last.get("run") != n:
            last["run"] = n
            if emit and not last.get("busy"):
                self.counted.emit(dict(last))

    def _restore_band(self):
        """After a run in parts (or its question), the band shows the saved routine again: what this run did is in
        the terminal and in the line under the band. Also after a run during which the routine changed."""
        if (getattr(self, "_band_custom", False) or getattr(self, "_band_stale", False)) \
                and not getattr(self, "_running", False):
            self.show_routine()

    # ------------------------------------------------ (2.0.1, huma M5) the arrow of "Update everything"
    # Its entries are asked of the menu each time, never kept (as pkgdetails.a_dl_rpm): with PySide6 6.12 a kept
    # Python object of a menu entry can die while the entry is still there.
    @property
    def dup_act(self):
        """"Simulate it first…": the window of the whole update (zypper dup --dry-run; zypper update on Leap)."""
        return self.more_menu.actions()[0]

    @property
    def parts_act(self):
        """"Update in parts…"."""
        return self.more_menu.actions()[1]

    def _open_more(self):
        """The menu of the green button's arrow: "Simulate it first…" and "Update in parts…", under the button,
        at its right edge. (Each says to wait itself when something runs; during the routine the arrow is hidden
        with the button.)"""
        self.more_menu.adjustSize()
        at = QPoint(self.run_split.width() - self.more_menu.sizeHint().width(), self.run_split.height())
        self.more_menu.popup(self.run_split.mapToGlobal(at))

    # ------------------------------------------------ (2.0.1, huma M6) the band folds while the terminal shows
    def _terminal_open(self):
        t = getattr(self.ctx, "terminal", None)
        return isinstance(t, QWidget) and shiboken6.isValid(t) and not t.isHidden()

    def _toggle_fold(self):
        """"Show it ▾" (the whole band, while the terminal shows) and "Fold it ▴" (one line again)."""
        self._unfolded = not self._unfolded
        self._fold_apply()

    def _fold_apply(self):
        """While the terminal shows, the band of the routine (its boxes, the link to Settings, the last result) and
        the bands under it (the new Tumbleweed, a newer Leap) fold into the band's first line: its title, what they
        say in short (_fold_text), "Show it ▾" and the green button. The list keeps its room. When the terminal
        hides, everything is whole again; when it shows again, it folds again."""
        if getattr(self, "_fold_busy", False) or not shiboken6.isValid(self) or not hasattr(self, "_fold_timer"):
            return
        self._fold_busy = True
        try:
            term = self._terminal_open()
            if not term:
                self._unfolded = False  # the next time the terminal shows, the band folds again
            folded = term and not self._unfolded
            self._folded = folded
            self.band_body.setVisible(not folded)
            # an empty container would still take the page's spacing
            self.news_host.setVisible(not folded and (not self.tw_band.isHidden() or not self.leap_band.isHidden()))
            self.fold_lbl.setVisible(folded)
            self.fold_btn.setVisible(term)
            if folded:
                self.fold_btn.setText(_("Show it ▾"))
                self.fold_btn.setToolTip(_("Shows the whole band of your routine again, and the bands under it. While "
                                           "the terminal is open they fold into this line, so that the list keeps "
                                           "its room. Nothing changes."))
            else:
                self.fold_btn.setText(_("Fold it ▴"))
                self.fold_btn.setToolTip(_("Folds the band of your routine into one line again while the terminal "
                                           "is open, so that the list has more room. Nothing changes."))
            self._head.setStretchFactor(self._head_btns, 0 if folded else 1)
            # one line: the title in the middle of it, as the short words; whole, at the top (the buttons may wrap)
            align = Qt.AlignmentFlag.AlignVCenter if folded else Qt.AlignmentFlag.AlignTop
            for wdg in (self.routine_lbl, self._head_info):
                self._head.setAlignment(wdg, align)
            if folded:
                self._fold_text()
                self._fold_timer.start()
            else:
                self._fold_timer.stop()
        finally:
            self._fold_busy = False

    def _fold_text(self):
        """The folded band as a thin bar: one piece for each box of the routine (and the extra ones), with its name
        under it. Done: green, with ✓; the one that runs: its name in bold with its count, green as far as its box
        is filled (or a piece that keeps moving); still to come: grey. Its tooltip says it in words, with the new
        Tumbleweed (or a newer Leap), which folds away too."""
        if not getattr(self, "_folded", False) or not shiboken6.isValid(self.fold_lbl):
            return
        bar = self.fold_lbl
        boxes = [self.strip.itemAt(i).widget() for i in range(self.strip.count())]
        boxes = [b for b in boxes if isinstance(b, StepBox) and shiboken6.isValid(b) and not b.isHidden()]
        running = getattr(self, "_running", False)
        self._fold_timer.setInterval(150 if running else 800)
        phases, words = [], []
        for b in boxes:
            ph = workstrip.Phase(b.title_lbl.text().replace("\n", " "))
            state = b.state if b.state in ("running", "done", "failed") else "pending"
            if state == "running" and not running:
                state = "pending"
            ph.state = state
            said = b.state_lbl.text() if b.state_lbl.textFormat() != Qt.TextFormat.RichText else ""
            if state == "running":
                ph.frac = b._fill
                ph.count = said.replace("\n", " ")
            phases.append(ph)
        cur = next((i for i, ph in enumerate(phases) if ph.state == "running"), None)
        if cur is not None:
            step = _("Step {i} of {n}: {step}").format(i=cur + 1, n=len(phases), step=phases[cur].name)
            words.append(f"{step} · {phases[cur].count}" if phases[cur].count else step)
        elif not self.result_lbl.isHidden() and self.result_lbl.text():
            words.append(self.result_lbl.text())
        else:
            words.append(" → ".join(ph.name for ph in phases) if phases else self.routine_text())
        if not self.tw_band.isHidden() and self.tw_band.title.text():
            words.append(self.tw_band.title.text())
        if not self.leap_band.isHidden() and self.leap_title.text():
            words.append(self.leap_title.text())
        text = "\n".join(w.replace("\n", " ") for w in words if w)
        old = [(p.name, p.state, p.frac, p.count) for p in bar.phases]
        bar.phases = phases
        if bar.moving():
            bar.t += self._fold_timer.interval() / 1000
        if old != [(p.name, p.state, p.frac, p.count) for p in phases] or bar.moving():
            bar.update()
        if text != bar.toolTip():
            bar.setToolTip(text)
            bar.setAccessibleDescription(text)

    def fold_words(self):
        """What the folded bar says, in words (its tooltip): for the tests and the screen reader."""
        return self.fold_lbl.toolTip()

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
            self.ctx.settings["routine"] = dlg.text()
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

    def _set_running(self, running):
        """The buttons of the routine band while it runs (Stop takes the place of Run) and after. "Will stop after
        this step" goes back to "Stop after this step" when a run starts or ends; _stop_asked (pressed during this
        run) is reset only when the next run starts, so that the end of the run can still read it."""
        self._running = running
        strip = getattr(self.ctx, "workstrip", None)
        if running and strip is not None and not getattr(self, "_fill_linked", False):
            self._fill_linked = True
            strip.step_progress.connect(self._step_fill)
        if running:
            self._stop_asked = False
            self._reboot_needed = False
            self.result_lbl.setStyleSheet("")  # orange only after a routine stopped on a problem
        self.run_btn.setVisible(not running)
        self.run_split.setVisible(not running)  # its arrow too: nothing else to start while the routine runs
        self.stop_btn.setText(_("Stop after this step"))
        self.stop_btn.setStyleSheet("")
        self.stop_btn.setVisible(running)
        self.stop_btn.setEnabled(running)
        self.edit_btn.setEnabled(not running)
        self.parts_act.setEnabled(not running)
        self.dup_act.setEnabled(not running)
        self._fold_text()

    def stop_after_step(self):
        """'Stop after this step': the runner stops after the step that runs now. The button shows it at once (a
        disabled orange "Will stop after this step"), the terminal says what will not run, and so does the band."""
        if not self.ctx.runner.busy and not getattr(self, "_running", False):
            return
        self.ctx.runner.stop_after_current()
        self._stop_asked = True
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText(_("Will stop after this step"))
        self.stop_btn.setStyleSheet(STOPPING_CSS)
        steps = list(getattr(self, "run_steps", None) or [])
        cur = getattr(self.ctx.runner, "index", -1)
        if not isinstance(cur, int) or not 0 <= cur < len(steps):
            cur = getattr(self, "_cur_step", 0)
        rest = [st for st in steps[cur + 1:] if getattr(st, "state", "pending") not in ("done", "failed")]
        if rest:
            first = rest[0].display()
            if getattr(rest[0], "band_title", None):  # a step of Zypp Desk's own (the servers' test): its name
                first = _("“{step}”").format(step=rest[0].band_title)
            if len(rest) == 1:
                text = _("When this step ends, Zypp Desk stops: {command} will not run.").format(command=first)
            else:
                more = len(rest) - 1
                text = ngettext("When this step ends, Zypp Desk stops: {command} and {n} more step will not run.",
                                "When this step ends, Zypp Desk stops: {command} and {n} more steps will not run.",
                                more).format(command=first, n=more)
        elif self._in_pre:
            text = _("When this step ends, Zypp Desk stops: the update will not be simulated or run.")
        else:
            text = _("This is the last step: when it ends, nothing else runs.")
        try:
            self.ctx.terminal.view.note(text, "info")
        except AttributeError:  # a window without a terminal (tests)
            pass
        for box in self.boxes[cur + 1:]:
            box.set_state("stopping", _("will not run"))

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

    def tick_scope(self):
        """(ticked rows, unticked rows the routine would update anyway): what "Update everything" does beyond
        the ticks."""
        kinds = self.routine_kinds()
        ticked, beyond = [], []
        for row, on in self._tick_rows():
            if on:
                ticked.append(row)
            elif row["kind"] in kinds:
                beyond.append(row)
        return ticked, beyond

    def update_everything(self):
        """The green button of the band. The routine updates the whole system: when some rows are ticked and it
        would also update rows you unticked, it asks first (Enter: "Not yet"), and offers to update only the ticked
        ones through the queue. With every row ticked, or none, it runs as always."""
        if self.ctx.runner.busy or self._flow_busy():
            self.run_routine()  # it says to wait
            return
        self.show_routine()
        ticked, beyond = self.tick_scope()
        if ticked and beyond:
            key = self._ask_whole(ticked, beyond)
            if key == "only":
                self.queue_ticked(apply=True)
                return
            if key != "all":
                self.result_lbl.setText(_("Nothing has been changed."))
                self.result_lbl.show()
                return
        self.run_routine()

    def update_in_parts(self):
        """"Update in parts…": the routine with its update split into the number of parts you choose, whatever the
        free space. Like "Update everything…" it asks first when rows are unticked; then the refresh, the
        simulation, and the question (parts_question). Each part is checked with a simulation before it runs."""
        if self.ctx.runner.busy or self._flow_busy():
            self.run_routine()  # it says to wait
            return
        self.show_routine()
        split = routine.split_for_parts(self.steps) if self.steps else None
        if split is None:
            self.result_lbl.setText(flow_texts()["no_final"])  # (on Leap, “zypper update”)
            self.result_lbl.show()
            return
        ticked, beyond = self.tick_scope()
        if ticked and beyond:
            key = self._ask_whole(ticked, beyond)
            if key == "only":
                self.queue_ticked(apply=True)
                return
            if key != "all":
                self.result_lbl.setText(_("Nothing has been changed."))
                self.result_lbl.show()
                return
        self._routine_in_parts(split, choose=True)

    def _ask_whole(self, ticked, beyond):
        """"Update the whole system?": what the routine does beyond the ticks. 'no', 'only', 'all' or None."""
        kinds = self.routine_kinds()
        whole = sum(1 for r in ticked if r["kind"] in kinds) + len(beyond)
        # what it does after the routine (_show_extras keeps it as the ticks are), on a line of its own
        dlg = whole_question(self, ticked, beyond, whole, list(self.steps),
                             self._queue_preview(self._ticked_actions(ticked)),
                             extra=list(getattr(self, "_extra_steps", [])), what=list(getattr(self, "_extra_what", [])))
        try:
            return dlg.exec()
        finally:
            dlg.deleteLater()

    def run_routine(self):
        if self.ctx.runner.busy or self._flow_busy():
            self.result_lbl.setText(_("Wait until the current command finishes."))
            self.result_lbl.show()
            return
        self.show_routine()
        if not self.steps:
            return
        # The usual routine downloads the whole update first ('dup -d'), so it all must fit at once. There is no
        # simulation here: only when the disk is clearly too full does it ask (statvfs only, at once).
        if routine.split_for_parts(self.steps) is not None:
            try:
                low = diskspace.routine_low()[0]
            except Exception:
                low = False
            if low:
                self._routine_asking = True
                self.result_lbl.setText(_("Looking at the free space…"))
                self.result_lbl.show()
                run_async(diskspace.routine_space, on_done=self._routine_space)
                return
        self._start_routine(self.steps)

    def _start_routine(self, steps):
        extra, self._run_web = [], []
        if steps is self.steps:  # the saved routine: then what is ticked and the routine does not update
            self._show_extras()
            extra, self._run_web = list(self._extra_steps), list(self._extra_web)
            # the boxes of the band follow the steps of the run: the routine's, then the extra commands
            self.boxes = self.boxes + [b for b in self.extra_boxes if b is not self._extra_note]
        # the servers tested before the first step that downloads (Settings › Downloads), with a box of its own
        own = mirrors.insert(list(steps), self.ctx.settings, None, _("before the routine"))
        self.run_steps = own + extra
        if len(own) > len(steps):
            self._add_test_box(own)
        self.result_lbl.setText("")
        self.result_lbl.hide()
        if self._clean_due_at_end():  # the bar of the "working" band also has the removal at the end
            self._keep_phases(self.run_steps, 0, self.run_steps)
        # before ctx.run: the routine may end inside it (no helper, no password) and _routine_done
        # must find the buttons as they are while it runs
        self._set_running(True)
        if not self.ctx.run(self.run_steps, _("Routine: {text}").format(text=self.routine_text()),
                            on_done=self._routine_done):
            self._run_web = []
            self._set_running(False)
            self._drop_phases()
            self._restore_band()  # the routine may have changed meanwhile

    def _add_test_box(self, steps):
        """The box of the servers' test, in the band of a run of the saved routine (its boxes follow the routine's
        steps: the test goes in before the step that downloads)."""
        k = next((j for j, st in enumerate(steps) if getattr(st, "mirrors_test", False)), None)
        if k is None or k > len(self.boxes):
            return
        box = StepBox(k + 1, steps[k], self)
        self._test_box_look(box)
        at = self.strip.indexOf(self.boxes[k]) if k < len(self.boxes) else self.strip.count()
        self.strip.insertWidget(at, box)
        self.boxes.insert(k, box)
        self._renumber()

    def _test_box_look(self, box):
        """The box of the servers' test, in the saved routine's band and in a run's own (in parts): its second line
        is not a command you could type, and its tooltip says what it does."""
        box.cmd_lbl.setStyleSheet("color: palette(placeholder-text);")
        box.cmd_lbl.setToolTip("")
        box.setToolTip(_("Before downloading, Zypp Desk asks each server of the repositories for 1 MiB and does not "
                         "use, for this download, the ones that do not answer, do not have today's files or are four "
                         "times slower than the fastest. It also sets a minimum speed for the download, well below "
                         "what the servers gave. Testing asks for no password; leaving servers aside asks for the "
                         "administrator password, like the other steps. Settings › Downloads turns it off."))

    def _test_box_done(self, box, st):
        """What the test found, on its box, with "Show them"."""
        res = getattr(st, "mirrors_result", None)
        lbl = box.state_lbl
        no_password = st.state == "failed" and st.code in PKEXEC_CANCELLED
        if no_password:  # nothing more ran: said as it is, in grey (the run did not work)
            box.set_state("skipped", _("no password given: nothing was downloaded"))
            return
        if res is None:
            box.set_state(st.state if st.state in ("done", "skipped") else "warning",
                          _("no repository to test") if st.state == "done" else None)
            return
        tested, aside = mirrors.counts(res)
        if st.state == "failed":  # optional: the download goes on with every server
            text = html.escape(_("the servers could not be left aside: zypper uses them all"))
        elif not res.get("answered"):
            text = html.escape(_("no server answered: zypper chooses them as usual"))
        else:
            text = html.escape(ngettext("{n} tested", "{n} tested", tested).format(n=tested) + " · " + (
                ngettext("{n} not used in this download", "{n} not used in this download", aside).format(n=aside)
                if aside else _("all of them used")))
            if st.state != "failed" and getattr(st, "min_speed_set", None):
                # one piece: non-breaking spaces, and a word joiner after the "/" of kB/s (Qt breaks a line
                # there even inside <nobr> or white-space:pre)
                text += " · " + html.escape(_("minimum {speed}").format(
                    speed=mirrors.kb_text(st.min_speed_set))).replace(" ", "&nbsp;").replace("/", "/\u2060")
        slow_line = st.state != "failed" and bool(res.get("slow_line"))
        if slow_line:  # the terminal says the rest
            text += " · " + html.escape(_("the connection is slower than the minimum speed"))
        box.set_state("warning" if st.state == "failed" or slow_line else "done")
        lbl.setTextFormat(Qt.TextFormat.RichText)
        link = html.escape(pgettext("servers", "Show them")).replace(" ", "&nbsp;")  # one link, never two lines
        lbl.setText(text + "&nbsp;· <a href='#'>" + link + "</a>")
        if not getattr(lbl, "_linked", False):
            lbl._linked = True
            lbl.linkActivated.connect(lambda _href, st=st: self._show_tested(st))
            # "Show them" is a stop of Tab, and Enter opens it (it only shows what the test found)
            keyboard_link(lbl, pgettext("servers", "Show them"))

    def _show_tested(self, st):
        from .mirrorsdlg import show_results
        show_results(self, getattr(st, "mirrors_result", None) or mirrors.load(), self.ctx.settings)

    def _step_fill(self, i, frac, text):
        """The box of the step that runs fills as it goes (WorkStrip.step_progress)."""
        if not getattr(self, "_running", False) or getattr(self, "_cleaning", False):
            return
        if 0 <= i < len(self.boxes) and shiboken6.isValid(self.boxes[i]) and self.boxes[i].state == "running":
            # the number and its "%" never on two lines (the translations keep their space a fixed one)
            pct = _("{pct}%").format(pct=round(100 * frac)).replace(" ", "\u00a0")
            words = f"{text}\u00a0· {pct}" if text else pct
            self.boxes[i].set_fill(frac, words)
            self._fold_text()

    def _routine_space(self, info, err):
        self._routine_asking = False
        self.result_lbl.hide()
        if self.ctx.runner.busy:
            self.result_lbl.setText(_("Wait until the current command finishes."))
            self.result_lbl.show()
            return
        if err or not info or not info["low"]:
            self._start_routine(self.steps)  # the check is a help: when it cannot tell, the routine runs as always
            return
        split = routine.split_for_parts(self.steps)
        args, _lic = routine.dup_arguments(split["dup"])
        first = [st.display() for st in split["pre"]] + [
            Step("zypper", ["--xmlout", "-n", *args, "--dry-run"], lang="C", capture=True).display()]
        cleaning = free_steps(info["free"])
        # as usual: the routine, then what is ticked that it does not update (_start_routine)
        dlg = routine_question(self, info, list(self.steps) + list(getattr(self, "_extra_steps", [])), first,
                               cleaning, distro.kind())
        key = dlg.exec()
        dlg.deleteLater()
        if key == "usual":
            self._start_routine(self.steps)
        elif key == "parts":
            self._routine_in_parts(split)
        elif key == "free":
            self.ctx.run(cleaning, _("Free up space"), on_done=lambda ok: self._routine_freed(cleaning))
        else:
            self.result_lbl.setText(_("The routine did not run."))
            self.result_lbl.show()

    # ------------------------------------------------ the routine in parts: refresh, then the dup's question
    def _routine_say(self, text):
        self.result_lbl.setText(text)
        self.result_lbl.setVisible(bool(text))

    def _routine_in_parts(self, split, choose=False):
        """This run only: the refresh steps of the routine, then the same flow as the dup window with the
        routine's own dup (simulate, plan the parts, check them, ask), then the rest of the routine. choose
        ("Update in parts…"): whatever the free space, you choose the number of parts first, and each part is
        checked after that."""
        args, lic = routine.dup_arguments(split["dup"])
        dup = split["dup"]
        # what "Update everything" does after the routine (the ticked rows it does not update, as _show_extras keeps
        # them): in parts too, after the parts, the full update and the rest of the routine
        job = dict(args=tuple(args), now=_copy(dup),
                   download=Step(dup.program, [*dup.args, "--download-only"], cond=dup.cond, strict=dup.strict),
                   opts=heaps.update_options(args, lic), parent=self, say=self._routine_say, post=split["post"],
                   done=self._routine_done, routine=True, end=self._restore_band,
                   cancel=lambda: self._routine_say(_("The repositories were refreshed; nothing else has been "
                                                      "changed.")), choose=choose,
                   extra=[_copy(st) for st in getattr(self, "_extra_steps", [])],
                   web=list(getattr(self, "_extra_web", [])), what=list(getattr(self, "_extra_what", [])))
        job["resimulate"] = lambda: self._routine_simulate(job)
        if not split["pre"]:
            self._routine_simulate(job)
            return
        pre = [_copy(st) for st in split["pre"]]
        self.run_steps = pre
        self._show_steps(pre, custom=True)
        self._routine_say("")
        self._set_running(True)
        self._in_pre = True
        if not self.ctx.run(pre, _("Routine: {text}").format(text=routine.steps_text(pre)),
                            on_done=lambda ok: self._routine_pre_done(job, pre, split["join"], ok)):
            self._in_pre = False
            self._set_running(False)
            self._restore_band()

    def _routine_pre_done(self, job, pre, join, ok):
        # "Stop after this step" pressed on the last refresh step: nothing was left to skip in this run, but the
        # simulation and the update after it must not come
        asked, self._in_pre = self._stop_asked, False
        self._set_running(False)
        if asked or getattr(self.ctx.runner, "stopped", False) or any(st.code in (126, 127) for st in pre):
            self._job_end(job, _("The routine was stopped: the steps after it did not run."))
            return
        if not ok and join == "success":
            self._job_end(job, _("The routine stopped with errors: look at the terminal."))
            return
        QTimer.singleShot(0, lambda: self._routine_simulate(job))

    def _routine_simulate(self, job):
        if self.ctx.runner.busy:
            self._job_end(job, _("Wait until the current command finishes."))
            return
        sim = Step("zypper", ["--xmlout", "-n", *job["args"], "--dry-run"], lang="C", capture=True)
        self._sim_step = sim
        if self.ctx.run([sim], flow_texts()["sim"], on_done=lambda ok: self._routine_simulated(job, sim)):
            self._routine_say(_("Simulating…"))

    def _routine_simulated(self, job, sim):
        if getattr(self.ctx.runner, "stopped", False):  # "Stop now": zypper's output is cut, not a problem
            self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was changed."))
            return
        if sim.code in (126, 127):
            self._job_end(job, _("Not simulated: the administrator password was not given."))
            return
        res = parse_dry_run(sim.output, source=flow_texts()["source"])
        for line in summary_lines(res):
            self.ctx.terminal.view.note(line, "ok")
        if res["problems"]:
            # the same window as in "Simulate the dup…": choose, and the routine goes on
            items = self._solvable(res)
            if items:
                self._routine_say(_("zypper found a problem:") + "\n" + "\n".join(res["problems"][:3]))
                QTimer.singleShot(0, lambda: self._resolve(items, job=job))
                return
            self._job_end(job, _("zypper found a problem:") + "\n" + "\n".join(res["problems"][:3]))
            return
        if not _changes(res):
            self._routine_say(_("Nothing to do: the system is up to date."))
            if job["post"] or job.get("extra") or job.get("web"):
                self._run_job(job, [], "")  # the rest of the routine (Flatpak…) and the ticked extras still run
            else:
                self._restore_band()
            return
        self._prepare_question(job, res)

    def _routine_freed(self, cleaning):
        if any(s.code in (126, 127) for s in cleaning):
            self.result_lbl.setText(_("Nothing was freed: the administrator password was not given."))
            self.result_lbl.show()
            return
        self._after_change()  # old kernels may have gone
        QTimer.singleShot(0, self.run_routine)  # it looks at the space again: enough now, and the routine runs

    def _after_change(self):
        """The system changed (the routine, a dup): the pages look again (the main window knows which)."""
        fn = getattr(self.ctx, "after_change", None)
        if callable(fn):
            fn()
        else:
            from .. import tray
            tray.poke("check")
            self.reload()

    def _step_started(self, i):
        self._cur_step = i
        if getattr(self, "_cleaning", False):
            box = self._live_clean_box()
            if box is not None:
                box.set_state("running", _("removing…"))
            return
        if getattr(self, "_running", False) and i < len(self.boxes):
            self.boxes[i].set_state("running", _("running…"))
            self._fold_text()

    def _info_exit(self, i, st, code):
        """A zypper step of the routine ended with 102 or 103 (routine.info_exit): zypper did its work, so it counts
        as done and the routine goes on, as '&&' would after a success. With 103 a patch updated zypper itself,
        and zypper asks to run the same command once more to install the rest: Zypp Desk runs it once more, right
        after it. This runs before the runner looks at the next step. True when it was one of them."""
        kind = routine.info_exit(st, code)
        if kind is None or st.state not in ("failed", "done"):  # done: a runner that already counts them as success
            return False
        runner = self.ctx.runner
        st.state = "done"
        runner.last_ok = True
        view = getattr(getattr(self.ctx, "terminal", None), "view", None)
        if kind == "reboot":
            self._reboot_needed = True
            text = _("Exit code 102 is not an error: zypper did its work and says that the computer must be "
                     "restarted. The routine goes on.")
            self.boxes[i].set_state("done", _("done; restart the computer afterwards (exit code 102)"))
        elif getattr(st, "again", False) or not (0 <= i < len(runner.steps) and runner.steps[i] is st):
            text = _("Exit code 103 is not an error: a patch updated zypper itself again. Run the routine once "
                     "more later to install the rest.")
            self.boxes[i].set_state("done", _("done; zypper updated itself (exit code 103)"))
        else:
            again = _copy(st)
            again.again = True
            again.cond = "success"
            runner.steps.insert(i + 1, again)  # the runner takes its next step from this list
            if self.run_steps is not runner.steps:
                self.run_steps.insert(i + 1, again)
            box = StepBox(i + 2, again, self)
            self.strip.insertWidget(self.strip.indexOf(self.boxes[i]) + 1, box)
            self.boxes.insert(i + 1, box)
            self._renumber()
            text = _("Exit code 103 is not an error: a patch updated zypper itself, and zypper asks to run the same "
                     "command once more to install the rest. Zypp Desk runs it again now.")
            self.boxes[i].set_state("done", _("done; zypper updated itself, so it runs once more (exit code 103)"))
        if view is not None:
            view.note(text, "info")
        return True

    def _renumber(self):
        """The numbers of the band's boxes again, after a box was added in the middle of a run."""
        boxes = list(self.boxes)
        note = getattr(self, "_extra_note", None)
        if note is not None and shiboken6.isValid(note) and note not in boxes:
            boxes.append(note)
        clean = self._live_clean_box()
        if clean is not None and clean not in boxes:
            boxes.append(clean)
        for k, box in enumerate(boxes, 1):
            box.number = k
            if box.badge.text().isdigit():
                box.badge.setText(str(k))

    def _step_finished(self, i, code):
        if not getattr(self, "_running", False) or i >= len(self.boxes) or getattr(self, "_cleaning", False):
            return
        st = self.run_steps[i]
        if code == routine.REBOOT_NEEDED and st.program == "zypper":
            self._reboot_needed = True  # said at the end (a part of an update in parts too)
        if self._info_exit(i, st, code):
            return
        if getattr(st, "mirrors_test", False) and st.state in ("done", "failed"):
            self._test_box_done(self.boxes[i], st)
        elif st.state == "skipped" and self._stop_asked:
            self.boxes[i].set_state("skipped", _("did not run: you stopped the routine"))
        elif st.state == "skipped":
            self.boxes[i].set_state("skipped", _("skipped"))
        elif st.state == "done":
            self.boxes[i].set_state("done", _("done (exit code {code})").format(code=code))
        else:
            self.boxes[i].set_state("failed", _("failed (exit code {code})").format(code=code))
        self._fold_text()

    def _routine_done(self, ok, cleaned=False):
        """cleaned: the removal of what is no longer needed has run after the routine (_clean_start), or there
        was nothing for it to do."""
        if cleaned:  # as the routine itself ended (the removal's run has its own runner state)
            stopped, runner_stopped = getattr(self, "_clean_stopped", (False, False))
        else:
            runner_stopped = getattr(self.ctx.runner, "stopped", False)
            stopped = runner_stopped or getattr(self, "_stop_asked", False)
            # after an update that went well, the removal; after one that failed or was stopped, only the packages
            # kept for it are unlocked (a lock must not stay forgotten). A dependency problem goes to the problem
            # window first (_routine_problem).
            if (ok or stopped or self._problem_step() is None) and \
                    (ok and not stopped and self._clean_wanted() or unneeded.promised(self.ctx.settings)):
                self._clean_stopped = (stopped, runner_stopped)
                self._clean_start(ok and not stopped, stopped)
                return
        self._set_running(False)
        self._drop_phases()
        web, self._run_web = getattr(self, "_run_web", []), []
        reboot, self._reboot_needed = getattr(self, "_reboot_needed", False), False
        at = None if ok or stopped or cleaned else self._problem_step()
        if at is not None:
            # a dependency problem zypper does not solve alone with -n: the problem window, then the routine goes on
            QTimer.singleShot(0, lambda: self._routine_problem(at, web, reboot))
            return
        if web and not stopped:
            # the ticked programs from the web: downloaded and checked now, then the usual Apply question
            note = getattr(self, "_extra_note", None)
            if note is not None and shiboken6.isValid(note):  # the band may have been made again meanwhile
                note.set_state("running", _("being downloaded and checked: look at the terminal"))
            self.ctx.pages["websources"].get_new_versions(web, on_finished=lambda w=tuple(web): self._apply_queue(w))
        if not ok and stopped and runner_stopped:
            self.result_lbl.setText(_("The routine was stopped: the steps after it did not run."))
        else:
            self.result_lbl.setText(_("Routine finished.") if ok else _("The routine stopped with errors: look "
                                                                         "at the terminal."))
        said, self._clean_said = getattr(self, "_clean_said", ""), ""
        if said:
            self.result_lbl.setText(self.result_lbl.text() + " " + said)
        if reboot:
            self.result_lbl.setText(self.result_lbl.text() + " " + _("zypper says that the computer must be "
                                                                     "restarted."))
        self.result_lbl.show()
        self._restore_band()
        self._fold_text()
        after, self._after_clean = getattr(self, "_after_clean", None), None
        if after is not None:
            after()
        if ok and self.ctx.settings["after_routine_check_restart"]:
            run_async(backend.processes_using_deleted_files, on_done=self._ps_done)
        self._after_change()  # what it updated is not waiting any more: the list (and the tray) look again

    # ------------------------------------------------ a step of the routine stopped on a dependency problem
    # The routine runs its update with -n, and zypper stops (exit code 4) on a problem it cannot solve alone: a
    # locked package that a new version needs, for example. Instead of "look at the terminal", the step is
    # simulated to read the problem, and the problem window opens, as in "Update in parts…": what you choose runs
    # at once, the step is simulated again, and the routine goes on from that step with the steps that were left
    # (and what is ticked). Closing the window stops the routine: nothing was installed.
    def _problem_step(self):
        """The index of the routine's step that stopped on what may be a dependency problem: a zypper dup or
        update that ended with exit code 4. None otherwise."""
        steps = list(getattr(self, "run_steps", None) or [])
        for i, st in enumerate(steps):  # a refresh that failed before it (one repository down) does not matter
            if getattr(st, "state", "") == "failed" and st.program == "zypper" \
                    and routine._sub_args(st)[0] in ("dup", "dist-upgrade", "up", "update") \
                    and st.code == routine.PROBLEM_EXIT and i < len(self.boxes):
                return i
        return None

    def _routine_problem(self, i, web, reboot):
        st = self.run_steps[i]
        args, _lic = routine.dup_arguments(st)
        rest = [_copy(x) for x in self.run_steps[i:]]
        rest[0].cond = "always"  # the first step of the run that goes on
        job = dict(args=tuple(args), say=self._routine_say, rest=rest, boxes=list(self.boxes[i:]), web=web,
                   reboot=reboot, resolved=False,
                   apply_label=_("Do it now and carry on with the routine"),
                   note=_("The routine stopped before installing anything. What you choose here is done at once "
                          "(with the administrator password); then Zypp Desk simulates again and the routine goes "
                          "on with the steps that were left."),
                   cancel=lambda: self._routine_say(_("The routine was stopped: nothing has been installed.")))
        job["end"] = lambda: self._routine_problem_end(job)
        self._keep_phases(self.run_steps, i, rest)

        def again():
            self._routine_problem_sim(job, again=True)
        # the chosen solution did not run (no password): the routine ends here (MainWindow._solutions_done)
        again.on_fail = lambda: self._job_end(job, _("The chosen solution did not run: nothing has been installed."))
        job["resimulate"] = again
        self._dup_asking = True  # nothing else may start meanwhile (_flow_busy)
        self.boxes[i].set_state("problem", _("found a dependency problem: choose a solution"))
        for box in self.boxes[i + 1:]:
            box.set_state("pending", _("waits for your choice"))
        self.result_lbl.setStyleSheet(f"color: {ORANGE};")
        self._routine_say(_("zypper found a problem it cannot solve on its own. Zypp Desk is reading it: choose a "
                            "solution in the window, it is done at once and the routine goes on. Nothing has been "
                            "installed."))
        self._routine_problem_sim(job)

    def _routine_problem_sim(self, job, again=False):
        """Simulate the step that stopped (with the same options), to read the problem; again: after the chosen
        solutions."""
        job["resolved"] = job["resolved"] or again
        if self.ctx.runner.busy:
            self._job_end(job, _("Wait until the current command finishes."))
            return
        sim = Step("zypper", ["--xmlout", "-n", *job["args"], "--dry-run"], lang="C", capture=True)
        self._sim_step = sim
        if not self.ctx.run([sim], flow_texts()["sim"], on_done=lambda ok: self._routine_problem_simulated(job, sim)):
            self._job_end(job, _("The routine stopped with errors: look at the terminal."))

    def _routine_problem_simulated(self, job, sim):
        if getattr(self.ctx.runner, "stopped", False):
            self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was installed."))
            return
        if sim.code in (126, 127):
            self._job_end(job, _("Not simulated: the administrator password was not given. Nothing was installed."))
            return
        res = parse_dry_run(sim.output, source=flow_texts()["source"])
        for line in summary_lines(res):
            self.ctx.terminal.view.note(line, "ok")
        items = self._solvable(res) if res["problems"] else []
        if items:
            QTimer.singleShot(0, lambda: self._resolve(items, job=job))
            return
        if res["problems"]:
            self._job_end(job, _("zypper found a problem:") + "\n" + "\n".join(res["problems"][:3]))
            return
        if not job["resolved"]:
            # the step did not stop on a dependency problem (the network, a full disk…): as before
            job["other"] = True
            self._job_end(job, _("The routine stopped with errors: look at the terminal."))
            return
        self._routine_resume(job)

    def _routine_resume(self, job):
        """After the chosen solutions, the simulation has no problem: the routine goes on from the step that
        stopped, in a new run; the band's boxes from that step on follow it."""
        self._dup_asking = False
        self.result_lbl.setStyleSheet("")
        self._routine_say(job.get("auto_note") or "")
        self.boxes = list(job["boxes"])
        self.run_steps = list(job["rest"])
        self._run_web = list(job["web"])
        self._set_running(True)
        self._reboot_needed = job["reboot"]
        if not self.ctx.run(self.run_steps, _("Routine: {text}").format(text=routine.steps_text(self.run_steps)),
                            on_done=self._routine_done):
            self._run_web = []
            self._set_running(False)
            self._drop_phases()
            self._routine_say(_("The routine stopped with errors: look at the terminal."))
            self._restore_band()

    def _routine_problem_end(self, job):
        """The routine does not go on (the window was closed, the problem has no solution here, no password)."""
        self._dup_asking = False
        boxes = [b for b in job["boxes"] if shiboken6.isValid(b)]  # the band may have been made again meanwhile
        if job.get("other"):
            self.result_lbl.setStyleSheet("")
            if boxes:
                boxes[0].set_state("failed", _("failed (exit code {code})").format(code=routine.PROBLEM_EXIT))
        else:
            self.result_lbl.setStyleSheet(f"color: {ORANGE};")
            if boxes:
                boxes[0].set_state("problem", _("stopped on a dependency problem"))
        for box in boxes[1:]:
            box.set_state("skipped", _("did not run"))
        self._drop_phases()
        self._after_change()  # the refresh before it, and maybe a chosen solution, changed what there is

    def _keep_phases(self, steps, i, rest):
        """While the routine is stopped on a problem and goes on (several runs: a simulation, the solutions, a
        simulation again, the steps that were left), the bar of the "working" band keeps the routine's phases: what
        runs before it goes on counts in the phase of the step that stopped."""
        strip = getattr(self.ctx, "workstrip", None)
        if strip is None:
            return
        names, of_step = [], []
        for st in steps:
            name = workstrip.phase_name(st)
            if name is None and names:  # it goes with the step before it
                of_step.append(names[-1])
                continue
            name = name or workstrip.program_of(st)
            if not names or names[-1] != name:
                names.append(name)
            of_step.append(name)
        if len(set(names)) != len(names) or i >= len(of_step):
            return  # the same phase twice: each run shows its own phases
        for st, name in zip(rest, of_step[i:]):
            st.phase = name
        if self._clean_due_at_end() and unneeded.phase() not in names:
            names.append(unneeded.phase())  # the removal of what is no longer needed, in a run of its own
        strip.set_plan(names, current=names.index(of_step[i]))

    def _drop_phases(self):
        strip = getattr(self.ctx, "workstrip", None)
        if strip is not None:
            strip.clear_plan()

    def _ps_done(self, ps, err):
        if err or not ps:
            return
        if ps["core_updated"]:
            msg = _("Core libraries or services were updated: restarting the computer is recommended.")
        elif ps["processes"]:
            names = sorted({p["command"] for p in ps["processes"]})
            msg = _("No need to restart the computer. These programs still use old files; restart them: "
                    "{names}").format(names=", ".join(names[:12]))
        else:
            msg = _("No need to restart anything.")
        self.result_lbl.setText(self.result_lbl.text() + " " + msg)

    # ------------------------------------------------ what there is to update
    def activated(self):
        if self.loaded:
            self.load_updates()
        super().activated()

    def load_updates(self):
        self._look_unneeded()
        self.tw_band.look_again()  # the new Tumbleweed: zypper only when something changed; the network kept a while
        self._say(_("Looking…"))
        # the last answers stay on screen until the new ones arrive
        if not hasattr(self, "up_found"):
            self.up_found = {"repo": None, "flatpak": None, "web": None, "firmware": None}
        self.up_errors = {}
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
                if f.get("newer") or (f.get("newer") is None and f.get("changed")):  # = WebSourcesPage.counts_as_new
                    out.append(dict(name=src["package"], old=f.get("installed") or "", new=f.get("version") or "",
                                    where=websources.origin_text(src), changed=f.get("newer") is None))
            return out
        run_async(web, on_done=lambda res, err: self._up_part(rnd, "web", res, err))

    def _say(self, text):
        """The line under the title of the list: only when there is something to say."""
        self.up_lbl.setText(text)
        self.up_lbl.setVisible(bool(text))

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
        self._up_fill()

    def _up_fill(self):
        f = self.up_found
        # what you ticked or unticked, and what is selected, stay as they were when the list fills again
        kept, cur_key = {}, None
        for i in range(self.up_list.count()):
            it = self.up_list.item(i)
            row = it.data(ROW_ROLE)
            if row and not row.get("header"):
                kept[row_key(row)] = it.checkState()
        cur = self.up_list.currentItem()
        if cur and cur.data(ROW_ROLE) and not cur.data(ROW_ROLE).get("header"):
            cur_key = row_key(cur.data(ROW_ROLE))
        self.up_list.blockSignals(True)
        self.up_list.clear()
        self.updates = {u["name"]: u for u in (f["repo"] or [])}
        for u in f["repo"] or ():
            # the repository by the name Sources gives it (home:someone, openSUSE (oss)), not its alias
            u["repo_title"] = sources_data.title_of(dict(alias=u["repo"], name=u.get("repo_name") or u["repo"],
                                                         url=u.get("repo_url") or "")) or u["repo"]
        groups = [
            ("repo", _("Packages from the repositories"),
             [dict(kind="repo", name=u["name"], version=f"{u['old']} → {u['edition']}" if u["old"] else u["edition"],
                   where=u["repo_title"], data=u) for u in (f["repo"] or [])]),
            ("flatpak", _("Flatpak apps"),
             [dict(kind="flatpak", name=u.get("application") or "", version=u.get("version") or u.get("branch") or "",
                   where=u.get("origin") or "", data=u) for u in (f["flatpak"] or [])]),
            ("web", _("Programs from the web"),
             [dict(kind="web", name=u["name"], error=bool(u.get("error")), where=u["where"], data=u,
                   version=(_("could not check") if u.get("error") else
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
            hdr = QListWidgetItem(label)  # (the text: read by screen readers)
            hdr.setData(ROW_ROLE, {"header": label})
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            self.up_list.addItem(hdr)
            for row in rows:
                it = QListWidgetItem()
                it.setText(row["name"])  # typing on the list finds a row
                it.setData(ROW_ROLE, row)
                speak(it, self._spoken(row))
                # the row elides long names and versions: the tooltip has them whole
                it.setToolTip(f"{row['name']}\n{row['where']}" if row.get("error") else
                              "\n".join(x for x in (row["name"], row["version"], row["where"]) if x))
                if row.get("error"):
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                else:
                    it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                    it.setCheckState(kept.get(row_key(row), Qt.CheckState.Checked))
                    total += 1
                self.up_list.addItem(it)
                if row_key(row) == cur_key or select is None:
                    select = it if row_key(row) == cur_key or select is None else select
        self.up_list.blockSignals(False)
        if select is not None and self.up_list.currentItem() is None:
            self.up_list.setCurrentItem(select)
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
        errors = [f"{k}: {v[:80]}" for k, v in self.up_errors.items()]
        if busy:
            text = _("Looking…")
        elif total:
            text = ""  # the green number next to the title says it (a line less: the list keeps its room)
            self.up_count.setToolTip(ngettext("{n} update waiting.", "{n} updates waiting.", total).format(n=total))
        else:
            text = _("Everything is up to date.")
            self.details.show_simple(_("Everything is up to date."), "", icon("checkmark", "dialog-ok"), "")
        if errors:
            text = (text + "  " + _("(could not look: {error})").format(error="; ".join(errors))).strip()
        self._say(text)
        self._total = total
        # "Update everything (97)…": how many of them it updates (_run_label; again as the ticks change), and the
        # numbers for the Home page
        self._run_label(emit=False)
        self.counted.emit(dict(self._counted_last))
        self._update_tick_buttons()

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

    def _queue_of(self, actions):
        """A queue of its own with these changes alone (the queue's own code and settings): the bar at the bottom
        does not change."""
        from ..txqueue import TxQueue
        q = TxQueue(getattr(self.ctx.queue, "settings", None) or self.ctx.settings)
        with q.batch():
            for a in actions:
                q.add(a)
        return q

    def _queue_preview(self, actions):
        """The commands the queue would run for these changes alone (the queue's own code and settings), a long
        list of names shortened ('… and 90 more'): for a tooltip or a question."""
        return self._commands_shown(self._queue_of(actions).steps()) if actions else []

    @staticmethod
    def _commands_shown(steps):
        """Commands as a tooltip shows them: a long list of names shortened ('… and 90 more')."""
        out = []
        for st in steps:
            args = list(st.args)
            if "--" in args:
                i = args.index("--")
                out.append(heaps.shown([st.program, *args[:i + 1]], args[i + 1:], _more))
            else:
                out.append(st.display())
        return out

    def _update_tick_buttons(self):
        """The buttons under the list say what they act on: the one ticked row by name, or how many. The band shows
        again what "Update everything" does after the routine."""
        if not getattr(self, "_band_custom", False) and hasattr(self, "boxes"):
            self._show_extras()
        tickable = self._tick_rows()
        rows = [row for row, on in tickable if on]
        # the box over the list: hidden when there is nothing to tick (everything is up to date)
        total = len(tickable)
        self.all_box.setVisible(bool(total))
        self.all_box.setCheckState(Qt.CheckState.Checked if total and len(rows) == total else
                                   Qt.CheckState.PartiallyChecked if rows else Qt.CheckState.Unchecked)
        self.all_box.setText(ngettext("All ({n} of {total} ticked)", "All ({n} of {total} ticked)", total)
                             .format(n=_n(len(rows)), total=_n(total)))
        self.all_box.updateGeometry()
        sim, queue, _only = tick_labels(rows)
        n = len(rows)
        self.up_sim_btn.setText(sim)
        if not self._flash.isActive():
            self.up_queue_btn.setText(queue)
        self.up_sim_btn.setEnabled(n > 0)
        self.up_queue_btn.setEnabled(n > 0)
        if not n:
            tip = _("Tick one or more rows first.")
            self.up_sim_btn.setToolTip(tip)
            self.up_queue_btn.setToolTip(tip)
            return
        what = names_text(rows)
        web = [r for r in rows if r["kind"] == "web"]
        acts = self._ticked_actions(rows)
        q = self._queue_of(acts) if acts else None
        cmds = self._commands_shown(q.steps()) if q is not None else []
        repo = [r for r in rows if r["kind"] == "repo"]
        # (2.0.1, huma M5) it only simulates, the packages of the repositories (zypper cannot simulate the rest):
        # nothing is prepared
        self.up_sim_btn.setEnabled(bool(repo))
        if repo:
            sim_tip = [_("Simulates updating {names}, alone (zypper --dry-run): what would be installed, updated or "
                         "removed. Nothing changes and nothing is prepared; the window that shows it can prepare "
                         "them.").format(names=what)]
            if len(repo) < n:
                sim_tip.append(_("Flatpak apps, firmware and programs from the web cannot be simulated: they are "
                                 "left out."))
            sims = self._commands_shown(q.simulation_steps())
            if sims:
                sim_tip.append(_("It runs:") + "\n" + "\n".join(sims))
        else:
            sim_tip = [_("Flatpak apps, firmware and programs from the web cannot be simulated: only the packages "
                         "of the repositories can.")]
        q_tip = [_("Prepares {names} in the bar at the bottom. Nothing changes until you press “Do it now…”.").format(
            names=what)]
        if web:
            q_tip.append(_("Programs from the web are downloaded and checked first, then they join the prepared "
                           "changes."))
        if cmds:
            q_tip.append(_("“Do it now…” will run:") + "\n" + "\n".join(cmds))
        self.up_sim_btn.setToolTip("\n".join(sim_tip))
        self.up_queue_btn.setToolTip("\n".join(q_tip))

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
            for a in q.of("lock", "unlock"):
                if a.target == name:
                    return _("Prepared: to be locked") if a.kind == "lock" else _("Prepared: to be unlocked")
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
        """The words of every row for a screen reader again, after the prepared changes changed."""
        for i in range(self.up_list.count()):
            it = self.up_list.item(i)
            row = it.data(ROW_ROLE)
            if row and not row.get("header"):
                speak(it, self._spoken(row))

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
            return row["name"], _("could not check") + (": " + row["where"] if row.get("where") else "")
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
            self.details.show_simple(row["name"], _("could not check"), self.row_icon(row), html.escape(row["where"]))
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
            # the card's own main action: download, check, then prepared (nothing is installed yet)
            self.details.set_custom(_("Download the new version"),
                                    lambda n=name: self.ctx.pages["websources"].get_new_versions([n]),
                                    tip=_("Downloads the new version of {name} from {where} and checks it; then it "
                                          "is prepared in the bar at the bottom. Nothing is installed until you "
                                          "confirm it.").format(name=name, where=u["where"]))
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
        cmd_html = f"<p style='color:gray;font-family:monospace'>{esc(cmd.display())}</p>"
        tabs = []
        what = u.get("description") or u.get("release_summary") or ""
        if what:
            tabs.append((_("What changes"), "<p>" + "<br>".join(esc(x) for x in what.split("\n") if x.strip()) + "</p>"))
        if getattr(self, "_fw_devices", None):
            items = "".join(f"<li>{esc(d['name'])} <span style='color:gray'>{esc(d['version'])}</span></li>"
                            for d in self._fw_devices)
            tabs.append((_("All devices"), f"<p>{esc(_('Every device fwupd knows'))}</p><ul>{items}</ul>"))
        elif firmware.available():
            tabs.append((_("All devices"), f"<i>{esc(_('Loading…'))}</i>"))
            if not getattr(self, "_fw_devices_asked", False):
                self._fw_devices_asked = True
                run_async(firmware.devices, on_done=lambda res, err, r=row: self._fw_devices_loaded(r, res))
        self.details.show_simple(u["name"], u.get("release_summary") or u.get("vendor") or _("Firmware"),
                                 self.row_icon(row), table(rows) + warn + cmd_html, tabs)
        # it is only prepared: never green
        self.details.set_custom(_("Update"),
                                lambda: self.ctx.queue.add(Action("firmware", u["id"], name=u["name"],
                                                                  version=u["new_version"])),
                                tip=_("Prepares the update of {name} in the bar at the bottom. Nothing changes "
                                      "until you press “Do it now…”, which runs:").format(name=u["name"]) + "\n"
                                + cmd.display(),
                                queue=True)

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

    def refresh_and_look(self):
        """"Refresh": the repositories, then the list looks again (also when the password was not given: what the
        computer already knows)."""
        if self.ctx.runner.busy:
            self._say(_("Wait until the current command finishes."))
            return
        self.ctx.run([Step("zypper", ["-n", "-v", "refresh"])], _("Refresh every repository"),
                     on_done=lambda ok: self.load_updates())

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
        self._update_tick_buttons()

    def queue_ticked(self, apply=False):
        """The ticked rows go to the queue (the programs from the web once downloaded and checked). apply: then the
        usual Apply question ("Only digikam" in the question before "Update everything")."""
        n, web = 0, []
        with self.ctx.queue.batch():
            for i in range(self.up_list.count()):
                it = self.up_list.item(i)
                row = it.data(ROW_ROLE)
                if not row or row.get("header") or row.get("error") or not is_checked(it.checkState()):
                    continue
                if row["kind"] == "repo":
                    self.ctx.queue.add(Action("install", row["name"]))
                    n += 1
                elif row["kind"] == "flatpak":
                    self.ctx.queue.add(Action("flatpak-update", row["name"],
                                              installation=(row.get("data") or {}).get("installation") or "system"))
                    n += 1
                elif row["kind"] == "firmware":
                    u = row["data"]
                    self.ctx.queue.add(Action("firmware", u["id"], name=u["name"], version=u["new_version"]))
                    n += 1
                else:
                    web.append(row["name"])
        text = ngettext("{n} update prepared: simulate it or do it now in the bar at the bottom.",
                        "{n} updates prepared: simulate them or do them now in the bar at the bottom.",
                        n).format(n=n) if n else ""
        if web:
            text += " " + ngettext("{n} program from the web is being downloaded and checked; it joins the "
                                   "prepared changes when it is ready (look at the terminal).",
                                   "{n} programs from the web are being downloaded and checked one after the "
                                   "other; each joins the prepared changes when it is ready (look at the terminal).",
                                   len(web)).format(n=len(web))
        self._say(text.strip())  # first: the question below may write its own message
        if n:  # the button shows it happened; the line under the title says the rest
            self._flash.start()
            self.up_queue_btn.setText(_("Prepared ✓"))
        if apply:
            if self.ctx.runner.busy:
                self._say(_("Wait until the current command finishes."))
                return
            # it goes on once every program from the web is downloaded, checked and queued
            self.ctx.pages["websources"].get_new_versions(web, on_finished=self._apply_queue)
        elif web:
            self.ctx.pages["websources"].get_new_versions(web)

    # ------------------------------------------------ (2.0.1, huma M5) "Simulate the 3 ticked": only a simulation
    def simulate_ticked(self):
        """What updating only the ticked rows would do, with nothing prepared: a queue of their own is simulated
        (the same dry runs the bar's "Simulate it" makes), and its window can prepare them. zypper simulates the
        packages of the repositories; Flatpak apps, firmware and programs from the web are left out (a program from
        the web would have to be downloaded first, and downloading it prepares it)."""
        rows = [row for row, on in self._tick_rows() if on]
        repo = [r for r in rows if r["kind"] == "repo"]
        if not repo:
            return
        if self.ctx.runner.busy or self._flow_busy():
            self._say(_("Wait until the current command finishes."))
            return
        q = self._queue_of(self._ticked_actions(repo))
        sims = q.simulation_steps()
        command = " && ".join(self._commands_shown(q.steps()))  # what "Do it now…" would run once prepared
        title = ngettext("Simulation of the ticked update", "Simulation of the {n} ticked updates",
                         len(repo)).format(n=_n(len(repo)))
        if self.ctx.run(sims, title, on_done=lambda ok: self._ticked_simulated(sims, command, len(repo),
                                                                              len(rows) - len(repo))):
            self._say(_("Simulating…"))

    def _ticked_simulated(self, sims, command, simulated, not_simulated):
        why = why_not_simulated(sims, stopped=getattr(self.ctx.runner, "stopped", False))
        if why:  # stopped, or no password: zypper's words were cut short, they are not a result
            self._say(why)
            return
        res = merge_results([parse_dry_run(st.output, source="zypper " + (st.args[2] if len(st.args) > 2 else ""))
                             for st in sims])
        view = getattr(getattr(self.ctx, "terminal", None), "view", None)
        if view is not None:
            for line in summary_lines(res):
                view.note(line, "error" if res["problems"] and line.startswith(_("Problem: {text}").split("{")[0])
                          else "ok")
        self._say(_("Simulated: nothing has been changed, and nothing was prepared."))
        rows = [row for row, on in self._tick_rows() if on]
        _sim, prepare, _only = tick_labels(rows)
        removed = [it["name"] for it in res.get("groups", {}).get("to-remove", [])]
        dlg = TickedSimulationDialog(
            res, command, simulated, not_simulated, prepare,
            _("Prepares {names} in the bar at the bottom, and closes this window. Nothing changes until you press "
              "“Do it now…”.").format(names=names_text(rows)),
            parent=self, protected=protect.protected_rpms(self.ctx.settings, removed) if removed else ())
        rc = dlg.exec()
        chosen = list(getattr(dlg, "chosen", None) or [])
        dlg.deleteLater()
        if rc == TickedSimulationDialog.PREPARE:
            self.queue_ticked()
        elif rc == TickedSimulationDialog.RESOLVE and chosen:
            # the problem window showed what runs now and asked: its locks run at once, the rest is prepared, and
            # the prepared changes (now with the ticked ones) are simulated again
            self.queue_ticked()
            self.ctx.apply_solutions(chosen, then=self.ctx.simulate_queue, confirmed=True)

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
        menu = contextmenu.from_buttons(self, self.details.card_buttons())
        return contextmenu.show(menu, lst.viewport(), pos)

    def _apply_queue(self, extras=()):
        """The usual Apply question of the window, for what is in the queue now. extras: the programs from the web
        that "Update everything" downloaded after the routine: their installs are not the update itself (when only
        one of them fails, the notice at the end is not red: finished.optional)."""
        if not self.ctx.queue.actions:
            self._say(_("Nothing was prepared, so there is nothing to do."))
            return
        if extras:
            from ..txqueue import is_file_target
            for a in self.ctx.queue.of("install"):
                if is_file_target(a.target, a.opts) and a.opts.get("package") in set(extras):
                    a.optional = True
        self.ctx.apply_queue()

    # ------------------------------------------------ dup simulation, in its own window
    def _build_dup_dialog(self):
        dlg = QDialog(self)
        dlg.setWindowTitle(_("Simulate updating everything"))  # "Simulate it first…" of the green button's arrow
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
        self.o_from = QComboBox(dlg)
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
        self.sim_lbl = muted(_("It asks for the administrator password. Programs from the web are not in it."), dlg)
        self.sim_lbl.setToolTip(_("zypper needs root even to simulate, and it does not know a program from the web "
                                  "until its file is downloaded: tick those in the list and simulate them with the "
                                  "button under it."))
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
        res = parse_dry_run(st.output, source=flow_texts()["source"])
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
            self.sim_lbl.setText(_("zypper found a problem:") + "\n" + "\n".join(res["problems"][:3]))
            QTimer.singleShot(0, lambda: self._resolve(items, args, then, seen=seen))
        elif res["problems"]:
            self.sim_lbl.setText(_("zypper found a problem:") + "\n" + "\n".join(res["problems"][:5]))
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
                and self._clean_wanted():
            names = unneeded.replaceable(items)
            if names:
                job["auto_tried"] = True  # once: if it comes back, the problem window decides
                job["say"](_("Looking whether anything will need {names} after the update…").format(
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
        accepted = dlg.exec()
        chosen = dlg.chosen()
        wait = getattr(dlg, "wait_requested", False)
        dlg.deleteLater()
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
            "The routine goes on. {names} will not be needed after the update: Zypp Desk removes it at the end, "
            "without asking you.", "The routine goes on. {names} will not be needed after the update: Zypp Desk "
            "removes them at the end, without asking you.", n).format(names=join_list(names))
        box = next((b for b in job.get("boxes") or [] if shiboken6.isValid(b)), None)
        if box is not None:
            box.set_state("running", ngettext("{names}: nothing will need it; it stays until the end and is then "
                                              "removed", "{names}: nothing will need them; they stay until the end "
                                              "and are then removed", n).format(names=join_list(names)))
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
        names = [n for n in names if n in set(unneeded.promised(self.ctx.settings))]
        if not names:
            return
        self.ctx.terminal.view.note(_("The update did not end, so nothing is removed. Zypp Desk only takes away the "
                                      "lock it had put on {names} for it: the next update looks at it again.").format(
            names=join_list(names)), "info")

        def done(ok):
            if ok:
                unneeded.forget(self.ctx.settings, unlocked=names)
            self._show_extras()
        self.ctx.run([Step("zypper", ["-n", "removelock", "--", *names])], _("Take away the lock kept for the update"),
                     on_done=done)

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
        job["say"](_("Looking at the free space…"))
        self._job_async(dup_facts, res, getattr(self, "_repos", None),
                        on_done=lambda facts, err: self._facts_ready(job, res, facts if not err else {}))

    def _facts_ready(self, job, res, facts):
        if job.get("choose"):
            self._choose_parts(job, res, facts)
            return
        plan = facts.get("plan")
        if plan and plan["feasible"]:
            self._check_parts(job, res, facts, plan, {})  # the question comes once every part is checked
            return
        self._ask(job, res, facts)

    def _ask(self, job, res, facts):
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
                                                        what=job.get("what") or [], before=job.get("before") or []),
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
            self.ctx.run(mirrors.insert([_copy(job["download"])], self.ctx.settings, None, _("before the download")),
                         t["download"],
                         on_done=lambda ok: self._downloaded(job, ok))
        elif key == "remind":
            self._remind_tomorrow(job)
        elif key == "free":
            self.ctx.run(cleaning, _("Free up space"), on_done=lambda ok: self._job_freed(job, cleaning))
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

    @staticmethod
    def _job_after(job):
        """The steps after the update: the rest of the routine, then what is ticked that the routine does not
        update (each of those even if the step before failed, as after the routine)."""
        return list(job["post"]) + list(job.get("extra") or [])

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
        job["say"]("")  # "Looking at the free space…" and the like are over: the terminal says what runs
        web = list(job.get("web") or []) if job["routine"] else []
        if job["routine"]:
            title = _("Routine: {text}").format(text=routine.steps_text(chain))
            self.run_steps = chain
            self._show_steps(chain, custom=True)  # the band shows what runs
            if web:  # and, last, the programs from the web it downloads when it ends
                self._extra_note = self._web_box(len(chain) + 1, web)
            if self._clean_due_at_end():  # and the removal of what is no longer needed
                self._clean_box = self._make_clean_box(len(chain) + (2 if web else 1))
                self._keep_phases(chain, 0, chain)
            self._run_web = web  # before ctx.run: the run may end inside it
            self._set_running(True)
            if not chain:  # nothing to run, only the programs from the web to download
                QTimer.singleShot(0, lambda: job["done"](True))
                return

        def done(ok):
            job["done"](ok)
            if parts and not ok:
                if getattr(self, "_cleaning", False):  # the end waits for the unlock of what was kept: said after it
                    self._after_clean = lambda: self._parts_stopped(job, part_steps)
                else:
                    self._parts_stopped(job, part_steps)

        if not self.ctx.run(chain, title, on_done=done) and job["routine"]:
            self._run_web = []
            self._set_running(False)
            self._restore_band()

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

    def _choose_parts(self, job, res, facts):
        """"Update in parts…": the plans for 2, 3 and 4 parts (in a thread: rpm), then the question."""
        space = facts.get("space")
        if not space:
            self._job_end(job, _("The free space could not be read, so the update cannot be split into parts. "
                                 "Nothing has been changed."))
            return
        self._dup_asking = True
        job["say"](_("Working out the parts…"))
        self._job_async(self._plans_in, res, space,
                        on_done=lambda plans, err: self._parts_chosen(job, res, facts, plans or {}, err))

    @staticmethod
    def _plans_in(res, space):
        est = heaps.estimates(res, snapshots=space["snapshots"])
        return {n: heaps.plan_in(res, space, n, est=est) for n in heaps.CHOICES}

    def _parts_chosen(self, job, res, facts, plans, err):
        """The question; yes: the chosen plan is checked part by part (simulations), then it runs."""
        self._dup_asking = False
        if err is not None:
            self._job_end(job, _("The parts could not be worked out: {error}").format(error=err))
            return
        # one choice per number of parts that really comes out (on a nearly full disk 2 may give 4)
        choices = {}
        for n in heaps.CHOICES:
            p = plans.get(n)
            if p and p["feasible"] and len(p["parts"]) >= 2:
                choices.setdefault(len(p["parts"]), p)
        if not choices:
            if facts.get("plan") is not None:
                self._ask(job, res, facts)  # the disk is too full even in parts: that question says why
            else:
                self._job_end(job, _("This update is too small to split into parts: “Update everything…” does it at "
                                     "once. The repositories were refreshed; nothing else has been changed."))
            return
        self._dup_asking = True
        try:
            dlg = parts_question(job["parent"], res, facts, choices, job["opts"], job["now"],
                                 after=self._job_after(job) if job["routine"] else [], what=job.get("what") or [],
                                 system=distro.kind())
            key = dlg.exec()
            n = dlg.chosen
            dlg.deleteLater()
        finally:
            self._dup_asking = False
        if key != "parts" or n not in choices:
            job["cancel"]()
            job["end"]()
            return
        p = choices[n]
        space = dict(facts["space"], part_cap=p["part_cap"])  # a plan made again by review() keeps the size
        self._check_parts(job, res, dict(facts, space=space, plan=p), p, {})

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
        if self.ctx.run(steps, ngettext("Simulation of {n} part", "Simulation of {n} parts", n).format(n=n),
                        on_done=lambda ok: self._parts_simulated(job, res, facts, p, sims, todo, steps)):
            job["say"](ngettext("Checking the part with a simulation before asking…",
                                "Checking each of the {n} parts with a simulation before asking…", n).format(n=n))
        else:
            self._job_end(job, _("Wait until the current command finishes."))

    def _parts_simulated(self, job, res, facts, p, sims, todo, steps):
        if getattr(self.ctx.runner, "stopped", False):  # "Stop now" while the parts were checked
            self._job_end(job, _("Stopped as you asked: nothing more was simulated, and nothing was changed."))
            return
        if any(st.code in (126, 127) or st.state == "skipped" for st in steps):
            self._job_end(job, _("Not simulated: the administrator password was not given."))
            return
        new = []
        for part, st in zip(todo, steps):
            r = parse_dry_run(st.output, source="zypper update")
            new.append((heaps.part_key(part["names"]), r))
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
        if job.get("choose"):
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
        self._after_change()
