# SPDX-License-Identifier: GPL-3.0-or-later
"""One window that says what will happen, before it happens.

The same window for the question ("Update the whole computer?", "Install VLC?") and for the simulation ("Simulation of
the update of the whole computer"): what is simulated is exactly what its green button does. It says, for someone who
has never used it:

- what kind of change it is: updating (brings up to date what you have and, at the end, leaves it clean) or installing
  (adds something new and touches nothing else);
- the steps, numbered, in the order they run;
- three figures: what is added, what is updated, what is removed;
- whether the computer has to be restarted.

Two buttons: the safe one (Enter), and the green one with the verb of what it does. The packages and zypper's commands
are one click away, folded.

The figures come from zypper's solver, asked without a password (forecast.py), or from zypper's own simulation. When
they cannot be known (another computer, no python3-solv), the window says so instead of guessing.
"""

import shlex
import time

from PySide6.QtCore import QDateTime, QLocale, Qt
from PySide6.QtGui import QColor, QPainter, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QStackedLayout, QVBoxLayout,
                               QWidget)

from .. import diskspace, heaps, question, retired, routine, webkeep
from ..i18n import _, ngettext
from ..runner import zypper_subcommand
from ..simulation import human_size
from ..style import BLUE, BLUE_FILL, GREEN, GREY, GREY_FILL, ORANGE
from ..txqueue import installation_label
from ..ui import Chip, FlowLayout, discard, icon, mono
from ..updatejob import REFRESH, and_more, copy, short_name, update_words
from .updates import _n, join_list, names_text

SHOWN = 400  # names in the folded list, at most
ICONS = {"update": "system-software-update", "install": "package-new|list-add", "remove": "package-remove|edit-delete"}
OLD_LISTS_S = 30 * 60  # the figures say when the lists of the repositories are from, when they are older than this


def _circle(text, color, size=24):
    """A number in a filled circle, as the boxes of the work in progress have."""
    pm = QPixmap(size * 2, size * 2)
    pm.setDevicePixelRatio(2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawEllipse(0, 0, size, size)
    f = p.font()
    f.setBold(True)
    f.setPixelSize(int(size * 0.55))
    p.setFont(f)
    p.setPen(QColor("white"))
    p.drawText(0, 0, size, size, int(Qt.AlignmentFlag.AlignCenter), str(text))
    p.end()
    return pm


def steps_frame(steps):
    """What it will do, in order: one frame, a line for each step: (title, what it means), or (title, what it means,
    False) for a step that is not done this time (grey)."""
    f = question._frame("plansteps")
    v = QVBoxLayout(f)
    v.setContentsMargins(14, 10, 14, 12)
    v.setSpacing(9)
    v.addWidget(question.label(_("What it will do, in this order:") if len(steps) > 1 else _("What it will do:"),
                               muted=True, small=True))
    for i, (title, detail, *done) in enumerate(steps, 1):
        on = not done or bool(done[0])
        h = QHBoxLayout()
        h.setSpacing(11)
        pic = QLabel()
        pic.setPixmap(_circle(i, BLUE_FILL if on else GREY_FILL))
        pic.setFixedSize(24, 24)
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        tv.setSpacing(0)
        tv.addWidget(question.label(title, bold=True, muted=not on))
        if detail:
            tv.addWidget(question.label(detail, small=True, muted=True))
        h.addLayout(tv, 1)
        v.addLayout(h)
    return f


def _tile(number, word, detail, color, strong=False):
    f = question._frame("plantile", color if number not in ("0", "+0", "−0") else None, alpha_bg=0.07)
    f.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    v = QVBoxLayout(f)
    v.setContentsMargins(12, 8, 12, 9)
    v.setSpacing(1)
    top = QHBoxLayout()
    top.setSpacing(8)
    n = question.label(number, bold=True, color=color if number not in ("0", "+0", "−0") else GREY, wrap=False)
    nf = n.font()
    nf.setPointSizeF(nf.pointSizeF() * 1.7)
    n.setFont(nf)
    top.addWidget(n, 0, Qt.AlignmentFlag.AlignBaseline)
    top.addWidget(question.label(word, bold=True), 1, Qt.AlignmentFlag.AlignBaseline)
    v.addLayout(top)
    v.addWidget(question.label(detail, small=True, muted=not strong))
    v.addStretch(1)
    return f


def figures(new, changed, removed, removed_note="", strong=False):
    """Three figures: what is added, what is updated, what is removed. strong: the note under the last one matters."""
    w = QWidget()
    g = QGridLayout(w)
    g.setContentsMargins(0, 0, 0, 0)
    g.setHorizontalSpacing(8)
    tiles = [
        (f"+{_n(len(new))}" if new else "0", ngettext("is added", "are added", len(new)),
         names_text([dict(name=x) for x in new], 3) if new else _("Nothing new."), GREEN),
        (_n(len(changed)) if changed else "0", ngettext("is updated", "are updated", len(changed)),
         names_text([dict(name=x) for x in changed], 3) if changed else _("What you have stays as it is."), BLUE),
        (f"−{_n(len(removed))}" if removed else "0", ngettext("is removed", "are removed", len(removed)),
         (removed_note or names_text([dict(name=x) for x in removed], 3)) if removed else _("Nothing is removed."),
         ORANGE, strong)]
    for i, t in enumerate(tiles):
        g.addWidget(_tile(*t), 0, i)
        g.setColumnStretch(i, 1)
    return w


def _folded(closed, opened, text):
    """A link that opens a list under it (the packages, the commands): closed at first."""
    w = QWidget()
    v = QVBoxLayout(w)
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(3)
    body = question.label(text, small=True, selectable=True, muted=True, font=mono())
    body.setContentsMargins(14, 2, 0, 4)
    body.hide()
    row = QHBoxLayout()
    w.link = question._More(closed, opened, body)
    row.addWidget(w.link)
    row.addStretch(1)
    v.addLayout(row)
    v.addWidget(body)
    w.body = body
    return w


def folded_commands(cmds, note="", zypper=None, head=""):
    """The exact commands, folded under their link ("▸ Show zypper's commands"). zypper: whether they are zypper's
    (None: when any of them is; an app of Flatpak alone has flatpak's). head: a line over them."""
    if zypper is None:
        zypper = any("zypper" in c for c in cmds)
    return _folded(_("▸ Show zypper's commands") if zypper else _("▸ Show the commands"),
                   _("▾ Hide zypper's commands") if zypper else _("▾ Hide the commands"),
                   "\n".join(x for x in (head, _numbered(cmds, note)) if x))


def set_folded(w, closed, text):
    """Other words for a list made by _folded(), when what it lists changed: its link while closed, and the list."""
    w.body.setText(text)
    w.link.set_closed(closed)


def _note(text):
    """A small grey line between the figures and the rest."""
    lbl = question.label(text, small=True, muted=True)
    lbl.setContentsMargins(0, 0, 3, 0)
    return lbl


def simulated_tag():
    """The line at the top of a simulation: it works out, and nothing has been changed."""
    f = question._frame("plantag", BLUE, alpha_bg=0.10)
    h = QHBoxLayout(f)
    h.setContentsMargins(12, 7, 12, 7)
    h.setSpacing(9)
    h.addWidget(question.label(_("This is the result of the simulation: it can be done without problems."), bold=True), 1)
    h.addWidget(question.label(_("Nothing has been changed."), muted=True, wrap=False))
    return f


def stays_words(names, kept=True):
    """(title, text) about programs of yours that openSUSE's list of retired packages would take away (retired.py)."""
    n, what = len(names), names_text([dict(name=x) for x in names], 20)
    if kept:
        return (ngettext("{names} stays", "{names} stay", n).format(names=what),
                ngettext("It did not come from openSUSE. But openSUSE has retired a package of the same name, and with "
                         "this update zypper could take yours away too.",
                         "They did not come from openSUSE. But openSUSE has retired packages of the same names, and with "
                         "this update zypper could take yours away too.", n))
    return (ngettext("{names} will be removed", "{names} will be removed", n).format(names=what),
            ngettext("openSUSE has retired a package with this name, so zypper takes yours away too. To have it again, "
                     "you would have to install it again.",
                     "openSUSE has retired packages with these names, so zypper takes yours away too. To have them "
                     "again, you would have to install them again.", n))


class _Place(QWidget):
    """A place for one widget out of several, always as tall as the tallest one: what is under it does not move when it
    turns to another one (the box you are pressing stays under the mouse)."""

    def __init__(self, *widgets):
        super().__init__()
        self.stack = QStackedLayout(self)
        self.put(*widgets)

    def put(self, *widgets):
        """Other widgets; the same one of them is seen."""
        i = max(0, self.stack.currentIndex())
        for old in [self.stack.widget(k) for k in range(self.stack.count())]:
            self.stack.removeWidget(old)
            discard(old)
        for w in widgets:
            if len(widgets) > 1 and isinstance(w.layout(), QVBoxLayout):
                w.layout().addStretch(1)  # the shorter one keeps its lines together
            self.stack.addWidget(w)
        self.turn(i)

    def turn(self, i):
        self.stack.setCurrentIndex(min(i, self.stack.count() - 1))


class KeepBox(question.QFrame):
    """Programs of yours that zypper would take away with the update, because openSUSE has retired a package with the
    same name: they stay, unless you untick it. on_change(keep) is called when you do."""

    def __init__(self, names):
        super().__init__()
        self.names, self.on_change = list(names), None
        self.setObjectName("plankeep")
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 8, 12, 9)
        v.setSpacing(3)
        self.words = _Place(self._page(True), self._page(False))
        v.addWidget(self.words)
        self.check = QCheckBox(_("Keep {name}").format(name=names[0]) if len(names) == 1 else _("Keep them"))
        self.check.setChecked(True)
        self.check.setToolTip(_("While the update runs, Zypp Desk locks what stays, and unlocks it at the end."))
        # Enter on it would answer the question ("Not yet"). Nor does it untick it: that makes what the green button does
        # bigger. It says that Space chooses it
        question.enter_never(self.check)
        v.addWidget(self.check, 0, Qt.AlignmentFlag.AlignLeft)
        self.check.toggled.connect(self._show)
        self._show(True)

    def _page(self, keep):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        title, text = stays_words(self.names, keep)
        v.addWidget(question.label(title, bold=True))
        v.addWidget(question.label(text, small=True))
        return w

    def _show(self, keep):
        title, text = stays_words(self.names, keep)
        self.words.turn(0 if keep else 1)
        self.check.setAccessibleDescription(f"{title}. {text}")
        c = QColor(BLUE if keep else ORANGE)
        rgb = f"{c.red()}, {c.green()}, {c.blue()}"
        self.setStyleSheet(f"QFrame#plankeep {{ background: rgba({rgb}, 0.08); border: 1px solid rgba({rgb}, 0.40); "
                           "border-radius: 10px; }")
        if self.on_change:
            self.on_change(keep)


class PlanDialog(question.Question):
    """plan: what update_plan(), install_plan()… give: dict(kind "update" | "install" | "remove", title, sim_title,
    lead, steps [(title, what it means)], facts (forecast.figures(), or None when they are not known), also (names
    updated outside zypper), notes, after (a sentence in a blue box), danger [(title, text)] (red boxes: it would do
    more than what was asked for), commands, yes (the green button), never (it cannot be done from here), room
    (diskspace.update_room(): the box with the room on the disk, and whether to do it all at once or in parts), ways
    ({n: dict(steps, commands, yes)}: what the window says for that many parts), pick (the parts to start with), keep
    (the programs of yours that zypper would take away: KeepBox), without (the same dict, for when they are not kept)).
    simulated: the window of the simulation, whose green button does what it shows, with no other question. exec(): "yes",
    "no" or None; .pick is in how many parts (1: all at once), .keep whether those programs stay."""

    def __init__(self, parent, plan, simulated=False):
        facts = plan.get("facts") or {}
        known = bool(facts.get("ok"))
        items = [question.box("error", text, head) for head, text in plan.get("danger") or []]
        if simulated and not items:
            items.append(simulated_tag())
        self.pick, self.keep, self._plan = 1, True, plan
        self._both = [plan] + ([plan["without"]] if plan.get("without") else [])  # kept, not kept
        self._steps, self._figures = _Place(*[steps_frame(p["steps"]) for p in self._both]), None
        items.append(self._steps)
        self.keep_box = None
        if plan.get("keep"):  # before the figures: the one thing to decide is seen also on a small screen
            self.keep_box = KeepBox(plan["keep"])
            items.append(self.keep_box)
        count = _count(plan)
        if known:
            self._figures = _Place(*[_plan_figures(p) for p in self._both])
            items.append(self._figures)
        elif facts:  # the solver found a problem: zypper will stop on it, and a window asks what to do
            items.append(question.box("warn", _("Before it installs anything, Zypp Desk opens a window with the ways to "
                                                "solve it, explained, and you choose."),
                                      _("There is a problem to solve first.")))
        elif not plan.get("no_figures"):
            items.append(_note(_("How many packages it adds, updates or removes is only known when zypper looks: the "
                                 "simulation shows it without changing anything.")))
        items += [_note(x) for x in plan.get("notes") or []]
        if known and not simulated and old_lists(facts):
            items.append(_note(old_lists(facts)))
        self.room_box = None
        if plan.get("room"):
            self.room_box = RoomBox(plan["room"], bool(plan.get("ways")), plan.get("pick"))
            items.append(self.room_box)
        if plan.get("after"):
            items.append(question.box("info", plan["after"]))
        if plan.get("back"):
            items.append(_note("↩ " + plan["back"]))
        if known and restart_box(facts) is not None:
            items.append(restart_box(facts))
        self.folds = QWidget()
        fh = QVBoxLayout(self.folds)
        fh.setContentsMargins(2, 0, 0, 0)
        fh.setSpacing(3)
        self._packages = None
        if known and count:
            self._packages = _folded(_show_packages(count), _("▾ Hide the packages"),
                                     _listing(facts, plan.get("also") or []))
            fh.addWidget(self._packages)
        self._commands = None
        if plan.get("commands"):
            self._commands = folded_commands(plan["commands"], plan.get("commands_note"))
            fh.addWidget(self._commands)
        items.append(self.folds)
        title = plan["sim_title"] if simulated else plan["title"]
        super().__init__(
            parent, title, icon_name=ICONS[plan["kind"]], lead=plan["lead"], items=items, width=690,
            password=plan.get("password", True), password_note=plan.get("password_note"),
            buttons=[("no", _("Close") if simulated or plan.get("never") else _("Not yet"), False,
                      _("Nothing changes."))] + (
                [] if plan.get("never") else
                # never green when it would do more than what was asked for
                [("yes", plan["yes"], not plan.get("danger"), "\n".join(plan.get("commands") or []))]))
        if self.room_box is not None:
            self.room_box.on_pick = self._picked
            self._picked(self.room_box.pick)
        if self.keep_box is not None:
            self.keep_box.on_change = self._kept

    def _kept(self, keep):
        """What zypper would take away stays, or goes with the update: the figures and the commands say it."""
        self.keep = keep
        plan = self._plan if keep else self._plan.get("without") or self._plan
        self._steps.turn(0 if keep else 1)
        if self._figures is not None:
            self._figures.turn(0 if keep else 1)
        if self._packages is not None:
            set_folded(self._packages, _show_packages(_count(plan)), _listing(plan["facts"], plan.get("also") or []))
        self._show_way(plan)

    def _picked(self, n):
        """All at once, or in n parts: the steps, the commands and the green button say it."""
        if n == self.pick or n not in (self._plan.get("ways") or {}):
            return
        self.pick = n
        self._steps.put(*[steps_frame(((p.get("ways") or {}).get(n) or p)["steps"]) for p in self._both])
        self._show_way(self._plan if self.keep else self._plan.get("without") or self._plan)

    def _show_way(self, plan):
        way = (plan.get("ways") or {}).get(self.pick) or plan
        if self._commands is not None:
            self._commands.body.setText(_numbered(way["commands"], plan.get("commands_note")))
        if "yes" in self.buttons:
            self.buttons["yes"].setText(way["yes"])
            self.buttons["yes"].setToolTip("\n".join(way["commands"]))
        self.refit()


def old_lists(facts):
    """What the figures are from, when the lists of the repositories are not of now; ""."""
    if not facts.get("lists") or time.time() - facts["lists"] <= OLD_LISTS_S:
        return ""
    return _("These figures are from the lists of {when}. Zypp Desk looks for what is new first, so there may be a few "
             "more.").format(when=_when(facts["lists"]))


def way_back(snapshots):
    """What can be done when an update goes wrong, said before it starts. snapshots: diskspace.snapshots_in_use();
    None when it is not known (then nothing is promised)."""
    if snapshots is None:
        return ""
    if snapshots:
        return _("If something goes wrong: a snapshot of the system is taken first. You can go back to it from History or, "
                 "if the computer does not start, from the menu it shows when it is turned on.")
    return _("If something goes wrong: History has “Undo…”, which puts back the versions that a repository still has.")


def restart_box(facts):
    """The orange box that says that the computer has to be restarted afterwards; None."""
    if not facts.get("restart"):
        return None
    kernel = facts.get("kernel")
    return question.box(
        "warn", _("You can go on working and restart when it suits you."),
        _("Afterwards the computer has to be restarted: there is a new kernel ({version}).").format(version=kernel)
        if kernel else _("Afterwards the computer has to be restarted."))


def _moves(plan):
    """(added, updated, removed, of these the ones that nothing needs any more): the names, from the plan's figures."""
    facts = plan.get("facts") or {}
    new = [x[0] for x in facts.get("new") or []]
    changed = [x[0] for x in facts.get("changed") or []] + list(plan.get("also") or [])
    replaced, clean = [x[0] for x in facts.get("removed") or []], [x[0] for x in facts.get("clean") or []]
    return new, changed, replaced, clean


def _count(plan):
    new, changed, replaced, clean = _moves(plan)
    return len(new) + len(changed) + len(set(replaced) | set(clean))


def _plan_figures(plan):
    new, changed, replaced, clean = _moves(plan)
    facts = plan.get("facts") or {}
    return figures(new, changed, replaced + [x for x in clean if x not in replaced],
                   _removed_note(replaced, clean, plan["kind"], facts),
                   any(facts.get(k) for k in ("retired", "orphaned", "broken")))


def _show_packages(n):
    return ngettext("▸ Show the package", "▸ Show the {n} packages", n).format(n=_n(n))


def _numbered(cmds, note=""):
    return "\n".join([*(f"{i}. {c}" if len(cmds) > 1 else c for i, c in enumerate(cmds, 1)), *([note] if note else [])])


class RoomBox(question.QFrame):
    """The room on the disk for the update, and how to do it: all at once, or in 2, 3 or 4 parts, when there is little.
    room: diskspace.update_room(); ways: the parts can be chosen; pick: the parts to start with (None: what is best).
    on_pick(n) is called when another one is chosen."""

    def __init__(self, room, ways=True, pick=None):
        super().__init__()
        self.room, self.on_pick = room, None
        choose = ways and room["splits"]
        self.pick = (pick or room["best"]) if choose else 1
        if choose and not self._can(self.pick):
            self.pick = room["best"]
        self.setObjectName("planroom")
        c = QColor(ORANGE)
        self.setStyleSheet(
            "QFrame#planroom { background: rgba(%d, %d, %d, 0.08); border: 1px solid rgba(%d, %d, %d, 0.40); "
            "border-radius: 10px; }" % ((c.red(), c.green(), c.blue()) * 2) if room["state"] != "fits" else
            "QFrame#planroom { background: palette(base); border: 1px solid rgba(127, 140, 141, 0.35); "
            "border-radius: 10px; }")
        v = QVBoxLayout(self)
        v.setContentsMargins(14, 10, 14, 11)
        v.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(10)
        pic = QLabel()
        pic.setPixmap(icon("drive-harddisk").pixmap(22, 22))
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(1)
        title, detail = self._words(choose, bool(pick and pick > 1))
        words.addWidget(question.label(title, bold=True))
        words.addWidget(question.label(detail, small=True, muted=True))
        head.addLayout(words, 1)
        v.addLayout(head)
        disk = room["cache"]  # where it downloads: what changes with the parts
        self.bar = question.Bar(disk["used"], room["need"].get(self.pick, 0), disk["used"] + disk["free"])
        v.addWidget(self.bar)
        self.chips, self.say = {}, None
        if not choose:
            return
        v.addSpacing(3)
        row = FlowLayout(spacing=8)  # (in German they do not fit on one line)
        row.addWidget(question.label(_("How do you want to do it?"), bold=True, wrap=False))
        group = QButtonGroup(self)
        group.setExclusive(True)
        for n in (1,) + diskspace.PARTS:
            text = _("All at once") if n == 1 else ngettext("In {n} part", "In {n} parts", n).format(n=_n(n))
            chip = Chip(text, n == self.pick, self)
            if n != self.pick:  # Tab goes to the one that is chosen, then the arrows (from there on Qt does it itself)
                chip.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
            chip.setAccessibleName(f'{_("How do you want to do it?")} {text}')
            if not self._can(n):
                chip.setEnabled(False)
                chip.setToolTip(_("There is not enough room on the disk to do it all at once.") if n == 1 else
                                ngettext("There is not enough room on the disk to do it in {n} part.",
                                         "There is not enough room on the disk to do it in {n} parts.", n).format(
                                    n=_n(n)))
            else:
                chip.setToolTip(self._say(n))
            chip.toggled.connect(lambda on, k=n: on and self._choose(k))
            question.enter_presses(chip)  # Enter chooses it, as Space does (it changes nothing yet)
            group.addButton(chip)
            row.addWidget(chip)
            self.chips[n] = chip
        v.addLayout(row)
        self.say = question.label(self._say(self.pick), small=True, muted=True)
        v.addWidget(self.say)

    def _can(self, n):
        """Whether doing it in n parts may be chosen: not when it surely does not fit. The best one always can (when none
        fits for sure, Zypp Desk makes as many parts as the disk needs)."""
        fits = self.room.get("fits") or {}
        return fits.get(n, n > 1 or self.room["state"] != "over") or n == self.room["best"] and n > 1

    def _words(self, choose, asked):
        r, hs = self.room, human_size
        free = hs(r["cache"]["free"])
        better = r["best"] if choose and r["best"] > 1 else 0
        if not r["known"]:
            title = _("There is little room on the disk") if r["state"] != "fits" else _("Room on the disk")
            detail = _("There are {free} free. How much this update takes is only known when zypper looks.").format(
                free=free)
        else:
            title = _("There is not enough room for this update") if r["none"] else {
                "fits": _("There is room on the disk"), "tight": _("The disk is nearly full"),
                "over": _("It does not fit on the disk all at once")}[r["state"]]
            need = r["need"][1]
            detail = _("All at once it takes {need}, and there are {free} free.").format(need=hs(need), free=free) \
                if need >= diskspace.MiB else _("It takes no more room, and there are {free} free.").format(free=free)
        if not r["same"]:
            detail += " " + _("That is on the disk of {folder}, where the downloads go. On the system disk it takes "
                              "{need} more, and there are {free} free.").format(
                folder=r["cache"]["mount"], need=hs(r["grows"]), free=hs(r["root"]["free"]))
        if r["none"]:
            detail += " " + (_("At least {short} more free space is needed, counting the {margin} that Zypp Desk keeps "
                               "free as room to spare.") if r["keeps"] else
                             _("Even split into parts, at least {short} more free space is needed, counting the {margin} "
                               "that Zypp Desk keeps free as room to spare.")).format(
                short=hs(r["short"]), margin=hs(r["spare"]))
            detail += " " + (_("Free up space first, for example the old snapshots: History says how to delete one.")
                             if r["snapshots"] else _("Free up space first."))
            detail += " " + _("Computer says how full the disk is, and “See what takes room…” says what can go.")
        elif better and r["known"] and not r["works"].get(better):
            detail += " " + _("Even in parts there may not be enough: then Zypp Desk says it before it installs "
                              "anything, and how to free up space.")
        elif better:
            detail += " " + ngettext("Better in {n} part.", "Better in {n} parts.", better).format(n=_n(better))
        elif r["keeps"] and (asked or r["state"] != "fits"):
            detail += " " + _("Doing it in parts would save nothing: your repositories keep what they download.")
        elif asked and not choose:
            detail += " " + _("It is a small update, so it is done all at once.")
        return title, detail

    def _say(self, n):
        """What doing it in n parts means, in a line."""
        if n == 1:
            return _("It downloads everything and then installs it.")
        text = _("It downloads and installs the first half, deletes what it downloaded, and then does the other half.") \
            if n == 2 else _("It downloads and installs the first part, deletes what it downloaded, and goes on with the "
                             "next one.")
        size = self.room["need"].get(n)
        if size and size >= diskspace.MiB:
            text += " " + _("It takes about {size} at most.").format(size=human_size(size))
        if (self.room.get("works") or {}).get(n) is False:
            text += " " + _("With so little room there may be more parts: Zypp Desk works out how many.")
        return text

    def _choose(self, n):
        self.pick = n
        self.say.setText(self._say(n))
        self.bar.extra = self.room["need"].get(n, 0)
        self.bar.update()
        if self.on_pick:
            self.on_pick(n)


def _when(ts):
    """'14:05' for today, else the day and the time, in the user's own format."""
    when, loc = QDateTime.fromSecsSinceEpoch(int(ts)), QLocale()
    if when.date() == QDateTime.currentDateTime().date():
        return _("today at {time}").format(time=loc.toString(when.time(), QLocale.FormatType.ShortFormat))
    return loc.toString(when, QLocale.FormatType.ShortFormat)


def _yours(facts):
    """Of what openSUSE's list takes away, the names that did not come from openSUSE: it has retired another package."""
    return {x[0] for x in facts.get("keep") or [] if x[2] != "protected"}


def _removed_note(replaced, clean, kind, facts):
    """Why packages go, under their figure. facts: of those replaced, the ones that go because openSUSE has retired
    them (retired), only because no repository has them any more and the routine asks for it (orphaned), or though they
    are yours, because they do not work with what is new (broken): they are said by name."""
    if kind == "remove" or not (replaced or clean):
        return ""
    old = [x for x in replaced if x in set(facts.get("retired") or [])]
    mine = [x for x in old if x in _yours(facts)]
    old = [x for x in old if x not in mine]
    loose = [x for x in replaced if x in set(facts.get("orphaned") or [])]
    lost = [x for x in replaced if x in set(facts.get("broken") or [])]
    said = []
    if lost:
        said.append(ngettext("{names}: it does not work with the new packages.",
                             "{names}: they do not work with the new packages.", len(lost)).format(
            names=names_text([dict(name=x) for x in lost], 6)))
    if mine:
        said.append(ngettext("{names}: named like a package that openSUSE has retired.",
                             "{names}: named like packages that openSUSE has retired.", len(mine)).format(
            names=names_text([dict(name=x) for x in mine], 3)))
    if old:
        said.append(ngettext("{names}: openSUSE has retired it.", "{names}: openSUSE has retired them.", len(old)).format(
            names=names_text([dict(name=x) for x in old], 3)))
    if loose:
        said.append(ngettext("{names}: no repository has it any more.", "{names}: no repository has them any more.",
                             len(loose)).format(names=names_text([dict(name=x) for x in loose], 3)))
    if said:
        text, old = " ".join(said), lost + mine + old + loose
        others, clean = [x for x in replaced if x not in old], [x for x in clean if x not in old]
        if others and clean:
            text += " " + _("The new versions replace the others or do not work with them, or nothing needs them any "
                            "more.")
        elif others:
            text += " " + ngettext("The new versions replace the other one, or do not work with it.",
                                   "The new versions replace the others, or do not work with them.", len(others))
        elif clean:
            text += " " + ngettext("Nothing needs the other one any more.", "Nothing needs the others any more.",
                                   len(clean))
        return text
    if not replaced:
        return ngettext("Nothing needs it any more.", "Nothing needs them any more.", len(clean))
    if not clean:
        return ngettext("The new versions replace it, or do not work with it.",
                        "The new versions replace them, or do not work with them.", len(replaced))
    return _("The new versions replace them or do not work with them, or nothing needs them any more.")


def _listing(facts, also):
    """The folded list: every package, with its versions."""
    out = []

    def group(head, lines):
        if lines:
            out.append(head)
            out.extend("  " + x for x in lines[:SHOWN])
            if len(lines) > SHOWN:
                out.append("  " + ngettext("… and {n} more", "… and {n} more", len(lines) - SHOWN).format(
                    n=_n(len(lines) - SHOWN)))

    short = lambda v: str(v).split(":", 1)[-1]  # noqa: E731 - the epoch means nothing to people
    group(_("Added:"), [f"{n}  {short(v)}" for n, v in facts.get("new") or []])
    group(_("Updated:"), [f"{n}  {short(a)} → {short(b)}" for n, a, b in facts.get("changed") or []] + list(also))
    marks = {**dict.fromkeys(facts.get("broken") or [], _("(does not work with the new packages)")),
             **dict.fromkeys(facts.get("orphaned") or [], _("(in no repository any more)")),
             **dict.fromkeys(facts.get("retired") or [], _("(retired by openSUSE)")),
             **dict.fromkeys(_yours(facts).intersection(facts.get("retired") or []),
                             _("(named like one that openSUSE has retired)"))}
    group(_("Removed:"), list(dict.fromkeys(
        f"{n}  {short(v)}" + (f"  {marks[n]}" if n in marks else "")
        for k in ("removed", "clean") for n, v in facts.get(k) or [])))
    return "\n".join(out)


def _short_command(st):
    """A command with a long list of names shortened."""
    from .. import heaps
    from .updates import _more
    args = list(st.args)
    if st.program == "zypper" and "--" in args and len(args) - args.index("--") > 6:
        i = args.index("--")
        return heaps.shown([st.program, *(shlex.quote(x) for x in args[:i + 1])], args[i + 1:], _more)
    return st.display()


# ------------------------------------------------------------------ an update
def _download_words(job, facts):
    """(title, what it means) of the step that downloads."""
    moved = len(facts.get("new") or []) + len(facts.get("changed") or [])
    if not facts.get("ok") or not moved:
        return _("Download what is new"), _("If a download fails, nothing is installed.")
    title = ngettext("Download {n} package", "Download {n} packages", moved).format(n=_n(moved))
    size = facts.get("download") or 0
    if not size:
        return title, _("Everything is already downloaded.")
    detail = _("{size}. If a download fails, nothing is installed.").format(size=human_size(size))
    if job.names is not None:
        more = len(job.with_them)
        if more:  # why five when three are ticked
            detail = ngettext("What you ticked and {n} package it needs.", "What you ticked and {n} packages it needs.",
                              more).format(n=_n(more)) + " " + detail
    return title, detail


def _parts_words(parts, facts):
    """(title, what it means) of the two steps of an update in parts: they are worked out, then done."""
    moved = len(facts.get("new") or []) + len(facts.get("changed") or []) if facts.get("ok") else 0
    title = ngettext("Update in {n} part", "Update in {n} parts", parts).format(n=_n(parts))
    if moved:
        title = ngettext("{what}: {n} package", "{what}: {n} packages", moved).format(what=title, n=_n(moved))
    size = facts.get("download") if facts.get("ok") else 0
    detail = _("It downloads and installs one part, deletes what it downloaded, and goes on with the next one.")
    return [(ngettext("Work out the {n} part", "Work out the {n} parts", parts).format(n=_n(parts)),
             _("zypper simulates each one first: if they cannot be done, nothing is installed.")),
            (title, (_("{size} in all.").format(size=human_size(size)) + " " if size else "") + detail)]


def job_steps(job, simulated=False, parts=1):
    """What the job will do: [(title, what it means)], in the order it runs. parts: in how many parts."""
    facts = job.facts or {}
    # what is new too, as when they are downloaded and as zypper counts them
    moved = len(facts.get("new") or []) + len(facts.get("changed") or []) if facts.get("ok") else 0
    out, seen = [], set()

    def add(key, title, detail):
        if key not in seen:
            seen.add(key)
            out.append((title, detail))

    downloads = any(st.program == "zypper" and routine.is_download_only(st) for st in job.steps)
    for st in job.steps:
        sub = zypper_subcommand(st.args) if st.program == "zypper" else ""
        if sub in REFRESH:
            add("refresh", _("Look for what is new"), (_("Done a moment ago, for this simulation.") if job.asked else
                 _("Done already, a few minutes ago.")) if simulated else
                _("It asks the repositories for today's lists."))
        elif parts > 1 and st.program == "zypper" and (routine.is_download_only(st) or sub in (
                "patch", "dup", "dist-upgrade", "up", "update")):
            for k, words in enumerate(_parts_words(parts, facts)):
                add(f"parts{k}", *words)
        elif st.program == "zypper" and routine.is_download_only(st):
            if sub == "patch":
                add("patch-download", _("Download the patches"), _("If a download fails, nothing is installed."))
            else:
                add("download", *_download_words(job, facts))
        elif sub == "patch":
            add("patch", _("Install the patches"), _("The corrections of openSUSE, the security ones among them."))
        elif sub in ("dup", "dist-upgrade", "up", "update"):
            if job.names is not None:
                n, more = len(job.names), job.with_them
                title = update_words(n, job.names[0], len(more)) if more else \
                    _("Update only {name}").format(name=job.names[0]) if n == 1 else \
                    ngettext("Update only the ticked one", "Update only the {n} ticked", n).format(n=_n(n))
                detail = names_text([dict(name=x) for x in job.names + more]) if n + len(more) > 1 else ""
            else:
                title = ngettext("Update the whole system: {n} package", "Update the whole system: {n} packages",
                                 moved).format(n=_n(moved)) if moved else _("Update the whole system")
                names = [x[0] for x in facts.get("changed") or []]
                detail = names_text([dict(name=x) for x in _known_first(names)]) if names else ""
            if not downloads:
                first = _download_words(job, facts)
                detail = " ".join(x for x in (detail + "." if detail else "", first[1]) if x)
            add("update", title, detail)
        elif st.program == "flatpak":
            add("flatpak", _("Update the Flatpak apps"), _("All of them, as your routine says."))
        elif st.program == "fwupdmgr":
            add("firmware", _("Update the firmware"), _("It may want a restart to finish."))
        else:
            add(st.display(), st.display(), _("A step of your routine."))
    covered = {"flatpak"} if "flatpak" in seen else set()
    flat = [r.get("title") or r["name"] for r in job.rows if r["kind"] == "flatpak"] if not covered else []
    if flat:
        out.append((ngettext("Update {n} app from Flatpak", "Update {n} apps from Flatpak", len(flat)).format(
            n=_n(len(flat))),
                    names_text([dict(name=x) for x in flat])))
    firm = [r["name"] for r in job.rows if r["kind"] == "firmware"] if "firmware" not in seen else []
    if firm:
        out.append((_("Update the firmware of {names}").format(names=join_list(firm)),
                    _("Keep the computer plugged in. It may want a restart to finish.")))
    if job.web:
        out.append((_("Update {names}, from its website").format(names=join_list(job.web)) if len(job.web) == 1 else
                    ngettext("Update {n} program from the web", "Update {n} programs from the web",
                             len(job.web)).format(n=_n(len(job.web))),
                    (_("It is downloaded and checked before it is installed.") if len(job.web) == 1 else
                     _("{names}. Each one is downloaded and checked before it is installed.").format(
                         names=join_list(job.web))) + (" " + _("zypper cannot simulate this step.") if simulated else "")))
    if job.web_repo:
        out.append(webkeep.words())
    if job.clean:
        clean = [x[0] for x in facts.get("clean") or []]
        if clean:
            detail = ngettext("Removes {n} package that nothing needs any more: {names}.",
                              "Removes {n} packages that nothing needs any more: {names}.", len(clean)).format(
                n=_n(len(clean)), names=names_text([dict(name=x) for x in clean]))
        elif facts.get("ok"):
            detail = _("Removes what nothing needs any more. Now there is nothing.")
        else:
            detail = _("Removes what nothing needs any more.")
        out.append((_("Leave it clean"), detail))
    return out


# programs people know come first in the few names that show
KNOWN = ("kernel-default", "MozillaFirefox", "MozillaThunderbird", "libreoffice", "plasma6-workspace", "Mesa", "systemd",
         "glibc", "gimp", "digikam", "vlc", "kdenlive")


def _known_first(names):
    have = set(names)
    first = [x for x in KNOWN if x in have]
    return first + [x for x in names if x not in first]


def _parts_commands(job, split, parts):
    """The commands of the update in parts, before the packages of each part are known."""
    args, lic = routine.dup_arguments(split["dup"])
    part = ["zypper", "-n", "-v", *heaps.update_options(args, lic)["globals"],
            *heaps.part_args([], heaps.update_options(args, lic)), "…"]
    return ([st.display() for st in split["pre"]] + [" ".join(["zypper --xmlout -n", *args, "--dry-run"])]
            + [" ".join(part) + "  " + _("(part {i} of {n})").format(i=_n(i), n=_n(parts)) for i in range(1, parts + 1)]
            + [st.display() for st in retired.hold([copy(split["dup"])], job.held)]
            + [st.display() for st in split["post"] + job.extra])


def update_plan(job, simulated=False):
    """What the window says of an updatejob.UpdateJob, with its figures (job.facts) and the room on the disk
    (job.room). When zypper would take away something of yours (job.keep), also what it would say without keeping it."""
    plan = _update_plan(job, simulated)
    names = retired.choice(job.facts, job.keep) if job.names is None and not job.let_go else []
    if names:
        facts, plan["keep"] = job.facts, names
        job.let_them_go()
        plan["without"] = _update_plan(job, simulated)
        job.let_go, job.facts = set(), facts
    return plan


def _update_plan(job, simulated):
    facts = job.facts or {}
    n = len(job.rows)
    rest = job.rest
    notes = []
    stuck = facts.get("stuck") or []
    if stuck:
        notes.append(ngettext("{names} cannot be updated on its own: it goes with the next whole update.",
                              "{names} cannot be updated on their own: they go with the next whole update.",
                              len(stuck)).format(names=names_text([dict(name=x) for x in stuck])))
    if job.late:
        notes.append(_("Zypp Desk has not finished looking for new versions of these, so they are not in this update: "
                       "{list}.").format(list=join_list(job.late)))
    safe = [n for n, _v, why in retired.going(facts or None, job.keep) if why == "protected"]
    if safe and job.names is None:  # zypper would take them away too (retired.py)
        notes.append(ngettext("You protected {names}: it stays.", "You protected {names}: they stay.",
                              len(safe)).format(names=_names(safe)))
    known = [n for n, _v, why in retired.going(facts or None, job.keep) if why == "known"]
    if known and job.names is None:  # you have already said that they stay
        notes.append(ngettext("{names} stays, as you said: openSUSE has retired a package of the same name, but yours did "
                              "not come from openSUSE.",
                              "{names} stay, as you said: openSUSE has retired packages of the same names, but yours did "
                              "not come from openSUSE.", len(known)).format(names=_names(known)))
    flat = [r.get("title") or r["name"] for r in job.rows if r["kind"] in ("flatpak", "firmware")]
    one = job.rows[0].get("title") or job.rows[0]["name"] if n == 1 else ""
    single = one if len(one) <= 24 else ""
    more = len(job.with_them)
    if more and not job.whole:  # what is ticked needs others: the title and the button count them, as the figures do
        title = _("Update {name}?").format(name=and_more(one, more)) if n == 1 else ngettext(
            "Update the {m} ticked and {n} more?", "Update the {m} ticked and {n} more?", more).format(
            m=_n(n), n=_n(more))
        sim = ngettext("Simulation of the update of {name} and {n} more",
                       "Simulation of the update of {name} and {n} more", more).format(
            name=short_name(one), n=_n(more)) if n == 1 else ngettext(
            "Simulation of the update of the {m} ticked and {n} more",
            "Simulation of the update of the {m} ticked and {n} more", more).format(m=_n(n), n=_n(more))
        yes = update_words(n, one, more)
    elif job.whole:
        title, sim, yes = (_("Update the whole computer?"), _("Simulation of the update of the whole computer"),
                           _("Update everything"))
    elif single:
        title, sim, yes = (_("Update only {name}?").format(name=single),
                           _("Simulation of the update of {name}").format(name=single),
                           _("Update {name}").format(name=single))
    else:
        title = ngettext("Update only the ticked one?", "Update only the {n} ticked?", n).format(n=_n(n))
        sim = ngettext("Simulation of the update of the ticked one", "Simulation of the update of the {n} ticked",
                       n).format(n=_n(n))
        yes = ngettext("Update the ticked one", "Update the {n} ticked", n).format(n=_n(n))
    steps = job.run_steps(refreshed=simulated)
    split = routine.split_for_parts(job.steps) if job.whole and job.names is None else None
    ways = {}
    if split is not None and job.room and job.room["splits"]:
        ways = {k: dict(steps=job_steps(job, simulated, k), commands=_parts_commands(job, split, k),
                        yes=ngettext("Update in {n} part", "Update in {n} parts", k).format(n=_n(k)))
                for k in diskspace.PARTS}
        ways[1] = dict(steps=job_steps(job, simulated), commands=[_short_command(st) for st in steps], yes=yes)
    return dict(
        kind="update", title=title, sim_title=sim, yes=yes, facts=job.facts, also=flat + list(job.web), notes=notes,
        lead=_("Updating brings up to date what you already have and, at the end, leaves it clean.") if job.clean else
        _("Updating brings up to date what you already have."),
        steps=job_steps(job, simulated),
        after="" if rest <= 0 else ngettext(
            "The other one stays as it is until the next whole update.",
            "The other {n} stay as they are until the next whole update.", rest).format(n=_n(rest)),
        back=way_back(job.snapshots) if job.zypper and not simulated else "",
        commands=[_short_command(st) for st in steps], commands_note="" if not job.held else ngettext(
            "The lock keeps {names} while the update runs: openSUSE has retired a package of the same name.",
            "The locks keep {names} while the update runs: openSUSE has retired packages of the same names.",
            len(job.held)).format(names=_names(job.held)),
        password=(any(st.root for st in steps) or bool(job.web)) and not (job.room and job.room["none"]),
        password_note=question.firmware_note(steps),
        room=job.room if split is not None else None, ways=ways, pick=job.pick,
        never=split is not None and bool(job.room and job.room["none"]),  # (the box with the room says why)
        no_figures=not job.zypper)  # only Flatpak apps, firmware or the web: zypper has nothing to count


# ------------------------------------------------------------------ an installation, a removal
def install_plan(title, steps, facts, source="", flatpak=False, app=True):
    """A program that is not installed yet: the program, what it needs, and nothing else, unless it cannot be without
    (then the window says it). title: the program's name for people; steps: the commands; source: where it comes from;
    flatpak: a Flatpak app (zypper has nothing to say about it); app: it has an entry in the menu (a library or a command
    has none, and the window does not promise it)."""
    f = facts or {}
    known = bool(f.get("ok"))
    needs = max(0, len(f.get("new") or []) - 1)
    size = human_size(f["download"]) if known and f.get("download") else ""
    dl = ngettext("Download {name} and {n} package it needs", "Download {name} and {n} packages it needs", needs).format(
        name=title, n=_n(needs)) if needs else _("Download {name}").format(name=title)
    where = _("From {source}.").format(source=source) if source else ""
    if f.get("changed") or f.get("removed"):
        lead = _("Installing adds something new. To do it, zypper also has to change some of what you have: the figures "
                 "say how much.")
    else:
        lead = _("Installing adds something new. It updates nothing and removes nothing of what you have.")
    notes = [_("A Flatpak app brings what it needs with it, separate from the packages of the system.")] if flatpak else []
    return dict(kind="install", title=_("Install {name}?").format(name=title),
                sim_title=_("Simulation of the installation of {name}").format(name=title), lead=lead,
                steps=[(dl, " ".join(x for x in (size + "." if size else "", where) if x)),
                       (_("Install it") if not needs else _("Install it all"),
                        _("Then {name} is in the menu.").format(name=title) if app else "")],
                facts=facts, no_figures=flatpak, notes=notes, commands=[_short_command(st) for st in steps],
                password=any(st.root for st in steps),
                yes=_("Install {name}").format(name=title) if len(title) <= 24 else _("Install it"))


def switch_plan(title, steps, facts, to, why):
    """A program you have that goes to another vendor's version, with the packages made from the same source. to: where it
    comes from now, in words; why: whynot.reason()."""
    f = facts or {}
    n = len(f.get("changed") or []) if f.get("ok") else 0
    size = human_size(f["download"]) + "." if f.get("ok") and f.get("download") else ""
    notes = [_("Two vendors do not always build a program the same way: something it could do (play a kind of video, for "
               "example) may be missing afterwards. If you miss it, “Undo…” brings back the one you have now.")]
    return dict(kind="install", title=_("Switch {name} to {vendor}?").format(name=title, vendor=to),
                sim_title=_("Simulation of the change of {name}").format(name=title),
                lead=_("You keep the program and its settings: only who makes the package changes. From now on it is updated "
                       "from {vendor}.").format(vendor=to),
                steps=[(_("Download {name} from {vendor}").format(name=title, vendor=to), size),
                       (_("Put it in place of the one from {vendor}").format(vendor=why["mine"]) if why["mine"] else
                        _("Put it in place of the one you have"),
                        ngettext("{n} package goes together with it.", "{n} packages go together with it.", n - 1).format(
                            n=_n(n - 1)) if n > 1 else "")],
                facts=facts, notes=notes, commands=[_short_command(st) for st in steps],
                password=any(st.root for st in steps), yes=_("Switch it to {vendor}").format(vendor=to))


def names_of(several, limit=3):
    """The names of the ones ticked in Programs, in a sentence: "GIMP, Inkscape and Krita", "… and 4 more"."""
    return _names([d["title"] for d in several], limit)


def _names(names, limit=6):
    return names_text([dict(name=x) for x in names], limit)


def _flatpak_notes(several):
    """The Flatpak apps among the ticked ones: for whom they are, and that the figures do not count them."""
    out, alone = [], all(d["kind"] == "flatpak" for d in several)
    for inst in ("system", "user"):
        some = [d for d in several if d["kind"] == "flatpak" and (d.get("installation") or "system") == inst]
        if some:
            text = ngettext("{names} is installed {for_whom}.", "{names} are installed {for_whom}.", len(some)) if alone \
                else ngettext("{names} is a Flatpak app, {for_whom}: it brings what it needs with it, and the figures do "
                              "not count it.",
                              "{names} are Flatpak apps, {for_whom}: they bring what they need with them, and the "
                              "figures do not count them.", len(some))
            out.append(text.format(names=names_of(some, 6), for_whom=installation_label(inst)))
    if alone and out:
        out[0] = _("A Flatpak app brings what it needs with it, separate from the packages of the system.") + " " + out[0]
    return out


def several_plan(several, steps, facts):
    """The ones ticked in Programs, all in one window (pages/donow.install). several: dicts with title, name, kind, app
    and source."""
    f = facts or {}
    names, n = names_of(several), len(several)
    asked = {d["name"] for d in several if d["kind"] == "package"}
    needs = len([x for x in f.get("new") or [] if x[0] not in asked]) if f.get("ok") else 0
    size = human_size(f["download"]) + "." if f.get("ok") and f.get("download") else ""
    download = ngettext("Download {names} and {n} package they need", "Download {names} and {n} packages they need",
                        needs).format(names=names, n=_n(needs)) if needs else _("Download {name}").format(name=names)
    sources = list(dict.fromkeys(d["source"] for d in several if d.get("source")))
    where = _("From {source}.").format(source=join_list(sources)) if 0 < len(sources) <= 4 else ""
    if f.get("changed") or f.get("removed"):
        lead = _("Installing adds something new. To do it, zypper also has to change some of what you have: the figures "
                 "say how much.")
    else:
        lead = _("Installing adds something new. It updates nothing and removes nothing of what you have.")
    apps = [d["title"] for d in several if d.get("app")]
    menu = ("" if not apps else _("Then {name} is in the menu.").format(name=apps[0]) if len(apps) == 1 else
            _("Then the programs are in the menu."))
    return dict(kind="install", title=_("Install {name}?").format(name=names),
                sim_title=_("Simulation of the installation of {name}").format(name=names), lead=lead,
                steps=[(download, " ".join(x for x in (size, where) if x)), (_("Install it all"), menu)],
                facts=facts, no_figures=all(d["kind"] == "flatpak" for d in several), notes=_flatpak_notes(several),
                commands=[_short_command(st) for st in steps], password=any(st.root for st in steps),
                yes=ngettext("Install the ticked one", "Install the {n} ticked", n).format(n=_n(n)))


def remove_several_plan(several, steps, goes, protected=()):
    """The ones ticked in Programs that go (pages/donow.remove_several). goes: cleandeps.goes_with() of them, or None when
    it is not known (zypper checks it, and the window comes back if something else would go). Also "expected": every
    package that this window says will go."""
    from .donow import others_words
    names, known = names_of(several), goes is not None
    own = [d["name"] for d in several if d["kind"] != "flatpak"]
    parts, others, only = ([x for x, _size in (goes or {}).get(k) or []] for k in ("parts", "others", "only"))
    said = [(_("Remove {name} and what is part of it").format(name=names), _names(parts)) if parts else
            (_("Remove {name}").format(name=names), "")]
    always = _("Only packages that came in as dependencies: the ones you installed yourself always stay.")
    if own:
        title = _("Remove what only they needed")
        if only:
            size = human_size(sum(x for _name, x in goes["only"]))
            said.append((title, _("{names}: {size}.").format(names=_names(only), size=size) + " " + always))
        elif known:
            said.append((title, _("Nothing: what they use is also used by other packages, or you installed it yourself."),
                         False))
        else:
            said.append((title, always))
    notes = [_("zypper checks it before it removes anything: if something else would go too, Zypp Desk says it and asks "
               "again.")] if own else []
    if any(d["kind"] == "flatpak" for d in several):
        notes.append(_("The settings and the data of the Flatpak apps stay in your home folder, in case you install them "
                       "again."))
    if protected:
        notes.append(ngettext("You protected {names}: it stays.", "You protected {names}: they stay.",
                              len(protected)).format(names=_names(protected)))
    gone = list(dict.fromkeys(own + parts + only + others))
    danger = [(ngettext("{n} package you did not choose would be removed too",
                        "{n} packages you did not choose would be removed too", len(others)).format(n=_n(len(others))),
               others_words(others, names))] if others else []
    n = len(gone) + len(several) - len(own)
    return dict(kind="remove", title=_("Remove {name}?").format(name=names), sim_title="",
                lead=_("Removing takes them away from the computer. Your documents stay.") if len(several) > 1 else
                _("Removing takes the program away from the computer. Your documents stay."), steps=said,
                facts=dict(ok=True, new=[], changed=[], removed=[[x, ""] for x in gone]) if known else None,
                no_figures=True, notes=notes, danger=danger, commands=[_short_command(st) for st in steps],
                password=any(st.root for st in steps), expected=set(gone),
                # (the figures over it count also what goes with them)
                yes=ngettext("Remove it", "Remove all {n}", n).format(n=_n(n)) if others else
                ngettext("Remove the ticked one", "Remove the {n} ticked", len(several)).format(n=_n(len(several))))


def remove_plan(title, steps, facts, others=(), protected=(), said=None, several=False):
    """A removal that would take away more than what was asked for (pages/donow.remove), as zypper simulated it: the same
    window as the one that asked first (pages/removedlg.py), with its steps (said), and a red box that says what else
    would go."""
    from .donow import others_words
    n = len(facts.get("removed") or [])
    danger = []
    if protected:
        danger.append((ngettext("{n} protected app would be removed", "{n} protected apps would be removed",
                                len(protected)).format(n=_n(len(protected))),
                       ngettext("You protected {names}. To remove it, stop protecting it first.",
                                "You protected {names}. To remove them, stop protecting them first.",
                                len(protected)).format(names=", ".join(protected[:12]))))
    elif others:
        danger.append((ngettext("{n} package you did not choose would be removed too",
                                "{n} packages you did not choose would be removed too", len(others)).format(
            n=_n(len(others))), others_words(others, title)))
    return dict(kind="remove", title=_("Remove {name}?").format(name=title),
                sim_title=_("Simulation of the removal of {name}").format(name=title),
                lead=_("Removing takes them away from the computer. Your documents stay.") if several else
                _("Removing takes the program away from the computer. Your documents stay."),
                steps=list(said) if said else [
                    (ngettext("Remove {n} package", "Remove {n} packages", n).format(n=_n(n)), "")],
                facts=facts, danger=danger, commands=[_short_command(st) for st in steps], never=bool(protected),
                yes=ngettext("Remove it", "Remove all {n}", n).format(n=_n(n)))


def uninstall_plan(title, steps, delete_data):
    """A Flatpak app that goes, with its data or without."""
    return dict(kind="remove", title=_("Uninstall {name}?").format(name=title), sim_title="",
                lead=_("Uninstalling takes the app away from the computer. Nothing else is removed."),
                steps=[(_("Uninstall {name}").format(name=title), "")] + (
                    [(_("Delete its data"), _("What it kept in your home folder: its settings, its history… They "
                                              "cannot be brought back."))] if delete_data else []),
                facts=None, no_figures=True,
                notes=[] if delete_data else [_("Its settings and its data in your home folder stay, in case you "
                                                "install it again.")],
                commands=[_short_command(st) for st in steps], password=any(st.root for st in steps),
                yes=_("Uninstall {name}").format(name=title) if len(title) <= 24 else _("Uninstall it"))
