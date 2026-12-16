# SPDX-License-Identifier: GPL-3.0-or-later
"""Remove a package, and if you want also what only it needed (zypper remove --clean-deps).

A program that has a bridge package (bridge.py: Zypp Desk made it so that a program made for Fedora could be
installed) offers to remove its bridge too; removing a bridge that its program still needs says that the
program goes with it.
"""

import html

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QScrollArea, QVBoxLayout, QWidget)

from .. import bridge, cleandeps, question
from ..i18n import _, ngettext
from ..question import enter_never, enter_presses
from ..simulation import human_size
from ..style import ORANGE
from ..tasks import run_async
from ..txqueue import Action, TxQueue
from ..ui import button, heading, mono, muted, stop_only_if_it_scrolls
from .workstrip import Spinner

LIST_MIN = 110  # px: what is always seen of the list of what goes
SCREEN_PART = 0.62  # of the screen: the window grows from where it opened, so never more than this


class RemoveDialog(QDialog):
    """now: the removal is done at once ("Remove VLC", green: zypper simulates it first, pages/donow.remove), not
    prepared in the bar at the bottom. title: the program's name for people."""

    def __init__(self, ctx, d, qicon, target, parent=None, title="", now=False):
        super().__init__(parent)
        self.ctx, self.d, self.target = ctx, d, target
        self.title, self.now = title or d["name"], now
        self._closed = False  # the first look (a thread) may answer after the window is gone
        self._ready, self._verb, self._warning = not now, "", ""
        self.setWindowTitle(_("Remove {name}").format(name=self.title))
        self.resize(560, 480)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        top = QHBoxLayout()
        pic = QLabel(self)
        pic.setPixmap(qicon.pixmap(48, 48))
        top.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        head = heading(_("Remove {name}").format(name=self.title), 1.3, self)
        head.setTextFormat(Qt.TextFormat.PlainText)
        tv.addWidget(head)
        inst = d.get("installed") or {}
        self.sub = muted(f"{d['name']} {inst.get('edition', '')}", self)
        self.sub.setTextFormat(Qt.TextFormat.PlainText)
        tv.addWidget(self.sub)
        top.addLayout(tv, 1)
        lay.addLayout(top)

        # all that goes, in one list that scrolls when it is long: nothing of it may be cut without a sign
        box = QFrame(self)
        box.setObjectName("card")
        self._scroll = sc = QScrollArea(box)
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        sc.setMinimumHeight(LIST_MIN)
        inner = QWidget()
        bv = QVBoxLayout(inner)
        bv.setContentsMargins(0, 0, 0, 0)
        # what needs it and is nothing without it (its translations, its plugins): it goes in any case
        self.parts_lbl = QLabel(inner)
        self.parts_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.parts_lbl.setWordWrap(True)
        self.parts_lbl.hide()
        bv.addWidget(self.parts_lbl)
        self.clean = QCheckBox(_("Also remove what only {name} needed").format(name=self.title), inner)
        f = self.clean.font()
        f.setBold(True)
        self.clean.setFont(f)
        self.clean.setChecked(True)
        self.clean.toggled.connect(self._update)
        bv.addWidget(self.clean)
        under = QHBoxLayout()  # under the box, with room for its tick
        under.setContentsMargins(24, 0, 0, 0)
        self.spin = Spinner(inner)  # it takes a few seconds: something moves meanwhile
        self._turn = QTimer(self)
        self._turn.setInterval(40)
        self._turn.timeout.connect(self._turned)
        self._turn.start()
        under.addWidget(self.spin, 0, Qt.AlignmentFlag.AlignTop)
        self.list_lbl = QLabel(_("Looking at what it uses…"), inner)
        self.list_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self.list_lbl.setWordWrap(True)
        under.addWidget(self.list_lbl, 1)
        bv.addLayout(under)
        # beside the box it is about: without the box it says nothing
        self.only_note = muted(_("Only packages that came in as dependencies: the ones you installed yourself always "
                                 "stay."), inner)
        self.only_note.setContentsMargins(24, 0, 0, 0)
        self.only_note.hide()
        bv.addWidget(self.only_note)
        bv.addStretch(1)
        sc.setWidget(inner)
        stop_only_if_it_scrolls(sc)
        ov = QVBoxLayout(box)
        ov.addWidget(sc)
        lay.addWidget(box, 1)

        # its bridge package (shown once it is known that there is one)
        self.bridges, self.bridge_users = [], []
        self.with_bridge = QCheckBox(self)
        self.with_bridge.setChecked(True)
        self.with_bridge.toggled.connect(self._update)
        self.with_bridge.hide()
        self.bridge_note = QLabel(self)
        self.bridge_note.setTextFormat(Qt.TextFormat.PlainText)
        self.bridge_note.setWordWrap(True)
        self.bridge_note.setStyleSheet("color: palette(placeholder-text);")
        self.bridge_note.hide()
        lay.addWidget(self.with_bridge)
        lay.addWidget(self.bridge_note)

        self.others_box = QVBoxLayout()  # (a red box, when another program would go too)
        lay.addLayout(self.others_box)
        self.total = QLabel(self)
        lay.addWidget(self.total)
        self.cmd = QLabel(self)
        self.cmd.setFont(mono())
        self.cmd.setTextFormat(Qt.TextFormat.PlainText)
        self.cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cmd.setWordWrap(True)
        self.cmd.setStyleSheet("color: palette(placeholder-text);")
        lay.addWidget(self.cmd)
        note = muted(_("zypper checks it before it removes anything: if something else would go too, Zypp Desk says it "
                       "and asks again.") if now else
                     _("Only packages that came in as dependencies are listed: the ones you installed yourself "
                       "always stay. This is a first look at what {name} uses directly; Simulate gives the exact "
                       "list, which can be longer.").format(name=d["name"]), self)
        note.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(note)

        self.wait_lbl = muted(_("Something else is running now: you can remove it when it ends."), self)
        self.wait_lbl.hide()
        lay.addWidget(self.wait_lbl)
        if now:
            self._watch = QTimer(self)  # the window may stay open while a command runs: the button comes back by itself
            self._watch.setInterval(500)
            self._watch.timeout.connect(self._look_busy)
            self._watch.start()

        btns = QHBoxLayout()
        btns.addStretch(1)
        # the same buttons as the questions: "Not yet", then what it does
        cancel = button(_("Not yet"), None, self.reject)
        cancel.setAutoDefault(False)
        cancel.setToolTip(_("Close this window: nothing changes.") if now else
                          _("Close this window: nothing is prepared."))
        btns.addWidget(cancel)
        # the name when it is short; a long one would make the button too wide (the title says it)
        self.sim_btn = button(_("Simulate removing {name}").format(name=d["name"]) if len(d["name"]) <= 20
                              else _("Simulate the removal"), "media-playback-start",
                              lambda: self._queue(simulate=True))
        self.sim_btn.setAutoDefault(False)
        self.sim_btn.setToolTip(_("Prepares the removal of {name} and simulates the prepared changes (zypper "
                                  "--dry-run): the exact list of what would be removed. Nothing changes.").format(
            name=d["name"]))
        btns.addWidget(self.sim_btn)
        if now:
            # it removes it: green, never with Enter, and the safe one is the default
            self.sim_btn.hide()
            self._verb = _("Remove {name}").format(name=self.title) if len(self.title) <= 24 else _("Remove it")
            self.ok_btn = button(self._verb, None, self._do_now)
            self.ok_btn.setAutoDefault(False)
            enter_never(self.ok_btn)
            cancel.setDefault(True)
        else:
            # it is only prepared: never green; Enter takes it (nothing changes on the computer)
            self.ok_btn = button(_("Prepare the removal"), "list-add", lambda: self._queue())
            self.ok_btn.setDefault(True)
        btns.addWidget(self.ok_btn)
        # Enter on the other two does what they say, not "Prepare the removal" in their place
        enter_presses(cancel, self.sim_btn)
        lay.addLayout(btns)

        self.deps, self.own = None, 0
        self.parts, self.others = [], []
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

    def _fit(self):
        """As tall as what it says, up to most of the screen; then the list scrolls (as question.Question._fit)."""
        if self._closed:
            return
        sc, inner = self._scroll, self._scroll.widget()
        scr = (self.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        width = sc.width() - sc.verticalScrollBar().sizeHint().width()
        lay = inner.layout()
        need = (lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.totalSizeHint().height()) + 2
        rest = self.height() - sc.height()
        self.resize(self.width(), rest + max(LIST_MIN, min(need, int(scr.height() * SCREEN_PART) - rest)))

    def done(self, result):
        self._closed = True
        self._turn.stop()
        super().done(result)

    def _loaded(self, res, err):
        if self._closed:
            return
        self._turn.stop()
        self.spin.hide()
        if err or res is None:
            self.list_lbl.setText(_("Could not look ({error}). Simulate shows what would be removed.").format(
                error=err))
            self.deps = []
        else:
            self.own, self.deps, self.bridges, self.bridge_users, own_bridge = res[:5]
            known = res[5] if len(res) > 5 else None
            if known:
                self._show_known(known)
            self._show_bridges(own_bridge)
            if self.own:
                self.sub.setText(f"{self.sub.text()} · {human_size(self.own)}")
            self.list_lbl.setText("\n".join(f"{n}    {human_size(s)}" for n, s in self.deps) if self.deps else
                                  _("Nothing: what it uses is also used by other packages, or you installed it "
                                    "yourself."))
            self.only_note.setVisible(self.now and bool(self.deps))
        self._update()
        for ms in (0, 30):  # once it is laid out with all of it
            QTimer.singleShot(ms, self, self._fit)

    def _show_known(self, known):
        """All that goes is known before it asks: nothing is left for a second question after the password."""
        self.parts, self.others = known["parts"], known["others"]
        if self.parts:
            rows = "<br>".join(f"{html.escape(n)}&nbsp;&nbsp;&nbsp;&nbsp;{human_size(s)}" for n, s in self.parts)
            self.parts_lbl.setText("<p><b>{}</b></p><p style='margin-left:24px'>{}</p>".format(
                html.escape(ngettext("This goes with it: it is part of it, or does nothing without it",
                                     "These {n} go with it: they are part of it, or do nothing without it",
                                     len(self.parts)).format(n=len(self.parts))), rows))
            self.parts_lbl.show()
        if not self.deps:  # nothing to choose
            self.clean.hide()
            self.list_lbl.setVisible(not self.parts)
        if self.others:
            from .donow import others_words
            n = len(self.others)
            words = others_words([x for x, _s in self.others], self.title)
            title = ngettext("{n} package you did not choose would be removed too",
                             "{n} packages you did not choose would be removed too", n).format(n=n)
            self.others_box.addWidget(question.box("error", words, title))
            self._warning = f"{title}. {words}"  # a screen reader reads it on the button: the box is after it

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
            self.with_bridge.show()
            self.bridge_note.show()
        elif own_bridge is not None and own_bridge.get("state") == "needed":
            self.bridge_note.setText(_("This is the bridge package of {program}, which still needs it: removing it "
                                       "removes {program} too.").format(program=own_bridge["program"]))
            self.bridge_note.setStyleSheet(f"color: {ORANGE};")
            self.bridge_note.show()
        self._update()

    def _action(self):
        return Action("remove", self.target, package=self.d["name"], clean_deps=self.clean.isChecked())

    def _actions(self):
        out = [self._action()]
        if self.bridges and self.with_bridge.isEnabled() and self.with_bridge.isChecked():
            out += [Action("remove", b["name"], package=b["name"], clean_deps=self.clean.isChecked())
                    for b in self.bridges]
        return out

    def _update(self):
        clean = self.clean.isChecked()
        q = TxQueue(getattr(self.ctx.queue, "settings", None) or {})  # the queue's own command for this removal
        for a in self._actions():
            q.add(a)
        commands = "\n".join(st.display() for st in q.steps())
        self.cmd.setText(commands)
        if self.now:
            # what goes with it is not known yet, or something else runs: the button is there (Tab stops at it, so that
            # the keys do what they always do), but grey, and it does nothing
            busy = self._busy()
            self._ready = self.deps is not None and not busy
            self.wait_lbl.setVisible(busy)
            self.ok_btn.setText(_("Looking…") if self.deps is None else self._verb)
            green = self._ready and not self.others  # (with a warning, never green: as in the window after a simulation)
            if self.ok_btn.property("primary") != green:
                self.ok_btn.setProperty("primary", green)
                self.ok_btn.style().unpolish(self.ok_btn)
                self.ok_btn.style().polish(self.ok_btn)
            self.ok_btn.setAccessibleDescription(self._warning)
        self.ok_btn.setToolTip((_("Removes {name} now (with the administrator password):") if self.now else
                                _("Prepares the removal of {name}. Nothing changes until you press “Do it now…”, "
                                  "which runs:")).format(name=self.d["name"]) + "\n" + commands)
        if self.deps is None:
            self.total.setText("")
            return
        if self.others and self._ready:
            count = len(self._expected())
            self.ok_btn.setText(ngettext("Remove it", "Remove all {n}", count).format(n=count))
        freed = self.own + (sum(s for _n, s in self.deps) if clean else 0) + sum(s for _n, s in self.parts + self.others)
        self.total.setText(_("In all, {size} are freed.").format(size=human_size(freed)) if freed else "")

    def _expected(self):
        """Every package that goes: what this window says."""
        return ({a.target for a in self._actions()} | {n for n, _s in self.parts + self.others}
                | ({n for n, _s in self.deps or []} if self.clean.isChecked() else set()))

    def _do_now(self):
        if not self._ready or self._busy():
            return  # (the window says why)
        acts, expected = self._actions(), self._expected()
        self.accept()
        from . import donow
        donow.remove(self.ctx, self.parentWidget(), acts, self.title, expected)

    def _queue(self, simulate=False):
        with self.ctx.queue.batch():
            for a in self._actions():
                self.ctx.queue.add(a)
        self.accept()
        if simulate:
            self.ctx.simulate_queue()
