# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""“Compare…”: your configuration files and the new ones an update left beside them (newconf.py), one at a time. It only
shows them: nothing changes."""

import html

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QListWidget, QPushButton, QTextBrowser, QVBoxLayout

from .. import newconf, question
from ..i18n import _, ngettext
from ..style import GREEN, GREY, ORANGE
from ..ui import icon, tip_text


class CompareDialog(QDialog):
    def __init__(self, items, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("Compare configuration files"))
        self.items = items
        v = QVBoxLayout(self)
        v.setContentsMargins(22, 18, 22, 16)
        v.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(12)
        pic = QLabel(self)
        pic.setPixmap(icon("document-edit").pixmap(48, 48))
        head.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        tv = QVBoxLayout()
        title = question.label(ngettext("{n} configuration file waits for you to look at it",
                                        "{n} configuration files wait for you to look at them", len(items)).format(
                                            n=len(items)), bold=True)
        f = title.font()
        f.setPointSizeF(f.pointSizeF() * 1.35)
        title.setFont(f)
        tv.addWidget(title)
        tv.addWidget(question.label(
            _("You had changed these files, so the update kept yours, which are the ones in use, and left the new ones "
              "beside them. If the new one has something you need, copy it into yours with an editor. This window only "
              "shows them."), muted=True))
        head.addLayout(tv, 1)
        v.addLayout(head)
        self.list = QListWidget(self)
        self.list.setAccessibleName(_("Configuration files"))
        for it in items:
            self.list.addItem(it["path"])
            self.list.item(self.list.count() - 1).setToolTip(tip_text(it["new"]))
        rows = min(len(items), 5)
        self.list.setFixedHeight(rows * max(22, self.list.sizeHintForRow(0)) + 8)
        self.list.setVisible(len(items) > 1)
        v.addWidget(self.list)
        self.key = question.label("")
        v.addWidget(self.key)
        self.view = QTextBrowser(self)
        self.view.setOpenLinks(False)
        self.view.setAccessibleName(_("What differs"))
        v.addWidget(self.view, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton(_("Close"), self)
        close.setDefault(True)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        v.addLayout(row)
        room = ((parent.screen() if parent is not None else None) or self.screen()).availableGeometry()
        self.resize(min(820, room.width() - 40), min(600, room.height() - 60))
        self.list.currentRowChanged.connect(self._show)
        self.list.setCurrentRow(0)

    def _show(self, n):
        if not 0 <= n < len(self.items):
            return
        it, e = self.items[n], html.escape
        lines = newconf.compare(it) if it["state"] == "differs" else None
        self.key.setTextFormat(Qt.TextFormat.RichText)
        self.key.setText(f"<b>{e(it['path'])}</b>" + ("" if lines is None else
                         f" &nbsp; <span style='color:{ORANGE}'>− {e(_('only in yours'))}</span> &nbsp; "
                         f"<span style='color:{GREEN}'>+ {e(_('only in the new one'))}</span>"))
        if lines is None:
            why = {"big": _("It is too long to compare here. In a terminal:"),
                   "binary": _("It is not a text file, so there are no lines to compare."),
                   }.get(it["state"], _("Only the administrator can read it. To compare them, in a terminal:"))
            cmd = "" if it["state"] == "binary" else f"<pre>{e(newconf.command(it))}</pre>"
            self.view.setHtml(f"<p>{e(why)}</p>{cmd}")
            return
        family = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        out = []
        for kind, text in lines:
            sign, colour = {"yours": ("−", ORANGE), "new": ("+", GREEN), "gap": ("⋯", GREY)}.get(kind, (" ", ""))
            style = f" style='color:{colour}'" if colour else ""
            out.append(f"<span{style}>{sign} {e(text)}</span>")
        self.view.setHtml(f"<pre style=\"font-family:'{family}'; white-space:pre-wrap\">" + "\n".join(out) + "</pre>")


def show(page, items):
    dlg = CompareDialog(items, page.window())
    dlg.exec()
    dlg.deleteLater()
