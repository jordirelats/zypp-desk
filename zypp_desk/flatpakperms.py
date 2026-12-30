# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""What a Flatpak app may do outside its sandbox, in words, from what “flatpak info --show-permissions” says.

It only explains: nothing here changes a permission. explain() gives [(open, text)]: open, a door the app has (orange in
the card), or something it cannot do (green). A green line is only said when it is sure; what has no words here stays in
Flatpak's own text, which the card shows under them.
"""

import configparser

from .i18n import _

# the folders of the person that Flatpak calls by a name of their own
FOLDERS = {"xdg-desktop": lambda: _("Desktop"), "xdg-documents": lambda: _("Documents"), "xdg-download": lambda: _("Downloads"),
           "xdg-music": lambda: _("Music"), "xdg-pictures": lambda: _("Pictures"), "xdg-videos": lambda: _("Videos"),
           "xdg-public-share": lambda: _("Public"), "xdg-templates": lambda: _("Templates")}
WHOLE = ("host", "home", "~", "/", "/home", "/var/home")


def parse(text):
    """{section: {key: [values] or, for the buses, text}}"""
    cp = configparser.ConfigParser(interpolation=None, strict=False, delimiters=("=",), comment_prefixes=("#",))
    cp.optionxform = str
    try:
        cp.read_string(text or "")
    except configparser.Error:
        return None
    return {s: dict(cp.items(s)) for s in cp.sections()}


def _list(context, key):
    return [x.strip() for x in context.get(key, "").split(";") if x.strip()]


def _files(items):
    """(the whole home or more: "rw", "ro" or "", [folders it may change], [folders it may only read], [others])."""
    whole, change, read, settings = "", [], [], []
    denied = {x[1:].partition(":")[0] for x in items if x.startswith("!")}
    for x in items:
        if x.startswith("!"):
            continue
        path, _sep, mode = x.partition(":")
        path = path.rstrip("/") or "/"
        ro = mode == "ro"
        if path in denied or path in ("host-etc", "host-os") or path.startswith(("xdg-run", "/run")):
            continue  # (host-os, host-etc: the programs and settings of the system, always only to read)
        if path in WHOLE:
            whole = "ro" if ro and whole != "rw" else "rw"
        elif path.startswith(("xdg-config", "xdg-data", "xdg-cache", "xdg-state", "~/.")):
            settings.append((path, ro))
        else:
            name, _s, rest = path.partition("/")
            shown = FOLDERS[name]() + ("/" + rest if rest else "") if name in FOLDERS else path
            (read if ro else change).append(shown)
    return whole, change, read, settings


def explain(text):
    """[(open, words)], the widest doors first; [] when it cannot be read."""
    from .pages.updates import join_list
    data = parse(text)
    if data is None or not text.strip():
        return []
    c = data.get("Context", {})
    shared, sockets, devices = _list(c, "shared"), _list(c, "sockets"), _list(c, "devices")
    bus = data.get("Session Bus Policy", {})
    whole, change, read, settings = _files(_list(c, "filesystems"))
    pipewire = any(x.partition(":")[0].startswith("xdg-run/pipewire") for x in _list(c, "filesystems"))
    out = []
    escapes = bus.get("org.freedesktop.Flatpak") in ("talk", "own") or "session-bus" in sockets
    if escapes:
        out.append((True, _("It can start programs outside its sandbox: it can do whatever you can.")))
    if whole == "rw":
        out.append((True, _("It can read and change all your files.")))
    elif whole == "ro":
        out.append((True, _("It can read all your files, without changing them.")))
    if change:
        out.append((True, _("It can read and change what is in: {folders}.").format(folders=join_list(change))))
    if read and not whole:
        out.append((True, _("It can read what is in: {folders}.").format(folders=join_list(read))))
    if any(not ro for _p, ro in settings) and whole != "rw":
        out.append((True, _("It can change files that other programs keep hidden in your home folder: {folders}.").format(
            folders=join_list([p.replace("xdg-config", "~/.config").replace("xdg-data", "~/.local/share").replace(
                "xdg-cache", "~/.cache").replace("xdg-state", "~/.local/state") for p, ro in settings if not ro]))))
    if "network" in shared:
        out.append((True, _("It can connect to the Internet.")))
    camera = "all" in devices or pipewire
    if camera and ("pulseaudio" in sockets or pipewire):
        out.append((True, _("It can use the camera and the microphone, and play sound.")))
    else:
        if camera:
            out.append((True, _("It can use the camera.")))
        if "pulseaudio" in sockets:
            out.append((True, _("It can play sound and use the microphone.")))
    if "all" in devices:
        out.append((True, _("It can use the devices you plug in, such as a game controller.")))
    elif "usb" in devices:
        out.append((True, _("It can use the USB devices you plug in.")))
    if "x11" in sockets or "fallback-x11" in sockets and "wayland" not in sockets:
        out.append((True, _("It uses the old way of drawing windows (X11): it can see what you type in other programs that use "
                            "it too.")))
    keys = [w for k, w in (("ssh-auth", _("your SSH keys")), ("gpg-agent", _("your GPG keys")),
                             ("pcsc", _("your smart cards"))) if k in sockets]
    if bus.get("org.freedesktop.secrets") in ("talk", "own") or any(k.startswith("org.kde.kwalletd") and v != "none"
                                                                    for k, v in bus.items()):
        keys.append(_("the passwords kept in the wallet of your desktop"))
    if keys:
        out.append((True, _("It can use {what}.").format(what=join_list(keys))))
    if escapes:
        return out  # (then nothing below is sure)
    if not whole:
        some = change or read
        out.append((False, _("It does not see the rest of your files, unless you open one with it.") if some else
                    _("It does not see your files, unless you open one with it.")))
    elif whole == "ro" and not change:
        out.append((False, _("It cannot change your files.")))
    if "network" not in shared:
        out.append((False, _("It cannot connect to the Internet.")))
    if not camera:
        out.append((False, _("It cannot use the camera without asking you.")))
    if "pulseaudio" not in sockets and not pipewire:
        out.append((False, _("It cannot use the microphone without asking you.")))
    return out
