# SPDX-License-Identifier: GPL-3.0-or-later
"""The servers tested before a download (mirrors.py): the window with what the test found ("Show them", on the
routine's box and in Settings), and the card "Downloads" of Settings, with the switch, the last test and "Test them
now"."""

import time

import shiboken6
from PySide6.QtCore import QDateTime, QLocale, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QPushButton, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout)

from .. import mirrors, question
from ..i18n import _, ngettext
from ..style import GREEN, RED
from ..tasks import run_async
from ..ui import Card, button, icon, muted
from .zyppconf import Switch

GREY = "#7f8c8d"


def when_text(t):
    """'today at 08:40', or the date and the time."""
    d = QDateTime.fromSecsSinceEpoch(int(t))
    loc = QLocale()
    hhmm = loc.toString(d.time(), "HH:mm")
    if d.date() == QDateTime.currentDateTime().date():
        return _("today at {time}").format(time=hhmm)
    return _("{date} at {time}").format(date=loc.toString(d.date(), QLocale.FormatType.ShortFormat), time=hhmm)


def speed_text(bps):
    return _("{speed} MB/s").format(speed=QLocale().toString(bps / 1e6, "f", 2)) if bps else "—"


class ResultsDialog(QDialog):
    """What the last test found: each repository, each of its servers, the speed of the test and whether this
    download uses it. "Test them again" tests now (no password, nothing downloaded into the system)."""

    def __init__(self, result, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("Servers tested"))
        self.result = result
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 18, 22, 16)
        v.setSpacing(10)
        head = QHBoxLayout()
        pic = QLabel(self)
        pic.setPixmap(icon("network-server-database", "network-server").pixmap(48, 48))
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        self.title = question.label("", bold=True)
        f = self.title.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        self.title.setFont(f)
        tv.addWidget(self.title)
        self.sub = question.label("", muted=True)
        tv.addWidget(self.sub)
        head.addLayout(tv, 1)
        v.addLayout(head)
        self.tree = QTreeWidget(self)
        self.tree.setColumnCount(3)
        self.tree.setHeaderLabels([_("Server"), _("Test"), _("In this download")])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.tree)
        v.addWidget(question.box("info", _(
            "Only for this download: Zypp Desk takes these servers out of the list zypper got from openSUSE, and "
            "zypper asks for it again 10 minutes after the last download (two hours after the test at the latest). "
            "No configuration file changes. The address of each repository is never left aside: zypper always uses "
            "it."), _("What it means")))
        bh = QHBoxLayout()
        bh.addStretch(1)
        self.again = QPushButton(icon("view-refresh"), _("Test them again"), self)
        self.again.setAutoDefault(False)
        self.again.setToolTip(_("Tests the servers again now. It downloads no package and asks for no password. "
                                "The next download uses what it finds."))
        self.again.clicked.connect(self._again)
        ok = QPushButton(_("OK"), self)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        bh.addWidget(self.again)
        bh.addWidget(ok)
        v.addLayout(bh)
        self.setFixedWidth(820)
        self._fill()

    def _fill(self):
        res = self.result or {}
        tested, aside = mirrors.counts(res)
        self.title.setText(ngettext("{n} server was tested", "{n} servers were tested", tested).format(n=tested)
                           if res else _("The servers have not been tested yet"))
        parts = []
        if res.get("when"):
            parts.append(when_text(res["when"]) + (", " + res["why"] if res.get("why") else ""))
        parts.append(_("the first MiB of the biggest file of today's list of packages of each repository"))
        self.sub.setText(" · ".join(parts))
        self.tree.clear()
        bold = QFont(self.tree.font())
        bold.setBold(True)
        rows = 0
        for r in res.get("repos", []):
            servers = r.get("servers", [])
            mirrors_ = [s for s in servers if s.get("verdict") != "always"]
            out = sum(1 for s in mirrors_ if s.get("verdict") != "in")
            top = QTreeWidgetItem([r.get("name") or r.get("alias", ""), "", (
                ngettext("{n} of {total} servers is not used", "{n} of {total} servers are not used", out).format(
                    n=out, total=len(mirrors_)) if out else _("all of them used"))])
            top.setFont(0, bold)
            top.setIcon(0, icon("folder-network", "folder"))
            alias = r.get("alias", "")
            top.setToolTip(0, alias if (r.get("name") or alias) == alias else f"{r.get('name')}\n{alias}")
            self.tree.addTopLevelItem(top)
            rows += 1
            for s in servers:
                verdict = s.get("verdict")
                mark = "✓ " if verdict == "in" else "• " if verdict == "always" else "✕ "
                it = QTreeWidgetItem([s.get("host", ""), speed_text(s.get("speed")) if verdict != "always" else "—",
                                      mark + mirrors.why_text(s)])
                it.setToolTip(0, s.get("url", ""))
                color = GREEN if verdict == "in" else GREY if verdict == "always" else RED
                it.setForeground(2, QBrush(QColor(color)))
                if verdict not in ("in", "always"):
                    it.setForeground(0, QBrush(QColor(RED)))
                it.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
                top.addChild(it)
                rows += 1
            top.setExpanded(True)
        if res and not res.get("answered", True):
            self.sub.setText(self.sub.text() + "\n" + _("No server answered: nothing was left aside."))
        self._fit_columns()
        h = self.tree.sizeHintForRow(0) if rows else 24
        self.tree.setFixedHeight(min(max(h, 20) * max(rows, 3) + self.tree.header().sizeHint().height() + 8, 500))
        self.setFixedHeight(self.layout().totalHeightForWidth(self.width()))

    def _fit_columns(self):
        """A long repository name ("fstrba's Home Project (openSUSE_Tumbleweed)") must not cut the last column: the
        first one takes what is left, at least as wide as the servers' names; the name ends with "…" (whole in its
        tooltip)."""
        hdr = self.tree.header()
        fm = QFontMetrics(self.tree.font())
        last, servers = 0, 0
        for k in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(k)
            last = max(last, fm.horizontalAdvance(top.text(2)))
            for j in range(top.childCount()):
                last = max(last, fm.horizontalAdvance(top.child(j).text(2)))
                servers = max(servers, fm.horizontalAdvance(top.child(j).text(0)))
        room = (self.width() - self.layout().contentsMargins().left() - self.layout().contentsMargins().right()
                - self.tree.verticalScrollBar().sizeHint().width() - 2 * self.tree.frameWidth())
        first = self.tree.sizeHintForColumn(0)
        least = servers + 2 * self.tree.indentation() + 16
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(0, max(least, min(first, room - self.tree.sizeHintForColumn(1) - last - 24)))

    def _again(self):
        self.again.setEnabled(False)
        self.again.setText(_("Testing…"))
        run_async(mirrors.test, None, None, _("tested by hand"), False, on_done=self._tested)

    def _tested(self, result, err):
        if not shiboken6.isValid(self):
            return
        self.again.setEnabled(True)
        self.again.setText(_("Test them again"))
        if err is None and result is not None:
            self.result = result
            self._fill()


def show_results(parent, result, settings=None):
    dlg = ResultsDialog(result, parent)
    dlg.exec()
    dlg.deleteLater()


class MirrorsCard(Card):
    """Settings › Downloads: test the servers before downloading (on by default), the last test, "Show it…" and
    "Test them now"."""

    def __init__(self, ctx, parent=None):
        super().__init__(_("Downloads"), parent)
        self.ctx = ctx
        row = QHBoxLayout()
        row.setSpacing(16)
        txt = QVBoxLayout()
        txt.setSpacing(1)
        t = QLabel(_("Test the servers before downloading"), self)
        f = t.font()
        f.setBold(True)
        t.setFont(f)
        txt.addWidget(t)
        txt.addWidget(muted(_("Before downloading packages, Zypp Desk tests the servers of the openSUSE repositories "
                              "and does not use the ones that are much slower than the others or do not have today's "
                              "files. A few seconds more, and no slow file of 25 minutes."), self))
        txt.addWidget(muted(_("Before the routine, “Update in parts” and “Apply the queue”. The test asks for no "
                              "password."), self))
        row.addLayout(txt, 1)
        self.switch = Switch(self)
        self.switch.setChecked(bool(ctx.settings.get("test_mirrors", True)))
        self.switch.setToolTip(_("On: the servers are tested before each download of Zypp Desk. Off: zypper "
                                 "chooses them as always."))
        self.switch.toggled.connect(self._toggled)
        row.addWidget(self.switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self.lay.addLayout(row)
        last = QFrame(self)
        last.setObjectName("lasttest")
        last.setStyleSheet("QFrame#lasttest { background: rgba(127,140,141,0.08); border-radius: 6px; }")
        lh = QHBoxLayout(last)
        lh.setContentsMargins(10, 6, 6, 6)
        self.last_lbl = QLabel(last)
        self.last_lbl.setWordWrap(True)
        lh.addWidget(self.last_lbl, 1)
        self.show_btn = button(_("Show it…"), "view-list-details", self._show, parent=last)
        self.show_btn.setToolTip(_("Each server of the last test, its speed and whether the download used it."))
        self.now_btn = button(_("Test them now"), "view-refresh", self._test_now, parent=last)
        self.now_btn.setToolTip(_("Tests the servers now. It downloads no package and asks for no password."))
        lh.addWidget(self.show_btn)
        lh.addWidget(self.now_btn)
        self.lay.addWidget(last)
        self.refresh()

    def _toggled(self, on):
        self.ctx.settings["test_mirrors"] = bool(on)
        self.ctx.settings.save()

    def refresh(self):
        res = mirrors.load()
        if res is None:
            self.last_lbl.setText(_("No test yet."))
            self.show_btn.setEnabled(False)
            return
        tested, aside = mirrors.counts(res)
        self.last_lbl.setText(_("Last test: {when} · {servers}, {unused}").format(
            when=when_text(res.get("when", time.time())),
            servers=ngettext("{n} server", "{n} servers", tested).format(n=tested),
            unused=ngettext("{n} was not used", "{n} were not used", aside).format(n=aside)))
        self.show_btn.setEnabled(True)

    def _show(self):
        show_results(self.window(), mirrors.load(), self.ctx.settings)

    def _test_now(self):
        self.now_btn.setEnabled(False)
        self.now_btn.setText(_("Testing…"))
        run_async(mirrors.test, None, None, _("tested by hand"), False, on_done=self._tested)

    def _tested(self, result, err):
        if not shiboken6.isValid(self):
            return
        self.now_btn.setEnabled(True)
        self.now_btn.setText(_("Test them now"))
        self.refresh()
        if err is None and result is not None:
            show_results(self.window(), result, self.ctx.settings)
