# SPDX-License-Identifier: GPL-3.0-or-later
"""Remove a package, and if you want also what only it needed (zypper remove --clean-deps).

The window has the frame of the one that asks before installing or updating (pages/plan.py): what it will do, in
numbered steps (the program and what is part of it; what only it needed, with the box that chooses it under them); the
three figures; the packages and zypper's commands, folded; "Not yet" and the button with the verb. What goes with the
program is worked out in a thread: until it is known, the steps say only the program, and the button waits ("Looking…",
grey; Tab still stops at it, and pressed it does nothing).

A program that has a bridge package (bridge.py: Zypp Desk made it so that a program made for Fedora could be
installed) offers to remove its bridge too; removing a bridge that its program still needs says that the
program goes with it.
"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QVBoxLayout, QWidget

from .. import bridge, cleandeps, question
from ..i18n import _, ngettext
from ..simulation import human_size
from ..style import ORANGE
from ..tasks import run_async
from ..txqueue import Action, TxQueue
from ..ui import tip_text  # noqa: I001
from ..ui import discard
from . import plan
from .updates import _n, names_text
from .workstrip import Spinner

ROOM = 560  # px: the names of what only it needed go in the text of its box when it is no wider than this (no wrap)


class _Slot(QWidget):
    """A place in the window whose content is made again when what goes is known: hidden while it is empty."""

    def __init__(self):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        self.hide()

    def put(self, *widgets):
        lay = self.layout()
        while lay.count():
            old = lay.takeAt(0).widget()
            if old is not None:
                discard(old)
        for w in widgets:
            lay.addWidget(w)
        self.setVisible(bool(widgets))


def _sized(names, size):
    """'vlc and vlc-lang: 16 MiB.'"""
    text = names_text([dict(name=x) for x in names])
    return _("{names}: {size}.").format(names=text, size=human_size(size)) if size else text


class RemoveDialog(question.Question):
    """now: the removal is done at once ("Remove VLC", green: zypper simulates it first, pages/donow.remove), not
    prepared in the bar at the bottom ("Prepare the removal", never green). title: the program's name for people. qicon:
    not shown (the window has the icon of a removal, as the other windows that ask before a change)."""

    def __init__(self, ctx, d, qicon, target, parent=None, title="", now=False):
        self.ctx, self.d, self.target = ctx, d, target
        self.title, self.now = title or d["name"], now
        self._closed = False  # the first look (a thread) may answer after the window is gone
        self._ready, self._warning, self.error, self.known = not now, "", "", False
        self.deps, self.own, self._shown = None, 0, 0
        self.parts, self.others = [], []
        self.bridges, self.bridge_users = [], []
        # the name when it is short; a long one would make the button too wide (the title says it)
        self._verb = _("Remove {name}").format(name=self.title) if len(self.title) <= 24 else _("Remove it")

        # every part of the body is made now, in the order it shows, so that Tab goes through it in that order
        self._danger = _Slot()  # a red box, when another program would go too
        self._steps = _Slot()
        under = QWidget()  # the steps, and under them the boxes that change them
        uv = QVBoxLayout(under)
        uv.setContentsMargins(0, 0, 0, 0)
        uv.setSpacing(8)
        uv.addWidget(self._steps)
        self.clean = QCheckBox()
        self.clean.setChecked(True)
        self.clean.hide()  # (once it is known whether something only it needed is there)
        uv.addWidget(self.clean)
        self.with_bridge = QCheckBox()  # its bridge package (shown once it is known that there is one)
        self.with_bridge.setChecked(True)
        self.with_bridge.hide()
        uv.addWidget(self.with_bridge)
        self.bridge_note = question.label("", small=True, muted=True)
        self.bridge_note.hide()
        uv.addWidget(self.bridge_note)
        self._figures = _Slot()  # while it looks, a turning sign; then the three figures
        looking = QWidget()
        lh = QHBoxLayout(looking)
        lh.setContentsMargins(3, 2, 3, 2)
        lh.setSpacing(8)
        self.spin = Spinner()  # it takes a few seconds: something moves meanwhile
        lh.addWidget(self.spin, 0, Qt.AlignmentFlag.AlignVCenter)
        lh.addWidget(question.label(_("Looking at what it uses…"), muted=True), 1)
        self._figures.put(looking)
        note = plan._note(_("zypper checks it before it removes anything: if something else would go too, Zypp Desk "
                            "says it and asks again.") if now else
                          _("Only packages that came in as dependencies are listed: the ones you installed yourself "
                            "always stay. This is a first look at what {name} uses directly; Simulate gives the exact "
                            "list, which can be longer.").format(name=d["name"]))
        self.wait_lbl = plan._note(_("Something else is running now: you can remove it when it ends."))
        self.wait_lbl.hide()
        folds = QWidget()
        fh = QVBoxLayout(folds)
        fh.setContentsMargins(2, 0, 0, 0)
        fh.setSpacing(3)
        self._packages = plan._folded("", _("▾ Hide the packages"), "")
        self._packages.hide()
        fh.addWidget(self._packages)
        commands = plan._folded(_("▸ Show zypper's commands"), _("▾ Hide zypper's commands"), "")
        self.cmd = commands.body
        fh.addWidget(commands)

        sim = _("Simulate removing {name}").format(name=d["name"]) if len(d["name"]) <= 20 else \
            _("Simulate the removal")
        buttons = [("no", _("Not yet"), False, _("Close this window: nothing changes.") if now else
                    _("Close this window: nothing is prepared."))]
        if not now:
            buttons.append(("sim", sim, False, _(
                "Prepares the removal of {name} and simulates the prepared changes (zypper --dry-run): the exact list "
                "of what would be removed. Nothing changes.").format(name=d["name"])))
        # now: it removes it, green, never with Enter (the safe one is the default); else it only prepares, never green
        buttons.append(("yes", self._verb if now else _("Prepare the removal"), True))
        super().__init__(parent, _("Remove {name}?").format(name=self.title), icon_name=plan.ICONS["remove"],
                         lead=_("Removing takes the program away from the computer. Your documents stay."),
                         items=[self._danger, under, self._figures, note, self.wait_lbl, folds], width=690,
                         password=now, buttons=buttons, queue=not now)
        self.ok_btn, self.sim_btn = self.buttons["yes"], self.buttons.get("sim")
        if not now:
            # it is only prepared: Enter takes it (nothing changes on the computer); on the other two Enter does what
            # they say, not "Prepare the removal" in their place
            cancel = self.buttons["no"]
            cancel.setDefault(False)
            cancel.setAutoDefault(False)
            question.enter_free(self.ok_btn)
            self.ok_btn.setAutoDefault(True)
            self.ok_btn.setDefault(True)
            question.enter_presses(cancel, self.sim_btn)
        self.clean.toggled.connect(self._update)
        self.with_bridge.toggled.connect(self._update)
        self._turn = QTimer(self)
        self._turn.setInterval(40)
        self._turn.timeout.connect(self._turned)
        self._turn.start()
        self._watch = QTimer(self)  # the window may stay open while a command runs: the button comes back by itself
        self._watch.setInterval(500)
        self._watch.timeout.connect(self._look_busy)
        if now:
            self._watch.start()
        self._update()
        run_async(self._look, d["name"], now, dict(getattr(ctx, "settings", None) or {}), on_done=self._loaded)

    @staticmethod
    def _look(name, now=False, settings=None):
        """(size, what only it needed, its bridges, who else needs them, the bridge itself when it is one, and, when it
        is removed now, all that goes with it: cleandeps.goes_with), in a thread."""
        bridges = [b for b in bridge.bridges_of(name) if b["name"] != name]
        users = sorted({u for b in bridges for u in bridge.users_of(b)})
        leaving = [b["name"] for b in bridges] if not users else []
        own_bridge = None
        if name.startswith(bridge.PREFIX):
            mine = bridge.installed_bridges([name])
            own_bridge = bridge.check_bridges(mine)[0] if mine else None
        known = cleandeps.goes_with([name, *leaving], settings) if now else None
        return (cleandeps.size_of(name), known["only"] if known else cleandeps.only_needed_by(name, also=leaving),
                bridges, users, own_bridge, known)

    def _turned(self):
        self.spin.angle = (self.spin.angle + 12) % 360
        self.spin.update()

    def _busy(self):
        working = getattr(self.ctx, "working", None)
        return bool(self.now and (working() if callable(working) else
                                  getattr(getattr(self.ctx, "runner", None), "busy", False)))

    def _look_busy(self):
        if self._busy() == self.wait_lbl.isHidden():
            self._update()

    def done(self, result):
        self._closed = True
        self._turn.stop()
        self._watch.stop()
        super().done(result)

    def _loaded(self, res, err):
        if self._closed:
            return
        self._turn.stop()
        if err or res is None:
            self.error = _("Could not look ({error}). Simulate shows what would be removed.").format(error=err)
            self.deps = []
        else:
            self.own, self.deps, self.bridges, self.bridge_users, own_bridge = res[:5]
            known = res[5] if len(res) > 5 else None
            if known:
                self._show_known(known)
            self._show_bridges(own_bridge)
        # the box only when there is something to choose: what the solver found, or a first look (then zypper may find
        # more, and the box still decides --clean-deps)
        self.clean.setVisible(bool(self.deps) or not self.known)
        self._update()

    def _show_known(self, known):
        """All that goes is known before it asks: nothing is left for a second question after the password."""
        self.known = True
        self.parts, self.others = list(known["parts"]), list(known["others"])
        if self.others:
            from .donow import others_words
            n = len(self.others)
            words = others_words([x for x, _s in self.others], self.title)
            title = ngettext("{n} package you did not choose would be removed too",
                             "{n} packages you did not choose would be removed too", n).format(n=_n(n))
            self._danger.put(question.box("error", words, title))
            self._warning = f"{title}. {words}"  # a screen reader reads it on the button: the box is far from it

    def _show_bridges(self, own_bridge):
        if self.bridges:
            names = ", ".join(b["name"] for b in self.bridges)
            self.with_bridge.setText(ngettext("Also remove its bridge package, {names}",
                                              "Also remove its bridge packages, {names}", len(self.bridges))
                                     .format(names=names))
            if self.bridge_users:
                # another program needs the same names: removing the bridge would take it away too
                self.with_bridge.setChecked(False)
                self.with_bridge.setEnabled(False)
                note = _("{others} also use it, so it stays: removing it would remove them too.").format(
                    others=", ".join(self.bridge_users))
            else:
                note = _("Zypp Desk made it so that {name}, a program made for Fedora, could be installed. Nothing "
                         "else needs it.").format(name=self.d["name"])
            self.bridge_note.setText(note)
            self.bridge_note.setContentsMargins(24, 0, 0, 0)  # (under the text of its box)
            self.with_bridge.show()
            self.bridge_note.show()
        elif own_bridge is not None and own_bridge.get("state") == "needed":
            self.bridge_note.setText(_("This is the bridge package of {program}, which still needs it: removing it "
                                       "removes {program} too.").format(program=own_bridge["program"]))
            self.bridge_note.setStyleSheet(f"color: {ORANGE};")
            self.bridge_note.show()

    def _bridges_going(self):
        return self.bridges if self.bridges and self.with_bridge.isEnabled() and self.with_bridge.isChecked() else []

    def _action(self):
        return Action("remove", self.target, package=self.d["name"], clean_deps=self.clean.isChecked())

    def _actions(self):
        return [self._action()] + [Action("remove", b["name"], package=b["name"], clean_deps=self.clean.isChecked())
                                   for b in self._bridges_going()]

    def said_steps(self):
        """What the window says it will do, in order: [(title, what it means[, False when it is not done])]."""
        if self.deps is None:  # still looking
            inst = self.d.get("installed") or {}
            return [(_("Remove {name}").format(name=self.title), f"{self.d['name']} {inst.get('edition', '')}".strip())]
        first = [self.d["name"]] + [n for n, _s in self.parts] + [b["name"] for b in self._bridges_going()]
        steps = [(_("Remove {name} and what is part of it").format(name=self.title) if len(first) > 1 else
                  _("Remove {name}").format(name=self.title), _sized(first, self.own + sum(s for _n, s in self.parts)))]
        if self.error:
            return steps
        title = _("Remove what only {name} needed").format(name=self.title)
        names = [n for n, _s in self.deps]
        if not names:
            steps.append((title, _("Nothing: what it uses is also used by other packages, or you installed it "
                                   "yourself."), False))
        elif self.clean.isChecked():
            detail = _sized(names, sum(s for _n, s in self.deps))
            if self.now:  # (prepared, the note under the figures says it)
                detail += " " + _("Only packages that came in as dependencies: the ones you installed yourself always "
                                  "stay.")
            steps.append((title, detail))
        else:
            steps.append((title, ngettext("Not done: {names} stays.", "Not done: {names} stay.", len(names)).format(
                names=names_text([dict(name=x) for x in names])), False))
        return steps

    def _removed(self):
        """[(name, size)] of every package that goes, as the window says it."""
        out = [(self.d["name"], self.own)] + list(self.parts) + [(b["name"], 0) for b in self._bridges_going()]
        out += list(self.deps or []) if self.clean.isChecked() else []
        out += list(self.others)
        seen = set()
        return [(n, s) for n, s in out if not (n in seen or seen.add(n))]

    def _row(self, name, size):
        """A line of the folded list: the name, the version of the program itself, and the size."""
        version = (self.d.get("installed") or {}).get("edition", "") if name == self.d["name"] else ""
        return "  " + "  ".join(x for x in (name, version, human_size(size) if size else "") if x)

    def _box_text(self):
        """The box says what it is about: its names too, when they fit on its line."""
        text = _("Also remove what only {name} needed").format(name=self.title)
        if self.deps:
            longer = f"{text} ({', '.join(n for n, _s in self.deps)})"
            if self.clean.fontMetrics().horizontalAdvance(longer) <= ROOM:
                return longer
        return text

    def _update(self):
        q = TxQueue(getattr(self.ctx.queue, "settings", None) or {})  # the queue's own command for this removal
        for a in self._actions():
            q.add(a)
        steps = q.steps()
        commands = "\n".join(st.display() for st in steps)
        self.cmd.setText(plan._numbered([plan._short_command(st) for st in steps]))
        self.clean.setText(self._box_text())
        if self.now:
            # what goes with it is not known yet, or something else runs: the button is there (Tab stops at it, so that
            # the keys do what they always do), but grey, and it does nothing
            busy = self._busy()
            self._ready = self.deps is not None and not busy
            self.wait_lbl.setVisible(busy)
            text = _("Looking…") if self.deps is None else self._verb
            if self.others and self.deps is not None:
                count = len(self._expected())
                text = ngettext("Remove it", "Remove all {n}", count).format(n=_n(count))
            self.ok_btn.setText(text)
            green = self._ready and not self.others  # (with a warning never green, as the window after a simulation)
            if self.ok_btn.property("primary") != green:
                self.ok_btn.setProperty("primary", green)
                self.ok_btn.style().unpolish(self.ok_btn)
                self.ok_btn.style().polish(self.ok_btn)
            self.ok_btn.setAccessibleDescription(self._warning)
        self.ok_btn.setToolTip(tip_text((_("Removes {name} now (with the administrator password):") if self.now else
                                _("Prepares the removal of {name}. Nothing changes until you press “Do it now…”, "
                                  "which runs:")).format(name=self.d["name"]) + "\n" + commands))
        self._show_steps(self.said_steps())
        if self.deps is not None:
            removed = self._removed()
            if self.error:
                self._figures.put(plan._note(self.error))
            else:
                self._figures.put(plan.figures([], [], [n for n, _s in removed]))
            total = len(removed)
            plan.set_folded(self._packages, ngettext("▸ Show the package", "▸ Show the {n} packages", total).format(
                n=_n(total)), "\n".join([_("Removed:")] + [self._row(n, s) for n, s in removed]))
            self._packages.setVisible(not self.error)
        self.refit()

    def _show_steps(self, said):
        """The frame of the steps again. With as many steps as before it keeps its height, so that the box under it
        stays where it was when it is ticked or unticked (the text of step 2 may be a line shorter)."""
        lay = self._steps.layout()
        old = lay.itemAt(0).widget() if lay.count() else None
        frame = plan.steps_frame(said)
        if old is not None and old.isVisible() and len(said) == self._shown:
            frame.layout().addStretch(1)  # (the room left over at its bottom)
            frame.setMinimumHeight(old.height())
        self._shown = len(said)
        self._steps.put(frame)

    def _expected(self):
        """Every package that goes: what this window says."""
        return ({a.target for a in self._actions()} | {n for n, _s in self.parts + self.others}
                | ({n for n, _s in self.deps or []} if self.clean.isChecked() else set()))

    def _press(self, key):
        """The buttons: 'yes' removes it now, or prepares it; 'sim' prepares it and simulates; 'no' closes it."""
        if key == "yes":
            if self.now:
                self._do_now()
            else:
                self._queue()
        elif key == "sim":
            self._queue(simulate=True)
        else:  # (closed, nothing done: rejected, as Esc)
            self.result_key = key
            self.reject()

    def _do_now(self):
        if not self._ready or self._busy():
            return  # (the window says why)
        acts, expected, said = self._actions(), self._expected(), self.said_steps()
        self.result_key = "yes"
        self.accept()
        from . import donow
        donow.remove(self.ctx, self.parentWidget(), acts, self.title, expected, said=said)

    def _queue(self, simulate=False):
        with self.ctx.queue.batch():
            for a in self._actions():
                self.ctx.queue.add(a)
        self.result_key = "sim" if simulate else "yes"
        self.accept()
        if simulate:
            self.ctx.simulate_queue()
