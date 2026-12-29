# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs whose authors keep an address that always gives the newest version, but whose web page does not say it.

The download page of Zoom, Chrome or Webex has no link that can be read: a script puts the address together in the
browser. The search of the authors' web sites (webrepos.py) reads pages and runs nothing, so it cannot find them.
This short list has the addresses that these authors keep: their repository when they have one (zypper then updates the
program like any other), else the RPM file.

Nothing here is trusted because it is written here: each time, webrepos reads what the address gives now (the packages
of the repository, the first bytes of the file) and checks that the key the authors publish signs it. When an address
stops working, the search goes on as for any other program.

A new entry: an https address of the authors' own site, with no version in it, and the address of their key.
"""

import re
from typing import NamedTuple


class Known(NamedTuple):
    package: str        # the package to install: the first of the results
    title: str          # the name people know
    names: tuple        # what people write to look for it, in small letters and without signs (plain)
    page: str           # the page where the authors offer it
    key: str            # their signing key
    url: str = ""       # the RPM file, always the newest one
    repo: str = ""      # or their repository
    match: str = ""     # what the names of its packages have in common (a repository may have several)
    arch: tuple = ("x86_64",)


KNOWN = (
    Known("zoom", "Zoom", ("zoom", "zoomus", "zoomclient", "zoommeetings", "zoomworkplace"),
          "https://zoom.us/download", "https://zoom.us/linux/download/pubkey",
          url="https://zoom.us/client/latest/zoom_openSUSE_x86_64.rpm"),
    Known("webex", "Webex", ("webex", "ciscowebex", "webexteams", "webexmeetings"),
          "https://www.webex.com/downloads.html",
          "https://binaries.webex.com/WebexDesktop-CentOS-Official-Package/webex_public.key",
          url="https://binaries.webex.com/WebexDesktop-CentOS-Official-Package/Webex.rpm"),
    Known("google-chrome-stable", "Google Chrome", ("chrome", "googlechrome", "googlechromestable"),
          "https://www.google.com/chrome/", "https://dl.google.com/linux/linux_signing_key.pub",
          repo="https://dl.google.com/linux/chrome/rpm/stable/x86_64/", match="google-chrome"),
    Known("microsoft-edge-stable", "Microsoft Edge", ("edge", "msedge", "microsoftedge", "microsoftedgestable"),
          "https://www.microsoft.com/edge/download", "https://packages.microsoft.com/keys/microsoft.asc",
          repo="https://packages.microsoft.com/yumrepos/edge/", match="microsoft-edge"),
    Known("opera-stable", "Opera", ("opera", "operabrowser", "operastable"),
          "https://www.opera.com/download", "https://rpm.opera.com/rpmrepo.key",
          repo="https://rpm.opera.com/rpm/", match="opera"),
    Known("vivaldi-stable", "Vivaldi", ("vivaldi", "vivaldibrowser", "vivaldistable"),
          "https://vivaldi.com/download/", "https://repo.vivaldi.com/archive/linux_signing_key.pub",
          repo="https://repo.vivaldi.com/archive/rpm/x86_64/", match="vivaldi"),
    Known("teamviewer-suse", "TeamViewer", ("teamviewer", "teamviewersuse"),
          "https://www.teamviewer.com/download/linux/", "https://linux.teamviewer.com/pubkey/currentkey.asc",
          repo="https://linux.teamviewer.com/yum/stable/main/binary-x86_64/", match="teamviewer"),
    Known("anydesk", "AnyDesk", ("anydesk",),
          "https://anydesk.com/downloads/linux", "https://keys.anydesk.com/repos/RPM-GPG-KEY",
          repo="https://rpm.anydesk.com/opensuse/x86_64/", match="anydesk"),
    Known("mullvad-vpn", "Mullvad VPN", ("mullvad", "mullvadvpn", "mullvadbrowser"),
          "https://mullvad.net/download/vpn/linux", "https://repository.mullvad.net/rpm/mullvad-keyring.asc",
          repo="https://repository.mullvad.net/rpm/stable/x86_64/", match="mullvad"),
    Known("nordvpn", "NordVPN", ("nordvpn",),
          "https://nordvpn.com/download/linux/", "https://repo.nordvpn.com/gpg/nordvpn_public.asc",
          repo="https://repo.nordvpn.com/yum/nordvpn/centos/x86_64/", match="nordvpn"),
)


def plain(name):
    return re.sub(r"[^a-z0-9]", "", (name or "").lower())


def find(term, arch="x86_64"):
    """The program of the list that people call like this, for this processor; or None."""
    t = plain(term)
    return next((k for k in KNOWN if arch in k.arch and (t in k.names or t == plain(k.package))), None)


def key_address(package):
    """Where the authors of this package publish the key that signs it, or ''."""
    return next((k.key for k in KNOWN if k.package == package), "")
