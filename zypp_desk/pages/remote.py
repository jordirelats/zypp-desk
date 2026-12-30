# SPDX-License-Identifier: GPL-3.0-or-later
"""Another computer at home (02/12/2026): the pieces of the window (maquetes remot-v1, approved by the owner).

 - Switcher: at the top of the sidebar, which computer this window looks after; a click opens its menu.
 - RemoteBand: over the page, always, when the window is about another computer (blue).
 - ConnectDialog: "Look after another computer": which one, which way, and the test of the connection.
 - ask_password: the administrator password of the other computer, asked by Zypp Desk (from afar nobody else can ask it).

The logic (ssh, the test, the key, waypipe) is in remote.py and host.py.
"""

import os
import time

from PySide6.QtCore import QProcess, QProcessEnvironment, Qt, QTimer
from PySide6.QtWidgets import (QAbstractButton, QButtonGroup, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel,
                               QLineEdit, QMenu, QRadioButton, QSizePolicy, QVBoxLayout, QWidget)

from .. import VERSION, adminsession, host, question, remote, tasks
from ..i18n import _, dots
from ..ui import button, icon, mono
from ..wheelguard import guard as wheel_guard

BLUE_RGB = "41,128,185"


def _small(text, muted=True, bold=False, selectable=False, font=None):
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.TextFormat.PlainText)  # names come from the network
    lbl.setWordWrap(True)
    f = font or lbl.font()
    f.setPointSizeF(f.pointSizeF() * 0.92)
    f.setBold(bold)
    lbl.setFont(f)
    if muted:
        lbl.setStyleSheet("color: palette(placeholder-text);")
    if selectable:
        lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return lbl


def mode_of(win):
    """None (this computer), "window" (this window runs here and is shown on another computer: way 1) or "ssh" (this
    window looks after another computer: way 2)."""
    if host.is_remote():
        return "ssh"
    if remote.seen_from():
        return "window"
    return None


def computer_name(win):
    """The name of the computer this window looks after, as the band and the questions say it."""
    mode = mode_of(win)
    if mode == "ssh":
        return host.name()
    if mode == "window":
        return remote.this_computer()
    return remote.this_computer()


# ------------------------------------------------------------------ the band
class RemoteBand(QFrame):
    """Over the page while the window is about another computer: which one, and how. Not closable."""

    def __init__(self, win, parent=None):
        super().__init__(parent)
        self.win = win
        self.setObjectName("remoteband")
        self.setStyleSheet(f"QFrame#remoteband {{ border: 1px solid rgba({BLUE_RGB},0.7); border-radius: 10px;"
                           f" background: rgba({BLUE_RGB},0.12); }}")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 8, 8)
        lay.setSpacing(12)
        pic = QLabel(self)
        pic.setPixmap(icon("computer-laptop", "computer").pixmap(32, 32))
        lay.addWidget(pic)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = QLabel(self)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        f = self.title.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 1.08)
        self.title.setFont(f)
        col.addWidget(self.title)
        self.detail = QLabel(self)
        self.detail.setTextFormat(Qt.TextFormat.PlainText)
        self.detail.setWordWrap(True)
        self.detail.setStyleSheet("color: palette(placeholder-text);")
        col.addWidget(self.detail)
        lay.addLayout(col, 1)
        mode = mode_of(win)
        name = computer_name(win)
        if mode == "window":
            self.title.setText(_("This window belongs to the computer {computer}").format(computer=name))
            self.detail.setText(_("You see it on this computer through SSH (from {address}). Everything you do here "
                                  "is done on {computer}, and the password it asks for is that computer's.").format(
                address=remote.seen_from(), computer=name))
            b = button(_("Close the connection"), "network-disconnect", win.close)
            b.setToolTip(_("Closes this window. Nothing changes on {computer}. If something is running, it asks "
                           "first.").format(computer=name))
        else:
            self.title.setText(_("You are working on {computer}").format(computer=name))
            self.detail.setText(_("This window belongs to this computer, but what you see and what you change belong "
                                  "to {computer}: the commands go there over SSH ({dest}).").format(
                computer=name, dest=host.target()["dest"]))
            b = button(_("Back to this computer"), "go-previous", lambda: back_home(win))
            b.setToolTip(_("Leaves {computer} and looks after this computer again. If there are prepared changes "
                           "for {computer}, it asks first.").format(computer=name))
        lay.addWidget(b)
        self.button = b


def back_home(win):
    """Way 2: the window of this computer (the one that is open, or a new one), and this one closes."""
    from ..tray import open_main
    if win.close():  # it asks first when something runs or the queue holds changes
        open_main([])


# ------------------------------------------------------------------ the switcher at the top of the sidebar
class Switcher(QAbstractButton):
    """Which computer this window looks after. A click (or Space, Enter) opens the menu. compact: one line (the top
    row of the window), the second line in the tooltip. A button: a screen reader says its name, and a click counts
    only when the mouse is let go on it."""

    def __init__(self, win, parent=None, compact=False):
        super().__init__(parent)
        self.win = win
        self.setObjectName("switcher")
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        mode = mode_of(win)
        if mode:
            self.setStyleSheet(f"QAbstractButton#switcher {{ border: 1px solid rgba({BLUE_RGB},0.7); border-radius: 8px;"
                               f" background: rgba({BLUE_RGB},0.14); }}"
                               f"QAbstractButton#switcher:pressed {{ background: rgba({BLUE_RGB},0.28); }}"
                               "QAbstractButton#switcher:focus { border: 2px solid palette(highlight); }")
        else:
            self.setStyleSheet("QAbstractButton#switcher { border: 1px solid rgba(127,140,141,0.40); border-radius: 8px; }"
                               "QAbstractButton#switcher:hover { background: rgba(39,174,96,0.10); }"
                               "QAbstractButton#switcher:pressed { background: rgba(39,174,96,0.28); }"
                               "QAbstractButton#switcher:focus { border: 2px solid palette(highlight); }")
        h = QHBoxLayout(self)
        h.setContentsMargins(8, 0 if compact else 5, 8, 0 if compact else 5)
        h.setSpacing(6 if compact else 8)
        if compact:
            self.setFixedHeight(32)
        pic = QLabel(self)
        pic.setPixmap(icon("computer-laptop", "computer").pixmap(18 if compact else 26, 18 if compact else 26))
        h.addWidget(pic)
        v = QVBoxLayout()
        v.setSpacing(0)
        if mode == "ssh":
            name, sub = host.name(), _("from afar · over SSH")
        elif mode == "window":
            name, sub = remote.this_computer(), _("from afar · its own window")
        else:
            name, sub = _("This computer"), _("the one you are at")
        self.name_lbl = QLabel(name, self)
        self.name_lbl.setTextFormat(Qt.TextFormat.PlainText)
        f = self.name_lbl.font()
        f.setBold(True)
        self.name_lbl.setFont(f)
        v.addWidget(self.name_lbl)
        if not compact:
            v.addWidget(_small(sub))
        h.addLayout(v, 1)
        h.addWidget(QLabel("▾", self))
        tip = _("Which computer you look after. Click to choose another computer at home (over SSH).")
        self.setToolTip(f"{name} ({sub})\n{tip}" if compact else tip)
        self.setAccessibleName(name)
        self.setAccessibleDescription(f"{sub}. {tip}")
        self.clicked.connect(lambda _c=False: self.open_menu())

    def paintEvent(self, ev):
        from .frame import paint_styled
        paint_styled(self)

    def keyPressEvent(self, ev):
        # Space presses it like any button; Enter too
        if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not ev.isAutoRepeat():
            self.click()
            return
        super().keyPressEvent(ev)

    def build_menu(self):
        win = self.win
        menu = QMenu(self)
        mode = mode_of(win)
        if mode == "window":
            a = menu.addAction(icon("network-disconnect"), _("Close the connection (this window)"))
            a.triggered.connect(win.close)
            return menu
        here = menu.addAction(icon("computer-laptop"), _("This computer"))
        here.setCheckable(True)
        here.setChecked(mode is None)
        if mode == "ssh":
            here.triggered.connect(lambda: back_home(win))
        known = [c for c in remote.known(win.settings)
                 if not (mode == "ssh" and remote.dest_of(c.get("user"), c["address"]) == host.target()["dest"])]
        if known:
            menu.addSection(_("Other computers at home"))
            for c in known:
                a = menu.addAction(icon("computer-laptop"), dots(c.get("name") or c["address"]))
                a.setToolTip(remote.dest_of(c.get("user"), remote.with_port(c["address"], c.get("port"))))
                a.triggered.connect(lambda _c=False, c=c: ConnectDialog.open(win, c))
        menu.addSeparator()
        a = menu.addAction(icon("list-add"), _("Another computer…"))
        a.triggered.connect(lambda: ConnectDialog.open(win, None))
        return menu

    def open_menu(self):
        menu = self.build_menu()
        menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        menu.deleteLater()


# ------------------------------------------------------------------ "Look after another computer"
def _radio_card(title, detail, on):
    f = QFrame()
    f.setObjectName("rcard")
    v = QVBoxLayout(f)
    v.setContentsMargins(12, 8, 12, 9)
    v.setSpacing(2)
    r = QRadioButton(title)
    rf = r.font()
    rf.setBold(True)
    r.setFont(rf)
    r.setChecked(on)
    v.addWidget(r)
    d = _small(detail)
    d.setContentsMargins(26, 0, 0, 0)
    v.addWidget(d)
    f.radio, f.detail = r, d

    def paint(checked):
        border = "palette(highlight)" if checked else "rgba(127,140,141,0.40)"
        bg = "rgba(61,174,233,0.08)" if checked else "transparent"
        f.setStyleSheet(f"QFrame#rcard {{ border: 1px solid {border}; border-radius: 10px; background: {bg}; }}")
    r.toggled.connect(paint)
    paint(on)
    f.mousePressEvent = lambda ev: r.setChecked(True)
    return f


def _note(kind, title, text, buttons=()):
    """A coloured note as question.box, with buttons at its right."""
    color = {"info": question.BLUE, "warn": question.ORANGE, "error": question.RED, "ok": question.GREEN}[kind]
    f = question._frame("rnote_" + kind, color)
    h = QHBoxLayout(f)
    h.setContentsMargins(12, 8, 10, 8)
    v = QVBoxLayout()
    v.setSpacing(2)
    if title:
        v.addWidget(question.label(title, bold=True))
    if isinstance(text, (list, tuple)):
        for t in text:
            v.addWidget(t if isinstance(t, QWidget) else question.label(t, small=True))
    elif text:
        v.addWidget(question.label(text, small=True))
    h.addLayout(v, 1)
    for b in buttons:
        h.addWidget(b, 0, Qt.AlignmentFlag.AlignVCenter)
    return f


WAYS = ("window", "ssh")


class ConnectDialog(question.Question):
    """Which computer, which way (its window with waypipe, or this window over SSH), and the test of the connection.
    "Test the connection" stays in the question; the green-less "Connect…" tests first when it was not tested."""

    _open = None

    @classmethod
    def open(cls, win, computer=None):
        if cls._open is not None:
            cls._open.raise_()
            cls._open.activateWindow()
            return
        dlg = cls(win, computer)
        cls._open = dlg
        try:
            dlg.exec()
        finally:
            cls._open = None
            dlg.deleteLater()

    def __init__(self, win, computer=None):
        computer = computer or {}
        form = QWidget()
        g = QGridLayout(form)
        g.setContentsMargins(0, 0, 0, 0)
        g.setHorizontalSpacing(10)
        g.setVerticalSpacing(6)
        l_addr = QLabel(_("Computer:"))
        g.addWidget(l_addr, 0, 0)
        addr = QComboBox()
        addr.setEditable(True)
        addr.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        addr.setMinimumWidth(260)
        wheel_guard(addr)  # (the wheel in passing chose another computer)
        addr.lineEdit().setPlaceholderText(_("for example laptop.local"))
        # a screen reader says what the field is (its label), not only "editable text"
        l_addr.setBuddy(addr)
        addr.setAccessibleName(_("Computer"))
        addr.lineEdit().setAccessibleName(_("Computer"))
        addr.setAccessibleDescription(_("its name or address on the home network, for example laptop.local"))
        g.addWidget(addr, 0, 1)
        where = _small("")
        g.addWidget(where, 0, 2)
        l_user = QLabel(_("User:"))
        g.addWidget(l_user, 1, 0)
        user = QLineEdit(computer.get("user") or os.environ.get("USER") or "")
        l_user.setBuddy(user)
        user.setAccessibleName(_("User"))
        user.setAccessibleDescription(_("your user on that computer"))
        g.addWidget(user, 1, 1)
        g.addWidget(_small(_("your user on that computer")), 1, 2)
        g.setColumnStretch(2, 1)
        how = QLabel(_("How do you want to work on it?"))
        f = how.font()
        f.setBold(True)
        how.setFont(f)
        way = computer.get("way") if computer.get("way") in WAYS else "window"
        c1 = _radio_card(_("Open its window"), "", way == "window")
        c2 = _radio_card(_("Work on it from this window"), "", way == "ssh")
        result = QWidget()
        rv = QVBoxLayout(result)
        rv.setContentsMargins(0, 0, 0, 0)
        rv.setSpacing(8)
        super().__init__(
            win, _("Look after another computer"), window_title=_("Another computer"), icon_name="computer-laptop",
            lead=_("Zypp Desk can look after another computer at home through SSH, without opening anything to the "
                   "internet."),
            extra=[form, how, c1, c2, result], commands_=[("-", ["-"])], password=False, queue=True, width=700,
            help_topic="remote",
            buttons=[("no", _("Not yet"), False),
                     ("test", _("Test the connection"), False,
                      _("Checks whether the computer answers, whether it lets you in with your key, and whether it "
                        "has Zypp Desk and waypipe. Nothing changes on it.")),
                     ("yes", _("Connect"), True, "")])
        self.win = win
        self.addr, self.user, self.where = addr, user, where
        self.cards = {"window": c1, "ssh": c2}
        self.ways = QButtonGroup(self)  # one or the other (each sits in a card of its own)
        self.ways.addButton(c1.radio)
        self.ways.addButton(c2.radio)
        self.result_box = rv
        self.probed = None  # (user, what the address field says, way-independent result)
        self.copied = None  # (user, the field): your key was copied there in this question
        self.busy = False
        self.connect_after = False
        self._fill_addresses(computer)
        addr.currentTextChanged.connect(self._changed)
        user.textChanged.connect(self._changed)
        c1.radio.toggled.connect(self._changed)
        self._changed()
        self._show_hint()
        tasks.run_async(remote.discover, on_done=self._discovered)

    # ------------------------------------------------------------ the fields
    def _fill_addresses(self, computer):
        """The computers you connected to first, then the hosts of ~/.ssh/config and the ones found on the network
        (_discovered), in the list. Only a computer you connected to before is written in the field: a host of
        ~/.ssh/config may be anything (a router, a server at work)."""
        seen = set()
        known = remote.known(self.win.settings)
        for c in known:
            if c["address"] not in seen:
                seen.add(c["address"])
                self.addr.addItem(icon("computer-laptop"), remote.with_port(c["address"], c.get("port")),
                                  c.get("name") or "")
        for h in remote.ssh_config_hosts():
            if h not in seen:
                seen.add(h)
                self.addr.addItem(icon("network-server"), h, "")
        first = computer if computer.get("address") else (known[0] if known else {})
        self.addr.setCurrentText(remote.with_port(first.get("address") or "", first.get("port")))

    def _discovered(self, found, error):
        if error or not found:
            return
        current = self.addr.currentText()
        have = {self.addr.itemText(i) for i in range(self.addr.count())}
        for c in found:
            if c["address"] not in have:
                self.addr.addItem(icon("network-workgroup", "computer"), c["address"], c["name"])
        if self.addr.currentText() != current:  # the first item of an empty list would take the field
            self.addr.setEditText(current)
        self._changed()

    def typed(self):
        return self.addr.currentText().strip()

    def address(self):
        """The computer, without the port that may be written after it (server.local:2222)."""
        return remote.split_port(self.typed())[0]

    def port(self):
        """The SSH port: the one written after the address, else the one remembered for it; None is ssh's own."""
        a, port = remote.split_port(self.typed())
        if port:
            return port
        return next((c.get("port") for c in remote.known(self.win.settings) if c["address"] == a), None)

    def user_name(self):
        return self.user.text().strip()

    def way(self):
        return "window" if self.cards["window"].radio.isChecked() else "ssh"

    def name(self):
        """How to call it: its own host name once tested, else what the list knows, else its address."""
        if self.probed and self.probed[:2] == (self.user_name(), self.typed()) and self.probed[2].get("name"):
            return self.probed[2]["name"]
        i = self.addr.findText(self.typed())
        known = self.addr.itemData(i) if i >= 0 else ""
        return known or self.address().split(".")[0] or _("the other computer")

    def _changed(self, *_a):
        a, u, name = self.address(), self.user_name(), self.name()
        i = self.addr.findText(a)
        known = self.addr.itemData(i) if i >= 0 else ""
        if any(c["address"] == a for c in remote.known(self.win.settings)):
            self.where.setText(_("you connected to it before"))
        elif known:
            self.where.setText(_("{name}, found on the home network").format(name=known))
        else:
            self.where.setText("")
        # (no name yet: "it", not "the other computer" as if it were one)
        self.cards["window"].detail.setText(
            _("The Zypp Desk of {computer}, in a window here, as if you were sitting at it. It does everything. waypipe is "
              "needed on both computers.").format(computer=name) if a else
            _("Its own Zypp Desk, in a window here, as if you were sitting at it. It does everything. waypipe is needed on "
              "both computers."))
        self.cards["ssh"].detail.setText(
            _("This window uses the zypper of {computer}. Lighter on a slow connection, but “Programs from the web” and "
              "“Own installers” are not there.").format(computer=name) if a else
            _("This window uses the zypper of the other computer. Lighter on a slow connection, but “Programs from the "
              "web” and “Own installers” are not there."))
        dest = remote.dest_of(u, a) if a else "user@computer"
        self.set_commands([(_("Open its window:"), [" ".join(remote.window_command(u, a or "computer")[:2]) + " "
                                                    + dest + " zypp-desk"]),
                           (_("Work on it from this window:"), [f"ssh {dest} zypper …"])],
                          _("The command each way uses:"))
        yes = self.buttons["yes"]
        yes.setText(_("Connect to {computer}").format(computer=name) if a else _("Connect"))
        if self.way() == "window":
            tip = _("Opens the window of {computer} here. Nothing changes on this computer or on that one.")
        else:
            tip = _("Opens a window of this computer that works on {computer}. Nothing changes on either computer.")
        yes.setToolTip(tip.format(computer=name) if a else "")
        tested = self.probed and self.probed[:2] == (u, self.typed())
        if not tested and self.probed is not None and not self.busy:
            self._show_hint()
        elif tested:
            self._show_result(self.probed[2])
        self._buttons()

    def _buttons(self):
        ok = bool(self.address()) and remote.valid_dest(self.user_name(), self.address())
        self.buttons["test"].setEnabled(ok and not self.busy)
        self.buttons["yes"].setEnabled(ok and not self.busy and self._ready_or_untested())

    def _ready_or_untested(self):
        tested = self.probed and self.probed[:2] == (self.user_name(), self.typed())
        return not tested or self._ready(self.probed[2])[0]

    # ------------------------------------------------------------ the result
    def _clear_result(self):
        while self.result_box.count():
            w = self.result_box.takeAt(0).widget()
            if w is not None:
                w.hide()
                w.deleteLater()

    def _set_result(self, *widgets):
        self._clear_result()
        for w in widgets:
            self.result_box.addWidget(w)
        self.refit()

    def _show_hint(self):
        self._set_result(_small(_("“Test the connection” checks whether the computer answers and lets you in with "
                                  "your key. It changes nothing.")))

    def _ready(self, res):
        """(can connect this way, what is missing)."""
        if res.get("state") != "ok":
            return False, ""
        if self.way() == "window":
            if not res["app"]:
                return False, "app"
            if not res["waypipe_remote"]:
                return False, "waypipe_remote"
            if not res["waypipe_local"]:
                return False, "waypipe_local"
            return True, ""
        if not (res["zypper"] and res["python"]):
            return False, "zypper"
        return True, ""

    def _show_result(self, res):
        name, a = self.name(), self.address()
        state = res.get("state")
        if state == "ok":
            lines = [_("{computer} answers over SSH and lets you in with your key, without a password.").format(
                computer=name)]
            if res["helper"]:
                lines.append(_("It has Zypp Desk {version}.").format(version=res["helper"]))
            else:
                lines.append(_("It does not have Zypp Desk."))
            if res["waypipe_remote"] and res["waypipe_local"]:
                lines.append(_("Both computers have waypipe."))
            widgets = [_note("ok", "✓ " + _("Connection tested"), " ".join(lines))]
            ready, missing = self._ready(res)
            if self.way() == "window":
                if missing == "app":
                    widgets.append(_note("warn", None, _("{computer} does not have Zypp Desk, so its window cannot be "
                                                         "opened. Work on it from this window instead.").format(
                        computer=name)))
                elif missing == "waypipe_remote":
                    b = button(_("Install it from this window…"), "list-add",
                               lambda: self._waypipe_there())
                    b.setToolTip(_("Opens a window of this computer that works on {computer}, with waypipe already "
                                   "looked up. Nothing is installed until you say yes.").format(
                        computer=name))
                    widgets.append(_note("warn", None, _("{computer} does not have waypipe.").format(computer=name),
                                         [b]))
                elif missing == "waypipe_local":
                    if mode_of(self.win) is None:
                        b = button(_("Prepare the installation of waypipe"), "list-add", self._waypipe_here)
                        b.setToolTip(_("Prepares the installation of waypipe on this computer, in the bar at the "
                                       "bottom. Nothing is installed until you press “Do it now…”."))
                        widgets.append(_note("warn", None, _("This computer does not have waypipe."), [b]))
                    else:
                        widgets.append(_note("warn", None, _("This computer does not have waypipe.")))
            else:
                if missing == "zypper":
                    widgets.append(_note("error", None, _("{computer} has no zypper or no Python 3: this window cannot "
                                                          "work on it.").format(computer=name)))
                elif not res["helper"]:
                    widgets.append(_note("warn", None, _("Without Zypp Desk on {computer}, this window can show what "
                                                         "it has, but it cannot change anything: the administrator "
                                                         "commands go through Zypp Desk's helper there.").format(
                        computer=name)))
                elif res["helper"] != VERSION:
                    widgets.append(_note("info", None, _("{computer} has Zypp Desk {theirs}; this window is {ours}. "
                                                         "Something may not work until both have the same "
                                                         "version.").format(computer=name, theirs=res["helper"],
                                                                            ours=VERSION)))
            self._set_result(*widgets)
            return
        if state == "new-host":
            scan = res.get("scan") or {}
            prints = scan.get("fingerprints") or []
            if not prints and scan.get("through"):
                self._set_result(_note("warn", None, _(
                    "ssh reaches {address} through another computer (~/.ssh/config), and Zypp Desk cannot read its key "
                    "from here. Connect to it once in a terminal (ssh {address}), accept its key there, and test the "
                    "connection again.").format(address=a)))
                return
            if not prints:
                self._set_result(_note("error", None, _("{address} does not show its key: Zypp Desk does not connect "
                                                        "to it.").format(address=a)))
                return
            b = button(_("I trust it"), "security-high", lambda: self._trust(scan))
            b.setToolTip(_("Keeps this key in ~/.ssh/known_hosts: from now on ssh checks that {computer} is always "
                           "this one.").format(computer=name))
            fp = _small(prints[0], muted=False, selectable=True, font=mono())
            self._set_result(_note("info", _("It is the first time you connect to {computer}").format(computer=name), [
                _("Check that its key is this one:"), fp,
                _small(_("On {computer}, this command shows it: ssh-keygen -lf "
                         "/etc/ssh/ssh_host_ed25519_key.pub").format(computer=name), selectable=True)], [b]))
            return
        if state == "changed-host":
            self._set_result(_note("error", _("The key of {computer} is not the one you knew").format(computer=name),
                                   _("Perhaps it was reinstalled; or someone pretends to be it. Zypp Desk does not "
                                     "connect. If you know why it changed, remove the old key in a terminal: "
                                     "ssh-keygen -R {address}").format(address=res.get("known_as") or a)))
            return
        if state == "no-key" and self.copied == (self.user_name(), self.typed()):
            # the key was copied and it still does not let you in: copying it again would change nothing
            if remote.key_asks_password():
                text = _("Your key is on {computer} now, but the key has a password of its own, and ssh cannot ask "
                         "for it from this window. Open the key for this session in a terminal (ssh-add), and test "
                         "the connection again.")
            else:
                text = _("Your key is on {computer} now, but it still does not let you in with the key alone. "
                         "Perhaps it asks for a second step (a code), or it does not accept keys. Zypp Desk can only "
                         "enter with a key and nothing else.")
            self._set_result(_note("warn", None, text.format(computer=name)))
            return
        if state == "no-key":
            b = button(_("Copy your key there…"), "dialog-password", self._copy_key)
            b.setToolTip(_("Puts your SSH key on {computer} (ssh-copy-id), so that from now on it lets you in "
                           "without a password. It asks first.").format(computer=name))
            self._set_result(_note("info", None, _("{computer} lets you in only with a password. Zypp Desk needs to "
                                                   "enter with your key.").format(computer=name), [b]))
            return
        texts = {
            "no-name": _("No computer called {address} was found. Check that it is on, and its name (for example "
                         "laptop.local, or laptop.local:2222 when its SSH is not on the usual port)."),
            "no-ssh": _("{address} answers, but SSH is not running there. On it, turn SSH on (sudo systemctl enable "
                        "--now sshd) and open the SSH port in the firewall of the home network."),
            "unreachable": _("{address} does not answer. Check that it is on and on the same network."),
        }
        if state in texts:
            text = texts[state].format(address=a)
            if state == "no-ssh" and not self.port():
                text += " " + _("If its SSH is on another port, write it after the name: {address}:2222.").format(
                    address=a)
            self._set_result(_note("warn", None, text))
        else:
            self._set_result(_note("error", None, _("It could not connect: {error}").format(
                error=res.get("message") or "?")))

    # ------------------------------------------------------------ actions
    def press(self, key):
        if key == "test":
            self._test()
            return
        if key == "yes":
            tested = self.probed and self.probed[:2] == (self.user_name(), self.typed())
            if not tested:
                self.connect_after = True
                self._test()
                return
            if self._ready(self.probed[2])[0]:
                self._connect()
            return
        super().press(key)

    _press = press

    def _test(self):
        u, a = self.user_name(), self.address()
        if not remote.valid_dest(u, a) or self.busy:
            return
        self.busy = True
        self._buttons()
        self._set_result(_small(_("Testing the connection with {address}…").format(address=a)))
        port, typed = self.port(), self.typed()

        def done(res, error):
            self.busy = False
            if error is not None:
                res = {"state": "error", "message": str(error)}
            self.probed = (u, typed, res)
            self._changed()
            if self.connect_after and res.get("state") == "ok" and self._ready(res)[0] and \
                    (u, typed) == (self.user_name(), self.typed()):
                self._connect()
            self.connect_after = False
        tasks.run_async(remote.probe, u, a, port, on_done=done)

    def _trust(self, scan):
        try:
            remote.trust_scanned(scan.get("raw") or "")
        except (OSError, ValueError) as e:
            self._set_result(_note("error", None, str(e)))
            return
        self._test()

    def _copy_key(self):
        u, a, name = self.user_name(), self.address(), self.name()
        cmds = []
        if remote.own_key() is None:
            cmds.append("ssh-keygen -t ed25519 -N \"\" -f ~/.ssh/id_ed25519")
        port, typed = self.port(), self.typed()
        cmds.append(" ".join(remote.copy_key_command(u, a, port)))
        extra = []
        if remote.own_key() is None:
            extra.append(question.box("info", _("You have no SSH key yet: Zypp Desk makes one (~/.ssh/id_ed25519), "
                                                "without a password of its own. Whoever can use your user on this "
                                                "computer will also be able to enter {computer}.").format(
                computer=name)))
        if not remote.askpass():
            question.Question(self, _("Copy your key there"), password=False, lead=_(
                "No program here can ask for the password in a window. Run this in a terminal, and then test the "
                "connection again:"), commands_=cmds, buttons=[("no", _("Close"), False)]).exec()
            return
        if not question.confirm(
                self, _("Copy your key to {computer}?").format(computer=name), _("Yes, copy it"),
                lead=_("{computer} will ask for your password on it ({user}) once, in a window. From then on, ssh lets "
                       "you in with your key.").format(computer=name, user=u),
                extra=extra, commands_=cmds, password=False):
            return
        self.busy = True
        self._buttons()
        self._set_result(_small(_("Copying your key to {computer}…").format(computer=name)))

        def work():
            if remote.own_key() is None:
                remote.make_key()
            return remote.copy_key(u, a, port)

        def done(result, error):
            self.busy = False
            ok, msg = result if result else (False, str(error))
            if ok:
                self.copied = (u, typed)
                self._test()
            else:
                self._set_result(_note("error", None, _("The key could not be copied: {error}").format(error=msg)))
                self._buttons()
        tasks.run_async(work, on_done=done)

    def _waypipe_here(self):
        from ..txqueue import Action
        self.win.queue.add(Action("install", "waypipe"))
        self.buttons["no"].setFocus()

    def _waypipe_there(self):
        u, a = self.user_name(), self.address()
        res = self.probed[2]
        remote.remember(self.win.settings, a, u, res.get("name") or self.name(), "ssh", self.port())
        start_this_window(self.win, u, a, res.get("name") or self.name(), self.port(), extra=["--search", "waypipe"])
        self.press("no")

    def _connect(self):
        u, a = self.user_name(), self.address()
        res = self.probed[2]
        name = res.get("name") or self.name()
        port = self.port()
        remote.remember(self.win.settings, a, u, name, self.way(), port)
        if self.way() == "window":
            open_its_window(self.win, u, a, name, port)
        else:
            start_this_window(self.win, u, a, name, port)
        super().press("yes")


# ------------------------------------------------------------------ starting the two ways
def _start_detached(program, args, env_extra=None, log=None):
    proc = QProcess()
    proc.setProgram(program)
    proc.setArguments(list(args))
    env = QProcessEnvironment.systemEnvironment()
    for k, v in (env_extra or {}).items():
        env.insert(k, v)
    proc.setProcessEnvironment(env)
    proc.setStandardInputFile(QProcess.nullDevice())
    if log:
        proc.setStandardOutputFile(str(log))
        proc.setStandardErrorFile(str(log))
    r = proc.startDetached()
    if isinstance(r, tuple):
        return bool(r[0]), (r[1] if len(r) > 1 else 0)
    return bool(r), proc.processId()


def _alive(pid):
    if not pid:
        return True  # unknown: say nothing
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    try:  # a child that ended and was not waited for yet
        with open(f"/proc/{pid}/stat", encoding="ascii", errors="replace") as f:
            return f.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return False


def _watch(win, pid, log, what):
    """A window started on its own that ends within a few seconds failed to start: say why (the end of its log)."""
    started = time.monotonic()

    def check():
        if _alive(pid):
            if time.monotonic() - started < 20:
                QTimer.singleShot(3000, check)
            return
        tail = ""
        try:
            tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-6:])
        except OSError:
            pass
        from ..ui import error_box
        error_box(win, what, _("It ended at once.") + ("\n\n" + tail if tail else ""))
    QTimer.singleShot(2500, check)


def open_its_window(win, user, address, name, port=None):
    """Way 1: waypipe ssh user@address zypp-desk, on its own (closing this window does not close it)."""
    cmd = remote.window_command(user, address, port)
    log = remote.log_path(address)
    ok, pid = _start_detached(cmd[0], cmd[1:], log=log)
    if not ok:
        from ..ui import error_box
        error_box(win, _("Open its window"), _("waypipe could not be started."))
        return
    _watch(win, pid, log, _("The window of {computer}").format(computer=name))


def start_this_window(win, user, address, name, port=None, extra=()):
    """Way 2: a window of this computer that works on the other one (zypp-desk --remote user@address)."""
    program, args, env = remote.this_window_command(user, address, name, port)
    log = remote.log_path(address)
    ok, pid = _start_detached(program, [*args, *extra], env, log=log)
    if ok:
        _watch(win, pid, log, _("Work on {computer}").format(computer=name))


def end_shared_connection():
    """Way 2, when the window closes: the shared ssh connection goes too (else it waits two minutes)."""
    t = host.target()
    if not t or not t.get("ctl"):
        return
    try:
        import subprocess
        subprocess.Popen(["ssh", "-o", f"ControlPath={t['ctl']}", "-O", "exit", t["dest"]],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


# ------------------------------------------------------------------ the password, when Zypp Desk asks for it
def _password_question(win, title, label, lead, info, commands, commands_title, yes_tip):
    """A question with a password field. Returns the password, or None (cancelled)."""
    field = QWidget()
    pv = QVBoxLayout(field)
    pv.setContentsMargins(0, 0, 0, 0)
    pv.setSpacing(4)
    lbl = QLabel(label)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    pv.addWidget(lbl)
    le = QLineEdit()
    le.setEchoMode(QLineEdit.EchoMode.Password)
    le.setMinimumWidth(320)
    row = QHBoxLayout()
    row.addWidget(le)
    row.addStretch(1)
    pv.addLayout(row)
    lbl.setBuddy(le)
    cmds = [c for c in commands if c] or None
    dlg = question.Question(
        win, title, window_title=_("Password"), icon_name="dialog-password", lead=lead,
        extra=[field, question.box("info", info)], commands_=cmds, commands_title=commands_title if cmds else None,
        password=False, width=620,
        buttons=[("no", _("Cancel"), False, _("Does nothing. What was prepared stays prepared.")),
                 ("yes", _("Continue"), True, yes_tip)])
    for b in dlg.buttons.values():  # Enter in the field answers; no button takes it first
        b.setDefault(False)
        b.setAutoDefault(False)
    le.returnPressed.connect(lambda: le.text() and dlg.press("yes"))
    QTimer.singleShot(0, le.setFocus)
    try:
        # it comes in the middle of a job: while you write somewhere else it waits (the letters would go to its field)
        key = dlg.exec() if question.comes_alone(dlg, deaf=False) else None
        return le.text() if key == "yes" else None
    finally:
        le.clear()
        dlg.deleteLater()


def _session_words():
    """What the password opens, when it is the administrator session's (adminsession.py); "" when it is only for the
    commands shown."""
    if adminsession.STATE.mode == "each":
        return ""
    return _("It is asked once: {until}. Until then, its changes go without asking.").format(
        until=adminsession.until_words())


def ask_password(win, prompt, commands, computer, user=None):
    """The password of the other computer (maqueta D of 02/12/2026). user: whose (root, or an administrator's own
    where the administrators are a group). Returns the password, or None (cancelled)."""
    shown = prompt.strip()
    if user in (None, "", "root"):
        title, label = _("Root password of {computer}"), _("Root password of {computer}:")
    else:
        title, label = _("Password for {user} on {computer}"), _("Password for {user} on {computer}:")
    if not shown or shown.lower().startswith("password"):
        shown = label.format(user=user, computer=computer)
    return _password_question(
        win, title.format(user=user, computer=computer), shown,
        _("To make these changes on {computer} you have to be its administrator. You are working on it from "
          "afar, and its desktop cannot ask you: Zypp Desk asks instead.").format(computer=computer),
        _("It travels encrypted over SSH, and Zypp Desk does not keep it anywhere.") + " " + _session_words()
        if _session_words() else
        _("It travels encrypted over SSH, and Zypp Desk does not keep it anywhere. From another computer it is "
          "asked each time Zypp Desk makes changes there, and not remembered: polkit only remembers it for the person "
          "sitting at the computer."),
        commands, (_("It starts with these commands, on {computer}:") if _session_words() else
                   _("For these commands, on {computer}:")).format(computer=computer),
        _("Checks the password on {computer} and runs the commands shown.").format(computer=computer))


def ask_password_here(win, prompt, user, desktop, commands, computer):
    """The password on this computer when its desktop has nobody to ask for it (IceWM, Sway…; pkagent.py; maqueta
    D2 of 11/12/2026). user: whose password polkit asks for (root, or an administrator's own where the
    administrators are a group). Returns the password, or None (cancelled)."""
    shown = prompt.strip()
    root = user in (None, "", "root")
    nameless = (computer or "").split(".")[0] in ("", "localhost")  # a computer nobody named: "this computer"
    if root and nameless:
        title = _("Root password of this computer")
        if not shown or shown.lower().startswith("password"):
            shown = _("Root password of this computer:")
    elif root:
        title = _("Root password of {computer}").format(computer=computer)
        if not shown or shown.lower().startswith("password"):
            shown = _("Root password of {computer}:").format(computer=computer)
    else:
        title = _("Password for {user}").format(user=user)
        if not shown or shown.lower().startswith("password"):
            shown = _("Password for {user}:").format(user=user)
    if desktop:
        lead = _("To make these changes you have to be an administrator. This desktop ({desktop}) has no program "
                 "that asks for the password, so Zypp Desk asks instead.").format(desktop=desktop)
    else:
        lead = _("To make these changes you have to be an administrator. This desktop has no program that asks "
                 "for the password, so Zypp Desk asks instead.")
    return _password_question(
        win, title, shown, lead,
        _("It goes straight to the system (polkit), which grants the permissions on this computer, and Zypp Desk "
          "does not keep it anywhere.") + " " + _session_words() if _session_words() else
        _("It goes straight to the system (polkit), which grants the permissions on this computer, and Zypp Desk "
          "does not keep it anywhere. For 5 minutes polkit does not ask for it again; for keys, new repositories "
          "and other changes that need your trust it asks each time."),
        commands, _("It starts with these commands:") if _session_words() else _("For these commands:"),
        _("Checks the password and runs the commands shown."))
