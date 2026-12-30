# SPDX-License-Identifier: GPL-3.0-or-later
"""The band "The new Tumbleweed" under the routine on Updates, and its two windows (maquetes falten-v1-B, C and D).

TumbleweedBand: only on Tumbleweed, and only when there is a newer version than yours. It says which one and how old
it is, what it brings (the most important packages first, in words: "the kernel 7.3.6") and how it goes: a dot,
green when Bugzilla has no serious new bug of Tumbleweed since it came out, orange when it has some (Major), red when
some are critical (Critical or Blocker). "What it brings…" lists every package that changes; "New bugs…" lists the
bugs, the serious first, each one opening in Bugzilla. Everything is read in threads (twnews.py); without the network
the band says what it knows, and with nothing new it is not there. Nothing here changes the computer.
"""

import shiboken6
from PySide6.QtCore import Signal, QDate, QEvent, QLocale, QObject, Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import question, twnews
from ..i18n import _, ngettext
from ..style import GREEN, ORANGE, RED
from ..tasks import run_async
from ..ui import open_web  # noqa: I001
from ..ui import FlowLayout, button, icon, tip_text

GREY = question.GREY
DOT_COLORS = {"green": GREEN, "orange": ORANGE, "red": RED}
ITEMS_SHOWN = 8  # bugs shown one by one in "New bugs…"; the rest under "Show them"
SUMMARY_SHOWN = 120  # a longer title of a bug is cut there (the whole one is in its explanation)
BAND_NAMES = 4  # important packages named in the band
KIND_ICONS = {"changed": "system-software-update", "added": "list-add", "removed": "list-remove"}


def _n(n):
    return QLocale().toString(int(n))


def CLOSE_TIP():
    return _("Closes this window. Nothing changes.")


def _join(parts):
    """'a', 'a and b', 'a, b and c'."""
    if len(parts) > 1:
        return _("{list} and {last}").format(list=", ".join(parts[:-1]), last=parts[-1])
    return "".join(parts)


# ------------------------------------------------------------------ texts
def title_text(info, today=None):
    """'The new Tumbleweed: 20261130, from 2 days ago'."""
    new = info["new"]
    days = twnews.days_old(new, today)
    if days == 0:
        return _("The new Tumbleweed: {version}, from today").format(version=new)
    if days == 1:
        return _("The new Tumbleweed: {version}, from yesterday").format(version=new)
    return ngettext("The new Tumbleweed: {version}, from {n} day ago",
                    "The new Tumbleweed: {version}, from {n} days ago", days).format(version=new, n=_n(days))


def title_tip(info):
    if info.get("source") == "web":
        return _("Yours is {mine}. {new} is the newest Tumbleweed published on download.opensuse.org; your "
                 "repositories cannot tell yet which one they will give you (refresh them).").format(
            mine=info["mine"], new=info["new"])
    return _("Yours is {mine}. {new} is the one your repositories will give you with the next update of the whole "
             "system (zypper dup).").format(mine=info["mine"], new=info["new"])


def brings_text(r):
    """'Brings the kernel 7.3.6, Qt 6.12.1, Firefox 161.0 and 27 more packages.'"""
    rows = r["rows"]
    if not rows:
        if r.get("missing"):
            return _("openSUSE has not published its list of changes yet.")
        return _("Its list of changes names no package.")
    names = [twnews.friendly(x["key"], x["new"]) for x in rows if x.get("important")][:BAND_NAMES]
    if not names:
        names = [x["name"] for x in rows[:3]]
    rest = len(rows) - len(names)
    if rest:
        what = ngettext("{list} and {n} more package", "{list} and {n} more packages", rest).format(
            list=", ".join(names), n=_n(rest))
    else:
        what = _join(names)
    return _("Brings {what}.").format(what=what)


def how_text(b):
    """'none serious', '2 of them serious', '1 of them critical and 3 serious'."""
    parts = []
    if b["critical"]:
        parts.append(ngettext("{n} of them critical", "{n} of them critical", b["critical"]).format(
            n=_n(b["critical"])))
    if b["serious"]:
        parts.append(ngettext("{n} of them serious", "{n} of them serious", b["serious"]).format(
            n=_n(b["serious"])))
    return _join(parts) if parts else _("none serious")


def bugs_text(b):
    """The line next to the dot: 'Since it came out, 16 new Tumbleweed bugs in Bugzilla; none serious.'"""
    n = len(b["bugs"])
    if not n:
        return _("Since it came out, no new Tumbleweed bugs in Bugzilla.")
    if b.get("more"):
        count = ngettext("Since it came out, more than {n} new Tumbleweed bug in Bugzilla",
                         "Since it came out, more than {n} new Tumbleweed bugs in Bugzilla", n).format(n=_n(n))
    else:
        count = ngettext("Since it came out, {n} new Tumbleweed bug in Bugzilla",
                         "Since it came out, {n} new Tumbleweed bugs in Bugzilla", n).format(n=_n(n))
    return _("{bugs}; {how}.").format(bugs=count, how=how_text(b))


def CAUTION():
    return _("A reported bug does not mean it will happen to you: many are about particular hardware or programs.")


def bugs_lead(b):
    n = len(b["bugs"])
    version = b["version"]
    if not n:
        first = _("Nothing reported in Bugzilla since {version} came out.").format(version=version)
    else:
        count = _("more than {n}").format(n=_n(n)) if b.get("more") else _n(n)
        first = _("Reported in Bugzilla since {version} came out: {count}, {how}.").format(
            version=version, count=count, how=how_text(b))
    return first + " " + CAUTION()


def change_text(x):
    """'7.3.5 → 7.3.6'; 'new package, 1.0'; 'removed'; 'same version, with changes'."""
    if x["kind"] == "removed":
        return _("removed")
    if x["kind"] == "added":
        return _("new package, {version}").format(version=x["new"]) if x["new"] else _("new package")
    if x["old"] and x["new"]:
        return f"{x['old']} → {x['new']}"
    if x["new"]:
        return f"→ {x['new']}"
    return _("same version, with changes")


def rest_summary(rest, limit=3):
    """A few names of the rest, the families of packages that change together first: 'Qt 6.12.1, btrfsmaintenance,
    gnome-remote-desktop…'."""
    fams = {}
    for r in rest:
        if "-" in r["name"]:
            fams.setdefault(r["name"].split("-", 1)[0], []).append(r)
    parts, used = [], set()
    for prefix in sorted((p for p, rs in fams.items() if len(rs) >= 3), key=lambda p: (-len(fams[p]), p)):
        rs = fams[prefix]
        versions = {x["new"] for x in rs}
        key = twnews.FAMILIES.get(prefix)
        if key and len(versions) == 1 and "" not in versions:
            parts.append(twnews.friendly(key, versions.pop()))
        else:
            parts.append(f"{prefix}-… ({_n(len(rs))})")
        used.update(x["name"] for x in rs)
    parts += [r["name"] for r in rest if r["name"] not in used]
    text = ", ".join(parts[:limit]) + ("…" if len(parts) > limit else "")
    return text[:1].upper() + text[1:]


def notes_of(r):
    """What could not be counted, in words (a warning in "What it brings…")."""
    out = []
    if r.get("missing"):
        dates = r["missing"]
        out.append(ngettext("The list of changes of {versions} could not be read: its packages are not counted.",
                            "The lists of changes of {versions} could not be read: their packages are not counted.",
                            len(dates)).format(versions=_join(dates)))
    if r.get("partial"):
        if r.get("first") and r["first"] != r["new"]:
            out.append(_("Only the versions from {first} on could be read: what changed before them is not "
                         "counted.").format(first=r["first"]))
        else:
            out.append(_("The list of versions could not be read: these are only the changes of {version}.").format(
                version=r["new"]))
    return out


def sources_lines(r):
    """Where it comes from: one address, or the first and the last when there are many."""
    urls = r.get("urls") or []
    if len(urls) <= 3:
        return urls
    return [urls[0], "…", urls[-1]]


class _OpenOnClick(QObject):
    """A click on a row of "New bugs…" opens that bug in Bugzilla."""

    def __init__(self, url, parent):
        super().__init__(parent)
        self.url = url

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.MouseButtonRelease and ev.button() == Qt.MouseButton.LeftButton:
            open_web(self.url)
            return True
        return False


def _bug_icon(b):
    if b["severity"] in twnews.CRITICAL:
        return "dialog-error"
    if b["severity"] in twnews.SERIOUS:
        return "dialog-warning"
    return "tools-report-bug"


# ------------------------------------------------------------------ the band
class TumbleweedBand(QFrame):
    """The new Tumbleweed, what it brings and how it goes. Updates does not show it whole: a line under its list says
    it (changed: its words again) and opens its two windows. look_again() when the page looks for updates again (after
    a refresh or an update the answer changes); there: whether there is a newer one."""

    changed = Signal()

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.setObjectName("twband")
        self.setStyleSheet("QFrame#twband { border: 1px solid rgba(39,174,96,0.55); border-radius: 10px;"
                           " background: rgba(39,174,96,0.07); }")
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 8, 10, 8)
        h.setSpacing(12)
        pic = QLabel(self)
        pic.setPixmap(icon("distributor-logo-opensuse", "start-here-opensuse", "system-software-update")
                      .pixmap(32, 32))
        h.addWidget(pic, 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = question.label("", bold=True)
        col.addWidget(self.title)
        self.brings_lbl = question.label("", small=True, muted=True)
        col.addWidget(self.brings_lbl)
        dots = QHBoxLayout()
        dots.setSpacing(5)
        self.bugs_lbl = question.label("", small=True)
        self.dot = QLabel("●", self)
        self.dot.setFont(self.bugs_lbl.font())
        dots.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)
        dots.addWidget(self.bugs_lbl, 1)
        col.addLayout(dots)
        h.addLayout(col, 1)
        self.b_brings = button(_("What it brings…"), "view-list-details", self.open_brings)
        self.b_bugs = button(_("New bugs…"), "tools-report-bug", self.open_bugs)
        btns = QWidget(self)
        flow = FlowLayout(btns, spacing=6, right=True)
        flow.addWidget(self.b_brings)
        flow.addWidget(self.b_bugs)
        h.addWidget(btns, 0, Qt.AlignmentFlag.AlignVCenter)
        self.info = None  # twnews.find_new()'s last answer
        self.news = None  # twnews.brings()'s answer for the version shown
        self.bug_info = None  # twnews.bugs()'s answer for the version shown
        self._gen = 0
        self._shown = None  # (yours, the new one) the band speaks about
        self._busy = set()  # what is being read now ("brings", "bugs")
        self.there = False
        self._set_brings(None)
        self._set_bugs(None)

    # ------------------------------------------------ looking
    def look_again(self):
        """Look again whether there is a newer Tumbleweed (zypper only when something changed on the computer: a
        refresh, an update), then what it brings and its bugs (from the cache when they were read a while ago)."""
        self._gen += 1
        gen = self._gen
        run_async(twnews.find_new, self.info, on_done=lambda res, err: self._found(gen, res, err))

    def _found(self, gen, res, err):
        if not shiboken6.isValid(self):
            return  # the answer came after the band was deleted (its page was made again)
        if gen != self._gen:
            return  # a later look is on its way
        if err is not None or not res or not res.get("new"):
            self.info = res if err is None else None
            self._shown = None
            self._say_there(False)
            return
        self.info = res
        key = (res["mine"], res["new"])
        self.title.setText(title_text(res))
        self.title.setToolTip(title_tip(res))
        if key != self._shown:  # another version to speak about: what it brings and its bugs, from the start
            self._shown = key
            self.news = self.bug_info = None
            self._set_brings(None)
            self._set_bugs(None)
            self._read("brings", key, twnews.brings, res)
        elif self.news is None:
            self._read("brings", key, twnews.brings, res)  # it could not be read before: again
        self._read("bugs", key, twnews.bugs, res["new"])  # kept an hour: the same answer until then
        self._say_there(True)

    def _say_there(self, there):
        self.there = there
        self.changed.emit()

    def _read(self, what, key, fn, arg):
        if what in self._busy:
            return
        self._busy.add(what)
        run_async(fn, arg, on_done=lambda res, err: self._got(what, key, res, err))

    def _got(self, what, key, res, err):
        if not shiboken6.isValid(self):
            return  # the answer came after the band was deleted
        self._busy.discard(what)
        if key != self._shown:
            return  # about a version the band no longer speaks about
        if what == "brings":
            self.news = res if err is None else None
            self._set_brings(res, err)
        else:
            if err is None:
                self.bug_info = res
                self._set_bugs(res)
            elif self.bug_info is None:
                self._set_bugs(None, err)  # an answer read before stays until a new one comes
        self.changed.emit()

    # ------------------------------------------------ what the band says
    def _set_brings(self, r, err=None):
        if r is None:
            self.brings_lbl.setText(_("What it brings cannot be read now.") if err is not None
                                    else _("Looking at what it brings…"))
            self.brings_lbl.setToolTip(tip_text(str(err) if err is not None else ""))
            self.b_brings.setEnabled(False)
            self.b_brings.setToolTip(_("What it brings could not be read: download.opensuse.org does not answer. "
                                       "Nothing changes.") if err is not None else _("Looking…"))
            return
        self.brings_lbl.setText(brings_text(r))
        self.brings_lbl.setToolTip("")
        self.b_brings.setEnabled(bool(r["rows"]))
        self.b_brings.setToolTip(_("The packages that change from your version to the new one, with the version "
                                   "before and the new one, the most important first. Nothing changes."))

    def _set_bugs(self, b, err=None):
        if b is None:
            self.dot.setStyleSheet(f"color: {GREY};")
            self.bugs_lbl.setText(_("Bugzilla cannot be asked now.") if err is not None
                                  else _("Looking at Bugzilla…"))
            self.bugs_lbl.setToolTip(tip_text(str(err) if err is not None else ""))
            self.b_bugs.setEnabled(False)
            self.b_bugs.setToolTip(_("The new bugs could not be read: Bugzilla does not answer. Nothing changes.")
                                   if err is not None else _("Looking…"))
            return
        self.dot.setStyleSheet(f"color: {DOT_COLORS.get(b['color'], GREY)};")
        self.bugs_lbl.setText(bugs_text(b))
        self.bugs_lbl.setToolTip(_("Green: no serious bug reported. Orange: some serious ones (Major). Red: some "
                                   "critical ones (Critical or Blocker).") + "\n" + CAUTION())
        self.b_bugs.setEnabled(True)
        self.b_bugs.setToolTip(_("The Tumbleweed bugs reported in Bugzilla since it came out, the serious first. "
                                 "Nothing changes."))

    # ------------------------------------------------ the two windows
    def open_brings(self):
        r = self.news
        if not r:
            return
        imp = [x for x in r["rows"] if x.get("important")]
        rest = [x for x in r["rows"] if not x.get("important")]
        items = [question.item(KIND_ICONS.get(x["kind"]), x["name"], change_text(x)) for x in imp]
        if rest:
            more = [f"{x['name']}  {change_text(x)}" for x in rest]
            title = ngettext("{n} package", "{n} packages", len(rest)) if not imp else \
                ngettext("{n} more package", "{n} more packages", len(rest))
            items.append(question.item("view-list-details", title.format(n=_n(len(rest))), rest_summary(rest),
                                       more=more))
        notes = notes_of(r)
        if not r["rows"]:
            lead = _("Compared with yours ({mine}), its list of changes names no package.").format(mine=r["mine"])
        elif imp:
            lead = _("Compared with yours ({mine}), these packages change. The most important first:").format(
                mine=r["mine"])
        else:
            lead = _("Compared with yours ({mine}), these packages change:").format(mine=r["mine"])
        dlg = question.Question(
            self.window(), _("What Tumbleweed {version} brings").format(version=r["new"]),
            window_title=f"Tumbleweed {r['new']}", icon_name="system-software-update", lead=lead, items=items,
            extra=[question.box("warn", "\n".join(notes))] if notes else (), password=False, width=640,
            commands_=sources_lines(r), commands_title=_("Where it comes from:"),
            buttons=[("no", _("Close"), False, CLOSE_TIP())])
        dlg.exec()
        dlg.deleteLater()

    def open_bugs(self):
        b = self.bug_info
        if not b:
            return
        items = []
        for x in b["bugs"][:ITEMS_SHOWN]:
            title = x["summary"] if len(x["summary"]) <= SUMMARY_SHOWN else \
                x["summary"][:SUMMARY_SHOWN].rstrip() + "…"
            it = question.item(_bug_icon(x), title, f"{x['component']} · {x['severity']} · #{x['id']}")
            it.setCursor(Qt.CursorShape.PointingHandCursor)
            it.setToolTip(tip_text(x["summary"] + "\n\n" + _(
                "Opens bug #{number} in Bugzilla, in your browser. Nothing changes.").format(number=x["id"])))
            it.installEventFilter(_OpenOnClick(twnews.bug_url(x["id"]), it))
            items.append(it)
        rest = b["bugs"][ITEMS_SHOWN:]
        if rest:
            items.append(question.item("view-list-details",
                                       ngettext("{n} more", "{n} more", len(rest)).format(n=_n(len(rest))), "",
                                       more=[f"#{x['id']}  {x['component']}: {x['summary']}" for x in rest]))
        day = twnews.when(b["version"])
        since = QLocale().toString(QDate(day.year, day.month, day.day), QLocale.FormatType.ShortFormat)
        source = _("{site} (product {product}, since {date})").format(site=twnews.BUGZILLA, product=twnews.PRODUCT,
                                                                       date=since)
        dlg = question.Question(
            self.window(), _("New Tumbleweed bugs"), window_title="Bugzilla", icon_name="tools-report-bug",
            lead=bugs_lead(b), items=items, password=False, width=680, commands_=[source],
            commands_title=_("Where it comes from:"),
            buttons=[("web", _("Open it in Bugzilla"), False,
                      _("Opens this list in Bugzilla, in your browser. Nothing changes.")),
                     ("no", _("Close"), False, CLOSE_TIP())])
        answer = dlg.exec()
        dlg.deleteLater()
        if answer == "web":
            QDesktopServices.openUrl(QUrl(twnews.buglist_url(b["version"])))

