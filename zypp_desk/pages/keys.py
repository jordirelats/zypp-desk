# SPDX-License-Identifier: GPL-3.0-or-later
"""Signing keys: every key rpm trusts, grouped by who uses it, with a card to delete the ones nobody needs,
and the dialog to import a new key after looking at it (owner, fingerprint, the files it signs)."""

from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QDateTime, QLocale, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QPushButton, QScrollArea, QStackedWidget,
                               QStyle, QStyledItemDelegate, QVBoxLayout, QWidget)

from .. import backend, host
from .. import keys as keyring
from ..focuskeep import keep
from ..i18n import _, ngettext, pgettext
from ..question import confirm
from ..style import (BLUE, CHOSEN, GREEN, GREY, ORANGE, PURPLE, RED, as_icon, ink, pill_fill, row_hover,
                     row_selected, title_grey)
from ..tasks import run_async
from ..txqueue import Action, repo_info
from ..ui import (Card, PAGE_MARGINS, Page, RoomSplitter, button, error_box, heading, hline, mono, muted, see_through,
                  stop_only_if_it_scrolls)
from .markbar import prepares_line
from .programlist import A11Y_TEXT, over_titles
from .sources_data import origin_color, orphan_keys

AMBER = "#f39c12"
ROW_ROLE = Qt.ItemDataRole.UserRole
MARKS = {"queued": ("new", BLUE), "repos": ("ok", GREEN), "packages": ("warn", AMBER), "vendor": ("ok", BLUE),
         "opensuse": ("ok", GREEN), "source": ("warn", AMBER), "unused": ("bad", RED)}

NOTE_CSS = {  # the sentence about what deleting means: tinted, readable in light and dark themes
    "green": "background: rgba(39, 174, 96, 0.13); border-radius: 8px; padding: 10px 12px;",
    "orange": "background: rgba(246, 116, 0, 0.12); border-radius: 8px; padding: 10px 12px;",
    "grey": "background: rgba(127, 140, 141, 0.13); border-radius: 8px; padding: 10px 12px;",
    "red": "background: rgba(218, 68, 83, 0.12); border-radius: 8px; padding: 10px 12px;",
}


def group_titles(unknown_packages=False):
    return {
        "queued": _("Will be imported"),
        "repos": _("Used by your repositories"),
        "packages": _("Sign packages you have installed"),
        # keys nothing uses yet, but a vendor's package keeps them, or they look like a vendor's next key
        "vendor": _("Probably needed by a vendor"),
        "opensuse": _("Shipped by openSUSE"),
        # the source is there, but disabled, or signed with another key now
        "source": _("Of a source you have, not in use now"),
        # when rpm could not tell which packages each key signed, only the repositories are sure
        "unused": _("Used by no repository") if unknown_packages else _("Used by nobody"),
    }


@lru_cache(maxsize=32)
def shield(mark, color, size=32):
    """A shield with a mark: 'ok' (tick), 'warn' (!), 'bad' (cross) or 'new' (+)."""
    pm = QPixmap(size * 2, size * 2)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.scale(size * 2 / 32, size * 2 / 32)
    path = QPainterPath()
    path.moveTo(16, 2)
    path.lineTo(28, 6)
    path.lineTo(28, 15)
    path.cubicTo(28, 23, 22.5, 28, 16, 31)
    path.cubicTo(9.5, 28, 4, 23, 4, 15)
    path.lineTo(4, 6)
    path.closeSubpath()
    base = QColor(as_icon(color))
    grad = QLinearGradient(0, 2, 0, 31)
    grad.setColorAt(0, base.lighter(118))
    grad.setColorAt(1, base.darker(112))
    p.setPen(QPen(base.darker(125), 1))
    p.setBrush(grad)
    p.drawPath(path)
    pen = QPen(QColor("white"), 2.6)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if mark == "ok":
        p.drawPolyline([QPointF(10.5, 16), QPointF(14.5, 20.5), QPointF(21.5, 11)])
    elif mark == "warn":
        p.drawLine(QPointF(16, 9.5), QPointF(16, 17.5))
        p.drawPoint(QPointF(16, 22.5))
    elif mark == "bad":
        p.drawLine(QPointF(11.5, 11), QPointF(20.5, 20))
        p.drawLine(QPointF(20.5, 11), QPointF(11.5, 20))
    else:
        p.drawLine(QPointF(16, 10), QPointF(16, 22))
        p.drawLine(QPointF(10, 16), QPointF(22, 16))
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def group_icon(group, size=32):
    mark, color = MARKS.get(group, ("ok", GREEN))
    return shield(mark, color, size)


def fmt_date(epoch):
    if not epoch:
        return ""
    loc = QLocale()
    fmt = loc.dateFormat(QLocale.FormatType.ShortFormat)
    if "yyyy" not in fmt:
        fmt = fmt.replace("yy", "yyyy")  # 2021, not 21: keys live for decades
    return loc.toString(QDateTime.fromSecsSinceEpoch(int(epoch)).date(), fmt)


def plain_label(text="", parent=None, wrap=True):
    lbl = QLabel(text, parent)
    lbl.setTextFormat(Qt.TextFormat.PlainText)  # key names and e-mails come from the key: never rich text
    lbl.setWordWrap(wrap)
    return lbl


def key_title(k):
    return k.get("name") or k.get("email") or k.get("keyid") or "?"


# ---------------------------------------------------------------------------------------------- the list

class KeyDelegate(QStyledItemDelegate):
    """A row: shield, name in bold with the key ID below (blue, monospace), pills on the right.
    Group titles are small grey capitals."""

    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def sizeHint(self, option, index):
        row = index.data(ROW_ROLE)
        return QSize(200, 32 if row and row.get("header") else 52)

    def paint(self, p, option, index):
        row = index.data(ROW_ROLE)
        if not row:
            return super().paint(p, option, index)
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(4, 1, -4, -1)
        pal = option.palette
        if row.get("header"):
            f = QFont(option.font)
            f.setPointSizeF(option.font.pointSizeF() * 0.85)
            f.setBold(True)
            f.setCapitalization(QFont.Capitalization.AllUppercase)
            f.setLetterSpacing(QFont.SpacingType.PercentageSpacing, 106)
            p.setFont(f)
            p.setPen(title_grey(pal))
            p.drawText(r.adjusted(8, 0, 0, -4), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignBottom,
                       row["header"])
            p.restore()
            return
        k = row["key"]
        if option.state & QStyle.StateFlag.State_Selected:
            bg = row_selected()
        elif option.state & QStyle.StateFlag.State_MouseOver:
            bg = row_hover()
        else:
            bg = None  # every row the same, as the other lists of cards (no stripes: those are for tables)
        if bg is not None:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(r, 9, 9)
        group_icon(k["group"]).paint(p, QRect(r.left() + 12, r.center().y() - 15, 30, 30))
        tx = r.left() + 56
        # the pills, from the right
        small = QFont(option.font)
        small.setPointSizeF(option.font.pointSizeF() * 0.85)
        sfm = QFontMetrics(small)
        right = r.right() - 10
        room_for_pills = max(80, int(r.width() * 0.5))
        for text, color in self.page.pills(k):
            text = sfm.elidedText(text, Qt.TextElideMode.ElideRight, 190)
            pw = sfm.horizontalAdvance(text) + 18
            if r.right() - 10 - (right - pw) > room_for_pills:
                break
            pr = QRect(right - pw, r.center().y() - 10, pw, 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(pill_fill(color))
            p.drawRoundedRect(pr, 10, 10)
            p.setPen(QColor(ink(color)))
            p.setFont(small)
            p.drawText(pr, Qt.AlignmentFlag.AlignCenter, text)
            right = pr.left() - 6
        room = right - tx - 8
        bold = QFont(option.font)
        bold.setBold(True)
        p.setFont(bold)
        p.setPen(pal.text().color())
        p.drawText(QRect(tx, r.top() + 6, room, 20), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetrics(bold).elidedText(key_title(k), Qt.TextElideMode.ElideRight, room))
        p.setFont(mono())
        p.setPen(QColor(ink(BLUE)))
        p.drawText(QRect(tx, r.top() + 26, room, 18), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   k.get("keyid") or "")
        p.restore()


# ---------------------------------------------------------------------------------------------- the card

class KeyDetails(QWidget):
    """Who the key belongs to, its dates, who uses it, what deleting it means, and the button to do it."""

    def __init__(self, page, parent=None):
        super().__init__(parent)
        self.page = page
        self.key = None
        v = QVBoxLayout(self)
        v.setContentsMargins(6, 4, 6, 4)
        top = QHBoxLayout()
        self.icon = QLabel(self)
        self.icon.setFixedSize(52, 52)
        top.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignTop)
        names = QVBoxLayout()
        names.setSpacing(2)
        self.name = heading("", 1.3, self)
        self.name.setTextFormat(Qt.TextFormat.PlainText)
        self.name.setWordWrap(True)
        self.email = muted("", self)
        self.email.setTextFormat(Qt.TextFormat.PlainText)
        names.addWidget(self.name)
        names.addWidget(self.email)
        top.addLayout(names, 1)
        v.addLayout(top)
        v.addSpacing(6)
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(18)
        self.grid.setVerticalSpacing(7)
        self.grid.setColumnStretch(1, 1)
        self.rows = {}
        for key, label in (("id", _("ID")), ("fpr", _("Fingerprint")), ("created", _("Created")),
                           ("expires", _("Expires")), ("installed", _("Imported")), ("repos", _("Used by")),
                           ("packages", _("Signed"))):
            lbl = muted(label, self)
            val = plain_label("", self)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            n = self.grid.rowCount()
            self.grid.addWidget(lbl, n, 0, Qt.AlignmentFlag.AlignTop)
            self.grid.addWidget(val, n, 1)
            self.rows[key] = (lbl, val)
        self.rows["id"][1].setFont(mono())
        self.rows["id"][1].setStyleSheet(f"color: {BLUE};")
        self.rows["fpr"][1].setFont(mono())
        # two fixed lines of five groups (keys.nice_fpr(…, 2)): wrapped at the card's width, it broke 5 + 4 + 1
        self.rows["fpr"][1].setWordWrap(False)
        v.addLayout(self.grid)
        v.addSpacing(10)
        self.note = plain_label("", self)
        v.addWidget(self.note)
        v.addStretch(1)
        self.cmd = muted("", self)
        self.cmd.setTextFormat(Qt.TextFormat.PlainText)
        self.cmd.setFont(mono())
        self.cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        v.addWidget(self.cmd)
        # Delete only prepares the deletion (the grey line under the buttons says so); Keep takes it out again
        brow = QHBoxLayout()
        self.b_delete = button(_("Delete this key"), "edit-delete", parent=self)
        self.b_delete.clicked.connect(self._delete)
        self.b_keep = button(_("Keep this key"), "edit-undo", self._keep)
        brow.addWidget(self.b_delete)  # as on the package card (B4): their own width, not the whole card
        brow.addWidget(self.b_keep)
        brow.addStretch(1)
        v.addLayout(brow)
        self.prep_line = prepares_line(self)
        v.addWidget(self.prep_line)
        self.show_message(_("Loading…"))

    def show_message(self, text):
        self.key = None
        self.icon.clear()
        self.name.setText(text)
        self.email.setText("")
        for lbl, val in self.rows.values():
            lbl.hide()
            val.hide()
        self.note.hide()
        self.cmd.setText("")
        self.prep_line.hide()
        self.b_delete.hide()
        self.b_keep.hide()

    def _row(self, key, text, color=None):
        lbl, val = self.rows[key]
        lbl.setVisible(bool(text))
        val.setVisible(bool(text))
        val.setText(text or "")
        if key not in ("id", "fpr"):
            val.setStyleSheet(f"color: {color};" if color else "")

    def show_key(self, k):
        self.key = k
        state = self.page.ctx.queue.key_state(k["fpr"]) if k.get("fpr") else None
        self.icon.setPixmap(group_icon(k["group"], 48).pixmap(48, 48))
        self.name.setText(key_title(k))
        self.email.setText(k.get("email") or "")
        self._row("id", k.get("keyid"))
        self._row("fpr", keyring.nice_fpr(k["fpr"], 2) if k.get("fpr") else "")
        if k.get("pending"):
            for key in ("created", "expires", "installed", "repos", "packages"):
                self._row(key, "")
            self._note(_("It will be imported when you press “Do it now…”. Until then, nothing changes."), "green")
            self.cmd.setText(_("rpm --import (key {keyid}, checked)").format(keyid=k.get("keyid", "")))
            self.cmd.show()
            self.prep_line.hide()
            self.b_delete.hide()
            self.b_keep.setText(_("Do not import key {keyid}").format(keyid=k["keyid"]) if k.get("keyid") else
                                _("Do not import this key"))
            self.b_keep.setToolTip(_("Takes its import out of the prepared changes. Nothing else changes."))
            self.b_keep.show()
            return
        self._row("created", fmt_date(k.get("created")))
        if k.get("revoked"):
            self._row("expires", _("revoked by its owner"), RED)
        elif k.get("expired"):
            self._row("expires", _("expired on {date}").format(date=fmt_date(k.get("expires"))), ORANGE)
        else:
            self._row("expires", fmt_date(k["expires"]) if k.get("expires") else _("never"))
        self._row("installed", fmt_date(k.get("installed")) or _("unknown"))
        repos = k.get("repos") or []
        self._row("repos", "\n".join(name if enabled else _("{name} (disabled)").format(name=name)
                                     for _alias, name, enabled in repos) or _("no repository"))
        n = k.get("packages")
        self._row("packages", _("unknown: rpm could not tell") if n is None else
                  ngettext("{n} of the packages you have", "{n} of the packages you have", n).format(n=n) if n else
                  _("none of the packages you have"))
        self._note(*self.page.delete_meaning(k, state))
        self.cmd.setText(k.get("remove_command") or "")
        self.cmd.setVisible(not k.get("shipped"))
        keyid = k.get("keyid") or ""
        if state == "key-remove":
            self.prep_line.hide()
            self.b_delete.hide()
            self.b_keep.setText(_("Keep key {keyid}").format(keyid=keyid) if keyid else _("Keep this key"))
            self.b_keep.setToolTip(_("Takes its deletion out of the prepared changes: the key stays."))
            self.b_keep.show()
        else:
            self.b_keep.hide()
            self.prep_line.show()
            self.b_delete.show()
            ask = k.get("group") == "vendor"  # probably still needed: a question comes first
            self.b_delete.setText((_("Delete key {keyid}…") if ask else _("Delete key {keyid}")).format(keyid=keyid)
                                  if keyid else (_("Delete this key…") if ask else _("Delete this key")))
            self.b_delete.setEnabled(not k.get("shipped") and bool(k.get("fpr")))
            if k.get("shipped"):
                tip = _("openSUSE ships this key: it is never deleted from here.")
            else:
                tip = _("Prepares the deletion of the key “{name}” in the bar at the bottom. Nothing changes until "
                        "you press “Do it now…”.").format(name=key_title(k))
                if ask:
                    tip += " " + _("A vendor probably still needs it: you are asked first.")
                if k.get("remove_command"):
                    tip += "\n" + k["remove_command"]
            self.b_delete.setToolTip(tip)

    def _note(self, text, tone):
        self.note.setText(text)
        self.note.setStyleSheet(NOTE_CSS.get(tone, NOTE_CSS["grey"]))
        self.note.show()

    def _delete(self):
        k = self.key
        if not k:
            return
        if k.get("group") == "vendor" and not confirm(  # probably still needed: only after a clear question
                self, _("This key is probably still needed by a vendor"), _("Delete it anyway"),
                window_title=_("Delete the signing key"), icon_name="security-low|dialog-warning",
                items=[("security-low|object-unlocked|edit-delete",
                        pgettext("change", "Stop trusting the signing key “{name}”").format(name=key_title(k)),
                        _("Key ID {keyid}").format(keyid=k.get("keyid") or "?"))],
                warning=self.page.delete_meaning(k)[0],
                means=_("it is only prepared: nothing changes until you press “Do it now…”."),
                password=False, help_topic="repos", queue=True):
            return
        self.page.queue_delete([k])

    def _keep(self):
        k = self.key
        if not k:
            return
        self.page.ctx.queue.discard("key-import" if k.get("pending") else "key-remove", k["fpr"])


# ---------------------------------------------------------------------------------------------- the page

class KeysPage(Page):
    key = "keys"
    title = _("Signing keys")
    icon_name = "security-high"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.keys = []
        self.busy = False
        self.error = ""
        self._round = 0
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        self.summary = muted(_("Reading the keys…"), self)
        lay.addWidget(self.summary)

        left = Card(None, self)
        left.lay.setContentsMargins(8, 6, 8, 8)
        self.list = QListWidget(self)
        self.list.setAccessibleName(self.title)
        over_titles(self.list)
        self.list.setFrameShape(QFrame.Shape.NoFrame)
        self.list.setItemDelegate(KeyDelegate(self))
        self.list.setMouseTracking(True)
        self.list.setStyleSheet("QListWidget { background: transparent; }")
        self.list.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list.currentItemChanged.connect(lambda cur, _prev: self._show(cur))
        left.lay.addWidget(self.list, 1)

        right = Card(None, self)
        right.lay.setContentsMargins(12, 14, 14, 12)
        # in a low window the card scrolls: squeezed, it hid part of the fingerprint
        self.details = KeyDetails(self)
        self.details_scroll = scroll = QScrollArea(right)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setAccessibleName(_("Signing key"))
        stop_only_if_it_scrolls(scroll)
        scroll.setWidget(self.details)
        see_through(scroll)
        right.lay.addWidget(scroll)

        split = RoomSplitter(Qt.Orientation.Horizontal, self)  # a low window: the list scrolls, not the page
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([640, 430])
        split.setChildrenCollapsible(False)
        lay.addWidget(split, 1)

        # the header buttons live as long as the page (the window takes them away and puts them back); without a
        # parent until then, so they never show up inside the page (never show() or hide() them meanwhile)
        self.b_unused = button("", "edit-delete", self.delete_unused)
        # not green: importing is only prepared (this page changes nothing at once)
        self.b_import = button(_("Import a key…"), "list-add", self.import_key)
        self.b_import.setToolTip(_("Get a key from a web address, a file or its fingerprint, and look at it first. Its "
                                   "import is prepared in the bar at the bottom (rpm --import): nothing changes until "
                                   "you press “Do it now…”."))
        self._update_unused_button()
        ctx.queue.changed.connect(self._queue_changed)
        keep(self, *self.header_actions(), then=lambda: self.list)

    def header_actions(self):
        return [self.b_unused, self.b_import]

    # ------------------------------------------------------------ loading
    def reload(self):
        self._round += 1
        rnd = self._round
        self.busy = True
        self.error = ""
        if not self.keys:
            self.summary.setText(_("Reading the keys…"))
            self.details.show_message(_("Loading…"))
        self._update_unused_button()
        run_async(self._read, on_done=lambda res, err: self._loaded(rnd, res, err))

    @staticmethod
    def _read():
        """The keys, with the ones of a source you have told apart from those of nobody, as Sources counts them."""
        found = keyring.list_keys()
        try:
            nobody = {k["fpr"] for k in orphan_keys(found, backend.repos())}
        except (backend.ZypperError, OSError):  # zypper is busy: as they were
            return found
        for k in found:
            if k["group"] == "unused" and not k.get("shipped") and k.get("fpr") not in nobody:
                k["group"] = "source"
        return found

    def _loaded(self, rnd, res, err):
        if rnd != self._round:
            return  # an older reload answered late
        self.busy = False
        if err:
            self.error = str(err)
            self.summary.setText(_("The keys could not be read: {error}").format(error=self.error))
            if not self.keys:
                self.details.show_message(_("The keys could not be read."))
        else:
            self.keys = res or []
            self._repo_colors()
            n = len(self.keys)
            self.summary.setText(ngettext("You have {n} key. Each one lets you install what it signs.",
                                          "You have {n} keys. Each one lets you install what it signs.", n)
                                 .format(n=n))
        self._fill()

    def _repo_colors(self):
        """The pill of the repository a key is used by takes that repository's colour, the same as on every page
        (sources_data.origin_color: openSUSE's own green, the others purple). Read once, from the .repo files."""
        for k in self.keys:
            repos = k.get("repos") or []
            if repos:
                alias, name, _enabled = repos[0]
                url = repo_info(alias).get("url") or ""
                k["repo_color"] = origin_color("repo", dict(alias=alias, name=name, url=url))

    # ------------------------------------------------------------ what each key means
    def pills(self, k):
        out = []
        state = self.ctx.queue.key_state(k["fpr"]) if k.get("fpr") else None
        if state == "key-remove":
            out.append((_("will be deleted"), RED))
        if k.get("pending") or state == "key-import":
            out.append((_("will be imported"), GREEN))
            return out
        if k.get("revoked"):
            out.append((_("revoked"), RED))
        elif k.get("expired"):
            out.append((_("expired"), ORANGE))
        if k["group"] == "repos":
            repos = k["repos"]
            text = repos[0][0] + (f" +{len(repos) - 1}" if len(repos) > 1 else "")
            # grey when none of its repositories is enabled
            out.append((text, k.get("repo_color", PURPLE) if any(e for _a, _n, e in repos) else GREY))
        elif k["group"] == "packages":
            n = k["packages"]
            out.append((ngettext("{n} package", "{n} packages", n).format(n=n), PURPLE))
        elif k["group"] == "vendor":
            kind, what = k["vendor"]
            out.append((what, GREY) if kind == "package" else (_("next key"), BLUE))
        if k.get("shipped"):
            out.append((_("kept"), GREY))
        return out

    def delete_meaning(self, k, state=None):
        """A plain sentence about what deleting this key means, and its tone."""
        if state == "key-remove":
            return _("It will be deleted when you press “Do it now…”. Until then, nothing changes."), "red"
        if k.get("shipped"):
            return _("openSUSE ships this key with the system, so it stays: Zypp Desk never deletes it. If it "
                     "were deleted, the next update of openSUSE's keys would bring it back."), "grey"
        repos = k.get("repos") or []
        n = k.get("packages")
        if repos:
            names = ", ".join(name for _a, name, _e in repos)
            return ngettext("Deleting it removes no program, but {names} uses it: at its next refresh, zypper will "
                            "refuse that repository, and nothing will be updated from it until you import this key "
                            "again (“Import a key…”).",
                            "Deleting it removes no program, but {names} use it: at their next refresh, zypper will "
                            "refuse those repositories, and nothing will be updated from them until you import this "
                            "key again (“Import a key…”).", len(repos)).format(names=names), "orange"
        if n:
            return ngettext("Deleting it removes no program, but rpm can no longer check the package it signed, "
                            "and a new version signed with this key will be refused until you import it again.",
                            "Deleting it removes no program, but rpm can no longer check the {n} packages it "
                            "signed, and new versions signed with this key will be refused until you import it "
                            "again.", n).format(n=n), "orange"
        vendor = k.get("vendor")
        if vendor and vendor[0] == "package":
            return _("The package {package} keeps this key with its other keys, and imports it again each time it "
                     "is updated. Deleting it removes no program, but it would come back.").format(
                package=vendor[1]), "orange"
        if vendor:
            twin = vendor[1]
            names = ", ".join(name for _a, name, _e in twin.get("repos") or [])
            if names:
                return ngettext("It has the same owner as the key {keyid}, which {names} uses now, and it is newer: "
                                "vendors publish their next key before they switch to it. If you delete it, {names} "
                                "will stop updating when they switch, until you import it again.",
                                "It has the same owner as the key {keyid}, which {names} use now, and it is newer: "
                                "vendors publish their next key before they switch to it. If you delete it, {names} "
                                "will stop updating when they switch, until you import it again.",
                                len(twin["repos"])).format(keyid=twin.get("keyid", ""), names=names), "orange"
            return _("It has the same owner as the key {keyid}, which signed packages you have, and it is newer: "
                     "vendors publish their next key before they switch to it. If you delete it, their next versions "
                     "will be refused until you import it again.").format(keyid=twin.get("keyid", "")), "orange"
        text = _("Deleting it removes no program. If its source needs it again, zypper will ask you for it.") \
            if k["group"] == "source" else _("Deleting it removes no program. If you ever add this repository again, "
                                             "zypper will ask you for it again.")
        if n is None:
            text = _("Zypp Desk could not read which packages this key signed. If one of yours is signed with it, "
                     "rpm can no longer check it after you delete the key.")
            return text, "orange"
        if k.get("expired"):
            text += " " + _("It has expired anyway.")
        return text, "green"

    # ------------------------------------------------------------ the list
    def _pending_imports(self):
        have = {k["fpr"] for k in self.keys}
        out = []
        for a in self.ctx.queue.of("key-import"):
            if a.target in have:
                continue
            out.append({"fpr": a.target, "keyid": a.target[-8:], "name": a.opts.get("name") or "", "email": "",
                        "group": "queued", "pending": True, "repos": [], "packages": 0, "shipped": False})
        return out

    def _fill(self):
        cur = self.list.currentItem()
        cur_fpr = cur.data(ROW_ROLE)["key"].get("fpr") if cur and cur.data(ROW_ROLE) and \
            not cur.data(ROW_ROLE).get("header") else None
        unknown = any(k.get("packages") is None for k in self.keys)
        titles = group_titles(unknown)
        rows = self._pending_imports() + self.keys
        self.list.blockSignals(True)
        self.list.clear()
        select = None
        for group in ("queued", *keyring.GROUPS[:-1], "source", "unused"):
            members = [k for k in rows if k["group"] == group]
            if not members:
                continue
            hdr = QListWidgetItem()
            hdr.setData(ROW_ROLE, {"header": f"{titles[group]} · {len(members)}"})
            hdr.setData(A11Y_TEXT, f"{titles[group]} · {len(members)}")
            hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            self.list.addItem(hdr)
            for k in members:
                it = QListWidgetItem(key_title(k))  # the text is drawn by the delegate; it is there for screen
                it.setData(ROW_ROLE, {"key": k})  # readers and to find a key by typing
                tip = [key_title(k)]
                if k.get("email"):
                    tip.append(k["email"])
                if k.get("fpr"):
                    tip.append(keyring.nice_fpr(k["fpr"]))
                it.setToolTip("\n".join(tip))
                it.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                self.list.addItem(it)
                if select is None or (cur_fpr and k.get("fpr") == cur_fpr):
                    select = it  # the first key, or the one that was selected before
        self.list.blockSignals(False)
        if select is not None:
            self.list.setCurrentItem(select)
            self._show(select)
            if self.list.row(select) <= 1:
                self.list.scrollToTop()  # the group title above the first key stays in sight
        elif not self.busy:
            self.details.show_message(_("No signing keys.") if not self.error else _("The keys could not be read."))
        self._update_unused_button()

    def _show(self, item):
        row = item.data(ROW_ROLE) if item else None
        if row and not row.get("header"):
            self.details.show_key(row["key"])

    def _queue_changed(self):
        self.list.viewport().update()
        if self.keys or self._pending_imports():
            self._fill()

    # ------------------------------------------------------------ actions
    def unused(self):
        """Keys nobody uses that can be deleted (their deletion not prepared already)."""
        return [k for k in self.keys if k["group"] == "unused" and k.get("fpr") and not k.get("shipped")
                and k.get("packages") is not None and self.ctx.queue.key_state(k["fpr"]) != "key-remove"]

    def _update_unused_button(self):
        n = len(self.unused())
        self.b_unused.setText(ngettext("Delete the unused key…", "Delete the {n} unused keys…", n).format(n=n)
                              if n and not self.busy else _("Delete the unused keys…"))
        self.b_unused.setEnabled(n > 0 and not self.busy)
        self.b_unused.setToolTip(
            _("Keys no repository uses and that signed none of your packages. Asks first; their deletion is prepared "
              "in the bar at the bottom (rpmkeys --delete, one for each key).") if n else
            _("Reading the keys…") if self.busy else
            _("No unused key is left to delete."))

    def queue_delete(self, keys):
        with self.ctx.queue.batch():
            for k in keys:
                if k.get("fpr") and not k.get("shipped"):
                    self.ctx.queue.add(Action("key-remove", k["fpr"], name=key_title(k), keyid=k.get("keyid", ""),
                                              nvr=k.get("nvr", "")))

    def delete_unused(self):
        keys = self.unused()
        if not keys:
            return
        lines = [f"{k['keyid']}  {key_title(k)}" + (" — " + _("expired") if k.get("expired") else "") for k in keys]
        # it is only prepared: not green, and its words say so
        yes = ngettext("Prepare the deletion of the unused key", "Prepare the deletion of the {n} unused keys",
                       len(keys)).format(n=len(keys))
        tip = ngettext("Prepares the deletion of the key in the bar at the bottom (rpmkeys --delete).",
                       "Prepares the deletion of the {n} keys in the bar at the bottom (rpmkeys --delete, one for each "
                       "key).", len(keys)).format(n=len(keys))
        tip += " " + _("Nothing changes until you press “Do it now…”.")
        if confirm(
                self, ngettext("Delete {n} key that no repository uses and that signed none of your packages?",
                               "Delete these {n} keys that no repository uses and that signed none of your packages?",
                               len(keys)).format(n=len(keys)),
                yes, buttons=[("no", _("Not yet"), False), ("yes", yes, True, tip)],
                window_title=_("Delete the unused keys"), icon_name="edit-delete",
                items=[("security-low|object-unlocked|edit-delete",
                        ngettext("Stop trusting {n} signing key", "Stop trusting {n} signing keys", len(keys)).format(
                            n=len(keys)), ngettext("No repository uses it, and it signed none of your packages.",
                                                   "No repository uses them, and they signed none of your packages.",
                                                   len(keys)),
                        lines)],
                means=ngettext("no program is removed. It is only prepared: nothing changes until you press “Do it "
                               "now…”.",
                               "no program is removed. They are only prepared: nothing changes until you press “Do it "
                               "now…”.", len(keys)),
                password=False, help_topic="repos", queue=True):
            self.queue_delete(keys)

    def import_key(self):
        open_import_dialog(self.ctx, self)


# ---------------------------------------------------------------------------------------------- import dialog

SEG_CSS = f"""
QPushButton[seg="true"] {{ border: 1px solid rgba(127, 140, 141, 0.45); border-radius: 0px; padding: 6px 14px;
  background: palette(base); }}
QPushButton[seg="true"]:hover {{ background: rgba(39, 174, 96, 0.10); }}
QPushButton[seg="true"]:checked {{ background: {CHOSEN}; color: palette(highlighted-text); border-color: {CHOSEN}; }}
QPushButton[seg="true"]:focus {{ border: 2px solid palette(highlight); padding: 5px 13px; }}
QPushButton[seg="true"]:checked:focus {{ border-color: palette(text); }}
QPushButton[segpos="first"] {{ border-top-left-radius: 7px; border-bottom-left-radius: 7px; }}
QPushButton[segpos="last"] {{ border-top-right-radius: 7px; border-bottom-right-radius: 7px; }}
"""


class _WayButton(QPushButton):
    """One of the ways to get the key. An arrow goes to the next one and presses it, as Qt does with buttons that
    exclude each other: by_arrow tells it from a click or Space."""
    by_arrow = False

    def keyPressEvent(self, ev):
        _WayButton.by_arrow = ev.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down)
        try:
            super().keyPressEvent(ev)
        finally:
            _WayButton.by_arrow = False


class ImportKeyDialog(QDialog):
    """Get a key (from a web address, a file or its fingerprint), look at it, and prepare its import.

    url / fingerprint: start fetching at once. hint: who publishes the key (for example a company's name), shown in the
    label of the field where the fingerprint published by the vendor can be pasted to compare.
    """

    MODES = ("url", "file", "fpr")

    def __init__(self, ctx, parent=None, url="", fingerprint="", hint="", for_repo=""):
        super().__init__(parent)
        self.ctx = ctx
        self.for_repo = for_repo  # the alias of the repository that needs this key (the queue review shows it)
        self.data = None
        self.found = None
        self._round = 0
        self._closed = False
        self.setWindowTitle(_("Import a signing key"))
        self.setMinimumWidth(680)
        self.setStyleSheet(SEG_CSS)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 16, 20, 16)
        lay.setSpacing(10)
        lay.addWidget(heading(_("Import a signing key"), 1.3, self))

        seg = QHBoxLayout()
        seg.setSpacing(0)
        self.seg = QButtonGroup(self)
        self.seg.setExclusive(True)
        for i, (mode, text, tip) in enumerate((
                ("url", _("From a web address"), _("Download the key from a web address (https).")),
                ("file", _("From a file"), _("Read the key from a file on this computer.")),
                ("fpr", _("By its fingerprint"), _("Look the key up on keys.openpgp.org by its fingerprint.")))):
            b = _WayButton(text, self)  # a switch between the three ways, not an action
            b.setToolTip(tip)
            b.setCheckable(True)
            b.setProperty("seg", True)
            b.setProperty("segpos", "first" if i == 0 else "last" if i == 2 else "middle")
            b.setAutoDefault(False)
            self.seg.addButton(b, i)
            seg.addWidget(b)
        seg.addStretch(1)
        lay.addLayout(seg)

        self.inputs = QStackedWidget(self)
        self.url = QLineEdit(url, self)
        self.url.setAccessibleName(_("From a web address"))
        self.url.setPlaceholderText("https://…")
        self.url.returnPressed.connect(self.fetch)
        self.file = QLineEdit(self)
        self.file.setAccessibleName(_("From a file"))
        self.file.setReadOnly(True)
        self.file.setPlaceholderText(_("Choose the key file (.asc, .key, .gpg, .pub)"))
        self.fpr_in = QLineEdit(fingerprint, self)
        self.fpr_in.setAccessibleName(_("By its fingerprint"))
        self.fpr_in.setPlaceholderText(_("40 hexadecimal digits, spaces allowed"))
        self.fpr_in.returnPressed.connect(self.fetch)
        for edit, text, slot, tip in (
                (self.url, _("Download the key"), self.fetch,
                 _("Download the key from this address and show what it is. Nothing is imported yet.")),
                (self.file, _("Choose a file…"), self.choose_file,
                 _("Choose the key file and show what it is. Nothing is imported yet.")),
                (self.fpr_in, _("Look up the key"), self.fetch,
                 _("Ask keys.openpgp.org for the key with this fingerprint and show what it is. Only the fingerprint "
                   "is sent; nothing is imported yet."))):
            w = QWidget(self)
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 0, 0, 0)
            h.addWidget(edit, 1)
            b = button(text, None, slot)
            b.setToolTip(tip)
            b.setAutoDefault(False)
            h.addWidget(b)
            self.inputs.addWidget(w)
        self.seg.idClicked.connect(self._mode_changed)
        lay.addWidget(self.inputs)
        self.fpr_note = muted(_("It is looked up on keys.openpgp.org, a public key server. Only the key with exactly "
                                "this fingerprint is accepted."), self)
        self.fpr_note.hide()
        lay.addWidget(self.fpr_note)

        self.status = plain_label("", self)
        self.status.hide()
        lay.addWidget(self.status)

        # what the key is
        self.card = Card(None, self)
        self.card.lay.setContentsMargins(16, 14, 16, 14)
        top = QHBoxLayout()
        self.k_icon = QLabel(self)
        self.k_icon.setFixedSize(40, 40)
        top.addWidget(self.k_icon, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(2)
        self.k_name = plain_label("", self)
        f = self.k_name.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.12)
        self.k_name.setFont(f)
        self.k_email = muted("", self)
        self.k_email.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self.k_name)
        body.addWidget(self.k_email)
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(1, 1)
        self.k_rows = {}
        for key, label in (("fpr", _("Fingerprint")), ("created", _("Created")), ("expires", _("Expires")),
                           ("signs", _("Signs"))):
            lbl = muted(label, self)
            val = plain_label("", self)
            val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            n = grid.rowCount()
            grid.addWidget(lbl, n, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(val, n, 1)
            self.k_rows[key] = (lbl, val)
        self.k_rows["fpr"][1].setFont(mono())
        body.addSpacing(6)
        body.addLayout(grid)
        self.k_have = plain_label("", self)
        self.k_have.hide()
        body.addWidget(self.k_have)
        top.addLayout(body, 1)
        self.card.lay.addLayout(top)
        self.card.hide()
        lay.addWidget(self.card)

        # compare with what the vendor publishes
        who = hint.strip()
        self.cmp_lbl = plain_label(_("Fingerprint published by {who} (optional, to compare):").format(who=who) if who
                                   else _("Fingerprint the vendor publishes (optional, to compare):"), self)
        lay.addWidget(self.cmp_lbl)
        ch = QHBoxLayout()
        self.cmp = QLineEdit(self)
        self.cmp.setAccessibleName(self.cmp_lbl.text())
        self.cmp.setFont(mono())
        self.cmp.setPlaceholderText(_("Paste it from the vendor's web site"))
        self.cmp.textChanged.connect(self._compare)
        self.cmp_mark = QLabel(self)
        self.cmp_mark.setMinimumWidth(130)
        ch.addWidget(self.cmp, 1)
        ch.addWidget(self.cmp_mark)
        lay.addLayout(ch)

        warn = plain_label(_("A key lets rpm install as root anything signed with it. Import only keys of sites "
                             "you trust."), self)
        warn.setStyleSheet(NOTE_CSS["orange"])
        lay.addWidget(warn)
        lay.addWidget(hline())

        foot = QHBoxLayout()
        self.cmd = muted("", self, wrap=False)
        self.cmd.setTextFormat(Qt.TextFormat.PlainText)
        self.cmd.setFont(mono())
        foot.addWidget(self.cmd, 1)
        cancel = button(_("Cancel"), None, self.reject)
        cancel.setToolTip(_("Close this window without importing anything."))
        cancel.setAutoDefault(False)
        # it is only prepared: not green (the green button is the one that changes the system now)
        self.b_add = button(_("Prepare the import of the key"), "list-add", self.add_to_queue)
        self.b_add.setAutoDefault(False)
        foot.addWidget(cancel)
        foot.addWidget(self.b_add)
        lay.addLayout(foot)

        start = "fpr" if fingerprint and not url else "url"
        self.seg.button(self.MODES.index(start)).setChecked(True)
        self.inputs.setCurrentIndex(self.MODES.index(start))
        self.fpr_note.setVisible(start == "fpr")
        if fingerprint:
            self.cmp.setText(fingerprint)
        self._update_footer()
        if url or fingerprint:
            QTimer.singleShot(0, self.fetch)

    # ------------------------------------------------------------ getting the key
    def mode(self):
        return self.MODES[self.inputs.currentIndex()]

    def _mode_changed(self, i):
        self.inputs.setCurrentIndex(i)
        self.fpr_note.setVisible(self.MODES[i] == "fpr")
        # (passing over it with the arrows opens nothing: Space, a click or "Choose a file…" do)
        if self.MODES[i] == "file" and not self.file.text() and not _WayButton.by_arrow:
            QTimer.singleShot(0, self.choose_file)

    def _set_status(self, text, color=None):
        self.status.setText(text)
        self.status.setStyleSheet(f"color: {color};" if color else "color: palette(placeholder-text);")
        self.status.setVisible(bool(text))
        if self.isVisible():
            QTimer.singleShot(0, self, self._grow)

    def _clear(self):
        self.data = None
        self.found = None
        self.card.hide()
        self._update_footer()

    def choose_file(self):
        path, _f = QFileDialog.getOpenFileName(self, _("Choose the public key file"), self.file.text() or "",
                                               _("Keys (*.asc *.key *.pub *.gpg);;All files (*)"))
        if not path:
            return
        self.file.setText(path)
        try:
            with open(path, "rb") as f:
                data = f.read(keyring.MAX_KEY + 1)
        except OSError as e:
            self._clear()
            self._set_status(str(e), RED)
            return
        if len(data) > keyring.MAX_KEY:
            self._clear()
            self._set_status(_("The file is bigger than 1 MiB: it is not a signing key."), RED)
            return
        self._start("file", data)

    def fetch(self):
        mode = self.mode()
        if mode == "url":
            value = self.url.text().strip()
            if not value:
                return
        elif mode == "fpr":
            value = self.fpr_in.text().strip()
            if not keyring.normalize_fpr(value):
                self._clear()
                self._set_status(_("A fingerprint has 40 hexadecimal digits (0-9, A-F)."), RED)
                return
            self.cmp.setText(value)  # the key that comes back must be exactly this one
        else:
            self.choose_file()
            return
        self._start(mode, value)

    def _start(self, mode, value):
        self._round += 1
        rnd = self._round
        self._clear()
        self._set_status(_("Downloading…") if mode == "url" else _("Looking it up on keys.openpgp.org…")
                         if mode == "fpr" else _("Reading the file…"))
        run_async(self._job, mode, value, self.ctx.settings,
                  on_done=lambda res, err: self._done(rnd, res, err))

    @staticmethod
    def _job(mode, value, settings):
        """In a thread: get the bytes, read the key, and look at what it means here."""
        if mode == "url":
            data = keyring.fetch_url(value)
        elif mode == "fpr":
            data = keyring.fetch_fingerprint(value)
        else:
            data = value
        found = keyring.inspect_key(data)
        res = {"data": data, "keys": found}
        if len(found) != 1:
            return res
        k = found[0]
        if mode == "fpr" and k["fpr"] != keyring.normalize_fpr(value):
            raise ValueError(_("The key server sent a different key: it was not used."))
        # what is shown and compared is the copy that goes to the queue (gpg's own copy of that key, and only it)
        res["data"] = keyring.armored(data, k["fpr"])
        res["keys"] = found = keyring.inspect_key(res["data"])
        if len(found) != 1 or found[0]["fpr"] != k["fpr"]:
            raise ValueError(_("The key could not be read."))
        k = found[0]
        res["installed"] = keyring.installed_keys().get(k["fpr"])
        try:
            # the files of the programs from the web are this computer's: not counted for another one (host.py)
            res["files"] = [] if host.is_remote() else \
                keyring.local_files_signed_by(k["ids"] | k["fprs"], keyring.web_folders(settings))
        except OSError:
            res["files"] = []
        return res

    def _done(self, rnd, res, err):
        if self._closed or rnd != self._round:
            return
        if err:
            self._set_status(str(err), RED)
            return
        found = res["keys"]
        if not found:
            self._set_status(_("There is no signing key in it."), RED)
            return
        if len(found) > 1:
            self._set_status(ngettext("It holds {n} keys: import them one at a time, so that you can check each "
                                      "fingerprint.", "It holds {n} keys: import them one at a time, so that you can "
                                      "check each fingerprint.", len(found)).format(n=len(found)), RED)
            return
        self._set_status("")
        self.data = res["data"]
        self.found = dict(found[0], installed_key=res.get("installed"), files=res.get("files") or [])
        self._show_found()

    def _show_found(self):
        k = self.found
        have = k.get("installed_key")
        self.k_icon.setPixmap(shield("bad" if k["expired"] or k["revoked"] else "ok",
                                     RED if k["expired"] or k["revoked"] else GREEN, 40).pixmap(40, 40))
        self.k_name.setText(k["name"] or _("(no name in the key)"))
        self.k_email.setText(k["email"])
        self.k_email.setVisible(bool(k["email"]))
        self.k_rows["fpr"][1].setText(keyring.nice_fpr(k["fpr"]))
        self.k_rows["created"][1].setText(fmt_date(k["created"]))
        exp = self.k_rows["expires"][1]
        if k["revoked"]:
            exp.setText(_("revoked by its owner"))
            exp.setStyleSheet(f"color: {RED};")
        elif k["expired"]:
            exp.setText(_("expired on {date}").format(date=fmt_date(k["expires"])))
            exp.setStyleSheet(f"color: {ORANGE};")
        else:
            exp.setText(fmt_date(k["expires"]) if k["expires"] else _("never"))
            exp.setStyleSheet("")
        files = [Path(f).name for f in k["files"]]
        sign_lbl, sign = self.k_rows["signs"]
        if files:
            # one file a line: file names have no spaces, a list of them would not wrap
            lines = ["✓ " + _("{file}, in your folder").format(file=f) for f in files[:3]]
            if len(files) > 3:
                lines.append(_("… and {n} more").format(n=len(files) - 3))
            sign.setText("\n".join(lines))
            sign.setStyleSheet(f"color: {GREEN};")
        sign_lbl.setVisible(bool(files))
        sign.setVisible(bool(files))
        if have:
            longer = (k["expires"] is None and have.get("expires")) or \
                (k["expires"] and have.get("expires") and k["expires"] > have["expires"])
            self.k_have.setText(_("You already have it. This copy is valid for longer: importing it updates it.")
                                if longer else _("You already have it."))
            self.k_have.setStyleSheet(f"color: {GREEN}; font-weight: 600;")
            self.k_have.show()
            k["update"] = bool(longer)
        else:
            self.k_have.hide()
        self.card.show()
        self._compare()
        QTimer.singleShot(0, self._grow)

    def _grow(self):
        """Make room for the key card (word-wrapped labels do not ask the dialog to grow by themselves)."""
        lay = self.layout()
        lay.activate()
        need = lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
        if need > self.height():
            self.resize(self.width(), need)

    # ------------------------------------------------------------ compare and add
    def _compare(self, *_a):
        text = self.cmp.text().strip()
        if not text or not self.found:
            self.cmp_mark.setText("")
        elif keyring.normalize_fpr(text) == self.found["fpr"]:
            self.cmp_mark.setText("✓ " + _("matches"))
            self.cmp_mark.setStyleSheet(f"color: {GREEN}; font-weight: 600;")
        else:
            self.cmp_mark.setText("✗ " + _("does not match"))
            self.cmp_mark.setStyleSheet(f"color: {RED}; font-weight: 600;")
        self._update_footer()

    def _compared(self):
        """True: the pasted fingerprint matches; False: it does not; None: nothing pasted."""
        text = self.cmp.text().strip()
        if not text or not self.found:
            return None
        return keyring.normalize_fpr(text) == self.found["fpr"]

    def _update_footer(self):
        k = self.found
        cmp = self._compared()
        if not k:
            self.cmd.setText("rpm --import")
            self.b_add.setText(_("Prepare the import of the key"))
            self.b_add.setEnabled(False)
            self.b_add.setToolTip(_("Get the key first: download it, choose its file or look it up."))
            return
        self.b_add.setText(_("Prepare the import of key {keyid}").format(keyid=k["fpr"][-8:]))
        self.cmd.setText(_("rpm --import (key {keyid}, checked)").format(keyid=k["fpr"][-8:]) if cmp else
                         _("rpm --import (key {keyid})").format(keyid=k["fpr"][-8:]))
        self.cmd.setToolTip(_("Before importing it, Zypp Desk checks as root that the file still holds exactly the "
                              "key with the fingerprint {fpr}.").format(fpr=keyring.nice_fpr(k["fpr"])))
        reason = ""
        if cmp is False:
            reason = _("The fingerprint you pasted does not match this key.")
        elif k.get("installed_key") and not k.get("update"):
            reason = _("You already have it.")
        elif k["revoked"]:
            reason = _("Its owner revoked this key: it must not be used.")
        self.b_add.setEnabled(not reason)
        self.b_add.setToolTip(reason or (_("Prepares the import of this key in the bar at the bottom. Nothing changes "
                                           "until you press “Do it now…”.") + "\n" + self.cmd.text()))

    def add_to_queue(self):
        k = self.found
        if not k or not self.data or not self.b_add.isEnabled():
            return
        try:
            path = keyring.save_for_import(self.data, k["fpr"])
        except (OSError, ValueError) as e:
            error_box(self, self.windowTitle(), str(e))
            return
        link = {"for_repo": self.for_repo} if self.for_repo else {}
        self.ctx.queue.add(Action("key-import", k["fpr"], path=path, name=k["name"] or k["email"] or k["fpr"][-8:],
                                  **link))
        self.accept()

    def done(self, r):
        self._closed = True  # answers that arrive later are dropped
        super().done(r)


def open_import_dialog(ctx, parent=None, **kw):
    """Open the import dialog (url=, fingerprint=, hint=, for_repo=); True when a key's import was prepared."""
    d = ImportKeyDialog(ctx, parent, **kw)
    try:
        return d.exec() == QDialog.DialogCode.Accepted
    finally:
        d.deleteLater()
