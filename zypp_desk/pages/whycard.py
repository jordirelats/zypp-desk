# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""“Why is it not updated?”, on the card of a program in Programs (../whynot.py finds the reason): the reason in words,
one button that does something about it (it asks first) and “Leave it as it is”, which closes the box for good."""

from PySide6.QtWidgets import QHBoxLayout, QPushButton, QVBoxLayout, QWidget
from shiboken6 import isValid

from .. import question, whynot
from ..i18n import _
from ..tasks import run_async
from ..txqueue import Action
from ..ui import LinkButton, discard, tip_text


def words(why, name, to, version):
    """(the reason, the button's words, its tooltip). name: the program's name for people; to: the repository's; version:
    the new one's, short."""
    k = why["kind"]
    if k == "lock":
        return (_("There is a lock on {name}, so zypper leaves it at the version you have. {version} is in {repo}.").format(
            name=name, version=version, repo=to), _("Look at the lock…"),
            _("Opens the page of locks, where it can be taken away."))
    if k == "vendor":
        mine = _("your {name} is from {vendor}").format(name=name, vendor=why["mine"]) if why["mine"] else \
            _("your {name} says no vendor").format(name=name)
        return (_("{version} is from {vendor}, and {mine}. Zypp Desk does not change the vendor without telling you.").format(
            version=version, vendor=why["theirs"], mine=mine), _("Switch it to {vendor}…").format(vendor=to),
            _("Works out what would change, with the packages that go together with it, and asks you. Nothing changes until "
              "you say yes."))
    if k == "priority":
        return (_("{version} is in {repo}, but {first} also has it and goes first: it has a better priority.").format(
            version=version, repo=to, first=why["first"]), _("Look at the priorities…"),
            _("Opens Sources, where the priority of each repository can be changed."))
    return (_("{version} is in {repo}, and needs other packages to change at the same time: it comes when everything is "
              "updated.").format(version=version, repo=to), _("Look at the updates…"),
            _("Opens Updates. Nothing changes until you say yes there."))


class WhyBox(QWidget):
    """card: programlist.ProgramCard; its page knows the repositories, the locks and what zypper would update."""

    def __init__(self, card):
        super().__init__(card)
        self.card, self.ctx = card, card.ctx
        self.why = self._for = self._box = None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 4, 0, 4)
        self.hide()

    def look(self):
        """What the card shows has changed: the box goes, and comes back when there is a reason."""
        d, page = self.card.current, self.card.page
        name = d["name"] if d and self.card.mode == "package" else ""
        here = name and d.get("installed") and getattr(page, "updates_known", False) and not self.card.overrides.get("here") \
            and name not in page.updates and self.ctx.queue.state_of(name) is None
        locked = name in page.locked_names
        found = whynot.newer(d) if here else []
        key = (name, d["installed"]["edition"], locked, tuple((v["repo"], v["edition"]) for v in found)) if found else None
        if key == self._for:
            return
        self._for = key
        self._show(None)
        if key is None:
            return
        repos = {n: r for n, r in page.repos.items() if r.get("enabled")}
        run_async(whynot.reason, dict(d), repos, locked,
                  on_done=lambda why, err: isValid(self) and self._for == key and not err and self._show(why))

    def _show(self, why):
        self.why = why
        if self._box is not None:
            discard(self._box)
            self._box = None
        d = self.card.current
        if not why or (self.ctx.settings.get(whynot.LEFT) or {}).get(d["name"]) == why["kind"]:
            self.hide()
            return
        self.name = (self.card.entry or {}).get("name") or d["name"]
        self.to = self.card.page.repo_pill(why["repo"])[0]
        text, button, tip = words(why, self.name, self.to, whynot.short_version(why["version"], d["installed"]["edition"]))
        box = self._box = question.box("warn", text, _("Why is it not updated?"))
        row = QHBoxLayout()
        row.setContentsMargins(0, 5, 0, 1)
        row.setSpacing(14)
        self.act = QPushButton(button.replace("&", "&&"))
        self.act.setToolTip(tip_text(tip))
        self.act.clicked.connect(lambda: self.go())
        question.enter_presses(self.act)
        self.leave = LinkButton(_("Leave it as it is"), self.leave_it, _("Closes this for good, for this program. Nothing changes."))
        question.enter_presses(self.leave)
        row.addWidget(self.act)
        row.addWidget(self.leave)
        row.addStretch(1)
        box.layout().addLayout(row)
        self.layout().addWidget(box)
        self.show()

    def leave_it(self):
        d = self.card.current
        if d and self.why:
            self.ctx.settings[whynot.LEFT] = {**(self.ctx.settings.get(whynot.LEFT) or {}), d["name"]: self.why["kind"]}
            self.ctx.settings.save()
        self.card.setFocus()
        self._show(self.why)

    def go(self):
        k = self.why["kind"]
        if k == "vendor":
            self._switch()
        elif k == "priority":
            self.ctx.go("sources")
        else:
            self.ctx.go({"lock": "locks"}.get(k, "updates"))

    def _switch(self):
        name, why, title, to = self.card.current["name"], self.why, self.name, self.to
        self.act.setEnabled(False)

        def ready(family, err):
            if not isValid(self) or self.why is not why:
                return
            self.act.setEnabled(True)
            from . import donow
            packages = family or [(name, why["version"], False)]
            actions = [Action("install", f"{n}={ed}", package=n, vendor=why["theirs"], oldpackage=older)
                       for n, ed, older in packages]
            donow.install(self.ctx, self.card, actions, title, to, switch=why)
        run_async(whynot.family, name, why["alias"], on_done=ready)
