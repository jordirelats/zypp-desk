# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings › The routine (redesign 2.0): what "Update everything" does, step by step, as boxes (as on Updates). The
dotted boxes are what Zypp Desk does around the routine's own steps, each with its switch: the Flatpak apps (a
'flatpak update -y' step of the routine), removing what is no longer needed at the end (settings "clean_unneeded")
and saying what must be restarted (settings "after_routine_check_restart"). Under them two options of the update:
going back to an older version (settings "dup_allow_downgrade", the dup window's) and changing vendor (the routine's
--allow-vendor-change). "Propose one…" and "Edit the steps…" open the windows of routine_proposals.py and
routine_editor.py.

Every switch changes the saved routine (or its setting) at once, as the editor's "Save the routine" does: nothing
runs and nothing changes on the computer until the routine runs."""

import shlex

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout

from .. import distro, routine
from .. import settings as settings_mod
from ..focuskeep import keep
from ..i18n import _
from ..style import RED
from ..ui import Card, ElidedLabel, app_link, button, heading, mono, muted
from .programlist import keyboard_link
from .settings_parts import CardGrid, OptionRow, small
from .zyppconf import Switch

FLATPAK_STEP = "flatpak update -y"
INSTALLS = ("dup", "update", "patch")  # the kinds of step after which the Flatpak apps are updated


# ------------------------------------------------------------------ the routine's text, changed one option at a time
def items_of(text):
    """The routine's steps (routine.to_items), or None when it cannot be split into steps."""
    try:
        return routine.to_items(text or "")
    except routine.RoutineError:
        return None


def text_of(items):
    """The steps as one line again. A step that was not changed keeps its words as they were written."""
    parts = []
    for it in items:
        cmd = (it.get("raw") or routine.item_command(it) or "").strip()
        if not cmd:
            continue
        if parts:
            parts.append("&&" if it.get("cond") == "success" else ";")
        parts.append(cmd)
    return " ".join(parts)


def has_flatpak(items):
    return any(it["kind"] == "flatpak" for it in items or ())


def with_flatpak(text, on):
    """The routine with a 'flatpak update -y' step (after its last step that installs, with ';': it runs even if the
    update failed, the apps do not depend on zypper), or without any; None when it cannot be split."""
    items = items_of(text)
    if items is None:
        return None
    if not on:
        items = [it for it in items if it["kind"] != "flatpak"]
    elif not has_flatpak(items):
        new = {"kind": "flatpak", "opts": set(), "cond": "always", "raw": FLATPAK_STEP}
        last = max((i for i, it in enumerate(items) if it["kind"] in INSTALLS), default=len(items) - 1)
        items.insert(last + 1, new)
    if items:
        items[0]["cond"] = "always"
    return text_of(items)


def option_steps(items, opt):
    """The steps where an option of the editor applies (routine.KIND_OPTIONS)."""
    return [it for it in items or () if opt in routine.KIND_OPTIONS.get(it["kind"], ())]


def has_option(items, opt):
    return any(opt in (it.get("opts") or ()) for it in option_steps(items, opt))


def mixed_option(items, opt):
    """Some steps have it and others not."""
    steps = option_steps(items, opt)
    on = [opt in (it.get("opts") or ()) for it in steps]
    return any(on) and not all(on)


def with_option(text, opt, on):
    """The routine with this option on (or off) in every step where it applies; None when it cannot be split. The
    steps that change are written again as the editor writes them."""
    items = items_of(text)
    if items is None:
        return None
    for it in option_steps(items, opt):
        opts = set(it.get("opts") or ())
        if (opt in opts) == on:
            continue
        opts = opts | {opt} if on else opts - {opt}
        it["opts"] = opts
        it["raw"] = routine.item_command(it)
    return text_of(items)


def describe(raw):
    """The box's title for one written step: the same words as the boxes of Updates (routine.describe)."""
    try:
        steps = routine.parse(raw)
    except routine.RoutineError:
        return None
    return routine.describe(steps[0]) if steps else None


# ------------------------------------------------------------------ the boxes
TILE_STYLE = ("QFrame#rtile {{ border: 1px {line} rgba(127,140,141,{alpha}); border-radius: 6px;"
              " background: {bg}; }}")
BADGE_STYLE = ("border-radius: 10px; border: 1px solid rgba(127,140,141,0.55); background: rgba(127,140,141,0.12);"
               " font-weight: 600;")


class StepTile(QFrame):
    """One step: its number (or "+" for a dotted one), what it does, its command. A dotted one has its switch."""

    def __init__(self, mark, title, command, dotted=False, switch=None, parent=None, words=False):
        super().__init__(parent)
        self.setObjectName("rtile")
        self.dotted = dotted
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 7, 10, 7)
        v.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(7)
        badge = QLabel(mark, self)
        badge.setFixedSize(20, 20)
        badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        badge.setStyleSheet(BADGE_STYLE)
        small(badge, 0.85)
        top.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        self.title = QLabel(title, self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.title.setWordWrap(True)
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        top.addWidget(self.title, 1)
        self.switch = switch
        if switch is not None:
            switch.setParent(self)
            top.addWidget(switch, 0, Qt.AlignmentFlag.AlignTop)
            switch.show()  # (setParent hides it)
            switch.setAccessibleName(title)
            switch.toggled.connect(self._look)
        v.addLayout(top)
        self.cmd = ElidedLabel(command, self)
        if not words:  # a command; words (when it is done) in the usual letters
            self.cmd.setFont(mono())
        small(self.cmd)
        self.cmd.setStyleSheet("color: palette(placeholder-text);")
        v.addWidget(self.cmd)
        self._look()

    def one_line(self):
        """The width at which the title takes one line."""
        m = self.layout().contentsMargins()
        sw = self.switch.sizeHint().width() + 7 if self.switch is not None else 0
        return m.left() + 20 + 7 + self.title.fontMetrics().horizontalAdvance(self.title.text()) + 2 + sw + m.right()

    def _look(self, *_a):
        off = self.switch is not None and not self.switch.isChecked()
        self.setStyleSheet(TILE_STYLE.format(line="dashed" if self.dotted else "solid",
                                             alpha="0.60" if self.dotted else "0.45",
                                             bg="none" if self.dotted else "palette(base)"))
        self.title.setStyleSheet("color: palette(placeholder-text);" if off else "")


class RoutineCard(Card):
    """The routine: its steps and the steps around it, two options, "Propose one…" and "Edit the steps…"."""
    changed = Signal()

    def __init__(self, ctx, parent=None):
        super().__init__(None, parent)
        self.ctx = ctx
        self.lay.setContentsMargins(16, 12, 16, 12)
        self.lay.setSpacing(8)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(heading(_("The routine"), 1.0, self), 0, Qt.AlignmentFlag.AlignVCenter)
        self.lead = small(muted(_("what “Update everything” does; the tray and “Update in parts” do the same"), self))
        head.addWidget(self.lead, 1, Qt.AlignmentFlag.AlignVCenter)
        self.propose_btn = button(_("Propose one…"), "games-hint", self.propose, parent=self)
        self.propose_btn.setToolTip(_("Ready routines, the first one made for this computer. The one you choose opens "
                                      "in the editor; nothing is saved until you save it there."))
        self.edit_btn = button(_("Edit the steps…"), "document-edit", self.edit, parent=self)
        self.edit_btn.setToolTip(_("Opens the editor of the routine: add, remove, move and change its steps. Nothing "
                                   "runs; the routine is saved when you press “Save the routine”."))
        head.addWidget(self.propose_btn, 0, Qt.AlignmentFlag.AlignTop)
        head.addWidget(self.edit_btn, 0, Qt.AlignmentFlag.AlignTop)
        self.lay.addLayout(head)

        self.tiles = CardGrid(min_width=168, spacing=8, parent=self, top=False)
        self.tiles.one_row = StepTile.one_line
        self.lay.addWidget(self.tiles)
        self.error = QLabel(self)
        self.error.setWordWrap(True)
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setStyleSheet(f"color: {RED};")
        self.error.hide()
        self.lay.addWidget(self.error)

        # the switches of the dotted boxes: made once, put in the boxes made again by refresh()
        self.sw_flatpak = Switch()
        self.sw_flatpak.setToolTip(_("On: after updating the system, the routine also updates the Flatpak apps "
                                     "(flatpak update -y). Off: the routine leaves them; “Update everything” still "
                                     "updates the Flatpak rows you tick on Updates."))
        self.sw_flatpak.toggled.connect(self._flatpak)
        self.sw_clean = Switch()
        self.sw_clean.setToolTip(_("When the update has gone well, it removes the packages that came in as a "
                                   "dependency of another one and that nothing needs any more (zypper packages "
                                   "--unneeded). Never what you installed yourself. It checks first that they take "
                                   "nothing else with them."))
        self.sw_clean.toggled.connect(lambda on: self._setting("clean_unneeded", on))
        self.sw_restart = Switch()
        self.sw_restart.setToolTip(_("When the routine has gone well, Zypp Desk asks zypper which programs still use "
                                     "old files and says whether the computer or some programs should be restarted "
                                     "(zypper ps -s, as you: no password)."))
        self.sw_restart.toggled.connect(lambda on: self._setting("after_routine_check_restart", on))

        opts = QGridLayout()
        opts.setHorizontalSpacing(28)
        opts.setVerticalSpacing(0)
        self.sw_down = Switch(self)
        self.down_row = OptionRow(_("Allow going back to an older version"),
                                  _("when a repository only has an older one (--allow-downgrade)"), [self.sw_down],
                                  parent=self)
        self.sw_down.setToolTip(_("On: an update of everything may install an older version when a repository only "
                                  "has that one, as zypper dup does. Off: the routine's dup steps keep the version "
                                  "you have (--no-allow-downgrade). “Update once with other options…” starts the same "
                                  "way."))
        self.down_row.set_tip(self.sw_down.toolTip())
        self.sw_down.toggled.connect(self._down)
        self.sw_vendor = Switch(self)
        self.vendor_row = OptionRow(_("Allow changing vendor"), _("for example, from openSUSE to Packman"),
                                    [self.sw_vendor], parent=self)
        self.vendor_tip = _("On: the routine's update may move a package to another vendor, for example VLC from "
                            "openSUSE to VideoLAN (--allow-vendor-change on its dup steps). Off is safer: each package "
                            "stays with the vendor it came from.")
        self.vendor_row.set_tip(self.vendor_tip)
        self.sw_vendor.setToolTip(self.vendor_tip)
        self.sw_vendor.toggled.connect(self._vendor)
        opts.addWidget(self.down_row, 0, 0, Qt.AlignmentFlag.AlignTop)
        opts.addWidget(self.vendor_row, 0, 1, Qt.AlignmentFlag.AlignTop)
        opts.setColumnStretch(0, 1)
        opts.setColumnStretch(1, 1)
        self.lay.addLayout(opts)
        self.lay.addWidget(small(muted(_("The dotted steps are switched on and off in their own box; the others, with "
                                         "“Edit the steps…”."), self)))
        # the window of the whole update with options for one time (another vendor, only one repository…)
        self.once_link = QLabel(app_link("once", _("Update once with other options…")), self)
        self.once_link.setToolTip(_("Opens a window to simulate, and then do, one update with options of its own: a "
                                    "change of vendor, only from one repository… Your routine stays as it is."))
        keyboard_link(self.once_link, _("Update once with other options…"))
        self.once_link.linkActivated.connect(lambda _h: self.ctx.pages["updates"].open_dup())
        self.lay.addWidget(self.once_link)
        keep(self)  # a switch goes to a new box when it is pressed (refresh)
        self.refresh()

    # ------------------------------------------------------------------ showing it
    def text(self):
        return routine.effective(settings_mod.routine_here(self.ctx.settings))

    @staticmethod
    def _quietly(sw, on):
        sw.blockSignals(True)
        sw.setChecked(bool(on))
        sw.blockSignals(False)
        sw.update()

    def refresh(self):
        """The boxes and the switches as the saved routine and the settings say now."""
        s = self.ctx.settings
        text = self.text()
        items = items_of(text)
        for w in list(self.tiles.items):
            if getattr(w, "switch", None) is not None:
                try:
                    w.switch.toggled.disconnect(w._look)
                except (RuntimeError, TypeError):
                    pass
        for sw in (self.sw_flatpak, self.sw_clean, self.sw_restart):
            sw.setParent(None)  # out of the old boxes before they go
        self.tiles.clear()
        problem = None
        try:
            routine.parse(text)
        except routine.RoutineError as e:
            problem = str(e)
        self.error.setText(_("The routine cannot run as it is: {problem} Change it with “Edit the steps…”.").format(
            problem=problem) if problem else "")
        self.error.setVisible(bool(problem))

        n = 0
        flatpak_shown = False
        for it in items or ():
            raw = it.get("raw") or routine.item_command(it)
            if it["kind"] == "flatpak":
                if not flatpak_shown:  # one box, where the routine updates them
                    self.tiles.add(self._flatpak_tile(True))
                    flatpak_shown = True
                continue
            n += 1
            tile = StepTile(str(n), describe(raw) or routine.kind_title(it["kind"]), raw, parent=self.tiles)
            nb = " "
            cond = (_("runs even if the previous one failed ( ; )").replace("( ; )", f"({nb};{nb})")
                    if it.get("cond") == "always" and n > 1 else
                    _("only if the previous one worked ( && )").replace("( && )", f"({nb}&&{nb})")
                    if it.get("cond") == "success" and n > 1 else "")
            tile.setToolTip(raw + ("\n" + cond if cond else ""))
            self.tiles.add(tile)
        if items is None:
            self.tiles.add(StepTile("!", _("Own routine"), text, parent=self.tiles))
        if not flatpak_shown:
            self.tiles.add(self._flatpak_tile(False))
        self._quietly(self.sw_clean, s.get("clean_unneeded", True))
        clean = StepTile("+", _("Remove what is no longer needed"), _("at the end, if there are any"), dotted=True,
                         switch=self.sw_clean, parent=self.tiles, words=True)
        clean.setToolTip(self.sw_clean.toolTip())
        self.tiles.add(clean)
        self._quietly(self.sw_restart, s.get("after_routine_check_restart", True))
        ps = StepTile("+", _("Say what must be restarted"), "zypper ps -s", dotted=True, switch=self.sw_restart,
                      parent=self.tiles)
        ps.setToolTip(self.sw_restart.toolTip())
        self.tiles.add(ps)
        self.tiles.relayout()
        # Tab goes through their switches in the order of the boxes, before the options under them
        before = self.edit_btn
        for tile in self.tiles.items:
            if getattr(tile, "switch", None) is not None:
                self.setTabOrder(before, tile.switch)
                before = tile.switch

        down_where, leap = option_steps(items, "no-downgrade"), distro.kind() == distro.LEAP
        self._quietly(self.sw_down, not has_option(items, "no-downgrade") if down_where
                      else s.get("dup_allow_downgrade", True) and not leap)
        # Leap is updated without dup, and its window of options never goes back either
        self.sw_down.setEnabled(bool(down_where) or not leap)
        self.down_row.set_sub(_("when a repository only has an older one (--allow-downgrade)")
                              if self.sw_down.isEnabled() else _("your routine has no dup step where it applies"))
        where = option_steps(items, "vendor-change")
        self._quietly(self.sw_vendor, has_option(items, "vendor-change"))
        self.sw_vendor.setEnabled(bool(where))
        if not where:
            self.vendor_row.set_sub(_("your routine has no dup step where it applies"))
        elif mixed_option(items, "vendor-change"):
            self.vendor_row.set_sub(_("only in some of its steps now: switching sets them all"))
        else:
            self.vendor_row.set_sub(_("for example, from openSUSE to Packman"))
        self.sw_flatpak.setEnabled(items is not None)
        self.edit_btn.setEnabled(True)

    def _flatpak_tile(self, on):
        self._quietly(self.sw_flatpak, on)
        tile = StepTile("+", _("And the Flatpak apps"), FLATPAK_STEP, dotted=True, switch=self.sw_flatpak,
                        parent=self.tiles)
        tile.setToolTip(self.sw_flatpak.toolTip())
        return tile

    # ------------------------------------------------------------------ changing it
    def _save_routine(self, text):
        if text is None:
            self.refresh()
            return
        settings_mod.set_routine_here(self.ctx.settings, text.strip())
        self.ctx.settings.save()
        self._tell()

    def _setting(self, key, value):
        self.ctx.settings[key] = bool(value)
        self.ctx.settings.save()
        self._tell(rebuild=False)  # the switch's own box already shows it

    def _tell(self, rebuild=True):
        """The band of Updates shows the routine again, and so do these boxes (after the switch's own click has
        ended: the switch moves into the new box)."""
        up = getattr(self.ctx, "pages", {}).get("updates")
        if up is not None and hasattr(up, "show_routine"):
            up.show_routine()
        if rebuild:
            QTimer.singleShot(0, self.refresh)
        self.changed.emit()

    def _flatpak(self, on):
        self._save_routine(with_flatpak(self.text(), on))

    def _vendor(self, on):
        self._save_routine(with_option(self.text(), "vendor-change", on))

    def _down(self, on):
        """The routine's dup steps (--no-allow-downgrade when off) and the dup window's own start, together."""
        self.ctx.settings["dup_allow_downgrade"] = bool(on)
        self.ctx.settings.save()
        self._save_routine(with_option(self.text(), "no-downgrade", not on))

    def set_recommends(self, on):
        """Settings › Installing and removing: recommended packages too (on), or --no-recommends in every step where
        the editor offers it (off)."""
        new = with_option(self.text(), "no-recommends", not on)
        if new is not None and new != self.text():
            settings_mod.set_routine_here(self.ctx.settings, new.strip())
            self.ctx.settings.save()
            self._tell()

    def edit(self, text=None):
        """The editor of the routine (with the routine given, a proposal, or the saved one)."""
        from .routine_editor import RoutineEditorDialog
        dlg = RoutineEditorDialog(text if isinstance(text, str) else self.text(), self.window(),
                                  clean=bool(self.ctx.settings.get("clean_unneeded", True)))
        try:
            if dlg.exec():
                settings_mod.set_routine_here(self.ctx.settings, dlg.text())
                self.ctx.settings["clean_unneeded"] = dlg.clean_checked()
                self.ctx.settings.save()
                self._tell()
        finally:
            dlg.deleteLater()

    def propose(self):
        """The proposed routines; the chosen one opens in the editor, where it is saved (or not)."""
        from .routine_proposals import ProposalsDialog
        dlg = ProposalsDialog(self.text(), self.window())
        try:
            chosen = dlg.chosen if dlg.exec() else None
        finally:
            dlg.deleteLater()
        if chosen:
            self.edit(chosen)


def routine_words(text):
    """The commands of a routine as written (for tests and tooltips)."""
    items = items_of(text) or []
    return [shlex.split(it.get("raw") or "") for it in items]
