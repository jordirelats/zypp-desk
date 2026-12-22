# SPDX-License-Identifier: GPL-3.0-or-later
"""The servers tested before a download (mirrors.py): the window with what the test found ("Show the last test…",
in Settings), and the card "Downloads" of Settings, with the switch, the last test and "Test them
now"."""

import functools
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
from ..ui import Card, button, icon, muted, tip_text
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
    if not bps:
        return "—"
    if bps < 1e4:  # a server that gives a few KB a second: "0.00 MB/s" would say nothing
        return _("{speed} kB/s").format(speed=QLocale().toString(bps / 1e3, "f", 1))
    return _("{speed} MB/s").format(speed=QLocale().toString(bps / 1e6, "f", 2))


def _capital(text):
    return text[:1].upper() + text[1:]


def _tested_by_hand(test):
    """A test made by hand (Settings, "Test them again"): nothing was left aside."""
    return bool(test.get("manual"))


def _left_aside(repo):
    return sum(1 for s in repo.get("servers", []) if s.get("verdict") not in ("in", "always"))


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
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setTextElideMode(Qt.TextElideMode.ElideRight)
        hdr = self.tree.header()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        v.addWidget(self.tree, 1)
        self.means_host = QVBoxLayout()
        self.means = None
        v.addLayout(self.means_host)
        bh = QHBoxLayout()
        bh.addStretch(1)
        self.again = QPushButton(icon("view-refresh"), _("Test them again"), self)
        self.again.setAutoDefault(False)
        self.again.setToolTip(_("Tests the servers of these repositories again now. It downloads no package and "
                                "asks for no password. A download in the next 15 minutes uses what it finds."))
        self.again.clicked.connect(self._again)
        ok = QPushButton(_("OK"), self)
        ok.setDefault(True)
        ok.clicked.connect(self.accept)
        bh.addWidget(self.again)
        bh.addWidget(ok)
        v.addLayout(bh)
        # as wide as the mockup, never wider than the screen; as high as it needs, never higher (the list scrolls)
        self._room = self._screen_room(parent)
        self.resize(min(820, self._room.width() - 40), 400)
        self._fill()

    def _screen_room(self, parent):
        scr = (parent.screen() if parent is not None else None) or self.screen()
        return scr.availableGeometry()

    def _means_text(self, res):
        if _tested_by_hand(res):
            return _("A test made by hand changes nothing. A download of Zypp Desk in the next 15 minutes leaves "
                     "aside the servers marked ✕, only for that download; a later one tests them again.")
        return _("Everything is normal and there is nothing for you to do: the download uses the servers that work "
                 "well. Only for this download, Zypp Desk takes the others out of the list zypper got for each "
                 "repository; zypper asks for the list again 10 minutes after the last download (two hours after the "
                 "test at the latest), and no configuration file changes. The address of each repository is always "
                 "used; openSUSE's passes each file on to a server it chooses, which can still be a slow one.")

    def _fill(self):
        res = self.result or {}
        manual = _tested_by_hand(res)
        repos = sorted(res.get("repos", []), key=lambda r: -_left_aside(r))  # the ones with servers left aside first
        tested, aside = mirrors.counts(res)
        if not res:
            self.title.setText(_("The servers have not been tested yet"))
        elif not repos:
            self.title.setText(_("No repository has a list of servers to test"))
        else:
            self.title.setText(ngettext("{n} server was tested", "{n} servers were tested", tested).format(n=tested))
        parts = []
        if res.get("when"):
            parts.append(when_text(res["when"]) + (", " + res["why"] if res.get("why") else ""))
        if repos:
            parts.append(_("the first MiB of the biggest file of today's list of packages of each repository"))
        lines = [_capital(" · ".join(parts))] if parts else []
        answered = res.get("answered", True)
        if repos and not answered:
            lines.append(_("No server answered: nothing was left aside."))
        elif repos:
            from .. import zyppconf
            own = zyppconf.minimum_speed()
            minimum = mirrors.automatic_minimum(res) if manual else res.get("min_speed")
            if own:
                lines.append(_("Minimum download speed: {speed}, set in zypp.conf (then Zypp Desk sets none).").format(
                    speed=mirrors.kb_text(own)))
            elif minimum and manual:
                lines.append(_("Minimum speed if you download now: {speed}").format(speed=mirrors.kb_text(minimum)))
            elif minimum:
                lines.append(_("Minimum speed of this download: {speed}").format(speed=mirrors.kb_text(minimum)))
        self.sub.setText("\n".join(lines))
        self.sub.setVisible(bool(lines))
        self.tree.setHeaderLabels([_("Server"), _("Test"), _("If you download now") if manual else
                                   _("In this download")])
        self.tree.clear()
        self.tree.setVisible(bool(repos))
        bold = QFont(self.tree.font())
        bold.setBold(True)
        rows = 0
        for r in repos:
            servers = r.get("servers", [])
            mirrors_ = [s for s in servers if s.get("verdict") != "always"]
            out = _left_aside(r)
            if not out:
                says = _("all of them used")
            elif manual:
                says = ngettext("{n} of {total} servers would not be used", "{n} of {total} servers would not be "
                                "used", out).format(n=out, total=len(mirrors_))
            else:
                says = ngettext("{n} of {total} servers is not used", "{n} of {total} servers are not used",
                                out).format(n=out, total=len(mirrors_))
            top = QTreeWidgetItem([r.get("name") or r.get("alias", ""), "", says])
            top.setFont(0, bold)
            top.setIcon(0, icon("folder-network", "folder"))
            alias = r.get("alias", "")
            top.setToolTip(0, tip_text(alias if (r.get("name") or alias) == alias else f"{r.get('name')}\n{alias}"))
            top.setToolTip(2, says)
            self.tree.addTopLevelItem(top)
            rows += 1
            for s in servers:
                verdict = s.get("verdict")
                unsure = verdict == "in" and (not answered or s.get("status") not in (None, "", "ok"))
                mark = "• " if verdict == "always" or unsure else "✓ " if verdict == "in" else "✕ "
                words = mark + mirrors.why_text(s)
                speed = speed_text(s.get("speed")) if verdict != "always" else "—"
                it = QTreeWidgetItem([s.get("host", ""), speed, words])
                it.setToolTip(0, tip_text(s.get("url", "")))
                it.setToolTip(1, speed)
                it.setToolTip(2, tip_text(words))
                color = GREY if verdict == "always" or unsure else GREEN if verdict == "in" else RED
                it.setForeground(2, QBrush(QColor(color)))
                if verdict not in ("in", "always"):
                    it.setForeground(0, QBrush(QColor(RED)))
                it.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
                top.addChild(it)
                rows += 1
            top.setExpanded(True)
        if self.means is not None:
            self.means.hide()
            self.means.deleteLater()
            self.means = None
        if repos:
            text = self._means_text(res)
            if res.get("min_speed") or (manual and mirrors.automatic_minimum(res)):
                text += " " + _("The minimum speed is only for that download too: a server that stays slower for a "
                                "minute is left for the next one, and if every server does, Zypp Desk downloads once "
                                "more without a minimum.")
            self.means = question.box("info", text, _("What it means"))
            self.means_host.addWidget(self.means)
        self.again.setVisible(bool(repos) or not res)
        self._fit_columns()
        # the list as high as its rows (at most 500 px); the window as high as that, never higher than the screen
        h = self.tree.sizeHintForRow(0) if rows else 24
        want = min(max(h, 20) * max(rows, 3) + self.tree.header().sizeHint().height() + 8, 500)
        self.tree.setMinimumHeight(min(want, 7 * max(h, 20)))
        self.tree.setMaximumHeight(want if repos else 0)
        self.layout().activate()
        tall = self.layout().totalHeightForWidth(self.width()) - self.tree.minimumHeight() + (want if repos else 0)
        self.resize(self.width(), min(tall, self._room.height() - 60))

    def _fit_columns(self):
        """A long repository name ("fstrba's Home Project (openSUSE_Tumbleweed)") or server name must not cut the
        last column: the first one takes what is left, at least as wide as the servers' names but never more than
        about half; a longer name ends with "…" (whole in its tooltip)."""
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
        least = min(servers + 2 * self.tree.indentation() + 16, room // 2)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        hdr.resizeSection(0, max(least, min(first, room - self.tree.sizeHintForColumn(1) - last - 24)))

    def _again(self):
        self.again.setEnabled(False)
        self.again.setText(_("Testing…"))
        only = [r["alias"] for r in (self.result or {}).get("repos", []) if r.get("alias")] or None
        run_async(functools.partial(mirrors.test, only, None, _("tested by hand"), False, manual=True),
                  on_done=self._tested)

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
    """Settings › Downloads: test the servers before downloading (on by default), the last test, "Show the last
    test…" and "Test them now…"."""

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
        txt.addWidget(muted(_("Before downloading packages, Zypp Desk tests the servers of the repositories and does "
                              "not use the ones that are much slower than the others or do not have today's files. "
                              "From what they gave, it also sets a minimum speed for that download, so that a server "
                              "that slows down in the middle is left for the next one. It takes a few seconds and a "
                              "few MiB of data: on a phone's data you may want it off."), self))
        txt.addWidget(muted(_("It runs before the downloads of the routine, “Update in parts”, “Update everything "
                              "now”, “Only download the update” and many prepared changes (“Do it now…”). The test "
                              "asks for no password; leaving servers aside asks for the usual one."), self))
        row.addLayout(txt, 1)
        self.switch = Switch(self)
        self.switch.setChecked(bool(ctx.settings.get("test_mirrors", True)))
        self.switch.setToolTip(_("On: the servers are tested before the downloads of Zypp Desk. Off: zypper chooses "
                                 "them as always (servers left aside by an earlier test stay aside until zypper "
                                 "downloads its list again, two hours at the most)."))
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
        self.show_btn = button(_("Show the last test…"), "view-list-details", self._show, parent=last)
        self.show_btn.setToolTip(_("Each server of the last test, its speed and whether the download used it."))
        self.now_btn = button(_("Test them now…"), "view-refresh", self._test_now, parent=last)
        self.now_btn.setToolTip(_("Tests the servers now and shows what it found. It downloads no package, asks for "
                                  "no password and changes nothing."))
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
        when = when_text(res.get("when") or time.time())
        tested, aside = mirrors.counts(res)
        if not res.get("repos"):
            self.last_lbl.setText(_("Last test: {when} · no repository to test").format(when=when))
        else:
            if not aside:
                unused = _("all of them used")
            elif _tested_by_hand(res):
                unused = ngettext("{n} would not be used", "{n} would not be used", aside).format(n=aside)
            else:
                unused = ngettext("{n} was not used", "{n} were not used", aside).format(n=aside)
            self.last_lbl.setText(_("Last test: {when} · {servers}, {unused}").format(
                when=when, servers=ngettext("{n} server", "{n} servers", tested).format(n=tested), unused=unused))
        self.show_btn.setEnabled(True)

    def _show(self):
        show_results(self.window(), mirrors.load(), self.ctx.settings)

    def _test_now(self):
        self.now_btn.setEnabled(False)
        self.now_btn.setText(_("Testing…"))
        run_async(functools.partial(mirrors.test, None, None, _("tested by hand"), False, manual=True),
                  on_done=self._tested)

    def _tested(self, result, err):
        if not shiboken6.isValid(self):
            return
        self.now_btn.setEnabled(True)
        self.now_btn.setText(_("Test them now…"))
        self.refresh()
        if err is None and result is not None:
            show_results(self.window(), result, self.ctx.settings)
