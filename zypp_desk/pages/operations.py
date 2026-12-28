# SPDX-License-Identifier: GPL-3.0-or-later
"""What a change did, and "Undo…" (operations.py keeps what each change did to the installed packages).

OperationBand: the band over the page after a change that touched packages: what it did (done, stopped half way or
ended with errors), "Show it" and "Undo…". OperationsDialog: every operation kept, each with what it did and "Undo…"
(History has a button for it). undo(): what undoing means now, a question, then the changes go to the queue and the
whole queue is simulated: nothing changes until it is applied, as for any other change.
"""

import datetime

from PySide6.QtCore import QDate, QLocale, Qt, QTime
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
                               QPlainTextEdit, QSplitter, QToolButton, QVBoxLayout)

from .. import finished, operations
from ..i18n import _, ngettext
from ..tasks import run_async
from ..txqueue import Action
from ..ui import Card, button, heading, icon


def when_text(t):
    """'today at 21:16', 'yesterday at 9:05' or '26/11/26 at 21:16', in the user's own date and time format."""
    d = datetime.datetime.fromtimestamp(t)
    today = datetime.date.today()
    loc = QLocale()
    time_text = loc.toString(QTime(d.hour, d.minute), QLocale.FormatType.ShortFormat)
    if d.date() == today:
        return _("today at {time}").format(time=time_text)
    if d.date() == today - datetime.timedelta(days=1):
        return _("yesterday at {time}").format(time=time_text)
    return _("{date} at {time}").format(date=loc.toString(QDate(d.year, d.month, d.day),
                                                           QLocale.FormatType.ShortFormat), time=time_text)


def what_text(op):
    """'36 removed, 2 installed, 1 updated'."""
    parts = []
    if op.get("removed"):
        n = len(op["removed"])
        parts.append(ngettext("{n} package removed", "{n} packages removed", n).format(n=n))
    if op.get("installed"):
        n = len(op["installed"])
        parts.append(ngettext("{n} package installed", "{n} packages installed", n).format(n=n))
    if op.get("changed"):
        n = len(op["changed"])
        parts.append(ngettext("{n} package updated or changed", "{n} packages updated or changed", n).format(n=n))
    return ", ".join(parts)


def names_text(names, n=3):
    """'konsole, dolphin and kate', or 'konsole, dolphin, kate and 33 more' (each name once)."""
    names = list(dict.fromkeys(names))
    shown, more = operations.short_names(names, n)
    if more:
        return ngettext("{names} and {n} more", "{names} and {n} more", more).format(names=", ".join(shown), n=more)
    if len(shown) > 1:
        return _("{list} and {last}").format(list=", ".join(shown[:-1]), last=shown[-1])
    return "".join(shown)


def versions_text(items, n=6):
    """'kernel-default 7.3.6-1.1, …' for [name, evr, …] items: which version, when several are installed at once."""
    return names_text([f"{it[0]} {operations.plain_evr(it[1])}" for it in items], n)


# what Undo does, the same words in the band and in the window
def UNDO_TIP():
    return _("Puts back the packages this change removed or updated (when a repository still has them) and removes "
             "the packages it installed, after a question, through the prepared changes and their simulation. "
             "Repositories, keys, locks and Flatpak apps are not undone.")


def headline(op):
    what = what_text(op)
    return {"done": _("Done: {what}."), "stopped": _("Stopped half way: {what}."),
            "failed": _("Ended with errors: {what}.")}.get(op.get("outcome"), _("Done: {what}.")).format(what=what)


def details_text(op):
    """Everything an operation did, one package per line, for "Show it"."""
    lines = [headline(op), when_text(op["time"]) + " · " + op.get("title", ""), ""]
    for key, title in (("removed", _("Removed")), ("installed", _("Installed")), ("changed", _("Changed"))):
        items = op.get(key) or []
        if not items:
            continue
        lines.append(f"{title} ({len(items)}):")
        for it in items:
            if key == "changed":
                lines.append(f"  {it[0]}  {operations.plain_evr(it[1])} → {operations.plain_evr(it[2])}")
            else:
                lines.append(f"  {it[0]}  {operations.plain_evr(it[1])}")
        lines.append("")
    if op.get("commands"):
        lines.append(_("Commands:"))
        lines += ["  " + c for c in op["commands"]]
    return "\n".join(lines)


class OperationBand(QFrame):
    """Over the page, after a change: what it did, "Show it" and "Undo…". Closed with ×, or by the next one."""

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.op = self.whole = None
        self.setObjectName("opband")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 8, 8)
        lay.setSpacing(10)
        self.pic = QLabel(self)
        lay.addWidget(self.pic)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = QLabel(self)
        f = self.title.font()
        f.setBold(True)
        self.title.setFont(f)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.detail = QLabel(self)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)  # package names come from outside
        self.detail.setStyleSheet("color: palette(placeholder-text);")
        self.detail.setWordWrap(True)
        col.addWidget(self.title)
        col.addWidget(self.detail)
        lay.addLayout(col, 1)
        self.b_show = button(_("Show what it did"), "view-list-details", self._show)
        self.b_show.setToolTip(_("Shows every package this change installed, removed or updated, and its commands, "
                                 "in the list of changes made with Zypp Desk. Nothing changes."))
        self.b_undo = button(_("Undo…"), "edit-undo", self._undo)
        close = QToolButton(self)
        close.setText("×")
        close.setAutoRaise(True)
        close.setToolTip(_("Hide this band (History still has it)"))
        close.clicked.connect(self.hide)
        for w in (self.b_show, self.b_undo, close):
            lay.addWidget(w)
        self.hide()

    def show_operation(self, op, whole=None):
        """op: the change just made. whole: what its whole job did, when it made several (an update and, at the end, the
        removal of what is no longer needed; an update in parts): {removed, installed, changed, n}. History keeps each
        one apart, and undoes them one by one: "Undo…" opens the list of them."""
        self.op, self.whole = op, whole
        said = dict(op, **{k: whole[k] for k in ("removed", "installed", "changed")}) if whole else op
        self.b_undo.setToolTip(_("This job made several changes: opens the list of them, where each one can be undone, "
                                 "the newest first. Nothing changes yet.") if whole else UNDO_TIP())
        ok = op.get("outcome") == "done"
        color = "39,174,96" if ok else "246,116,0"
        self.setStyleSheet(f"QFrame#opband {{ border: 1px solid rgba({color},0.6); border-radius: 10px;"
                           f" background: rgba({color},0.08); }}")
        self.pic.setPixmap(icon("dialog-ok-apply" if ok else "dialog-warning", "emblem-ok").pixmap(28, 28))
        self.title.setText(headline(said))
        names = [x[0] for x in (said.get("removed") or [])] + [x[0] for x in (said.get("installed") or [])] + \
                [x[0] for x in (said.get("changed") or [])]
        extra = (ngettext("It was made in {n} change: you can undo it.",
                          "It was made in {n} changes: you can undo each one.", whole["n"]).format(n=whole["n"]) if whole
                 else _("If something does not work as before, you can undo it.") if ok else
                 _("You can undo what was done."))
        self.detail.setText(names_text(names) + ". " + extra)
        self.show()

    def _show(self):
        if self.op:
            OperationsDialog.open(self.ctx, self, select=self.op["id"])

    def _undo(self):
        if self.op and self.whole:
            self._show()
        elif self.op:
            undo(self.ctx, self.op, self, busy=self.b_undo)


class OperationsDialog(QDialog):
    """Every change kept, the newest first; the chosen one's packages and "Undo…"."""

    @classmethod
    def open(cls, ctx, parent=None, select=None):
        dlg = cls(ctx, parent, select)
        dlg.exec()
        dlg.deleteLater()

    def __init__(self, ctx, parent=None, select=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setWindowTitle(_("Changes made with Zypp Desk"))
        self.resize(860, 560)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(self.windowTitle(), 1.3, self))
        intro = QLabel(_("Every change that installed, removed or updated packages, with what it did. “Undo…” "
                         "puts back the packages it removed or updated and removes the ones it installed (not "
                         "repositories, keys, locks or Flatpak apps)."), self)
        intro.setWordWrap(True)
        lay.addWidget(intro)
        split = QSplitter(Qt.Orientation.Horizontal, self)
        # the changes and what the chosen one did, each in a card, as in the pages (B1)
        lc = Card(None, split)
        lc.lay.setContentsMargins(8, 8, 8, 8)
        self.list = QListWidget(lc)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setWordWrap(True)  # what a change did goes on to a second line, never cut nor out of sight
        self.list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lc.lay.addWidget(self.list)
        tc = Card(None, split)
        tc.lay.setContentsMargins(8, 8, 8, 8)
        self.text = QPlainTextEdit(tc)
        self.text.setFrameShape(QFrame.Shape.NoFrame)
        self.text.setReadOnly(True)
        tc.lay.addWidget(self.text)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)
        self.ops = operations.load_all()
        for op in self.ops:
            it = QListWidgetItem(f"{when_text(op['time'])}\n{what_text(op)}")
            it.setData(Qt.ItemDataRole.UserRole, op["id"])
            it.setIcon(icon("dialog-ok-apply" if op.get("outcome") == "done" else "dialog-warning", "emblem-ok"))
            self.list.addItem(it)
        if not self.ops:
            self.text.setPlainText(_("Nothing yet: changes made with Zypp Desk will show here."))
        self.list.currentItemChanged.connect(lambda cur, _p: self._show(cur))
        # as in the other windows: Close, then the action at the right end; Enter only closes
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close = button(_("Close"), None, self.reject, parent=self)
        close.setToolTip(_("Closes this window. Nothing changes."))
        close.setDefault(True)
        buttons.addWidget(close)
        self.b_undo = button(_("Undo…"), "edit-undo", self._undo, parent=self)
        self.b_undo.setToolTip(UNDO_TIP())
        self.b_undo.setAutoDefault(False)  # Enter never starts an undo
        self.b_undo.setEnabled(False)
        buttons.addWidget(self.b_undo)
        lay.addLayout(buttons)
        idx = next((i for i, op in enumerate(self.ops) if op["id"] == select), 0)
        if self.ops:
            self.list.setCurrentRow(idx)

    def _op(self):
        it = self.list.currentItem()
        oid = it.data(Qt.ItemDataRole.UserRole) if it else None
        return next((op for op in self.ops if op["id"] == oid), None)

    def _show(self, item):
        op = self._op()
        self.b_undo.setEnabled(op is not None)
        if op:
            self.text.setPlainText(details_text(op))

    def _undo(self):
        op = self._op()
        if op:
            self.accept()
            undo(self.ctx, op, self.parent())


_looking = set()  # the changes whose undoing is being worked out: a second click waits for the first


def undo(ctx, op, parent=None, busy=None):
    """What undoing means now (in a thread: zypper and rpm, some seconds), then the question; yes puts it in the
    queue and the whole queue is simulated. Meanwhile it shows that it is looking: the waiting cursor, and the
    button or link that asked (busy) says “Looking at what undoing it means now…” and cannot be pressed again."""
    if op.get("id") in _looking:
        return
    _looking.add(op.get("id"))
    looking = _("Looking at what undoing it means now…")
    if getattr(ctx, "terminal", None) is not None:
        ctx.terminal.view.note(looking, "info")
    was = _busy_on(busy, looking)
    QApplication.setOverrideCursor(Qt.CursorShape.BusyCursor)

    def done(plan, err):
        QApplication.restoreOverrideCursor()
        _looking.discard(op.get("id"))
        _busy_off(busy, was)
        _ask(ctx, op, plan, err, parent)
    run_async(operations.undo_plan, op, on_done=done)


def _busy_on(w, text):
    """The button or link that asked says what is going on, and cannot be pressed meanwhile."""
    if w is None:
        return None
    was = (w.text(), w.isEnabled(), w.accessibleName())
    w.setText(text)
    w.setAccessibleName(text)
    w.setEnabled(False)
    return was


def _busy_off(w, was):
    import shiboken6
    if w is None or was is None or not shiboken6.isValid(w):  # (a row made again meanwhile)
        return
    w.setText(was[0])
    w.setEnabled(was[1])
    w.setAccessibleName(was[2])


def _ask(ctx, op, plan, err, parent):
    from .. import question
    from ..ui import info_box
    import shiboken6
    if parent is not None and not shiboken6.isValid(parent):
        parent = None  # (the band or the row that asked is gone)
    if err is not None or plan is None:
        info_box(parent, _("Undo"), _("It could not be worked out: {error}").format(error=err))
        return
    reinstall = [n for n in plan["reinstall"] if operations.safe_name(n)]
    remove = [n for n in plan["remove"] if operations.safe_name(n)]
    downgrade = [d for d in plan["downgrade"] if operations.safe_name(d[0]) and operations.safe_evr(d[1])]
    # a package with several versions installed at once (the kernel): that exact version
    put_back = [d for d in plan.get("reinstall_exact", []) if operations.safe_name(d[0]) and operations.safe_evr(d[1])]
    take_away = [d for d in plan.get("remove_exact", [])
                 if operations.safe_name(d[0]) and operations.safe_evr(d[1]) and operations.safe_name(d[2])]
    cannot = plan["cannot"]
    old = [c[0] for c in cannot if c[1] in ("gone", "old version gone")]
    since = [c[0] for c in cannot if c[1] == "removed since"]
    last = [c[0] for c in cannot if c[1] == "last version"]
    needed = [c[0] for c in cannot if c[1] == "needed"]
    warnings = []
    if old:
        warnings.append(ngettext("{n} change cannot be undone: no repository has its earlier version any more "
                                 "({names}).",
                                 "{n} changes cannot be undone: no repository has their earlier versions any more "
                                 "({names}).", len(old)).format(n=len(old), names=names_text(old)))
    if since:
        warnings.append(ngettext("{n} package was removed after this change, so its update is not undone ({names}).",
                                 "{n} packages were removed after this change, so their updates are not undone "
                                 "({names}).", len(since)).format(n=len(since), names=names_text(since)))
    if last:
        warnings.append(ngettext("{n} package is not removed: no other version of it is installed ({names}).",
                                 "{n} packages are not removed: no other version of them is installed ({names}).",
                                 len(last)).format(n=len(last), names=names_text(last)))
    if needed:
        warnings.append(ngettext("{n} package that came with it stays: what you have now needs it ({names}).",
                                 "{n} packages that came with it stay: what you have now needs them ({names}).",
                                 len(needed)).format(n=len(needed), names=names_text(needed)))
    if any(finished.is_running_kernel(d[0], d[1]) for d in take_away):
        warnings.append(_("One of them is the kernel the computer runs now: restart the computer right after it."))
    if not (reinstall or remove or downgrade or put_back or take_away):
        if not cannot:
            text = _("There is nothing to undo: it is already as before.")
        elif old and not (since or last or needed):
            text = _("It cannot be undone: no repository has the earlier versions any more ({names}).").format(
                names=names_text(old))
        else:
            text = "\n".join(warnings)
        info_box(parent, _("Undo"), text)
        return
    items = []
    if reinstall:
        items.append(("system-software-install|list-add", ngettext(
            "Install again {n} package it removed", "Install again {n} packages it removed", len(reinstall)).format(
            n=len(reinstall)), names_text(reinstall, 6) + " · " + _("the version the repositories have now"),
            reinstall))
    if put_back:
        items.append(("system-software-install|list-add", ngettext(
            "Install again {n} version it removed", "Install again {n} versions it removed", len(put_back)).format(
            n=len(put_back)), versions_text(put_back) + " · " + _("the other versions stay installed"),
            [f"{n} {v}" for n, v in put_back]))
    if remove:
        items.append(("edit-delete", ngettext("Remove {n} package it installed", "Remove {n} packages it installed",
                                              len(remove)).format(n=len(remove)), names_text(remove, 6), remove))
    if take_away:
        items.append(("edit-delete", ngettext("Remove {n} version it installed", "Remove {n} versions it installed",
                                              len(take_away)).format(n=len(take_away)),
                      versions_text(take_away) + " · " + _("the other versions stay installed"),
                      [f"{n} {operations.plain_evr(v)}" for n, v, _a in take_away]))
    if downgrade:
        names = [d[0] for d in downgrade]
        items.append(("go-down", ngettext("Put back the earlier version of {n} package",
                                          "Put back the earlier versions of {n} packages", len(downgrade)).format(
            n=len(downgrade)), names_text(names, 6), [f"{n} {v}" for n, v in downgrade]))
    title = _("Undo the change of {when}?").format(when=when_text(op["time"]))
    if not question.confirm(
            parent, title, _("Prepare the undo"), window_title=_("Undo"), icon_name="edit-undo",
            items=items, warning="\n".join(warnings) or None, password=False, help_topic="queue", queue=True,
            means=_("it is prepared, and all the prepared changes are simulated at once: you see everything that "
                    "would change, and nothing changes until you press “Do it now…”.")):
        return
    with ctx.queue.batch():
        for n in reinstall:
            ctx.queue.add(Action("install", n))
        for n, v in put_back:
            ctx.queue.add(Action("install", f"{n}={v}", oldpackage=True, package=n))
        for n in remove:
            ctx.queue.add(Action("remove", n))
        for n, v, a in take_away:
            # 'name.arch=version': that version only, and apart (for the queue) from an install of another one
            ctx.queue.add(Action("remove", operations.exact_target(n, v, a), package=n))
        for n, v in downgrade:
            ctx.queue.add(Action("install", f"{n}={v}", oldpackage=True, package=n))
    # History says "undone" once a run has changed every one of these packages (MainWindow._recorded)
    ctx.pending_undo = dict(id=op["id"], names=set(reinstall) | set(remove) | {n for n, _v in put_back}
                            | {n for n, _v, _a in take_away} | {n for n, _v in downgrade})
    ctx.simulate_queue()
