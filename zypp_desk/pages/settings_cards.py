# SPDX-License-Identifier: GPL-3.0-or-later
"""The cards of Settings (redesign 2.0), under the routine: Notifications, Installing and removing, Downloads, The
terminal, Another computer, For experts. Each option of Zypp Desk is only here.

What they do is what the cards of 1.3.1 did (notifysettings.NotifyCard, mirrorsdlg.MirrorsCard, the band "When
applying the queue", system.RpmFilesCard, appinfo.media_card, Terminal, Move to another computer); the zypp.conf card
(zyppconf.ZyppConfCard) opens in a window of its own from For experts. A window that looks after another computer
leaves out what belongs to this computer's desktop: the tray, the timer, the program that opens .rpm files and the
test of the servers (as before)."""

import shiboken6

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QRadioButton,
                               QScrollArea, QVBoxLayout, QWidget)

from .. import VERSION, adminsession, host, i18n, mirrors, question, tray, zyppconf
from ..focuskeep import keep
from ..i18n import _, ngettext, pgettext
from ..runner import Step
from ..style import ORANGE
from ..tasks import run_async
from ..ui import FlowLayout, button, error_box, muted, stop_only_if_it_scrolls
from ..wheelguard import guard as wheel_guard
from .settings_parts import OptionRow, SettingsCard, small
from .zyppconf import Switch


def _quietly(sw, on):
    sw.blockSignals(True)
    sw.setChecked(bool(on))
    sw.blockSignals(False)
    sw.update()


def _switch(checked, tip, parent=None):
    sw = Switch(parent)
    sw.setChecked(bool(checked))
    sw.setToolTip(tip)
    return sw


# ================================================================== Notifications
TIMER_COMMANDS = ("zypper --non-interactive --quiet refresh",
                  "zypper --non-interactive --quiet dist-upgrade --download-only --auto-agree-with-licenses",
                  "fwupdmgr refresh --assume-yes")


class NotificationsCard(SettingsCard):
    """The tray icon and its notifications, the system timer that keeps its count up to date, and the window's big
    notice when a job ends (the only one from afar: it is this window's)."""

    def __init__(self, ctx, here=True, parent=None):
        super().__init__(pgettext("settings", "Notifications"), "preferences-desktop-notification", parent)
        self.ctx = ctx
        self.here = here
        s = ctx.settings
        self.sw_notify = self.interval = self.sw_tray = self.sw_fw = self.sw_timer = self.timer_row = None
        if here:
            self.sw_notify = _switch(s.get("notify_enabled", True), _("The icon next to the clock says how many "
                                                                       "updates there are, and a notification says "
                                                                       "when new ones arrive."), self)
            self.add(OptionRow(_("Tell me when there are updates"), _("an icon in the tray"), [self.sw_notify],
                               parent=self))
            self.interval = QComboBox(self)
            try:
                cur = int(s.get("notify_interval_hours", 6))
            except (TypeError, ValueError):
                cur = 6
            for hours in tray.INTERVALS:
                self.interval.addItem(ngettext("{n} hour", "{n} hours", hours).format(n=hours), hours)
            self.interval.setCurrentIndex(tray.INTERVALS.index(min(tray.INTERVALS, key=lambda x: abs(x - cur))))
            self.interval.setToolTip(_("How often the tray icon counts the updates again, with the lists the timer "
                                       "refreshed."))
            wheel_guard(self.interval)  # the wheel scrolls the page: it changes it only after a click (or Tab)
            self.add(OptionRow(_("Check every"), "", [self.interval], parent=self))
            self.sw_tray = _switch(tray.autostart_enabled(), _("The icon starts when you log in (an entry in your "
                                                                "Autostart folder). Off: no icon, now either."), self)
            self.add(OptionRow(_("Put the icon in the tray when the computer starts"), "", [self.sw_tray],
                               parent=self))
            self.sw_fw = _switch(s.get("notify_firmware", True), _("The count and the notification also include new "
                                                                    "firmware (fwupd)."), self)
            self.add(OptionRow(_("Tell me about firmware too"), "", [self.sw_fw], parent=self))
        self.sw_finished = _switch(s.get("finished_notice", True), _("It says how it went and what changed, with "
                                                                     "“Show what it did”."), self)
        self.add(OptionRow(_("Show a big notice when an installation or an update ends"), "", [self.sw_finished],
                           parent=self))
        if here:
            # the package does not turn the timer on by itself (openSUSE's rule for services): it is turned on here
            self.sw_timer = _switch(False, "", self)
            self.sw_timer.setEnabled(False)  # until its state is read
            # its words do not switch it (as the other rows' do): switching it runs a command as root at once
            self.timer_row = self.add(OptionRow(_("Refresh the lists every six hours"),
                                                _("Reading the state of the timer…"), [self.sw_timer], parent=self,
                                                title_toggles=False))
            self._timer_tip()
            self.sw_notify.toggled.connect(lambda on: self._set("notify_enabled", on))
            self.sw_fw.toggled.connect(lambda on: self._set("notify_firmware", on))
            self.interval.currentIndexChanged.connect(
                lambda i: self._set("notify_interval_hours", self.interval.itemData(i)))
            self.sw_tray.toggled.connect(self._tray_toggled)
            self.sw_timer.toggled.connect(self._timer_toggled)
        self.sw_finished.toggled.connect(lambda on: self._set("finished_notice", on))

    def reload(self):
        """What lives outside the settings: the autostart file, the timer (in a thread)."""
        if not self.here:
            return
        _quietly(self.sw_tray, tray.autostart_enabled())
        self._timer_tip()
        from .notifysettings import timer_state
        run_async(timer_state, on_done=self._timer_read)

    def _set(self, key, value):
        self.ctx.settings[key] = value
        self.ctx.settings.save()
        if self.here:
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
            _quietly(self.sw_tray, tray.autostart_enabled())
            return
        if on:
            if not tray.tray_running():
                tray.start_tray()
        else:
            tray.poke("quit")  # no icon now either: that is what turning it off means

    # ------------------------------------------------------------------ the timer (root, through the helper)
    def _timer_tip(self):
        from .notifysettings import _ahead
        ahead = _ahead()
        cmds = [TIMER_COMMANDS[0]] + ([TIMER_COMMANDS[1]] if ahead else []) + [TIMER_COMMANDS[2]]
        if ahead:
            about = _("To know what is new, the repositories must be refreshed. A system timer does it as root, "
                      "without asking for a password. It also downloads the packages of the next upgrade, when the "
                      "computer is plugged in. It never installs anything by itself.")
        else:
            about = _("To know what is new, the repositories must be refreshed. A system timer does it as root, "
                      "without asking for a password. It only refreshes: it never installs anything by itself.")
        tip = "\n".join([about, _("Turning it on or off needs the administrator password."), "",
                         _("What the timer runs:")] + cmds)
        self.timer_row.title.setToolTip(tip)
        self.timer_row.sub.setToolTip(tip)
        self.sw_timer.setToolTip(tip)

    def _timer_toggled(self, on):
        """On: enable it and start it now; off: stop it and disable it (root, through the helper). It asks first: with
        the administrator open nothing else would stop a click that was not meant."""
        step = Step("refresh-timer", ["on" if on else "off"], root=True)
        title = _("Turn on the refresh timer") if on else _("Turn off the refresh timer")
        if not ask_timer(self, on, step):
            _quietly(self.sw_timer, not on)
            return
        started = self.ctx.run([step], title, on_done=lambda _ok: self.reload())
        if started is False:
            self.reload()

    def _timer_read(self, st, err):
        if not shiboken6.isValid(self):
            return
        if err is not None or st is None:
            self.sw_timer.setEnabled(False)
            self.timer_row.set_sub(_("Could not read the state of the timer."))
            return
        # on = it starts with the computer and it runs now; the switch turns it on or off in both senses
        _quietly(self.sw_timer, st["installed"] and st["enabled"] and st["active"])
        self.sw_timer.setEnabled(st["installed"])
        color = ORANGE
        if not st["installed"]:
            text = _("The timer is not installed on this computer yet: install.sh (or the zypp-desk package) "
                     "sets it up.")
        elif st["active"] and st["enabled"]:
            color = None
            text = _("The timer is on.")
            if st["last"]:
                from .notifysettings import _when
                text += " " + _("It last ran {when}.").format(when=_when(st["last"]))
        elif st["active"]:  # started by hand, but it will not start again with the computer
            text = _("The timer runs now, but it will not start again with the computer: turn it on to keep it.")
        elif st["enabled"]:  # turned on but not started yet: nothing is refreshed until a restart
            text = _("The timer is turned on, but it has not started yet: turn it on here to start it now.")
        else:
            text = _("The timer is off: the lists are only refreshed when you look for new updates or update.")
        fresh, stale = tray.refreshed_text(st.get("refreshed"))
        if fresh:
            text += "\n" + fresh
            if stale:
                color = ORANGE
        self.timer_row.set_sub(text, color)


# ================================================================== Installing and removing
class InstallCard(SettingsCard):
    """Recommended packages (one option for everything Zypp Desk installs), licenses, the program that opens .rpm
    files, and the screenshots and ratings of a program's card."""

    def __init__(self, ctx, here=True, parent=None):
        super().__init__(pgettext("settings", "Installing and removing"), "system-software-install", parent)
        self.ctx = ctx
        s = ctx.settings
        self.sw_rec = _switch(not s.get("apply_no_recommends", False), "", self)
        self.rec_row = self.add(OptionRow(_("Install recommended packages too"), "", [self.sw_rec], parent=self))
        self.only_requires = None  # zypp.conf's solver.onlyRequires, once read
        self.sw_lic = _switch(s.get("apply_accept_licenses", False), "", self)
        self.lic_row = self.add(OptionRow(_("Accept licenses without asking"), "", [self.sw_lic], parent=self))
        self.rpm_row = self.rpm_btn = None
        if here:
            self.rpm_btn = button(_("Use Zypp Desk"), "document-open", self._set_rpm, parent=self)
            self.rpm_btn.setEnabled(False)
            from .system import DESKTOP_ID, RPM_MIME
            self.rpm_cmd = f"xdg-mime default {DESKTOP_ID} {RPM_MIME}"
            self.rpm_btn.setToolTip(_("Makes Zypp Desk the program that opens .rpm files, for your user only, now.")
                                    + "\n" + self.rpm_cmd)
            self.rpm_row = self.add(OptionRow(_("A double click on an .rpm file"), _("Looking which program opens "
                                                                                    "them…"), [self.rpm_btn],
                                              parent=self))
        from .appinfo import SETTING, enabled
        self.media_key = SETTING
        self.sw_media = _switch(enabled(s), _("When you open the card of a program, Zypp Desk asks the program's web "
                                              "site or Flathub for its screenshots, and odrs.gnome.org for its "
                                              "ratings. Those sites see your IP address, as when you open a web page; "
                                              "nothing else is sent to them. They are kept in the cache, and without "
                                              "the internet the card stays as it was."), self)
        self.media_row = self.add(OptionRow(_("Show the screenshots and the ratings of the programs"),
                                            _("on a program's card"), [self.sw_media], parent=self))
        self.media_row.set_tip(self.sw_media.toolTip())
        self.media_row.checkbox = self.sw_media  # (the name the tests of 1.3.1 know)
        keep(self)  # "Use Zypp Desk" greys when it is done
        self.sw_media.toggled.connect(self._media)
        self.sw_lic.toggled.connect(lambda on: self._set("apply_accept_licenses", on))
        self.show_tips()

    def _set(self, key, value):
        self.ctx.settings[key] = bool(value)
        self.ctx.settings.save()
        self.show_tips()

    def _media(self, on):
        self.ctx.settings[self.media_key] = bool(on)
        self.ctx.settings.save()

    def queue_command(self):
        s = self.ctx.settings
        opts = (["--no-recommends"] if s.get("apply_no_recommends") else []) + \
               (["--auto-agree-with-licenses"] if s.get("apply_accept_licenses") else [])
        return " ".join(["zypper", "-n", "install", *opts, "--", "…"])

    def show_tips(self):
        cmd = "\n" + _("The prepared changes:") + " " + self.queue_command()
        rec = _("Recommended packages add optional parts (plugins, codecs, translations). Off, Zypp Desk installs "
                "only what is needed (--no-recommends): in the prepared changes, in the routine and in “Simulate "
                "updating everything”.")
        self.rec_row.set_tip(rec + cmd)
        self.sw_rec.setToolTip(rec + cmd)
        lic = _("Changes are made without questions (-n), after the question of “Do it now…” (and after the "
                "simulation, when the prepared changes remove packages). If a license must be accepted and this "
                "option is off, zypper stops and nothing is installed.")
        self.lic_row.set_tip(lic + cmd)
        self.sw_lic.setToolTip(lic + cmd)

    def show_recommends(self, routine_items):
        """The switch and its grey line: on when Zypp Desk installs them; a note when the routine or the window of
        the dup say otherwise now, or zypp.conf leaves them out for every program."""
        from .settings_routine import has_option, option_steps
        s = self.ctx.settings
        on = not s.get("apply_no_recommends", False)
        _quietly(self.sw_rec, on)
        other = []
        if bool(s.get("dup_no_recommends", False)) == on:
            other.append(_("“Update once with other options…”"))
        steps = option_steps(routine_items, "no-recommends")
        if steps and any(("no-recommends" in (it.get("opts") or ())) == on for it in steps):
            other.append(_("the routine"))
        if other:
            self.rec_row.set_sub(_("not the same now in {places}: switching sets them all").format(
                places=", ".join(other)), ORANGE)
        elif on and self.only_requires == "true":
            self.rec_row.set_sub(_("zypp.conf leaves them out for every program (solver.onlyRequires = true): see "
                                   "For experts › zypp.conf"), ORANGE)
        else:
            self.rec_row.set_sub(_("in everything Zypp Desk installs, the routine too"))

    # ------------------------------------------------------------------ the program that opens .rpm files
    def reload(self):
        if self.rpm_row is None:
            return
        from .system import rpm_opener
        run_async(rpm_opener, on_done=self._rpm_shown)

    def _set_rpm(self):
        self.rpm_btn.setEnabled(False)
        from .system import set_rpm_opener
        run_async(set_rpm_opener, on_done=self._rpm_done)

    def _rpm_done(self, st, err):
        if not shiboken6.isValid(self):
            return
        if err is not None:
            error_box(self, _(".rpm files"), _("The default could not be changed: {error}").format(error=err))
            self.reload()
            return
        self._rpm_shown(st, None)

    def _rpm_shown(self, st, err):
        if not shiboken6.isValid(self):
            return
        if err is not None or st is None:
            self.rpm_row.set_sub(_("Could not find out which program opens them: {error}").format(error=err))
            self.rpm_btn.setEnabled(False)
            return
        if not st["available"]:
            self.rpm_row.set_sub(_("xdg-mime (the xdg-utils package) is not installed, so the program that opens "
                                   "them cannot be chosen from here."))
            self.rpm_btn.setEnabled(False)
            return
        from .system import DESKTOP_ID
        if st["current"] == DESKTOP_ID:
            text = _("opens it with Zypp Desk: what is inside, who signed it, and install it")
        elif st["current"]:
            text = _("opens it with {program}").format(program=st["name"])
        else:
            text = _("no program is chosen to open it")
        if not st["ours"]:
            text += "\n" + _("Zypp Desk's menu entry is not installed (install.sh or the zypp-desk package adds it), "
                             "so it cannot be chosen yet.")
        self.rpm_row.set_sub(text)
        self.rpm_btn.setEnabled(st["ours"] and st["current"] != DESKTOP_ID)


# ================================================================== Downloads
def ask_timer(parent, on, step):
    """The question before turning the refresh timer on or off (a change as root), like that of ask_download_ahead."""
    from .notifysettings import _ahead
    if on:
        title = _("Refresh the lists every six hours?")
        items = [("view-refresh", _("Turn on the refresh timer"),
                  _("The lists of the repositories are refreshed every six hours, and when the computer starts. It "
                    "never installs anything by itself."))]
        if _ahead():
            items.append(("folder-download|download", _("Each time, the packages of the next upgrade are downloaded too"),
                          _("“Download the updates ahead” is on. They are not installed.")))
        means = _("the notifications will know what is new without you doing anything.")
        yes = _("Yes, turn it on")
    else:
        title = _("Stop refreshing the lists every six hours?")
        items = [("view-refresh", _("Turn off the refresh timer"),
                  _("The lists of the repositories are no longer refreshed on their own."))]
        means = _("the notifications will only know what is new after you look for new updates or update.")
        yes = _("Yes, turn it off")
    return question.confirm(parent, title, yes, window_title=_("Notifications"), icon_name="view-refresh",
                            items=items, means=means, commands_=[step.display()], help_topic="tray")


def ask_download_ahead(parent, on, step):
    """The question before switching the download ahead on or off (a change as root): what it does in words, what it
    means, the commands; Enter is "Not yet". (The same question as Notifications of 1.3.1.)"""
    from .notifysettings import DOWNLOAD_MINUTES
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
    return question.confirm(parent, title, yes, window_title=_("Notifications"), icon_name="folder-download",
                            items=items, means=means, commands_=commands,
                            commands_title=_("The commands it will use, in this order:"), help_topic="tray")


class DownloadsCard(SettingsCard):
    """The test of the servers before downloading (with the last test), the minimum speed Zypp Desk gives each
    download after it, and downloading the next update ahead with the timer."""

    def __init__(self, ctx, parent=None):
        super().__init__(_("Downloads"), "folder-download", parent)
        self.ctx = ctx
        tip = (_("Before downloading packages, Zypp Desk tests the servers of the repositories and does not use the "
                 "ones that are much slower than the others or do not have today's files. From what they gave, it "
                 "also sets a minimum speed for that download, so that a server that slows down in the middle is "
                 "left for the next one. It takes a few seconds and a few MiB of data: on a phone's data you may want "
                 "it off.") + "\n\n" +
               _("It runs before the downloads of the routine, “Update in parts”, “Update everything now”, “Only "
                 "download the update” and “Do it now…” when the prepared changes are big. The test asks for no "
                 "password; leaving servers aside asks for the usual one."))
        self.switch = _switch(ctx.settings.get("test_mirrors", True), tip, self)
        row = self.add(OptionRow(_("Test the servers before downloading"), _("and leave the slow ones aside"),
                                 [self.switch], parent=self))
        row.set_tip(tip)
        # the last test, under the switch (no line between them)
        last = QWidget(self)
        lv = QVBoxLayout(last)
        lv.setContentsMargins(0, 0, 0, 7)
        lv.setSpacing(4)
        self.last_lbl = small(muted("", last))
        lv.addWidget(self.last_lbl)
        btns = QWidget(last)
        flow = FlowLayout(btns, spacing=6)
        self.show_btn = button(_("Show the last test…"), "view-list-details", self._show, parent=btns)
        self.show_btn.setToolTip(_("Each server of the last test, its speed and whether the download used it."))
        self.now_btn = button(_("Test them now…"), "view-refresh", self._test_now, parent=btns)
        self.now_btn.setToolTip(_("Tests the servers now and shows what it found. It downloads no package, asks for "
                                  "no password and changes nothing."))
        flow.addWidget(self.show_btn)
        flow.addWidget(self.now_btn)
        lv.addWidget(btns)
        self.lay.addWidget(last)
        self.speed = QLabel(self)
        f = self.speed.font()
        f.setBold(True)
        self.speed.setFont(f)
        self.speed_row = self.add(OptionRow(_("Minimum speed"), _("if a server downloads slower, another one is used"),
                                            [self.speed], parent=self))
        self.own_minimum = 0  # one of yours in zypp.conf (bytes per second), once read
        from .notifysettings import _ahead
        self.sw_ahead = _switch(_ahead(), _("Each time the system timer refreshes the repositories, it also downloads "
                                            "the packages of the next upgrade, without installing them. Changing it "
                                            "asks first, and needs the administrator password."), self)
        self.ahead_row = self.add(OptionRow(_("Download the updates ahead"),
                                            _("without installing, each time the timer refreshes"), [self.sw_ahead],
                                            parent=self))
        self.ahead_row.set_tip(self.sw_ahead.toolTip())
        keep(self)  # "Test them now…" greys while it tests
        self.switch.toggled.connect(self._toggled)
        self.sw_ahead.toggled.connect(self._ahead_toggled)
        self.refresh()

    def _toggled(self, on):
        self.ctx.settings["test_mirrors"] = bool(on)
        self.ctx.settings.save()
        self._show_speed()

    def refresh(self):
        """The last test, again (a download may have tested the servers since)."""
        from .mirrorsdlg import _tested_by_hand, when_text
        import time
        res = mirrors.load()
        self.last = res
        if res is None:
            self.last_lbl.setText(_("No test yet."))
            self.show_btn.setEnabled(False)
        else:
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
                    when=when, servers=ngettext("{n} server", "{n} servers", tested).format(n=tested),
                    unused=unused))
            self.show_btn.setEnabled(True)
        self._show_speed()

    def reload(self):
        """zypp.conf's own minimum, if it has one (read in a thread), and the download ahead."""
        from .notifysettings import _ahead
        _quietly(self.sw_ahead, _ahead())
        run_async(zyppconf.minimum_speed, on_done=self._own_read)

    def _own_read(self, value, err):
        if not shiboken6.isValid(self):
            return
        self.own_minimum = value if err is None and value else 0
        self._show_speed()

    def _show_speed(self):
        if self.own_minimum:
            self.speed.setText(_("{speed}, yours").format(speed=mirrors.kb_text(self.own_minimum)))
            tip = _("zypp.conf has a minimum of its own (download.min_download_speed): Zypp Desk keeps it and sets "
                    "none. Change it in zypp.conf.")
        elif self.ctx.settings.get("test_mirrors", True):
            self.speed.setText(pgettext("speed", "Automatic"))
            tip = _("After the test of the servers, Zypp Desk sets a minimum for that download only, from the speeds "
                    "it measured. A server that stays slower for a minute is left for the next one; if every server is "
                    "that slow, it downloads once more without a minimum.")
            last = (self.last or {}).get("min_speed") if isinstance(getattr(self, "last", None), dict) else None
            if last:
                tip += "\n" + _("Last time: {speed}.").format(speed=mirrors.kb_text(last))
        else:
            self.speed.setText(pgettext("speed", "None"))
            tip = _("Without the test of the servers, Zypp Desk sets no minimum: zypper keeps a slow server.")
        self.speed.setToolTip(tip)
        self.speed_row.set_tip(tip)
        self.speed_row.title.setToolTip(tip)

    def _show(self):
        from .mirrorsdlg import show_results
        show_results(self.window(), mirrors.load(), self.ctx.settings)

    def _test_now(self):
        import functools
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
            from .mirrorsdlg import show_results
            show_results(self.window(), result, self.ctx.settings)

    # ------------------------------------------------------------------ download ahead (root, through the helper)
    def _ahead_toggled(self, on):
        from .notifysettings import _ahead
        step = Step("download-ahead", ["on" if on else "off"], root=True)
        if not ask_download_ahead(self, on, step):
            _quietly(self.sw_ahead, _ahead())
            return
        started = self.ctx.run([step], _("Download updates ahead"), on_done=lambda _ok: self._ahead_done())
        if started is False:
            _quietly(self.sw_ahead, _ahead())

    def _ahead_done(self):
        if not shiboken6.isValid(self):
            return
        from .notifysettings import _ahead
        _quietly(self.sw_ahead, _ahead())
        self.ahead_done()

    def ahead_done(self):
        """(SettingsPage: the timer's tooltip says whether it downloads too.)"""


# ================================================================== The terminal
class TerminalCard(SettingsCard):
    def __init__(self, ctx, parent=None):
        super().__init__(pgettext("settings", "The terminal"), "utilities-terminal", parent)
        self.ctx = ctx
        s = ctx.settings
        self.sw_show = _switch(s.get("show_terminal", True), _("zypper's own output, under the page: what it says, "
                                                               "line by line. The same as “Show the terminal” at "
                                                               "the top right."), self)
        self.add(OptionRow(_("Show what zypper says"), _("under the page, from the first time something runs"),
                           [self.sw_show], parent=self))
        self.sw_fold = _switch(s.get("fold_repeated_lines", True), _("A line that zypper repeats many times in a row "
                                                                     "shows once, with how many times."), self)
        self.add(OptionRow(_("Fold a line repeated many times in a row into one"), "", [self.sw_fold], parent=self))
        self.fold = self.sw_fold  # (the name of 1.3.1)
        self.sw_show.toggled.connect(self._show_toggled)
        self.sw_fold.toggled.connect(self._fold_toggled)
        self._hooked = None
        # "Show the terminal" of the status line is the same setting; the window makes it after its pages
        QTimer.singleShot(0, self._hook)

    def _hook(self):
        if not shiboken6.isValid(self):
            return
        toggle = getattr(self.ctx, "term_toggle", None)
        if toggle is None or toggle is self._hooked:
            return
        self._hooked = toggle
        toggle.toggled.connect(self._follow)  # (only a click on it changes the setting)
        # the setting, not whether the terminal shows now: it is hidden until something runs or it is asked for
        _quietly(self.sw_show, self.ctx.settings.get("show_terminal", True))

    def _follow(self, on):
        if shiboken6.isValid(self):
            _quietly(self.sw_show, on)

    def _show_toggled(self, on):
        toggle = getattr(self.ctx, "term_toggle", None)
        if toggle is not None:
            toggle.setChecked(on)  # the window saves it and shows or hides the terminal
        else:
            self.ctx.settings["show_terminal"] = bool(on)
            self.ctx.settings.save()

    def _fold_toggled(self, on):
        self.ctx.settings["fold_repeated_lines"] = bool(on)
        self.ctx.settings.save()
        term = getattr(self.ctx, "terminal", None)
        if term is not None:
            term.view.fold = bool(on)

    def sync(self):
        self._hook()
        _quietly(self.sw_show, self.ctx.settings.get("show_terminal", True))
        _quietly(self.sw_fold, self.ctx.settings.get("fold_repeated_lines", True))


# ================================================================== The administrator password
class PasswordCard(SettingsCard):
    """Once, until the window closes (adminsession.py); once, until some minutes go by without changes; or each time it
    is needed, as polkit says."""

    def __init__(self, ctx, parent=None):
        super().__init__(pgettext("settings", "Administrator password"), "dialog-password", parent)
        self.ctx = ctx
        self.group = QButtonGroup(self)
        self.radios = {}
        n = adminsession.IDLE_S // 60
        for key, title, sub in (
                ("window", _("Once, until you close the window"),
                 _("like YaST: asked at the first change; then the changes go without asking")),
                ("idle", ngettext("Once, until {n} minute without changes", "Once, until {n} minutes without changes",
                                  n).format(n=n),
                 _("the same, but it closes by itself if you leave the window open")),
                ("each", _("Each time it is needed"),
                 _("remembered 5 minutes for the usual changes; a key, a new repository or an .rpm file always ask"))):
            rb = QRadioButton(self)
            rb.setToolTip(_("From the next change on. If root mode is open, it closes."))
            self.group.addButton(rb)
            self.radios[key] = rb
            row = OptionRow(title, sub, [rb], parent=self)
            # a screen reader says of what it is a choice, and what the choice means
            rb.setAccessibleName(f"{self.title_text}: {title}")
            rb.setAccessibleDescription(sub)
            lay = row.layout()  # the round button at the left, as in the other lists of choices
            lay.removeWidget(rb)
            lay.insertWidget(0, rb, 0, Qt.AlignmentFlag.AlignTop)
            self.add(row)
        self.reload()
        for key, rb in self.radios.items():
            rb.toggled.connect(lambda on, k=key: on and self._chosen(k))

    def reload(self):
        now = self.ctx.settings.get("admin_session", "window")
        rb = self.radios.get(now, self.radios["window"])
        for b in self.radios.values():
            b.blockSignals(True)
        rb.setChecked(True)
        for b in self.radios.values():
            b.blockSignals(False)

    def _chosen(self, key):
        self.ctx.settings["admin_session"] = key
        self.ctx.settings.save()
        self.ctx.apply_admin_mode()


# ================================================================== The language
class LanguageCard(SettingsCard):
    """The language of Zypp Desk when it is not the computer's. Every text is read as the window starts, so it counts
    from the next time; the icon of the tray starts again now."""

    def __init__(self, ctx, parent=None):
        super().__init__(pgettext("settings", "Language"), "preferences-desktop-locale", parent)
        self.ctx = ctx
        self.box = QComboBox(self)
        self.box.addItem(_("The computer's ({language})").format(language=self._name(i18n.computer_language())), "")
        for code in sorted(i18n.available(), key=lambda c: self._name(c).lower()):
            self.box.addItem(self._name(code), code)
        self.box.setCurrentIndex(max(0, self.box.findData(ctx.settings.get("language") or "")))
        self.box.setToolTip(_("The language of Zypp Desk, of what zypper says in its terminal and of the help."))
        wheel_guard(self.box)
        self.add(OptionRow(_("Language of Zypp Desk"), _("from the next time you open the window"), [self.box], parent=self))
        self.box.currentIndexChanged.connect(lambda i: self._set(self.box.itemData(i)))

    @staticmethod
    def _name(code):
        # (Qt says "español de España" and "American English" for these two)
        name = {"en": "English", "es": "Español"}.get(code) or QLocale(code).nativeLanguageName()
        return name[:1].upper() + name[1:] if name else code

    def _set(self, code):
        self.ctx.settings["language"] = code
        self.ctx.settings.save()
        if not host.is_remote() and tray.tray_running():
            tray.poke("quit")
            QTimer.singleShot(1500, lambda: tray.tray_running() or tray.start_tray())


# ================================================================== Another computer
class AnotherCard(SettingsCard):
    def __init__(self, ctx, parent=None):
        super().__init__(pgettext("settings", "Another computer"), "network-workgroup", parent)
        self.ctx = ctx
        self.connect_btn = button(_("Another computer…"), "computer-laptop", self._connect, parent=self)
        from .remote import mode_of
        if mode_of(ctx) == "window":
            self.connect_btn.setEnabled(False)
            self.connect_btn.setToolTip(_("This window already shows another computer: close it to look after a "
                                          "different one."))
        else:
            self.connect_btn.setToolTip(_("Choose another computer at home and how to look after it: its own window "
                                          "here, or this window over SSH. Nothing changes until you connect."))
        self.add(OptionRow(_("Look after another computer at home"), _("over SSH"), [self.connect_btn], parent=self))
        self.save_btn = button(_("Save this computer's software…"), "document-export", self._export, parent=self)
        self.save_btn.setToolTip(_("Opens a window to choose what goes in the file and where to save it. Nothing "
                                   "changes on this computer."))
        self.open_btn = button(_("Open another computer's file…"), "document-import", self._import, parent=self)
        self.open_btn.setToolTip(_("Choose a file saved on another computer: Zypp Desk shows what it has. The changes "
                                   "to the system you choose are prepared in the bar at the bottom and run when you "
                                   "press “Do it now…”; the routine, the protected apps and the programs from the web "
                                   "change as soon as you answer."))
        row = self.add(OptionRow(_("Move to another computer"),
                                 _("the repositories, programs and settings, in a .zdesk file; no passwords or "
                                   "documents"), [self.save_btn, self.open_btn], below=True, parent=self))
        row.set_tip(_("Save in a file the repositories, programs and settings of this computer. On the other "
                      "computer, open the file with Zypp Desk: the changes to the system are prepared in the bar at "
                      "the bottom, for you to look at before you press “Do it now…”; the routine, the protected apps "
                      "and the programs from the web change as soon as you answer. The file has no passwords or "
                      "documents."))

    def _connect(self):
        from .remote import ConnectDialog
        ConnectDialog.open(self.ctx, None)

    def _export(self):
        from .migrate import open_export
        open_export(self.ctx, self)

    def _import(self):
        from .migrate import open_import
        open_import(self.ctx, self)


# ================================================================== For experts
class ZyppConfDialog(QDialog):
    """zypp.conf, how zypper works inside: the card of 1.3.1 (zyppconf.ZyppConfCard) in a window of its own. Its
    changes are prepared in the bar at the bottom."""

    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("How zypper works"))
        from .zyppconf import ZyppConfCard
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 10)
        sa = QScrollArea(self)
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        holder = QWidget()
        hv = QVBoxLayout(holder)
        hv.setContentsMargins(0, 0, 0, 0)
        self.card = ZyppConfCard(ctx, holder)
        hv.addWidget(self.card)
        hv.addStretch(1)
        sa.setWidget(holder)
        stop_only_if_it_scrolls(sa)
        lay.addWidget(sa, 1)
        foot = QHBoxLayout()
        foot.addWidget(small(muted(_("Each button prepares the change in the bar at the bottom; nothing changes until "
                                     "you confirm it."), self)), 1)
        close = button(_("Close"), None, self.accept, parent=self)
        close.setToolTip(_("Closes this window. What you prepared stays in the bar at the bottom."))
        close.setDefault(True)
        close.setFocus(Qt.FocusReason.OtherFocusReason)  # where it shows, not on the text
        foot.addWidget(close)
        lay.addLayout(foot)
        self.resize(840, 680)  # the card is at most 800 px wide


class ExpertsCard(SettingsCard):
    def __init__(self, ctx, parent=None):
        super().__init__(pgettext("settings", "For experts"), "utilities-terminal", parent)
        self.ctx = ctx
        self.dialog = ZyppConfDialog(ctx, self)  # made once: its card reads zypp.conf now, in a thread
        self.zconf = self.dialog.card
        self.expert_btn = button(_("Open Expert"), "utilities-terminal", lambda: self._go("expert"), parent=self)
        self.expert_btn.setToolTip(_("Opens Expert: every zypper command with its options, as a form, to copy, "
                                     "simulate, prepare or run."))
        self.add(OptionRow(_("All of zypper's commands"), _("Expert"), [self.expert_btn], parent=self))
        self.zconf_btn = button(_("Change zypp.conf…"), "configure", self._zypp_conf, parent=self)
        self.zconf_btn.setToolTip(_("Opens a window with a few zypp.conf settings in plain words: recommended "
                                    "packages, kernels to keep, connections, speed, vendor change. A change is "
                                    "prepared in the bar at the bottom.") + "\n" + zyppconf.DROPIN)
        self.add(OptionRow("zypp.conf", _("how zypper works inside, for every program"), [self.zconf_btn],
                           parent=self))
        self.help_btn = button(_("Open the Help"), "help-contents", lambda: self._go("help"), parent=self)
        self.help_btn.setToolTip(_("Opens the Help of Zypp Desk (F1)."))
        self.add(OptionRow(_("Help"), "F1", [self.help_btn], parent=self))
        self.about_btn = button(_("Open About"), "help-about", lambda: self._go("about"), parent=self)
        self.about_btn.setToolTip(_("Opens About: the version, the license and who made Zypp Desk."))
        self.add(OptionRow(_("About Zypp Desk"), _("{version} · credits").format(version=VERSION), [self.about_btn],
                           parent=self))

    def _go(self, key):
        go = getattr(self.ctx, "go", None)
        if go is not None:
            go(key)

    def _zypp_conf(self):
        self.zconf.reload()
        self.dialog.exec()


__all__ = ["AnotherCard", "DownloadsCard", "ExpertsCard", "InstallCard", "NotificationsCard", "TerminalCard",
           "ZyppConfDialog", "ask_download_ahead"]
