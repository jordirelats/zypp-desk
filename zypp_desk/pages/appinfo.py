# SPDX-License-Identifier: GPL-3.0-or-later
"""Screenshots and ratings on a program's card in Applications (02/12/2026; maquetes captures-v1, approved).

 - AppMedia: under the summary of the card, the rating (stars, the average, how many, "Read the reviews…") and the
   screenshots, one at a time (◀ ▶, where it comes from, its caption). A click shows it big (ShotViewer).
 - ReviewsDialog: the average with a bar for each number of stars, and what people wrote, in your language first.
 - media_card: Settings › Screenshots and ratings (on by default), which says what is asked of whom.

The data and the downloads are in appinfo.py; everything is fetched in threads, and an answer for a program that is
no longer on the card is dropped (a counter, as the other cards do).
"""

import datetime

from PySide6.QtCore import QLocale, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QDialog, QFrame, QHBoxLayout, QLabel, QScrollArea, QToolButton,
                               QVBoxLayout, QWidget)

from .. import appinfo, question
from ..i18n import _, ngettext
from ..tasks import run_async
from ..ui import APP_LINK_COLOR, Card, button, muted

STAR = "#f4b400"
EMPTY_STAR = "rgba(127,140,141,0.45)"
SETTING = "app_media"


def enabled(settings):
    return bool(settings.get(SETTING, True))


def stars_html(avg, size=16):
    full = max(0, min(5, int(round(avg))))
    return (f"<span style='color:{STAR}; font-size:{size}px'>{'★' * full}</span>"
            f"<span style='color:{EMPTY_STAR}; font-size:{size}px'>{'★' * (5 - full)}</span>")


def _small(text="", muted_=True, wrap=True):
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.TextFormat.PlainText)  # captions and reviews come from the network
    lbl.setWordWrap(wrap)
    f = lbl.font()
    f.setPointSizeF(f.pointSizeF() * 0.92)
    lbl.setFont(f)
    if muted_:
        lbl.setStyleSheet("color: palette(placeholder-text);")
    return lbl


def _link(text, slot, tip):
    b = QToolButton()
    b.setText(text)
    b.setAutoRaise(True)
    b.setStyleSheet(f"QToolButton {{ color: {APP_LINK_COLOR}; border: none; padding: 0; }}")
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setToolTip(tip)
    b.clicked.connect(slot)
    return b


def _scaled(path, width, max_height):
    pm = QPixmap(path)
    if pm.isNull():
        return pm
    pm = pm.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
    if pm.height() > max_height:
        pm = pm.scaledToHeight(max_height, Qt.TransformationMode.SmoothTransformation)
    return pm


# ------------------------------------------------------------------ on the card
class RatingRow(QWidget):
    """★★★★☆ 3,7 · 481 ratings, and under it «Read the reviews…»."""

    def __init__(self, on_reviews, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        h = QHBoxLayout()
        h.setSpacing(6)
        self.stars = QLabel(self)
        self.stars.setTextFormat(Qt.TextFormat.RichText)
        h.addWidget(self.stars)
        self.avg = QLabel(self)
        f = self.avg.font()
        f.setBold(True)
        self.avg.setFont(f)
        h.addWidget(self.avg)
        self.count = _small("", wrap=False)
        h.addWidget(self.count)
        h.addStretch(1)
        v.addLayout(h)
        v.addWidget(_link(_("Read the reviews…"), on_reviews,
                          _("Shows what other people wrote about it. Nothing changes.")), 0, Qt.AlignmentFlag.AlignLeft)

    def set_ratings(self, r):
        avg, total = appinfo.average(r)
        self.stars.setText(stars_html(avg))
        self.avg.setText(QLocale().toString(avg, "f", 1))
        self.count.setText("· " + ngettext("{n} rating", "{n} ratings", total).format(n=QLocale().toString(total)))
        self.setToolTip(_("Ratings from ODRS (odrs.gnome.org), the service Discover and GNOME Software use."))


class ShotBox(QWidget):
    """The screenshots: one at a time, the width of the card; ◀ ▶, «1 of 5», where it comes from, its caption. A
    click shows it big."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.shots, self.i, self.gen = [], 0, 0
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self.img = QLabel(self)
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setStyleSheet("QLabel { border: 1px solid rgba(127,140,141,0.35); border-radius: 8px;"
                               " background: palette(window); color: palette(placeholder-text); }")
        self.img.setCursor(Qt.CursorShape.PointingHandCursor)
        self.img.setToolTip(_("Click to see it big."))
        self.img.mousePressEvent = lambda ev: ev.button() == Qt.MouseButton.LeftButton and self.open_big()
        v.addWidget(self.img)
        nav = QHBoxLayout()
        nav.setSpacing(4)
        self.prev = QToolButton(self)
        self.prev.setText("◀")
        self.prev.setToolTip(_("The screenshot before"))
        self.prev.clicked.connect(lambda: self.show_i(self.i - 1))
        self.next = QToolButton(self)
        self.next.setText("▶")
        self.next.setToolTip(_("The next screenshot"))
        self.next.clicked.connect(lambda: self.show_i(self.i + 1))
        self.pos = _small("", wrap=False)
        nav.addWidget(self.prev)
        nav.addWidget(self.pos)
        nav.addWidget(self.next)
        nav.addStretch(1)
        self.where = _small("", wrap=False)
        nav.addWidget(self.where)
        v.addLayout(nav)
        self.caption = _small("")
        v.addWidget(self.caption)

    def width_for_picture(self):
        """As wide as the card's text, never wider: the card (pages/apps.Details, 330 px less its scroll bar) keeps
        18 px of margin on each side. Before the box is laid out its own width means nothing (Qt's default)."""
        card = self.parentWidget()
        while card is not None and card.objectName() != "card":
            card = card.parentWidget()
        # its minimum: the card's width once its scroll bar shows (Breeze's is 21 px), known from the start
        room = ((card.minimumWidth() or card.width()) - 38) if card is not None else 276
        return max(160, min(room, 276))

    def set_shots(self, shots):
        self.shots = shots
        self.show_i(0)

    def show_i(self, i):
        if not self.shots:
            return
        self.i = i % len(self.shots)
        s = self.shots[self.i]
        self.gen += 1
        gen = self.gen
        self.pos.setText(_("{i} of {n}").format(i=self.i + 1, n=len(self.shots)))
        self.prev.setVisible(len(self.shots) > 1)
        self.next.setVisible(len(self.shots) > 1)
        self.where.setText(s["host"])
        self.caption.setText(s["caption"])
        self.caption.setVisible(bool(s["caption"]))
        self.img.setPixmap(QPixmap())
        self.img.setText(_("Loading the screenshot…"))
        self.img.setFixedSize(self.width_for_picture(), 150)
        run_async(appinfo.picture, s["thumb"], on_done=lambda path, err, g=gen: self._loaded(g, path, err))

    def _loaded(self, gen, path, err):
        if gen != self.gen:
            return
        pm = _scaled(path, self.width_for_picture() - 2, 210) if path and not err else QPixmap()
        if pm.isNull():
            self.img.setText(_("This screenshot could not be loaded."))
            return
        self.img.setText("")
        self.img.setPixmap(pm)
        self.img.setFixedSize(self.width_for_picture(), pm.height() + 2)

    def open_big(self):
        if self.shots:
            ShotViewer(self.shots, self.i, self.property("app_name") or "", self.window()).exec()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Left:
            self.show_i(self.i - 1)
        elif ev.key() == Qt.Key.Key_Right:
            self.show_i(self.i + 1)
        else:
            super().keyPressEvent(ev)


class AppMedia(QWidget):
    """The rating and the screenshots of the program on a card. show_for(app) asks for them in threads; an answer
    for a program the card no longer shows is dropped."""

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx, self.app, self.gen = ctx, None, 0
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.rating = RatingRow(self.open_reviews, self)
        self.shots = ShotBox(self)
        v.addWidget(self.rating)
        v.addWidget(self.shots)
        self.rating.hide()
        self.shots.hide()
        self.hide()

    def show_for(self, app):
        self.gen += 1
        gen = self.gen
        self.app = app
        self.rating.hide()
        self.shots.hide()
        self.hide()
        if app is None or app.get("kind") not in appinfo.KINDS or not enabled(self.ctx.settings):
            return
        self.shots.setProperty("app_name", app.get("name") or "")
        run_async(appinfo.ratings, dict(app), on_done=lambda r, e, g=gen: self._ratings(g, r, e))
        run_async(appinfo.shots_for, dict(app), on_done=lambda s, e, g=gen: self._shots(g, s, e))

    def _ratings(self, gen, r, err):
        if gen != self.gen or err is not None or not r or not r.get("total"):
            return
        self.rating.set_ratings(r)
        self.rating.show()
        self.show()

    def _shots(self, gen, shots, err):
        if gen != self.gen or err is not None or not shots:
            return
        self.show()
        self.shots.show()
        self.shots.set_shots(shots)

    def open_reviews(self):
        if self.app is not None:
            ReviewsDialog(self.app, self.window()).exec()


# ------------------------------------------------------------------ a screenshot, big
class ShotViewer(QDialog):
    """One screenshot in its own window, at its own size (the original): Previous, Next (and the arrow keys)."""

    def __init__(self, shots, i, name, parent=None):
        super().__init__(parent)
        self.shots, self.i, self.gen = shots, i, 0
        self.setWindowTitle(_("Screenshots: {name}").format(name=name) if name else _("Screenshots"))
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 14, 16, 12)
        self.img = QLabel(self)
        self.img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img.setMinimumSize(640, 360)
        v.addWidget(self.img, 1)
        self.caption = QLabel(self)
        self.caption.setTextFormat(Qt.TextFormat.PlainText)
        self.caption.setWordWrap(True)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        v.addWidget(self.caption)
        bh = QHBoxLayout()
        self.b_prev = button(_("Previous"), "go-previous", lambda: self.show_i(self.i - 1))
        self.b_prev.setToolTip(_("The screenshot before (←)"))
        self.b_next = button(_("Next"), "go-next", lambda: self.show_i(self.i + 1))
        self.b_next.setToolTip(_("The next screenshot (→)"))
        self.pos = _small("", wrap=False)
        bh.addWidget(self.b_prev)
        bh.addWidget(self.pos)
        bh.addWidget(self.b_next)
        bh.addStretch(1)
        close = button(_("Close"), "window-close", self.accept)
        close.setToolTip(_("Closes this window."))
        close.setDefault(True)
        bh.addWidget(close)
        v.addLayout(bh)
        self.resize(1040, 700)
        self.show_i(i)

    def show_i(self, i):
        self.i = i % len(self.shots)
        s = self.shots[self.i]
        self.gen += 1
        gen = self.gen
        multi = len(self.shots) > 1
        self.b_prev.setVisible(multi)
        self.b_next.setVisible(multi)
        self.pos.setText(_("{i} of {n}").format(i=self.i + 1, n=len(self.shots)) + " · " + s["host"])
        self.caption.setText(s["caption"])
        self.img.setPixmap(QPixmap())
        self.img.setText(_("Loading the screenshot…"))
        run_async(appinfo.picture, s["source"], on_done=lambda path, err, g=gen: self._loaded(g, path, err, s))

    def _loaded(self, gen, path, err, s):
        if gen != self.gen:
            return
        if err is not None and s["source"] != s["thumb"]:  # the original failed: the smaller copy
            run_async(appinfo.picture, s["thumb"],
                      on_done=lambda p, e, g=gen: self._loaded(g, p, e, dict(s, source=s["thumb"])))
            return
        pm = QPixmap(path) if path and err is None else QPixmap()
        if pm.isNull():
            self.img.setText(_("This screenshot could not be loaded."))
            return
        self.img.setText("")
        self._pm = pm
        self._fit()

    def _fit(self):
        pm = getattr(self, "_pm", None)
        if pm is not None and not pm.isNull():
            self.img.setPixmap(pm.scaled(self.img.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                         Qt.TransformationMode.SmoothTransformation)
                               if pm.width() > self.img.width() or pm.height() > self.img.height() else pm)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Left:
            self.show_i(self.i - 1)
        elif ev.key() == Qt.Key.Key_Right:
            self.show_i(self.i + 1)
        else:
            super().keyPressEvent(ev)


# ------------------------------------------------------------------ the reviews
class ReviewsDialog(QDialog):
    """What people say: the average with a bar for each number of stars, and the reviews (your language first;
    with the box, also the others). Only read."""

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self.app, self.gen = app, 0
        name = app.get("name") or app.get("package") or ""
        self.setWindowTitle(_("Reviews: {name}").format(name=name))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 14)
        outer.setSpacing(12)
        head = QHBoxLayout()
        head.setSpacing(14)
        t = QLabel(_("What people say: {name}").format(name=name), self)
        t.setTextFormat(Qt.TextFormat.PlainText)
        f = t.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.35)
        t.setFont(f)
        head.addWidget(t, 1)
        outer.addLayout(head)
        self.summary = question._frame("rsum")
        self.summary_lay = QHBoxLayout(self.summary)
        self.summary_lay.setContentsMargins(14, 10, 14, 10)
        self.summary_lay.setSpacing(18)
        self.summary.hide()
        outer.addWidget(self.summary)
        self.others = QCheckBox(_("Show the reviews in other languages too"), self)
        self.others.setToolTip(_("The reviews in your language come first; with this box, also those in English, "
                                 "where most are."))
        self.others.toggled.connect(lambda _on: self.load())
        outer.addWidget(self.others)
        self.body = QWidget()
        self.body_lay = QVBoxLayout(self.body)
        self.body_lay.setContentsMargins(0, 0, 0, 0)
        self.body_lay.setSpacing(8)
        sc = QScrollArea(self)
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.Shape.NoFrame)
        sc.setWidget(self.body)
        outer.addWidget(sc, 1)
        outer.addWidget(_small(_("The ratings and the reviews come from ODRS (odrs.gnome.org), the service Discover "
                                 "and GNOME Software use. Zypp Desk only reads them.")))
        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        outer.addWidget(line)
        bh = QHBoxLayout()
        bh.addStretch(1)
        close = button(_("Close"), "window-close", self.accept)
        close.setToolTip(_("Closes this window."))
        close.setDefault(True)
        bh.addWidget(close)
        outer.addLayout(bh)
        self.resize(700, 760)
        run_async(appinfo.ratings, dict(app), on_done=self._ratings)
        self.load()

    def _ratings(self, r, err):
        if err is not None or not r or not r.get("total"):
            return
        avg, total = appinfo.average(r)
        left = QVBoxLayout()
        big = QLabel(QLocale().toString(avg, "f", 1))
        bf = big.font()
        bf.setPointSizeF(bf.pointSizeF() * 2.6)
        bf.setBold(True)
        big.setFont(bf)
        left.addWidget(big, 0, Qt.AlignmentFlag.AlignHCenter)
        st = QLabel(stars_html(avg))
        left.addWidget(st, 0, Qt.AlignmentFlag.AlignHCenter)
        left.addWidget(_small(ngettext("{n} rating", "{n} ratings", total).format(n=QLocale().toString(total)),
                              wrap=False), 0, Qt.AlignmentFlag.AlignHCenter)
        self.summary_lay.addLayout(left)
        bars = QVBoxLayout()
        bars.setSpacing(3)
        top = max(r.get(f"star{i}") or 0 for i in range(1, 6)) or 1
        for i in range(5, 0, -1):
            n = r.get(f"star{i}") or 0
            rh = QHBoxLayout()
            rh.addWidget(_small(f"{i} ★", wrap=False))
            bar = QFrame()
            bar.setFixedSize(int(260 * n / top) + 2, 9)
            bar.setStyleSheet(f"background: {STAR}; border-radius: 4px;")
            rh.addWidget(bar)
            rh.addWidget(_small(QLocale().toString(n), wrap=False))
            rh.addStretch(1)
            bars.addLayout(rh)
        self.summary_lay.addLayout(bars, 1)
        self.summary.show()

    def _clear(self):
        while self.body_lay.count():
            w = self.body_lay.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    def load(self):
        self.gen += 1
        gen = self.gen
        self._clear()
        self.body_lay.addWidget(_small(_("Reading the reviews…")))
        run_async(appinfo.reviews, dict(self.app), self.others.isChecked(),
                  on_done=lambda r, e, g=gen: self._reviews(g, r, e))

    def _reviews(self, gen, revs, err):
        if gen != self.gen:
            return
        self._clear()
        if err is not None:
            self.body_lay.addWidget(_small(_("The reviews could not be read: {error}").format(error=err)))
        elif not revs:
            self.body_lay.addWidget(_small(_("Nobody has written a review in your language yet.") if not
                                           self.others.isChecked() else _("Nobody has written a review yet.")))
        for r in revs or []:
            card = question._frame("rcard")
            cv = QVBoxLayout(card)
            cv.setContentsMargins(12, 9, 12, 10)
            cv.setSpacing(3)
            top = QHBoxLayout()
            top.addWidget(QLabel(stars_html(r["rating"], 13)))
            sm = QLabel(r["summary"])
            sm.setTextFormat(Qt.TextFormat.PlainText)
            sm.setWordWrap(True)
            f = sm.font()
            f.setBold(True)
            sm.setFont(f)
            top.addWidget(sm, 1)
            cv.addLayout(top)
            if r["description"]:
                d = QLabel(r["description"])
                d.setTextFormat(Qt.TextFormat.PlainText)
                d.setWordWrap(True)
                d.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                cv.addWidget(d)
            when = QLocale().toString(datetime.datetime.fromtimestamp(r["date"]).date(),
                                      QLocale.FormatType.LongFormat) if r["date"] else ""
            parts = [r["user"] or _("Anonymous")]
            if r["version"]:
                parts.append(_("version {version}").format(version=r["version"]))
            parts += [x for x in (r["distro"], when) if x]
            cv.addWidget(_small(" · ".join(parts)))
            self.body_lay.addWidget(card)
        self.body_lay.addStretch(1)


# ------------------------------------------------------------------ Settings
def media_card(ctx, parent=None):
    """Settings › Screenshots and ratings: on by default; says what is asked of whom."""
    card = Card(_("Screenshots and ratings"), parent)
    cb = QCheckBox(_("Show the screenshots and the ratings of the programs"), card)
    cb.setChecked(enabled(ctx.settings))

    def changed(on):
        ctx.settings[SETTING] = on
        ctx.settings.save()
    cb.toggled.connect(changed)
    card.lay.addWidget(cb)
    card.lay.addWidget(muted(_("When you open the card of a program, Zypp Desk asks the program's web site or Flathub "
                               "for its screenshots, and odrs.gnome.org for its ratings. Those sites see your IP "
                               "address, as when you open a web page; nothing else is sent to them. They are kept in "
                               "the cache, and without the internet the card stays as it was.")))
    card.checkbox = cb
    return card
