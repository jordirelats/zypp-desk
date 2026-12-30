# SPDX-License-Identifier: GPL-3.0-or-later
"""Computer (redesign 2.0): how this computer is, in one page.

At the left one card with a row for each thing, each with a coloured dot and its button: the system disk, the home
folder (when it is a disk of its own), the downloaded packages, the kernels, the restart, the packages no longer
needed and the snapshots, with the findings of the health check (health.py) as more rows. At the right three cards:
drivers and firmware, locks, languages. "More tasks" holds the maintenance tasks that have no row.

The pages of before (Maintenance, Drivers, Locks, Languages, and History for the snapshots) stay in the window: each
card opens its page, and the buttons call their functions (their questions, their commands), not copies of them.

Light: what is cheap (computer_facts.quick: statvfs, a few files, four rpm queries, one lspci) is read in a thread at
once; 'zypper needs-rebooting' in another; the health check in a third, as Maintenance does it, and only after it
what is no longer needed (one zypper and libsolv) and fwupd's list.
"""

import shutil
import time

import shiboken6

from PySide6.QtCore import QLocale, QProcess, Qt, QTime, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QMenu,
                               QToolButton, QVBoxLayout, QWidget)

from .. import finished, host
from ..focuskeep import keep
from ..i18n import _, ngettext, pgettext
from ..question import GREY, More
from ..question import label as qlabel
from ..runner import Step
from ..style import BLUE, GREEN, ORANGE, RED, as_icon
from ..tasks import run_async
from ..txqueue import Action
from ..ui import tip_text  # noqa: I001
from ..ui import CappedLabel, Card, ElidedLabel, LinkButton, PAGE_MARGINS, Page, app_link, button, heading, icon, muted
from . import computer_facts as facts
from .drivers import pill
from .system import MAINTENANCE, MAINTENANCE_BUTTONS, clear_layout, keyboard_links, maintenance_step, nice_bytes

GiB = 1024 ** 3
SEVERITY = {"high": RED, "medium": ORANGE, "low": GREY, "ok": GREEN}
# the icon of a finding's row, by the check that found it
FINDING_ICONS = {"firmware": "cpu", "flatpak-eol": "application-vnd.flatpak.ref|flatpak-discover",
                 "vendor": "package-x-generic", "repos": "repository|server-database",
                 "keys": "security-medium|security-high", "orphans": "package-x-generic",
                 "duplicates": "edit-copy", "unused-repos": "repository|server-database", "leftovers": "user-trash",
                 "new-config": "document-edit"}
DEVICE_ICONS = {"graphics": "video-display", "wifi": "network-wireless", "network": "network-wired",
                "bluetooth": "preferences-system-bluetooth", "sound": "audio-card", "camera": "camera-web",
                "reader": "media-flash-sd-mmc|media-flash"}
LOCK_ROWS = 7       # the locks shown on the card; the rest in Locks
QUICK_AGAIN = 60    # seconds: the cheap parts are read again when the page is shown after this long


def device_kind_name(kind):
    """The kind of a part, as a label in front of its name ("device": "Wi-Fi" is also a word inside sentences)."""
    return {"graphics": pgettext("device", "Graphics"), "wifi": pgettext("device", "Wi-Fi"),
            "network": pgettext("device", "Network"), "bluetooth": pgettext("device", "Bluetooth"),
            "sound": pgettext("device", "Sound"), "camera": pgettext("device", "Camera"),
            "reader": pgettext("device", "Card reader")}.get(kind, kind)


def state_word(color):
    """What the colour of a row's dot means, in words: for a screen reader and in its tooltip (the colour is never
    the only sign)."""
    return {GREEN: pgettext("state", "Fine"), ORANGE: pgettext("state", "Worth a look"),
            RED: pgettext("state", "Needs attention"), GREY: pgettext("state", "For information")}.get(color, "")


def dot(color, parent=None, meaning=""):
    d = QLabel(parent)
    d.setFixedSize(10, 10)
    d.setStyleSheet(f"background: {as_icon(color)}; border-radius: 5px;" if color else "background: transparent;")
    if meaning:
        d.setAccessibleName(meaning)
        d.setToolTip(meaning)
    return d


def link(text, tip, slot):
    """A blue link-like button at the foot of a card: it opens another page."""
    return LinkButton(text, slot, tip)


def separator(parent=None):
    line = QFrame(parent)
    line.setFixedHeight(1)
    line.setStyleSheet("background: rgba(127, 140, 141, 0.25); border: none;")
    return line


class StateRow(QWidget):
    """One thing of the computer: an icon, what it is in bold, how it is in grey, "▸ Details" when there are some,
    then a coloured dot and the buttons. below=True puts the buttons under the text (a finding of the health check:
    a long text and a long button side by side would make a narrow column). Every text is plain text (package names
    come from outside)."""

    def __init__(self, icon_names, title, text="", color=None, buttons=(), details=(), below=False, parent=None):
        super().__init__(parent)
        self.title, self.text, self.color = title, text, color
        self.buttons = list(buttons)
        h = QHBoxLayout(self)
        h.setContentsMargins(14, 9, 12, 9)
        h.setSpacing(12)
        pic = QLabel(self)
        pic.setPixmap(icon(*icon_names.split("|"), "computer").pixmap(24, 24))
        pic.setFixedSize(26, 26)
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        v = QVBoxLayout()
        v.setSpacing(1)
        v.addWidget(qlabel(title, bold=True))
        if text:
            v.addWidget(qlabel(text, small=True, muted=True))
        if below and self.buttons:
            row = QHBoxLayout()
            row.setContentsMargins(0, 5, 0, 1)
            for b in self.buttons:
                b.setParent(self)
                row.addWidget(b)
            row.addStretch(1)
            v.addLayout(row)
        if details:
            lines = list(details)
            body = qlabel("\n".join(lines[:400] + (["…"] if len(lines) > 400 else [])), small=True, muted=True,
                          selectable=True)
            body.setVisible(False)
            v.addWidget(More(_("▸ Details"), _("▾ Hide the details"), body), 0, Qt.AlignmentFlag.AlignLeft)
            v.addWidget(body)
        h.addLayout(v, 1)
        top = bool(details) or below
        h.addWidget(dot(color, self, state_word(color)), 0,
                    Qt.AlignmentFlag.AlignTop if top else Qt.AlignmentFlag.AlignVCenter)
        if not below:
            for b in self.buttons:
                b.setParent(self)
                h.addWidget(b, 0, Qt.AlignmentFlag.AlignTop if details else Qt.AlignmentFlag.AlignVCenter)


class CardHead(QWidget):
    """The top line of a card at the right: an icon, the title in bold, a grey note, and a button at the right."""

    def __init__(self, icon_name, title, right=None, parent=None):
        super().__init__(parent)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        pic = QLabel(self)
        pic.setPixmap(icon(*icon_name.split("|"), "computer").pixmap(20, 20))
        h.addWidget(pic)
        self.title = qlabel(title, bold=True, wrap=False)
        h.addWidget(self.title)
        self.note = ElidedLabel("", self)
        self.note.setStyleSheet("color: palette(placeholder-text);")
        f = self.note.font()
        f.setPointSizeF(f.pointSizeF() * 0.92)
        self.note.setFont(f)
        h.addWidget(self.note, 1)
        if right is not None:
            h.addWidget(right)


class ComputerPage(Page):
    key = "computer"
    title = _("How this computer is")
    icon_name = "computer"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        from .. import health
        health.set_size_format(nice_bytes)  # sizes in the findings' sentences, in the user's language
        self.facts = {}         # computer_facts.quick(): each part, or None
        self.restart = None     # True / False / None (not known)
        self.health = None      # health.run_all()
        self.fw_plan = None     # health.firmware_plan()
        self.extra = None       # computer_facts.extra(): what is no longer needed, fwupd's list
        self.busy = set()       # the parts being read: "quick", "restart", "health", "extra"
        self.checked_at = None
        self.room_dialog_open = None
        self._round = 0
        self._checked_once = False
        self._quick_at = 0.0

        # ---- the header: what this page is, how it was checked, and its two buttons
        self.h_title = heading(_("How this computer is"), 1.25)
        self.h_summary = muted("", wrap=False)
        self.b_check = button(_("Check again"), "view-refresh", self.check_again)
        self.b_check.setToolTip(_("Look at the computer again: what was installed, removed or changed since. Nothing "
                                  "changes."))
        self.b_more = QToolButton()
        self.b_more.setText(_("More tasks"))
        self.b_more.setIcon(icon("application-menu", "overflow-menu", "open-menu-symbolic"))
        self.b_more.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.b_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.b_more.setToolTip(_("The maintenance tasks of zypper that have no row on this page: check the "
                                 "dependencies, the recommended packages, old kernels, useless locks…"))
        self.menu = self._tasks_menu()
        self.b_more.setMenu(self.menu)

        # ---- the body: the rows at the left, the cards at the right
        outer = QVBoxLayout(self)
        outer.setContentsMargins(*PAGE_MARGINS)
        body = QHBoxLayout()
        body.setSpacing(12)
        outer.addLayout(body)
        outer.addStretch(1)
        left_col = QVBoxLayout()
        self.left = Card(None, self)
        self.left.lay.setContentsMargins(0, 2, 0, 4)
        self.left.lay.setSpacing(0)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(0)
        self.left.lay.addLayout(self.rows_box)
        self.foot = muted("", self.left)
        self.foot.setTextFormat(Qt.TextFormat.PlainText)
        self.foot.setContentsMargins(14, 6, 14, 4)
        self.left.lay.addWidget(self.foot)
        left_col.addWidget(self.left)
        left_col.addStretch(1)
        body.addLayout(left_col, 4)

        right_col = QVBoxLayout()
        right_col.setSpacing(12)
        # drivers and firmware
        self.c_drivers = Card(None, self)
        self.c_drivers.lay.setSpacing(6)
        self.drv_head = CardHead("cpu|preferences-system", _("Drivers and firmware"))
        self.c_drivers.lay.addWidget(self.drv_head)
        self.drv_box = QVBoxLayout()
        self.drv_box.setSpacing(4)
        self.c_drivers.lay.addLayout(self.drv_box)
        self.drv_fw = CappedLabel(self.c_drivers)
        self.drv_fw.setMaximumWidth(800)  # short lines, as in Settings
        self.drv_fw.setTextFormat(Qt.TextFormat.RichText)
        self.drv_fw.setWordWrap(True)
        self.drv_fw.setStyleSheet("color: palette(placeholder-text);")
        self.drv_fw.linkActivated.connect(lambda _href: self.ctx.go("updates"))
        self.c_drivers.lay.addWidget(self.drv_fw)
        self.c_drivers.lay.addWidget(link(
            _("More in Drivers ›"), _("Opens Drivers: every part of the computer, a better driver when there is one, "
                                      "and what is installed for hardware this computer does not have."),
            lambda: self.ctx.go("drivers")), 0, Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self.c_drivers)
        # locks
        self.c_locks = Card(None, self)
        self.c_locks.lay.setSpacing(4)
        self.b_add_lock = button(_("Lock a package…"), "object-locked", self.add_lock)
        self.b_add_lock.setToolTip(_("Opens a window to find packages and prepare their locks."))
        self.lock_head = CardHead("object-locked", _("Locks"), self.b_add_lock)
        self.c_locks.lay.addWidget(self.lock_head)
        self.locks_box = QVBoxLayout()
        self.locks_box.setSpacing(2)
        self.c_locks.lay.addLayout(self.locks_box)
        self.c_locks.lay.addWidget(link(
            _("More in Locks ›"), _("Opens Locks: what each lock is, unlocking, and cleaning the useless ones."),
            lambda: self.ctx.go("locks")), 0, Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self.c_locks)
        # languages
        self.c_langs = Card(None, self)
        self.c_langs.lay.setSpacing(4)
        self.b_add_lang = button(_("Add a language…"), "list-add", self.add_language)
        self.b_add_lang.setToolTip(_("Opens Languages with every language zypper knows, to prepare one."))
        self.lang_head = CardHead("preferences-desktop-locale", _("Languages"), self.b_add_lang)
        self.c_langs.lay.addWidget(self.lang_head)
        self.langs_box = QVBoxLayout()
        self.langs_box.setSpacing(2)
        self.c_langs.lay.addLayout(self.langs_box)
        self.c_langs.lay.addWidget(link(
            _("More in Languages ›"), _("Opens Languages: what each language brings, and removing one."),
            lambda: self.ctx.go("locales")), 0, Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self.c_langs)
        right_col.addStretch(1)
        body.addLayout(right_col, 3)

        self.b_clean = None  # the button of the row of the downloaded packages (made again with the row)
        ctx.queue.changed.connect(self._queue_changed)
        self._render()

    # ------------------------------------------------------------ the header
    def header_filters(self):
        # no list to filter here: the title and how the computer was checked, in one line (the mockup)
        return [self.h_title, self.h_summary]

    def header_actions(self):
        if not hasattr(self, "_zd_keep"):
            keep(self, self.b_more, self.b_check)
        return [self.b_more, self.b_check]

    def _tasks_menu(self):
        """Every maintenance task of Maintenance but "Clean the cache" (the row of the downloaded packages has it),
        with its simulation, and the snapshots by hand (History's)."""
        menu = QMenu(self.b_more)
        menu.setToolTipsVisible(True)
        self.task_actions = {}
        groups = (("verify", "inr"), ("purge", "cleanlocks"), ("ps", "reboot", "licenses"))
        by_key = {m[0]: m for m in MAINTENANCE}
        for n, keys in enumerate(groups):
            if n:
                menu.addSeparator()
            for key in keys:
                _k, title, _desc, sim, run = by_key[key]
                sim_label, run_label, run_tip = MAINTENANCE_BUTTONS[key]
                a = menu.addAction(icon("system-run"), run_label, lambda _c=False, k=key: self.task(k))
                a.setToolTip(run_tip + "\n" + maintenance_step(run).display())
                self.task_actions[key] = a
                if sim:
                    st = Step("zypper", ["-n", "-v", *sim])
                    s = menu.addAction(icon("media-playback-start"), sim_label,
                                       lambda _c=False, k=key: self.simulate(k))
                    s.setToolTip(_("Shows in the terminal what it would do, without changing anything. It needs "
                                   "the administrator password.") + "\n" + st.display())
                    self.task_actions["sim-" + key] = s
        sec = menu.addSection(_("Snapshots"))
        take = menu.addAction(icon("camera-photo"), _("Take a snapshot…"), self.take_snapshot)
        take.setToolTip(_("Asks first, then saves the system as it is now in a snapshot, which snapper keeps "
                          "until you delete it."))
        limits = menu.addAction(icon("configure"), _("How many are kept…"), self.snapshot_limits)
        limits.setToolTip(_("Shows how many snapshots snapper keeps before it deletes the oldest ones, and "
                            "lets you change it."))
        for name, a in (("snap_section", sec), ("snap_take", take), ("snap_limits", limits)):
            a.setObjectName(name)
            a.setVisible(False)  # only where snapper looks after / (computer_facts.snapshots)
        return menu

    # Asked of the menu each time, never kept: with PySide6 6.12 a kept Python object of a menu entry was seen dead
    # while the entry itself was still there (pkgdetails' "Download it…" entries had the same).
    def _menu_action(self, name):
        m = self.b_more.menu()
        return next((a for a in m.actions() if a.objectName() == name), None) if m is not None else None

    @property
    def snap_section(self):
        return self._menu_action("snap_section")

    @property
    def a_take(self):
        return self._menu_action("snap_take")

    @property
    def a_limits(self):
        return self._menu_action("snap_limits")

    def _busy_changed(self):
        busy = bool(self.busy & {"quick", "health"})
        self.b_check.setEnabled(not busy)
        self.b_check.setText(_("Checking…") if busy else _("Check again"))
        self._render_summary()

    # ------------------------------------------------------------ reading
    def reload(self):
        # the first look reuses what another page may have read this session; after a change, everything again
        self.check(refresh=self._checked_once)
        self._checked_once = True

    def check_again(self):
        self._checked_once = True
        self.check(refresh=True)

    def activated(self):
        # shown again after a while: the cheap parts again (the disk fills, a device is plugged in)
        if self.loaded and not self.busy and time.monotonic() - self._quick_at > QUICK_AGAIN:
            self._read_quick(self._round)
        super().activated()

    def check(self, refresh=True):
        self._round += 1
        rnd = self._round
        self.extra = None
        self._read_quick(rnd)
        self.busy |= {"restart", "health"}
        run_async(facts.restart, on_done=lambda res, err, r=rnd: self._restart_read(r, res, err))
        run_async(facts.slow, self.ctx.settings, refresh, on_done=lambda res, err, r=rnd: self._slow_read(r, res, err))
        self._busy_changed()
        self._render()

    def _read_quick(self, rnd):
        self.busy.add("quick")
        self._busy_changed()
        run_async(facts.quick, on_done=lambda res, err, r=rnd: self._quick_read(r, res, err))

    def _quick_read(self, rnd, res, err):
        if rnd != self._round:
            return  # an older look answered late
        self.busy.discard("quick")
        self._quick_at = time.monotonic()
        self.facts = res if res and not err else dict(errors={"all": str(err or "")})
        snaps = self.facts.get("snapshots") or {}
        for a in (self.snap_section, self.a_take, self.a_limits):
            if a is not None:
                a.setVisible(bool(snaps.get("root_config")))
        self.checked_at = QTime.currentTime()
        self._busy_changed()
        self._render()

    def _restart_read(self, rnd, res, err):
        if rnd != self._round:
            return
        self.busy.discard("restart")
        self.restart = None if err else res
        self._render_left()

    def _slow_read(self, rnd, res, err):
        if rnd != self._round:
            return
        self.busy.discard("health")
        if err or not res:
            self.health = dict(findings=[], room=None, clean=[], errors={"health": str(err or "")})
            self.fw_plan = None
        else:
            self.health, self.fw_plan = res["health"], res["fw_plan"]
        self.checked_at = QTime.currentTime()
        self._busy_changed()
        self._render()
        # only now what is no longer needed (zypper, then libsolv) and fwupd: not all at once on an older computer
        self.busy.add("extra")
        run_async(facts.extra, self.ctx.settings, on_done=lambda res2, err2, r=rnd: self._extra_read(r, res2, err2))

    def _extra_read(self, rnd, res, err):
        if rnd != self._round:
            return
        self.busy.discard("extra")
        self.extra = res if res and not err else dict(unneeded=None, unneeded_error=str(err or ""),
                                                      fw_updates=None, fw_error="")
        self._render()

    def _queue_changed(self):
        self._render_locks()
        self._render_langs()
        self._show_clean_state(self.b_clean)

    # ------------------------------------------------------------ drawing
    def _render(self):
        self._render_summary()
        self._render_left()
        self._render_drivers()
        self._render_locks()
        self._render_langs()

    def _render_summary(self):
        parts = []
        if self.facts.get("distro"):
            parts.append(self.facts["distro"])
        pkgs = getattr(self.ctx, "_pkgs", None)
        if pkgs:
            parts.append(ngettext("{n} package", "{n} packages", len(pkgs)).format(n=QLocale().toString(len(pkgs))))
        if self.busy & {"quick", "health"}:
            parts.append(_("checking…"))
        elif self.checked_at is not None:
            parts.append(_("checked {time}").format(
                time=QLocale().toString(self.checked_at, QLocale.FormatType.ShortFormat)))
        self.h_summary.setText(" · ".join(parts))

    def _render_left(self):
        clear_layout(self.rows_box)
        rows = self.rows()
        for i, r in enumerate(rows):
            if i:
                self.rows_box.addWidget(separator(self.left))
            self.rows_box.addWidget(r)
        self.foot.setText(self._foot_text())
        self.foot.setVisible(bool(self.foot.text()))

    def rows(self):
        """The rows of the card at the left, in order: a finding that matters a lot first, then the things of the
        mockup, then the other findings."""
        findings = (self.health or {}).get("findings") or []
        out = [self._finding_row(f) for f in findings if f["severity"] == "high"]
        out += self._disk_rows()
        out.append(self._cache_row())
        out.append(self._kernel_row())
        out.append(self._restart_row())
        out.append(self._unneeded_row())
        out.append(self._snapshot_row())
        out += [self._finding_row(f) for f in findings if f["severity"] != "high"]
        errs = (self.health or {}).get("errors") or {}
        if errs:
            from .. import health
            names = health.check_names()
            out.append(StateRow("dialog-information", _("Could not check: {checks}").format(
                checks=", ".join(names.get(k, k) for k in errs)),
                _("Check again later; if it keeps failing, the details say why."), GREY,
                details=[f"{names.get(k, k)}: {v}" for k, v in errs.items()]))
        return out

    def _foot_text(self):
        if "health" in self.busy:
            return _("Looking at the computer…") + " " + _("It takes a few seconds: packages, repositories, keys, "
                                                         "firmware and Flatpak apps.")
        clean = (self.health or {}).get("clean") or []
        if clean:
            from .. import health
            names = health.check_names(fine=True)
            return _("Nothing to look at in: {checks}").format(checks=", ".join(names.get(k, k) for k in clean))
        return ""

    # ---- the rows
    def _disk_rows(self):
        disks = self.facts.get("disks")
        if disks is None:
            if "quick" in self.busy or not self.facts:
                return [StateRow("drive-harddisk", _("System disk ({path})").format(path="/"), _("Looking…"))]
            return [StateRow("drive-harddisk", _("System disk ({path})").format(path="/"),
                             _("It could not be read."), GREY)]
        out = []
        for d in disks:
            pct, free, total = d["pct"], d["free"], d["total"]
            text = _("{pct}% full · {free} left of {total}").format(pct=pct, free=nice_bytes(free),
                                                                    total=nice_bytes(total))
            color = RED if pct >= 95 or free < GiB else ORANGE if pct >= 80 else GREEN
            if d["kind"] == "root":
                b = button(_("See what takes room…"), None, self.show_room)
                room = (self.health or {}).get("room")
                b.setEnabled(bool(room))
                b.setToolTip(_("The biggest packages, the Flatpak apps, the downloaded packages and the old kernels, "
                               "each with a link to where it can go. Nothing changes.") if room else
                             _("It can be seen when the check of the computer has ended."))
                out.append(StateRow("drive-harddisk", _("System disk ({path})").format(path=d["path"]), text, color,
                                    [b]))
            else:
                buttons = []
                if not host.is_remote():  # another computer's folder cannot be opened from here
                    filelight = shutil.which("filelight")
                    b = button(_("Open it in Filelight") if filelight else _("Open the folder"), None, self.open_home)
                    b.setToolTip(_("Filelight shows what takes room in your folder, as rings.") if filelight else
                                 _("Opens your folder in the file manager."))
                    buttons.append(b)
                out.append(StateRow("user-home|folder-home", _("Home folder ({path})").format(path=d["path"]), text,
                                    color, buttons))
        return out

    def _cache_row(self):
        c = self.facts.get("cache")
        if c is not None and not c["bytes"] and not self.clean_prepared():
            self.b_clean = None  # nothing to clean but the copies of the repositories' lists, which come back at once
            return StateRow("package-x-generic", _("Downloaded packages"), _("zypper keeps none in its cache"), GREEN)
        # it prepares the cleaning in the bar at the bottom, as “What do you want to do?” does (one rule for both);
        # “Do it now…” there asks first
        b = button(_("Prepare the clean-up"), None, self.clean_cache)
        self.b_clean = b
        b.setProperty("keep_as", "clean")
        self._show_clean_state(b)
        if c is None:
            return StateRow("package-x-generic", _("Downloaded packages"),
                            _("Looking…") if "quick" in self.busy else _("It could not be read."), GREY, [b])
        size = nice_bytes(c["bytes"])
        color = ORANGE if c["bytes"] >= GiB else GREEN
        if not c["bytes"]:
            return StateRow("package-x-generic", _("Downloaded packages"), _("zypper keeps none in its cache"), color,
                            [b])
        if c.get("installed") is None:
            return StateRow("package-x-generic", _("Downloaded packages"),
                            _("{size} in zypper's cache").format(size=size), color, [b])
        if c["installed"] >= c["bytes"]:  # the mockup's words, when they are true
            return StateRow("package-x-generic", _("Downloaded packages already installed"),
                            _("{size} in zypper's cache").format(size=size), color, [b])
        parts = []
        for key, text in (("installed", _("{size} already installed")), ("ahead", _("{size} for the next update")),
                          ("older", _("{size} of older versions")),
                          ("absent", _("{size} of packages you do not have"))):
            if c.get(key):
                parts.append(text.format(size=nice_bytes(c[key])))
        return StateRow("package-x-generic", _("Downloaded packages"), _("{size} in zypper's cache: {parts}").format(
            size=size, parts=", ".join(parts)), color, [b])

    def _kernel_row(self):
        k = self.facts.get("kernels")
        plan = (k or {}).get("plan")
        title = _("Kernels")
        if not plan:
            if k is None:
                return StateRow("preferences-system-linux", title,
                                _("Looking…") if "quick" in self.busy else _("They could not be read."), GREY)
            release = k.get("release") or ""
            return StateRow("preferences-system-linux", title,
                            _("You use {version}.").format(version=release) if release else _("They could not be "
                                                                                            "read."), GREY)
        inst, running = plan["installed"], plan.get("running")
        n = len(inst)
        newer = facts.newer_kernel(k)
        if running is None:
            text = ngettext("{n} installed; the one that runs now is not among them: restart",
                            "{n} installed; the one that runs now is not among them: restart", n).format(n=n)
        elif newer:
            text = ngettext("{n} installed: you use {version}; {newest} is newer and starts after a restart",
                            "{n} installed: you use {version}; {newest} is newer and starts after a restart",
                            n).format(n=n, version=running, newest=newer)
        else:
            others = [e for e in inst if e != running]
            if not others:
                text = _("One installed: {version}, which you use").format(version=running)
            elif len(others) == 1:
                text = ngettext("{n} installed: {version}, which you use, and {spare} as a spare",
                                "{n} installed: {version}, which you use, and {spare} as a spare", n).format(
                    n=n, version=running, spare=others[0])
            else:
                text = ngettext("{n} installed: {version}, which you use, and {k} older ones",
                                "{n} installed: {version}, which you use, and {k} older ones", n).format(
                    n=n, version=running, k=len(others))
        spare = running if newer else next((e for e in reversed(inst) if e != running), "") if running else ""
        if spare:
            text += ".\n" + _("If the computer does not start with the new one, choose {version} in the menu it shows when it "
                              "is turned on (in GRUB, under “Advanced options”).").format(version=spare)
        remove = plan.get("remove") or []
        buttons = []
        color = GREEN
        if remove:
            text += ("\n" if spare else " · ") + ngettext("{n} old one can go ({size})", "{n} old ones can go ({size})",
                                     len(remove)).format(n=len(remove), size=nice_bytes(plan.get("size") or 0))
            color = ORANGE
            b = button(MAINTENANCE_BUTTONS["purge"][1], None, lambda: self.task("purge"))
            b.setToolTip(MAINTENANCE_BUTTONS["purge"][2] + "\n" + maintenance_step(["purge-kernels"]).display())
            buttons.append(b)
        return StateRow("preferences-system-linux", title, text, color, buttons)

    def _restart_row(self):
        title = pgettext("computer", "Restart")  # a row: "Reiniciar" in Catalan, not the verb of a button
        newer = facts.newer_kernel(self.facts.get("kernels"))
        if self.restart is None and not newer:
            if "restart" in self.busy:
                return StateRow("system-reboot", title, _("Looking…"))
            return StateRow("system-reboot", title, _("zypper could not tell."), GREY)
        if self.restart or newer:
            text = (_("Needed: the newer kernel ({version}) starts after a restart").format(version=newer) if newer
                    else _("Needed: an update changed a basic part of the system"))
            buttons = []
            if finished.reboot_prompt_available():
                b = button(_("Restart now…"), None, finished.reboot_prompt)
                b.setToolTip(_("Opens Plasma's restart window, which asks you first. Nothing restarts from here."))
                buttons.append(b)
            return StateRow("system-reboot", title, text, RED if self.restart else ORANGE, buttons)
        k = (self.facts.get("kernels") or {}).get("plan")
        text = _("Not needed: you use the newest kernel") if k and k.get("running") else _("Not needed")
        return StateRow("system-reboot", title, text, GREEN)

    def _unneeded_row(self):
        title = _("Packages no longer needed")
        ex = self.extra
        if ex is None:
            return StateRow("edit-clear-all", title, _("Looking…"))
        p = ex.get("unneeded")
        if p is None:
            return StateRow("edit-clear-all", title, _("They could not be looked at."), GREY,
                            details=[ex["unneeded_error"]] if ex.get("unneeded_error") else ())
        auto = bool(self.ctx.settings.get("clean_unneeded", True))
        items = p.get("remove") or []
        n = len(items)
        if not n:
            text = _("None. They are removed by themselves at the end of each update.") if auto else _("None.")
            return StateRow("edit-clear-all", title, text, GREEN)
        size = sum(r.get("size") or 0 for r in items)
        if auto:
            text = ngettext("{n} package: it goes by itself at the end of the next update",
                            "{n} packages: they go by themselves at the end of the next update", n).format(n=n)
        else:
            text = ngettext("{n} package that nothing needs", "{n} packages that nothing needs", n).format(n=n)
        if size:
            text += " · " + nice_bytes(size)
        b = button(_("Show them in Programs"), "go-next", self.show_unneeded)
        b.setToolTip(_("Opens Programs with the packages that nothing needs any more (zypper packages --unneeded)."))
        return StateRow("edit-clear-all", title, text, GREEN if auto else ORANGE, [b],
                        details=[r["name"] for r in items])

    def _snapshot_row(self):
        title = _("Snapshots")
        s = self.facts.get("snapshots")
        if s is None:
            return StateRow("document-open-recent", title,
                            _("Looking…") if "quick" in self.busy else _("It could not be read."), GREY)
        if s["in_use"]:
            b = button(_("Show them in History"), "go-next", lambda: self.ctx.go("history"))
            b.setToolTip(_("Opens History, where each change shows its snapshots (it needs the administrator "
                           "password to read them)."))
            return StateRow("document-open-recent", title, _("snapper keeps one from before and after each change"),
                            GREEN, [b])
        if s.get("fstype") and s["fstype"] != "btrfs":
            text = _("This computer does not take them (the disk is {fs}). “Undo” works anyway.").format(
                fs=s["fstype"])
        else:
            text = _("This computer does not take them: snapper does not look after the system. “Undo” works anyway.")
        return StateRow("document-open-recent", title, text, GREY)

    def _finding_row(self, f):
        mp = self.ctx.pages.get("maintenance")
        buttons = []
        if f.get("action") and f.get("button") and mp is not None:
            # Maintenance's own button: the same place it opens, or the same question it asks
            b = button(f["button"].replace("&", "&&"), mp._health_icon(f), lambda _c=False, f=f: mp._health_act(f))
            b.setToolTip(mp._health_tip(f))
            buttons.append(b)
        return StateRow(FINDING_ICONS.get(f.get("check"), "dialog-information"), f["title"], f.get("text") or "",
                        SEVERITY.get(f.get("severity"), GREY), buttons, f.get("details") or (), below=True)

    # ---- the cards at the right
    def _render_drivers(self):
        clear_layout(self.drv_box)
        devs = self.facts.get("devices")
        if devs is None:
            self.drv_head.note.set_full_text(_("Looking…") if "quick" in self.busy else _("It could not be read."))
        else:
            missing = [d for d in devs if not d["driver"]]
            closed = [d for d in devs if d["proprietary"]]
            nvidia = [d for d in devs if d["vid"] == "10de" and d["driver"] != "nvidia"]
            if missing:
                note = ngettext("{n} part has no driver", "{n} parts have no driver", len(missing)).format(
                    n=len(missing))
            elif nvidia:
                note = _("NVIDIA's own driver can be installed from Drivers")
            elif closed:
                note = ngettext("{n} part uses a proprietary driver", "{n} parts use a proprietary driver",
                                len(closed)).format(n=len(closed))
            else:
                note = _("everything works with free drivers")
            self.drv_head.note.set_full_text(note)
            grid_w = QWidget(self.c_drivers)
            g = QGridLayout(grid_w)
            g.setContentsMargins(0, 2, 0, 0)
            g.setHorizontalSpacing(8)
            g.setVerticalSpacing(4)
            for r, d in enumerate(devs):
                pic = QLabel(grid_w)
                pic.setPixmap(icon(*DEVICE_ICONS.get(d["kind"], "cpu").split("|"), "cpu").pixmap(18, 18))
                g.addWidget(pic, r, 0)
                g.addWidget(qlabel(device_kind_name(d["kind"]), bold=True, small=True, wrap=False), r, 1)
                name = ElidedLabel(d["name"], grid_w)
                name.setToolTip(d["name"])
                f = name.font()
                f.setPointSizeF(f.pointSizeF() * 0.92)
                name.setFont(f)
                g.addWidget(name, r, 2)
                if d["driver"]:
                    p = pill(d["driver"], BLUE if d["proprietary"] else GREEN)
                    p.setToolTip(tip_text(_("The proprietary driver {driver}.").format(driver=d["driver"]) if d["proprietary"]
                                 else _("Free driver {driver}, part of the kernel.").format(driver=d["driver"])))
                else:
                    p = pill(_("no driver"), ORANGE)
                    p.setToolTip(_("No driver is using it."))
                g.addWidget(p, r, 3, Qt.AlignmentFlag.AlignRight)
            g.setColumnStretch(2, 1)
            if not devs:
                self.drv_box.addWidget(qlabel(_("Zypp Desk found no graphics, network, sound or printer to show."),
                                              small=True, muted=True))
            else:
                self.drv_box.addWidget(grid_w)
        line = self._firmware_line()
        self.drv_fw.setText(line)
        self.drv_fw.setVisible(bool(line))
        # its link (to Updates) is a stop of Tab and opens with Enter; without a link it is no stop at all
        keyboard_links(self.drv_fw, "<a " in line)

    def _firmware_line(self):
        """'Firmware: only what this computer uses (kernel-firmware-all locked) · Nothing new for the firmware of
        the computer' (rich text: the names are escaped; a link to Updates when fwupd has something new)."""
        import html
        from .. import health
        parts = []
        plan = self.fw_plan
        if plan:
            if plan.get("remove"):
                parts.append(html.escape(_("{size} for devices this computer does not have").format(
                    size=nice_bytes(plan.get("size_freed") or 0))))
            elif plan.get("locked"):
                parts.append(html.escape(_("only what this computer uses ({name} locked)").format(
                    name=health.FIRMWARE_ALL)))
            else:
                parts.append(html.escape(_("only what this computer uses")))
        ups = (self.extra or {}).get("fw_updates")
        if ups is not None:
            if ups:
                text = ngettext("{n} update for the computer's firmware", "{n} updates for the computer's firmware",
                                len(ups)).format(n=len(ups))
                parts.append(app_link("updates", text))
            else:
                parts.append(html.escape(_("nothing new for the computer's firmware")))
        if not parts:
            return ""
        return html.escape(_("Firmware: {what}").format(what="\x00")).replace("\x00", " · ".join(parts))

    def _render_locks(self):
        clear_layout(self.locks_box)
        items = self.facts.get("locks")
        q = self.ctx.queue
        if items is None:
            self.lock_head.title.setText(_("Locks"))
            self.locks_box.addWidget(qlabel(_("Looking…") if "quick" in self.busy else _("They could not be read."),
                                            small=True, muted=True))
            return
        unlocks = {"".join(a.target.split()) for a in q.of("unlock")}
        names = {lk["name"] for lk in items}
        rows = []
        for lk in items:
            shown = lk["name"] + (" " + lk["version"] if lk.get("version") else "")
            if "".join(lk["name"].split()) in unlocks or "".join(shown.split()) in unlocks:
                state, color = _("Prepared: to be unlocked"), GREEN
            elif lk.get("comment"):
                state, color = lk["comment"], None
            elif facts.is_pattern(lk["name"]):
                state, color = _("every package whose name matches it"), None
            elif lk.get("installed"):
                state, color = _("stays as it is"), None
            else:
                state, color = _("won't be installed"), None
            rows.append((shown, state, color, "object-locked"))
        for a in q.of("lock"):
            if a.target not in names:
                rows.append((a.target, _("Prepared: to be locked"), GREEN, "object-locked"))
        self.lock_head.title.setText(_("Locks · {n}").format(n=len(items)))
        if not rows:
            self.locks_box.addWidget(qlabel(_("No package is locked. A locked package is never installed, removed or "
                                              "updated until you unlock it."), small=True, muted=True))
            return
        for shown, state, color, ic in rows[:LOCK_ROWS]:
            self.locks_box.addWidget(self._lock_line(shown, state, color, ic))
        if len(rows) > LOCK_ROWS:
            rest = len(rows) - LOCK_ROWS
            self.locks_box.addWidget(qlabel(ngettext("and {n} more", "and {n} more", rest).format(n=rest), small=True,
                                            muted=True))

    def _lock_line(self, name, state, color, ic):
        pic = QLabel()
        pic.setPixmap(icon(ic).pixmap(16, 16))
        return self._name_line(self.c_locks, pic, name, state, color)

    @staticmethod
    def _name_line(parent, lead, name, state, color):
        """A line of a card at the right: an icon or a dot, a name in bold, and its state in grey (or in a colour:
        what is prepared)."""
        w = QWidget(parent)
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 1, 0, 1)
        h.setSpacing(7)
        lead.setParent(w)
        h.addWidget(lead, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(qlabel(name, bold=True, small=True, wrap=False))
        s = ElidedLabel(state, w)
        s.setToolTip(state)
        f = s.font()
        f.setPointSizeF(f.pointSizeF() * 0.92)
        s.setFont(f)
        s.setStyleSheet(f"color: {color};" if color else "color: palette(placeholder-text);")
        h.addWidget(s, 1)
        return w

    def _render_langs(self):
        clear_layout(self.langs_box)
        lg = self.facts.get("languages")
        if lg is None:
            self.langs_box.addWidget(qlabel(_("Looking…") if "quick" in self.busy else _("They could not be read."),
                                            small=True, muted=True))
            return
        from .locales import base_of, native_name
        q = self.ctx.queue
        adds = [a.target for a in q.of("locale-add")]
        removes = {a.target for a in q.of("locale-remove")}
        req = sorted(lg.get("requested") or ())
        bases = [base_of(c) for c in req + [c for c in adds if c not in req]]

        def name_of(code):
            # "Català" for ca_ES when no other Catalan is there (the mockup); the full name otherwise
            short = native_name(base_of(code)) if bases.count(base_of(code)) == 1 else ""
            return short or native_name(code) or code

        if lg.get("requested") is None:
            self.langs_box.addWidget(qlabel(_("zypper's languages could not be read."), small=True, muted=True))
        elif not req and not adds:
            self.langs_box.addWidget(qlabel(_("None: the programs come in English."), small=True, muted=True))
        for code in req:
            if code in removes:
                self.langs_box.addWidget(self._lang_line(name_of(code), _("Prepared: to be removed"), GREEN,
                                                         GREY, code))
            else:
                self.langs_box.addWidget(self._lang_line(
                    _("{language}: the programs come with their translations").format(language=name_of(code)), "",
                    None, GREEN, code))
        for code in adds:
            if code not in req:
                self.langs_box.addWidget(self._lang_line(name_of(code), _("Prepared: to be added"), GREEN, BLUE,
                                                         code))
        system, missing = lg.get("system"), lg.get("missing")
        if missing and missing not in adds:
            name = native_name(base_of(missing)) or native_name(missing) or missing
            self.langs_box.addWidget(qlabel(_("The computer's language, {language}, is not among them: its programs "
                                              "show parts in English.").format(language=name), small=True,
                                            color=ORANGE))
            b = button(_("Prepare {language}").format(language=name), None,
                       lambda _c=False, c=missing: self.prepare_language(c))
            b.setToolTip(_("Prepares adding the language in the bar at the bottom; nothing changes until you confirm "
                           "it.") + "\n" + Step("zypper", ["-n", "addlocale", "--", missing]).display())
            self.langs_box.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
            self.langs_box.addWidget(qlabel(_("Each button prepares the change in the bar at the bottom; nothing "
                                              "changes until you confirm it."), small=True, muted=True))
        elif system and system.split("_")[0] != "en" and not missing:
            self.langs_box.addWidget(qlabel(_("The computer's language is already there."), small=True, muted=True))

    def _lang_line(self, name, state, color, dot_color, code):
        """A language: its dot, and either one sentence (name = the sentence, state = '') or its name in bold and
        its state."""
        if state:
            w = self._name_line(self.c_langs, dot(dot_color), name, state, color)
        else:
            w = QWidget(self.c_langs)
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 1, 0, 1)
            h.setSpacing(7)
            h.addWidget(dot(dot_color, w), 0, Qt.AlignmentFlag.AlignVCenter)
            h.addWidget(qlabel(name, small=True), 1)
        w.setToolTip(code)
        return w

    # ------------------------------------------------------------ the buttons
    def task(self, key):
        """A maintenance task, as Maintenance runs it: its simulation and question first when it changes the
        system (verify, inr, purge, cleanlocks), at once when it only reads (ps, needs-rebooting, licenses)."""
        mp = self.ctx.pages.get("maintenance")
        if mp is not None:
            mp._maintenance(key)

    def simulate(self, key):
        """A task's simulation in the terminal, as Maintenance's "Simulate…" buttons do."""
        for k, title, _desc, sim, _run in MAINTENANCE:
            if k == key and sim:
                self.ctx.run([Step("zypper", ["-n", "-v", *sim])], title)
                return

    def clean_cache(self):
        """Prepares cleaning zypper's cache (Action("maintenance", "clean"), as the search's “Prepare it”): it runs
        with the other prepared changes, after “Do it now…” and its question."""
        if not self.clean_prepared():
            self.ctx.queue.add(Action("maintenance", "clean"))

    def clean_prepared(self):
        return any(a.target == "clean" for a in self.ctx.queue.of("maintenance"))

    def _show_clean_state(self, b):
        """The button of the downloaded packages: “Prepare the clean-up”, or “Prepared ✓” (off) while it is in the
        bar at the bottom, whose ✕ takes it out. Changed in place: the rows are not drawn again for it."""
        if b is None or not shiboken6.isValid(b):
            return
        prepared = self.clean_prepared()
        b.setText(_("Prepared ✓") if prepared else _("Prepare the clean-up"))
        b.setEnabled(not prepared)
        b.setToolTip((_("The clean-up is in the bar at the bottom: “Do it now…” there asks first, and its ✕ takes it "
                        "out.") if prepared else
                      _("Prepares cleaning zypper's cache in the bar at the bottom: the downloaded packages and the "
                        "copies of the repositories' lists go, and nothing installed changes. It is done with the "
                        "other prepared changes, when you press “Do it now…”, which asks first."))
                     + "\n" + maintenance_step(["clean", "--all"]).display())

    def take_snapshot(self):
        hp = self.ctx.pages.get("history")
        if hp is not None:
            hp.take_snapshot()

    def snapshot_limits(self):
        hp = self.ctx.pages.get("history")
        if hp is not None:
            hp.snapshot_limits()

    def show_unneeded(self):
        self.ctx.show_list("unneeded")

    def open_home(self):
        home = host.info().get("home") or ""
        exe = shutil.which("filelight")
        if exe:
            QProcess.startDetached(exe, [home])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(home))

    def add_lock(self):
        lp = self.ctx.pages.get("locks")
        if lp is not None:
            lp.add()  # its window: find packages, tick them, prepare their locks

    def add_language(self):
        lp = self.ctx.pages.get("locales")
        self.ctx.go("locales")
        if lp is not None:
            lp.b_all.setChecked(True)  # every language zypper knows
            lp.search.setFocus(Qt.FocusReason.OtherFocusReason)

    def prepare_language(self, code):
        if not any(a.target == code for a in self.ctx.queue.of("locale-add")):
            self.ctx.queue.add(Action("locale-add", code))

    def room_dialog(self):
        """"See what takes room…": Maintenance's card of what takes most room, in a window of its own. A link opens
        its place (Packages, Flatpak) or asks (clean the cache, remove old kernels), and closes the window."""
        room = (self.health or {}).get("room")
        mp = self.ctx.pages.get("maintenance")
        if not room or mp is None:
            return None
        dlg = QDialog(self)
        dlg.setWindowTitle(_("What takes room on the system disk"))
        v = QVBoxLayout(dlg)
        v.setContentsMargins(18, 16, 18, 12)
        intro = muted(_("The biggest packages, the Flatpak apps, the downloaded packages and the old kernels. Each "
                        "name opens the place where it can go; nothing changes from here."), dlg)
        intro.setMaximumWidth(620)
        v.addWidget(intro)
        card = mp._room_card(room)
        card.setParent(dlg)
        v.addWidget(card)
        v.addStretch(1)  # "▸ Show all" makes the card taller: the room it needs is taken from below
        for lbl in card.findChildren(QLabel):
            if lbl.textFormat() == Qt.TextFormat.RichText:
                # the downloaded packages: prepared in the bar at the bottom, as the row's button does (Maintenance's
                # card would ask and clean at once); Maintenance does nothing with a link it does not know
                if 'href="act:clean"' in lbl.text():
                    lbl.setText(lbl.text().replace('href="act:clean"', 'href="prepare:clean"'))
                lbl.linkActivated.connect(lambda href: self.clean_cache() if href == "prepare:clean" else None)
                lbl.linkActivated.connect(lambda _href: dlg.accept())
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, dlg)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        lay = dlg.layout()
        dlg.resize(660, lay.totalHeightForWidth(660) if lay.hasHeightForWidth() else dlg.sizeHint().height())
        return dlg

    def show_room(self):
        dlg = self.room_dialog()
        if dlg is None:
            return
        self.room_dialog_open = dlg
        dlg.exec()
        self.room_dialog_open = None
        dlg.deleteLater()
