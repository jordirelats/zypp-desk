# SPDX-License-Identifier: GPL-3.0-or-later
"""Settings → Notifications: the tray icon, how often it looks, firmware, downloading ahead, and the system
timer that refreshes the repositories (zypp-desk-refresh.timer).

The tray icon belongs to this computer: a window that looks after another one (host.py) leaves this card out
(pages/system.py). The timer and the flag of the download ahead are read through host all the same."""

import datetime
import os
import subprocess
from pathlib import Path

from PySide6.QtCore import QLocale, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPalette
from PySide6.QtWidgets import QAbstractButton, QComboBox, QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import backend, host, question, tray
from ..i18n import _, ngettext
from ..runner import Step
from ..style import GREEN, ORANGE, dot
from ..tasks import run_async
from ..ui import Card, error_box, mono, muted

AHEAD_FLAG = Path("/etc/zypp-desk/download-ahead")  # read by zypp-desk-refresh, written by the helper
TIMER = "zypp-desk-refresh.timer"
DOWNLOAD_MINUTES = 30  # helper/zypp-desk-refresh stops the download ahead after this (DOWNLOAD_MINUTES there)
TIMER_COMMANDS = ("zypper --non-interactive --quiet refresh",
                  "zypper --non-interactive --quiet dist-upgrade --download-only --auto-agree-with-licenses",
                  "fwupdmgr refresh --assume-yes")


class Switch(QAbstractButton):
    """An on/off switch like Plasma's (a pill with a knob): green when on."""

    def __init__(self, checked=False, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setChecked(checked)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(QSize(38, 22))

    def paintEvent(self, _ev):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, 2, 36, 20)
        pal = self.palette()
        if self.isChecked():
            track = QColor(GREEN)
        else:
            track = pal.color(QPalette.ColorRole.PlaceholderText)
            track.setAlpha(110)
        if not self.isEnabled():
            track.setAlpha(60)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(r, 10, 10)
        if self.hasFocus():
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(pal.color(QPalette.ColorRole.Highlight))
            p.drawRoundedRect(r.adjusted(-1, -1, 1, 1), 11, 11)
        x = r.right() - 18 if self.isChecked() else r.left() + 2
        knob = QRectF(x, r.top() + 2, 16, 16)
        p.setPen(QColor(0, 0, 0, 40))
        p.setBrush(QColor("white"))
        p.drawEllipse(knob)
        p.end()


class _ClickLabel(QLabel):
    clicked = Signal()

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MouseButton.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(ev)


def timer_state():
    """The system timer, read as the user (read-only): dict(installed, enabled, active, last), or None when there
    is no systemctl."""
    if not host.which("systemctl"):
        return None
    p = host.run(["systemctl", "show", "--timestamp=unix",
                  "--property=LoadState,UnitFileState,ActiveState,LastTriggerUSec", "--", TIMER],
                 capture_output=True, text=True, timeout=15, env=dict(os.environ, LC_ALL="C"),
                 stdin=subprocess.DEVNULL)
    d = dict(line.split("=", 1) for line in p.stdout.splitlines() if "=" in line)
    last = d.get("LastTriggerUSec", "")
    return dict(installed=d.get("LoadState") == "loaded",
                enabled=d.get("UnitFileState") in ("enabled", "enabled-runtime", "linked", "linked-runtime"),
                active=d.get("ActiveState") == "active",
                last=int(last[1:]) if last.startswith("@") and last[1:].isdigit() and int(last[1:]) > 0 else None,
                refreshed=backend.repos_refreshed_at())


def _ahead():
    """Whether the timer downloads the updates ahead (the flag the helper writes)."""
    return host.exists(AHEAD_FLAG)


def _when(ts):
    d = datetime.datetime.fromtimestamp(ts)
    today = datetime.date.today()
    t = QLocale().toString(d.time(), QLocale.FormatType.ShortFormat)
    if d.date() == today:
        return _("today at {time}").format(time=t)
    if d.date() == today - datetime.timedelta(days=1):
        return _("yesterday at {time}").format(time=t)
    return _("on {date} at {time}").format(date=QLocale().toString(d.date(), QLocale.FormatType.ShortFormat), time=t)


def ensure_tray(settings):
    """Call when the window starts. Once, bring an autostart set up by 0.4.x in line with the package's entry
    (tray.migrate_autostart: a tray turned off stays off). The first time (tray_autostart on, no autostart file
    yet), put the tray in the autostart folder; then start the tray if it should run at login and none is
    running."""
    try:
        tray.migrate_autostart(settings)
    except OSError:
        pass
    if not settings.get("tray_autostart", True):
        return
    if not settings.get("tray_autostart_done"):
        if not tray.autostart_path().exists():
            try:
                tray.write_autostart()
            except OSError:
                return
        settings["tray_autostart_done"] = True
        settings.save()
    # a file the user took away (Plasma's Autostart settings) is respected: no tray then
    if tray.autostart_enabled() and not tray.tray_running():
        tray.start_tray()


class NotifyCard(Card):
    """The settings of the tray icon and its notifications."""

    def __init__(self, ctx, parent=None):
        super().__init__(_("Notifications"), parent)
        self.ctx = ctx
        s = ctx.settings
        self.lay.setSpacing(6)

        self.sw_notify, row = self._switch_row(_("Tell me when there are updates"), s.get("notify_enabled", True))
        self.lay.addWidget(row)

        every = QWidget(self)
        h = QHBoxLayout(every)
        h.setContentsMargins(self.sw_notify.minimumWidth() + 10, 0, 0, 0)  # under the words, not the switch
        h.addWidget(QLabel(_("Check every"), every))
        h.addStretch(1)
        self.interval = QComboBox(every)
        try:
            cur = int(s.get("notify_interval_hours", 6))
        except (TypeError, ValueError):
            cur = 6
        for hours in tray.INTERVALS:
            self.interval.addItem(ngettext("{n} hour", "{n} hours", hours).format(n=hours), hours)
        nearest = min(tray.INTERVALS, key=lambda x: abs(x - cur))
        self.interval.setCurrentIndex(tray.INTERVALS.index(nearest))
        h.addWidget(self.interval)
        self.lay.addWidget(every)

        self.sw_tray, row = self._switch_row(_("Put the icon in the tray when the computer starts"),
                                             tray.autostart_enabled())
        self.lay.addWidget(row)
        self.sw_fw, row = self._switch_row(_("Tell me about firmware too"), s.get("notify_firmware", True))
        self.lay.addWidget(row)
        # the window's own notice when a change ends (finished.py); it is not the tray's, so it stays on when the
        # tray is off
        self.sw_finished, row = self._switch_row(_("Show a big notice when an installation or an update ends"),
                                                 s.get("finished_notice", True),
                                                 _("It says how it went and what changed, with “Show what it did”."))
        self.lay.addWidget(row)
        self.sw_ahead, row = self._switch_row(_("Download them ahead, without installing"), _ahead(),
                                              _("“Update everything” will go faster."))
        self.lay.addWidget(row)

        line = QFrame(self)
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: rgba(127, 140, 141, 0.35);")
        self.lay.addSpacing(4)
        self.lay.addWidget(line)
        # the package does not turn the timer on by itself (openSUSE's rule for services): it is turned on here
        self.sw_timer, row = self._switch_row(_("Refresh the lists every six hours"), False,
                                              _("Turning it on or off asks for the administrator password."))
        self.sw_timer.setEnabled(False)  # until its state is read
        self.lay.addWidget(row)
        self.about_timer = muted("", self)  # what the timer does (it changes with the download ahead)
        self.lay.addWidget(self.about_timer)
        state_row = QHBoxLayout()
        state_row.setSpacing(6)
        self.timer_dot = QLabel(self)
        self.timer_dot.hide()
        state_row.addWidget(self.timer_dot, 0, Qt.AlignmentFlag.AlignTop)
        self.timer_lbl = muted("", self)
        state_row.addWidget(self.timer_lbl, 1)
        self.lay.addLayout(state_row)
        # how old the lists are: what the tray counts is only as new as this
        self.fresh_lbl = muted("", self)
        self.fresh_lbl.hide()
        self.lay.addWidget(self.fresh_lbl)
        self.lay.addSpacing(2)
        self.lay.addWidget(muted(_("What the timer runs:"), self))
        self.cmd = self._mono("")
        self.lay.addWidget(self.cmd)
        self._show_commands()

        self.sw_notify.toggled.connect(lambda on: self._set("notify_enabled", on))
        self.sw_fw.toggled.connect(lambda on: self._set("notify_firmware", on))
        self.sw_finished.toggled.connect(lambda on: self._set("finished_notice", on))
        self.interval.currentIndexChanged.connect(
            lambda i: self._set("notify_interval_hours", self.interval.itemData(i)))
        self.sw_tray.toggled.connect(self._tray_toggled)
        self.sw_ahead.toggled.connect(self._ahead_toggled)
        self.sw_timer.toggled.connect(self._timer_toggled)
        self.reload()

    def _mono(self, text):
        lbl = QLabel(text, self)
        lbl.setFont(mono())
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.PlainText)
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lbl.setStyleSheet("color: palette(placeholder-text);")
        return lbl

    def _switch_row(self, text, checked, sub=None):
        w = QWidget(self)
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 3, 0, 3)
        h.setSpacing(10)
        sw = Switch(bool(checked), w)
        sw.setAccessibleName(text)
        h.addWidget(sw, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(1)
        lbl = _ClickLabel(text, w)
        lbl.setWordWrap(True)
        lbl.clicked.connect(sw.click)
        col.addWidget(lbl)
        if sub:
            col.addWidget(muted(sub, w))
        h.addLayout(col, 1)
        return sw, w

    @staticmethod
    def _quietly(sw, on):
        sw.blockSignals(True)
        sw.setChecked(on)
        sw.blockSignals(False)
        sw.update()

    def reload(self):
        """Read again what lives outside the settings: the autostart file, the flag, the timer."""
        self._quietly(self.sw_tray, tray.autostart_enabled())
        self._quietly(self.sw_ahead, _ahead())
        self._show_commands()
        run_async(timer_state, on_done=self._timer_read)

    # ------------------------------------------------ the plain settings
    def _set(self, key, value):
        self.ctx.settings[key] = value
        self.ctx.settings.save()
        tray.poke("reload")  # the tray reads them again now (it would anyway before its next check)

    def _tray_toggled(self, on):
        self.ctx.settings["tray_autostart"] = on
        self.ctx.settings["tray_autostart_done"] = True  # a choice made here is never undone by ensure_tray
        self.ctx.settings.save()
        try:
            if on:
                tray.write_autostart()
            else:
                tray.remove_autostart()
        except OSError as e:
            error_box(self, _("Notifications"), str(e))
            self._quietly(self.sw_tray, tray.autostart_enabled())
            return
        if on:
            if not tray.tray_running():
                tray.start_tray()
        else:
            tray.poke("quit")  # no icon now either: that is what turning it off means

    # ------------------------------------------------ download ahead (root, through the helper)
    def _ahead_toggled(self, on):
        step = Step("download-ahead", ["on" if on else "off"], root=True)
        if not self._ask_ahead(on, step):
            self._quietly(self.sw_ahead, _ahead())
            return
        started = self.ctx.run([step], _("Download updates ahead"), on_done=lambda _ok: self._ahead_done())
        if started is False:
            self._quietly(self.sw_ahead, _ahead())

    def _ask_ahead(self, on, step):
        """The question before switching the download ahead on or off (a change as root): what it does in words,
        what it means, the commands; Enter is "Not yet"."""
        if on:
            title = _("Download the updates ahead?")
            items = [("folder-download|download", _("Download the next upgrade ahead, without installing it"),
                      _("Each time the system timer refreshes the repositories, it also downloads the packages of "
                        "the next upgrade. They wait in zypper's cache (/var/cache/zypp/packages) until “Update "
                        "everything” installs them."))]
            means = _("“Update everything” will go faster, and a big upgrade can take a few gigabytes on the disk "
                      "until then. It only downloads when the computer is plugged in and the connection is not "
                      "metered (a phone hotspot). While it downloads, the computer does not go to sleep, also when "
                      "you close the lid: for {minutes} minutes at most, then it goes on at the next run.").format(
                minutes=DOWNLOAD_MINUTES)
            commands = [(_("Now, once:"), [step.display()]),
                        (_("Then, each time the timer runs (as root, without asking):"), list(TIMER_COMMANDS))]
            yes = _("Yes, download ahead")
        else:
            title = _("Stop downloading the updates ahead?")
            items = [("folder-download|download", _("Stop downloading the next upgrade ahead"),
                      _("The system timer only refreshes the repositories again."))]
            means = _("what was already downloaded stays until the next upgrade uses it.")
            commands = [(_("Now, once:"), [step.display()]),
                        (_("Then, each time the timer runs (as root, without asking):"),
                         [TIMER_COMMANDS[0], TIMER_COMMANDS[2]])]
            yes = _("Yes, stop downloading ahead")
        return question.confirm(self, title, yes, window_title=_("Notifications"), icon_name="folder-download",
                                items=items, means=means, commands_=commands,
                                commands_title=_("The commands it will use, in this order:"), help_topic="tray")

    def _ahead_done(self):
        self._quietly(self.sw_ahead, _ahead())
        self._show_commands()

    # ------------------------------------------------ the timer
    def _timer_toggled(self, on):
        """On: enable it and start it now; off: stop it and disable it (root, through the helper)."""
        step = Step("refresh-timer", ["on" if on else "off"], root=True)
        title = _("Turn on the refresh timer") if on else _("Turn off the refresh timer")
        started = self.ctx.run([step], title, on_done=lambda _ok: self.reload())
        if started is False:
            self.reload()

    def _show_commands(self):
        ahead = _ahead()
        cmds = [TIMER_COMMANDS[0]]
        if ahead:
            cmds.append(TIMER_COMMANDS[1])
        cmds.append(TIMER_COMMANDS[2])
        self.cmd.setText("\n".join(cmds))
        if ahead:
            self.about_timer.setText(_("To know what is new, the repositories must be refreshed. A system timer "
                                       "does it as root, without asking for a password. It also downloads the "
                                       "packages of the next upgrade, when the computer is plugged in. It never "
                                       "installs anything by itself."))
        else:
            self.about_timer.setText(_("To know what is new, the repositories must be refreshed. A system timer "
                                       "does it as root, without asking for a password. It only refreshes: it "
                                       "never installs anything by itself."))

    def _timer_read(self, st, err):
        self.fresh_lbl.hide()
        if err is not None or st is None:
            self.sw_timer.setEnabled(False)
            self.timer_lbl.hide()
            self.timer_dot.hide()
            return
        # on = it starts with the computer and it runs now; the switch turns it on or off in both senses
        self._quietly(self.sw_timer, st["installed"] and st["enabled"] and st["active"])
        self.sw_timer.setEnabled(st["installed"])
        if not st["installed"]:
            color = ORANGE
            text = _("The timer is not installed on this computer yet: install.sh (or the zypp-desk package) "
                     "sets it up.")
        elif st["active"] and st["enabled"]:
            color = GREEN
            text = _("The timer is on.")
            if st["last"]:
                text += " " + _("It last ran {when}.").format(when=_when(st["last"]))
        elif st["active"]:  # started by hand, but it will not start again with the computer
            color = ORANGE
            text = _("The timer runs now, but it will not start again with the computer: turn it on to keep it.")
        elif st["enabled"]:  # turned on but not started yet: nothing is refreshed until a restart
            color = ORANGE
            text = _("The timer is turned on, but it has not started yet: turn it on here to start it now.")
        else:
            color = ORANGE
            text = _("The timer is off: the lists are only refreshed when you look for new updates or update.")
        self.timer_dot.setPixmap(dot(color).pixmap(16, 16))
        self.timer_dot.show()
        self.timer_lbl.setText(text)
        self.timer_lbl.show()
        fresh, stale = tray.refreshed_text(st.get("refreshed"))
        if fresh:
            self.fresh_lbl.setText(fresh)
            self.fresh_lbl.setStyleSheet(f"color: {ORANGE};" if stale else "color: palette(placeholder-text);")
            self.fresh_lbl.show()


__all__ = ["NotifyCard", "Switch", "ensure_tray", "timer_state"]
