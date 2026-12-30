# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""How many packages the prepared changes are in all, inside the question of "Do it now…".

"2 changes" can be a signing key and a program that brings fifteen packages with it. The question opens at once and says
that it is looking; about a second later it has the same three figures as the windows of Programs and Updates, a
sentence ("16 packages in all: zoom and 15 that it needs") and the list, folded. The green button waits for them, a few
seconds at most (WAIT_MS): a slow computer or network never keeps it closed.

The figures come from zypper's solver, without a password (queueforecast.py). When they cannot be known, it says so.
"""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget
from shiboken6 import isValid

from .. import question, queueforecast
from ..i18n import _, ngettext, pgettext
from ..tasks import run_async
from ..ui import discard
from . import plan
from .updates import _n
from .workstrip import Spinner

WAIT_MS = 12000
ROOM = 128


class ComesWith(QWidget):
    """what: queueforecast.ask(); simulate(): opens the simulation, where a problem is solved; languages: a language
    is added too, whose packages nobody can count before."""

    def __init__(self, what, settings, simulate=None, languages=False):
        super().__init__()
        self.what, self.simulate, self.languages, self.facts = what, simulate, languages, None
        self.known = False  # the answer came (it may be that it cannot be known)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        looking = QWidget()
        h = QHBoxLayout(looking)
        h.setContentsMargins(3, 2, 3, 2)
        h.setSpacing(8)
        self.spin = Spinner()
        h.addWidget(self.spin, 0, Qt.AlignmentFlag.AlignVCenter)
        h.addWidget(question.label(_("Looking at how many packages it is in all…"), muted=True), 1)
        lay.addWidget(looking)
        self.setMinimumHeight(ROOM)  # (about what the figures take, so that the window and its buttons hardly move)
        self._turn = QTimer(self, interval=60)
        self._turn.timeout.connect(self._step)
        self._turn.start()
        QTimer.singleShot(WAIT_MS, self, lambda: self.known or self._wait(False))
        run_async(queueforecast.figures, what, dict(settings),
                  on_done=lambda facts, err: isValid(self) and self._came(None if err else facts))

    def _step(self):
        self.spin.angle = (self.spin.angle + 12) % 360
        self.spin.update()

    def showEvent(self, ev):
        super().showEvent(ev)
        if not self.known:
            self._wait(True)

    def _wait(self, on):
        """The green button of the question waits for the figures."""
        yes = getattr(self.window(), "buttons", {}).get("yes")
        if yes is not None and isValid(yes):
            yes.setEnabled(not on)

    def _came(self, facts):
        if facts and facts.get("asked"):  # the ones you asked for go first, also in the list
            mine = set(facts["asked"])
            facts = dict(facts, **{k: sorted(facts.get(k) or [], key=lambda x: x[0] not in mine) for k in ("new", "changed")})
        self.known, self.facts = True, facts
        self._turn.stop()
        self.setMinimumHeight(0)
        lay = self.layout()
        while lay.count():
            discard(lay.takeAt(0).widget())
        for w in self._said():
            lay.addWidget(w)
        # (a problem to solve first: the way on is the simulation, which shows the ways to solve it)
        self._wait(bool(facts) and not facts.get("ok") and self.simulate is not None)
        if isinstance(self.window(), question.Question):
            self.window().refit()

    def _said(self):
        facts = self.facts
        out = []
        if facts and facts.get("ok") and not (facts.get("missing") and not moved(facts)):
            p = dict(facts=facts, kind="update" if self.what["clean"] else "install")
            n = plan._count(p)
            words = sentence(facts)
            if words and n in (0, len(moved(facts))):  # (with packages that go away too, the three figures say it)
                out.append(question.label(words, bold=True))
            out.append(plan._plan_figures(p))
            if n:
                out.append(plan._folded(plan._show_packages(n), _("▾ Hide the packages"), plan._listing(facts, [])))
            stuck = facts.get("stuck") or []
            if stuck:
                out.append(plan._note(ngettext(
                    "{names} cannot be updated on its own: it goes with the next whole update.",
                    "{names} cannot be updated on their own: they go with the next whole update.",
                    len(stuck)).format(names=plan.names_text([dict(name=x) for x in stuck]))))
            if facts.get("missing"):
                out.append(plan._note(ngettext("Not counted: {names}. It is in no list of this computer.",
                                               "Not counted: {names}. They are in no list of this computer.",
                                               len(facts["missing"])).format(
                    names=plan.names_text([dict(name=x) for x in facts["missing"]]))))
            old = plan.old_lists(facts)
            if old:
                out.append(plan._note(old))
            restart = plan.restart_box(facts)
            if restart is not None:
                out.append(restart)
        elif facts and not facts.get("ok"):
            out.append(self._problem())
        else:
            out.append(plan._note(_("How many packages it adds, updates or removes is only known when zypper looks: the "
                                    "simulation shows it without changing anything.")))
        if self.what["flatpaks"]:
            out.append(plan._note(_("A Flatpak app brings what it needs with it, separate from the packages of the "
                                    "system.")))
        if self.languages:
            out.append(plan._note(_("The packages of the language you add are not counted.")))
        return out

    def _problem(self):
        """zypper will stop at a problem: the simulation opens the window with the ways to solve it."""
        f = question.box("warn", _("“Simulate” opens a window with the ways to solve it, explained, and you choose. "
                                   "Without that, zypper stops at the problem and does not install them."),
                         _("There is a problem to solve first."))
        if self.simulate is not None:
            b = QPushButton(pgettext("prepared", "Simulate"))
            b.setToolTip(_("zypper --dry-run of the prepared changes: what would be installed, updated or removed, "
                           "without changing anything (with the administrator password)."))
            b.clicked.connect(self._simulate)
            row = QHBoxLayout()
            row.addWidget(b)
            row.addStretch(1)
            f.layout().addSpacing(4)
            f.layout().addLayout(row)
        return f

    def _simulate(self):
        self.window().press("no")
        QTimer.singleShot(0, self.simulate)


def moved(facts):
    """The names of what is added or updated."""
    return {x[0] for k in ("new", "changed") for x in facts.get(k) or []}


def sentence(facts):
    """'16 packages in all: zoom and 15 that it needs.'"""
    names = moved(facts)
    asked = [x for x in facts.get("asked") or [] if x in names]
    if not names:  # (what cannot be updated on its own has its own note)
        if facts.get("stuck"):
            return ""
        return ngettext("It is already on this computer and up to date.",
                        "They are already on this computer and up to date.", len(facts.get("asked") or []) or 2)
    more = len(names) - len(asked)
    if not asked:
        return ""
    if not more:
        return _("No other package is needed.")
    if len(asked) == 1:
        return ngettext("{n} packages in all: {name} and {more} that it needs.",
                        "{n} packages in all: {name} and {more} that it needs.", more).format(
            n=_n(len(names)), name=asked[0], more=_n(more))
    return ngettext("{n} packages in all: the {k} you prepared and {more} that they need.",
                    "{n} packages in all: the {k} you prepared and {more} that they need.", more).format(
        n=_n(len(names)), k=_n(len(asked)), more=_n(more))


def of_queue(ctx, simulate):
    """The piece of the question for the prepared changes; None when they install nothing."""
    what = queueforecast.ask(ctx.queue, ctx.settings)
    return ComesWith(what, ctx.settings, simulate, bool(ctx.queue.of("locale-add"))) if what else None
