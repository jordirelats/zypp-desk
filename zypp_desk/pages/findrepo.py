# SPDX-License-Identifier: GPL-3.0-or-later
"""Find software on line: openSUSE Build Service, Fedora COPR, Flathub and the authors' own web sites.

Type a program name and see who publishes it, with how much each source can be trusted. The
buttons only prepare changes in the bar at the bottom (add a repository, install a package or a Flatpak app, import
the signing key of a repository that was just prepared, after its own question); nothing runs until
“Do it now…”. The prepared changes import keys first, so zypper already trusts the key when it adds the repository.

As in the other pages, the list is on the left and the card of the selected result on the right: what it
is, its description and its details. Flathub and COPR send the description with the results; for the Build
Service it is asked for after (the first rows at once, the others when the mouse reaches them or they are
selected).

The authors' web sites (webrepos.py): the repository that the authors of a program publish on their own site, found
from the package's address, Flathub or GitHub, and checked (its packages must be signed with the key the site
publishes). Adding it prepares three things, after one question: trust the key, add the repository with
priority 100 (the other packages that openSUSE also has stay openSUSE's; the package chosen comes from it), and
install the package. "Authors" (blue) only when the site comes from a trusted reference (webrepos.TRUSTED_ORIGINS);
a site found by its name only is "Found by name" (orange). Each search of the authors' sites stops the one before
it, and closing the window stops it too. The same tab also shows the RPM file the authors offer to download
(row kind "rpm": "Programs from the web" follows it, downloads it, checks it and prepares it) and a Flatpak
app they offer from their own server, not from Flathub (kind "flatpak": a .flatpakref, installed for the user with
flatpak install --from, after a question); the Flathub app is only in the Flathub tab. Repository rows are kind
"repo".
"""

import html
import re
import subprocess
import threading
import urllib.parse

import shiboken6
from PySide6.QtCore import QLocale, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QScrollArea,
                               QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import backend, distro, flatpak, host, keys, localrpm, online, sources, webrepos, websources
from ..explain import SERIOUS, WARN, severity_label
from ..i18n import _, ngettext, pgettext
from ..style import BLUE, GREEN, ORANGE, RED, as_icon, dot
from ..simulation import human_size
from ..tasks import run_async
from ..txqueue import Action, pkg_ident
from ..question import ask_change, confirm, show_help
from ..runner import Step
from ..ui import open_web  # noqa: I001
from ..ui import tip_text  # noqa: I001
from ..ui import Card, button, discard, icon, muted, rich_tip, stop_only_if_it_scrolls
from .apps import Details
from .bridges import queue_buttons
from .websources import key_item
from .markbar import flash_queued, prepares_line
from .repotools import REPO_ICON, commands_of, personal_project_question, pill, short

OBS_DESC_FIRST = 40  # Build Service results whose description is asked for as soon as they show

TRUST = {
    online.OFFICIAL: (GREEN, _("Official"), _("Official Tumbleweed package"),
                      _("Built and tested by openSUSE for Tumbleweed. It is already in your openSUSE repositories: "
                        "no repository needs to be added.")),
    online.TEAM: (BLUE, _("Community team"), _("openSUSE community project"),
                  _("A project of the openSUSE Build Service kept by a team, often the place where the official "
                    "package is prepared. It is built for Tumbleweed and is usually safe, but it can bring newer "
                    "libraries than the official ones.")),
    online.PERSONAL: (ORANGE, _("One person"), _("Personal project of one person"),
                      _("Projects whose name starts with home: belong to one person of the openSUSE Build Service. "
                        "It is built for Tumbleweed, but nobody else reviews it and it can stop being updated at any "
                        "time. Use it only if you trust this person or nothing better exists.")),
    online.FOREIGN: (RED, _("Made for Fedora"), _("Built for Fedora, not for openSUSE"),
                     _("COPR builds packages for Fedora. Library names and dependencies are different in openSUSE, "
                       "so installing them can fail or break other programs. Use it only when nothing else exists; "
                       "a Flatpak app is a safer choice.")),
    online.VERIFIED: (GREEN, _("Verified"), _("Verified on Flathub"),
                      _("The developers of the program confirmed on Flathub that this app is theirs. Flatpak apps "
                        "run apart from the system and do not touch openSUSE packages.")),
    online.UNVERIFIED: (BLUE, _("Not verified"), _("Not verified on Flathub"),
                        _("Someone packaged it for Flathub, but the developers of the program have not confirmed "
                          "it. Flatpak apps run apart from the system and do not touch openSUSE packages.")),
}
COPR_TUMBLEWEED = (ORANGE, _("Built for Tumbleweed on COPR"),
                   _("This COPR project also builds for openSUSE Tumbleweed, so the dependencies fit, but it is made "
                     "by one person or team on Fedora's build service and nobody at openSUSE reviews it."))


VENDOR_OK = (BLUE, _("Authors"), _("Repository of the program's authors"),
             _("The authors of the program publish it on their own web site. openSUSE does not review it, but Zypp "
               "Desk checked that its packages are signed with the key that the site publishes. It is added with "
               "priority 100: other packages that openSUSE also has keep coming from openSUSE, but the one you "
               "install comes from this site."))
VENDOR_BY_NAME = (ORANGE, _("Found by name"), _("Site found by its name only"),
                  _("Zypp Desk found this site by the program's name, and nobody checked that it belongs to the "
                    "authors of the program: anybody can publish a project with this name. Its packages are signed "
                    "with the key that the site publishes, which only shows that the same people made both. Add it "
                    "only if you know that this is the program's own site."))
VENDOR_RHEL = (ORANGE, _("Made for Red Hat"), _("Authors' repository made for Fedora or Red Hat"),
               _("The authors publish it for Fedora or Red Hat. The packages are signed with the site's key, but "
                 "library names can differ in openSUSE, so installing them can fail."))
VENDOR_UNCHECKED = (RED, _("Not checked"), _("Its packages could not be checked"),
                    _("The packages are not signed with the key that the site publishes, or the site does not say "
                      "which key it is. Zypp Desk does not add it."))
RPM_OK = (BLUE, _("Authors"), _("RPM file of the program's authors"),
          _("The authors offer this RPM file on their own web site; openSUSE does not review it. “Programs from the "
            "web” can follow it: it downloads each new version and checks it before preparing it, and Updates "
            "says when there is one."))
FLATPAK_OK = (BLUE, _("Authors"), _("Flatpak app from the authors' own server"),
              _("The authors offer this Flatpak app from their own server, not from Flathub. Installing it adds "
                "their remote, with the key that its .flatpakref file contains, to your user installation: its "
                "updates then come from there."))
FLATPAK_BY_NAME = (ORANGE, _("Found by name"), _("Site found by its name only"),
                   _("Zypp Desk found this site by the program's name, and nobody checked that it belongs to the "
                     "authors of the program. Installing the app adds this site's remote, with the key that its "
                     ".flatpakref file contains: do it only if you know that this is the program's own site."))
FLATPAK_UNSIGNED = (RED, _("Not checked"), _("Its .flatpakref file has no signing key"),
                    _("Flatpak checks every app with the key of its remote, and this .flatpakref file does not contain "
                      "one. Zypp Desk does not install it."))
FLATPAK_BAD_KEY = (RED, _("Not checked"), _("Its signing key cannot be used"),
                   _("Flatpak checks every app with the key of its remote, and the key in this .flatpakref file cannot "
                     "be used. {why} Zypp Desk does not install it."))
RPM_BY_NAME = (ORANGE, _("Found by name"), _("Site found by its name only"),
               _("Zypp Desk found this site by the program's name, and nobody checked that it belongs to the authors "
                 "of the program: anybody can publish a file with this name. Follow it only if you know that this "
                 "is the program's own site."))


def _host(url):
    """The site of an address, as people write it (without “www.”)."""
    host = urllib.parse.urlsplit(url or "").hostname or ""
    return host[4:] if host.startswith("www.") else host


def kind_of(row):
    """What a row of the authors' sites is: "repo" (a package of a repository), "rpm" (a file to download) or
    "flatpak" (the program's Flatpak app)."""
    return row.get("kind", "repo")


def vendor_ok(row):
    """Whether a repository found on the authors' site can be added: its packages are signed with the site's key."""
    x = row.get("repo")
    if not x:
        return False
    k = x.get("key")
    return bool(k and x.get("signed_by_key") and not k.get("revoked") and not k.get("expired"))


def vendor_trusted(row):
    """Whether the site of a result comes from a trusted reference (the installed package, openSUSE, a verified
    Flathub app, the address typed), not only from its name."""
    return bool(row["repo"].get("trusted"))


def signer_words(x):
    """Who signs an RPM file: the name of the authors' key when it is known, and its fingerprint in groups that wrap. A
    file often says both the fingerprint and the key ID, which is its end: once is enough."""
    if x.get("key"):
        return f"{x['key'].get('name') or ''} ({keys.nice_fpr(x['key']['fingerprint'])})".strip()
    return ", ".join(keys.nice_fpr(s) if len(s) == 40 else s for s in x["signers"]
                     if not any(o != s and o.endswith(s) for o in x["signers"]))


def found_label(x):
    """What the web page of a result is: where it was read, or (an address Zypp Desk knows) only the program's page."""
    return _("Home page") if x.get("origin") == webrepos.KNOWN else _("Found on")


def elsewhere_note(x):
    """'The repository is on …, another server than the page …' when the repository or its key are not on the site
    of the page where they were found; '' when they are."""
    e = x.get("elsewhere") or {}
    repo, key = e.get("repo") or "", e.get("key") or ""
    page = e.get("page") or _host(x.get("page"))
    if repo and key and repo == key:
        return _("The repository and its key are on {host}, another server than the page ({page}).").format(
            host=repo, page=page)
    if repo and key:
        return _("The repository is on {repo} and its key on {key}: other servers than the page ({page}).").format(
            repo=repo, key=key, page=page)
    if repo:
        return _("The repository is on {host}, another server than the page ({page}).").format(host=repo, page=page)
    if key:
        return _("Its key is on {host}, another server than the page ({page}).").format(host=key, page=page)
    return ""


def file_elsewhere_note(x):
    """'The file is on …, another server than the page …' for an RPM file or a .flatpakref that is not on the site of
    the page where it was found (webrepos.file_elsewhere); '' when it is."""
    if not x.get("elsewhere"):
        return ""
    return _("The file is on {host}, another server than the page ({page}).").format(host=x["elsewhere"],
                                                                                    page=_host(x.get("page")))


def trust_of(row, kind):
    if kind == "vendor" and kind_of(row) == "flatpak":
        x = row["ref"]
        if not x["signed"] and x.get("key_error"):
            color, short_, title, text = FLATPAK_BAD_KEY
            return color, short_, title, text.format(why=x["key_error"].rstrip(".") + ".")
        return FLATPAK_UNSIGNED if not x["signed"] else FLATPAK_OK if x["trusted"] else FLATPAK_BY_NAME
    if kind == "vendor" and kind_of(row) == "rpm":
        return RPM_OK if row["rpm"]["trusted"] else RPM_BY_NAME
    if kind == "vendor":
        color, short, title, text = (VENDOR_UNCHECKED if not vendor_ok(row) else
                                     VENDOR_BY_NAME if not vendor_trusted(row) else
                                     VENDOR_RHEL if row["repo"]["distro"] == "rhel" else VENDOR_OK)
        return color, short, title, text
    if kind == "copr" and row.get("tumbleweed"):
        color, title, text = COPR_TUMBLEWEED
        return color, distro.here(_("Tumbleweed build")), distro.here(title), distro.here(text)
    color, short_, title, text = TRUST[row["trust"]]
    return color, short_, distro.here(title), distro.here(text)


def place_of(kind, row):
    """The kind of place a result comes from (a key of sources.ORDER)."""
    if kind == "obs":
        return {online.OFFICIAL: "official", online.TEAM: "team"}.get(row["trust"], "personal")
    if kind == "copr":
        return "copr_tumbleweed" if row.get("tumbleweed") else "copr"
    if kind == "flathub":
        return "flathub_verified" if row.get("verified") else "flathub_unverified"
    k = kind_of(row)
    if k == "flatpak":
        x = row["ref"]
        return "vendor_unchecked" if not x["signed"] else "vendor_flatpak" if x["trusted"] else "vendor_by_name"
    if k == "rpm":
        return "vendor_rpm" if row["rpm"]["trusted"] else "vendor_by_name"
    if not vendor_ok(row):
        return "vendor_unchecked"
    if not vendor_trusted(row):
        return "vendor_by_name"
    return "vendor_rhel" if row["repo"]["distro"] == "rhel" else "vendor_repo"


def _lines(mark, color, texts):
    return "".join(f"<p style='margin:0 0 4px 0'><span style='color:{color}; font-weight:bold'>{mark}</span>&nbsp; "
                   f"{html.escape(t)}</p>" for t in texts)


class Notice(QLabel):
    """A line that takes no room while there is nothing to say."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        self.setStyleSheet("color: palette(placeholder-text);")
        self.hide()

    def setText(self, text):
        super().setText(text)
        self.setVisible(bool(text))


class ComparePanel(QWidget):
    """Where the program is: one card for each kind of place it was found in (the best result of each), the
    safest for this computer first, with what is good and what is not about installing it from there. Its buttons
    only show the result in its own tab, where the buttons to install it are."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self.owner = owner
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.status = Notice(self)
        lay.addWidget(self.status)
        self.head = QLabel(self)
        self.head.setWordWrap(True)
        self.head.setTextFormat(Qt.TextFormat.RichText)
        self.head.setMaximumWidth(900)
        lay.addWidget(self.head)
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.inner = QWidget(self.scroll)
        self.list = QVBoxLayout(self.inner)
        self.list.setContentsMargins(0, 4, 0, 0)
        self.list.setSpacing(8)
        self.list.addStretch(1)
        self.scroll.setWidget(self.inner)
        stop_only_if_it_scrolls(self.scroll)
        lay.addWidget(self.scroll, 1)
        self.foot = muted(_("The safest for openSUSE first. The other tabs have every result, and the buttons to "
                            "install."), self)
        lay.addWidget(self.foot)
        self.cards = []

    def clear(self, status=""):
        for c in self.cards:
            discard(c)
        self.cards = []
        self.head.setText("")
        self.status.setText(status)

    def show_entries(self, name, entries, waiting, failed=()):
        """entries: dicts of FindRepoDialog._compare_entries, safest first. waiting: the tabs still searching.
        failed: the places that could not be asked (no connection, a server that does not answer)."""
        self.clear()
        e = html.escape
        said = []
        if waiting:
            said.append(_("Still looking in: {places}.").format(places=", ".join(waiting)))
        if failed:
            said.append(_("Could not ask: {places}.").format(places=", ".join(failed)))
        self.status.setText(" ".join(said))
        if not entries:
            if failed and not waiting:
                # nothing can be concluded from places that did not answer: never "no place has it"
                self.head.setText(e(_("Nothing can be said yet: {places} could not be asked. Maybe this computer "
                                      "has no connection; search again when it has.").format(
                    places=", ".join(failed))))
            else:
                self.head.setText(e(_("Not found with exactly this name yet.")) if waiting or failed else
                                  e(_("No place has a program with exactly this name: look at the other tabs, which "
                                      "also show similar names.")))
            return
        best = entries[0]
        title = sources.family_title(sources.family(best["place"]))
        if len(entries) == 1:
            text = _("{name} is only in one place: {place}.").format(name=name, place=title)
        elif sources.recommendable(best["place"]):
            text = ngettext("{name} is in {n} place. The safest for this computer: {place}.",
                            "{name} is in {n} places. The safest for this computer: {place}.",
                            len(entries)).format(name=name, n=len(entries), place=title)
        else:
            text = ngettext("{name} is in {n} place, and it is not entirely safe: read what is not good about it.",
                            "{name} is in {n} places, and none is entirely safe: read what is not good about "
                            "each one.", len(entries)).format(name=name, n=len(entries))
        self.head.setText(f"<span style='font-size:large'>{e(text)}</span>")
        for i, en in enumerate(entries):
            card = self._card(en, i == 0 and sources.recommendable(en["place"]))
            self.list.insertWidget(self.list.count() - 1, card)
            self.cards.append(card)

    def _card(self, en, recommended):
        card = Card(parent=self.inner)
        h = QHBoxLayout()
        h.setSpacing(16)
        card.lay.addLayout(h)
        left = QWidget(card)
        left.setFixedWidth(270)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.setSpacing(4)
        top = QHBoxLayout()
        ic = QLabel(left)
        ic.setPixmap(en["icon"].pixmap(22, 22))
        top.addWidget(ic)
        t = QLabel(sources.family_title(sources.family(en["place"])), left)
        f = t.font()
        f.setBold(True)
        t.setFont(f)
        t.setWordWrap(True)
        top.addWidget(t, 1)
        lv.addLayout(top)
        what = muted(en["line"], left)
        what.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lv.addWidget(what)
        pills = QHBoxLayout()
        pills.setSpacing(6)
        if recommended:
            pills.addWidget(pill(pgettext("place", "Recommended"), GREEN))
        pills.addWidget(pill(en["trust_label"], en["trust_color"]))
        if en.get("installed"):
            pills.addWidget(pill(_("Installed from here"), BLUE))
        pills.addStretch(1)
        lv.addLayout(pills)
        lv.addStretch(1)
        h.addWidget(left)
        for texts, mark, color in ((en["pros"], "✓", GREEN), (en["cons"], "✗",
                                                               RED if sources.level(en["place"]) in
                                                               (sources.RISKY, sources.NO) else ORANGE)):
            lbl = QLabel(card)
            lbl.setTextFormat(Qt.TextFormat.RichText)
            lbl.setWordWrap(True)
            lbl.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
            lbl.setText(_lines(mark, color, texts))
            lbl.setMinimumWidth(220)
            h.addWidget(lbl, 1)
        see = button(_("See it"), "go-next", lambda _c=False, x=en: self.owner._show_in_tab(x))
        see.setAutoDefault(False)
        see.setToolTip(_("Show this result in its own tab, with the buttons to install it. It changes nothing."))
        h.addWidget(see, 0, Qt.AlignmentFlag.AlignTop)
        return card


class ResultCard(Details):
    """The card of the selected result, as in Applications, with its description under what it is."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.desc = QLabel(self)
        self.desc.setWordWrap(True)
        self.desc.setTextFormat(Qt.TextFormat.PlainText)  # it comes from the network
        self.desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.layout().insertWidget(self.layout().indexOf(self.summary) + 1, self.desc)
        self.info.setOpenExternalLinks(True)  # the home page; only http(s) addresses get a link
        self.clear(_("Choose a result from the list."))

    def clear(self, text=""):
        super().clear(text)
        if hasattr(self, "desc"):
            self.desc.setText("")

    def show_result(self, ic, name, summary, description, rows, note=""):
        self.show_app(ic, name, summary, rows, note)
        self.desc.setText(description or "")


class ResultPanel(QWidget):
    """One source: a status line, the list of results with the card of the selected one beside it, what the
    selected one means and its buttons."""

    def __init__(self, kind, columns, parent=None):
        super().__init__(parent)
        self.kind = kind
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 8, 8, 8)
        self.status = muted("", self)
        lay.addWidget(self.status)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels(columns)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        # the second column (the project, the summary) takes what the others leave: "Trust", the last one, is never cut
        head = self.tree.header()
        head.setStretchLastSection(False)
        head.setMinimumSectionSize(70)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        body.addWidget(self.tree, 1)
        self.card = ResultCard(self)
        scroll = QScrollArea(self)  # a long description scrolls inside the card's column
        scroll.setWidget(self.card)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(self.card.width() + scroll.verticalScrollBar().sizeHint().width() + 2)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        scroll.viewport().setAutoFillBackground(False)
        body.addWidget(scroll)
        lay.addLayout(body, 1)
        self.about = QLabel(self)
        self.about.setWordWrap(True)
        self.about.setTextFormat(Qt.TextFormat.RichText)
        self.about.setOpenExternalLinks(True)
        self.about.setMinimumHeight(64)
        self.about.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.about)
        self.buttons = QHBoxLayout()
        self.buttons.addStretch(1)
        lay.addLayout(self.buttons)
        # under the buttons that only prepare a change, once (the rules of 2.0): grey, never “To the queue:” in front
        # of them. Hidden when the result's button acts at once (an authors' Flatpak app)
        self.queue_lbl = prepares_line(self)
        self.queue_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        lay.addWidget(self.queue_lbl)

    def add_address_row(self, owner):
        """The authors' web sites: a web address to look at, when the site found is not the right one."""
        row = QHBoxLayout()
        row.addWidget(muted(_("Another web site:"), self))
        self.address = QLineEdit(self)
        self.address.setPlaceholderText(_("https://… the program's web address, if the site found is not the right "
                                          "one"))
        self.address.returnPressed.connect(owner.search_address)
        row.addWidget(self.address, 1)
        look = button(_("Look there"), "edit-find", owner.search_address)
        look.setToolTip(_("Read this web site, and the pages of it about installing on Linux, looking for an RPM "
                          "repository. It changes nothing."))
        look.setAutoDefault(False)
        row.addWidget(look)
        self.layout().insertLayout(1, row)

    def current(self):
        it = self.tree.currentItem()
        return it.data(0, Qt.ItemDataRole.UserRole) if it else None

    def set_about(self, color, label, title, text, extra=""):
        self.about.setText(f"<b style='color:{color}'>{html.escape(label)}</b> · <b>{html.escape(title)}</b><br>"
                           f"{html.escape(text)}{extra}")
        self.about.setStyleSheet(f"QLabel {{ border-left: 4px solid {as_icon(color)}; padding: 6px 10px; "
                                 "background: palette(base); border-radius: 6px; }")


class FindRepoDialog(QDialog):
    """The search on line: a window or, with leave (onlinepill.py), a part of a page, which stays as it was when you come
    back to it. leave(): what to do instead of closing."""

    def __init__(self, ctx, term="", parent=None, leave=None):
        super().__init__(parent or ctx)
        self.ctx = ctx
        self.leave = leave
        self._closed = False
        if leave is None:
            # Freed when closed; answers that arrive later (searches, icons, keys) see _closed and do nothing.
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self.setWindowTitle(_("Find software on line"))
            self.resize(1120, 720)  # the list and, beside it, the card of the selected result
        else:
            self.setWindowFlags(Qt.WindowType.Widget)
            # what is prepared here can be taken back from the bar at the bottom while it shows
            ctx.queue.changed.connect(self._queue_changed)
        self.generation = 0
        self.repos = []
        self.flatpak_remotes = []
        self.flatpak_installed = set()
        self.flatpak_user_apps = set()  # (app ID, branch) of the apps of the user installation
        self.icons = {}
        self.obs_desc = {}  # (project, package) → obs_description() or None: kept while the window is open
        self._obs_asking = set()
        self._pkg_term = None  # the package name looked for, when it is not what was typed
        self.vendor_found = None
        self.vendor_gen = 0  # its own count: another address there must not drop the answers of the other tabs
        self._vendor_said = [""]  # what the search of the authors' web sites is reading now (written by its thread)
        self._vendor_stop = threading.Event()  # set: the running search of the authors' sites stops (webrepos)
        self._rpm_keys = None  # the keys rpm trusts, read in a thread when the window opens (None until then)
        self._vendor_timer = QTimer(self)
        self._vendor_timer.setInterval(400)
        self._vendor_timer.timeout.connect(self._vendor_progress)

        lay = QVBoxLayout(self)
        if leave is not None:
            lay.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout()
        self.term = QLineEdit(self)
        self.term.setObjectName("bigsearch")
        self.term.setPlaceholderText(_("Name of the program or package, for example zed"))
        self.term.addAction(icon("edit-find"), QLineEdit.ActionPosition.LeadingPosition)
        self.term.setText(term)
        self.term.returnPressed.connect(self.search)
        top.addWidget(self.term, 1)
        # searching changes nothing: not green (B8), as "Search" in Packages and Locks. Not the default button:
        # Enter in a field runs only that field's own search (once), never this one as well
        b_search = button(_("Search"), "edit-find", self.search)
        b_search.setToolTip(_("Look for this name in the openSUSE Build Service, Fedora COPR and Flathub. Only the "
                              "name is sent. It changes nothing."))
        top.addWidget(b_search)
        lay.addLayout(top)
        lay.addWidget(muted(_("Looks in the openSUSE Build Service, in Fedora COPR, in Flathub and on the program's "
                              "own web site. Only the name you type is sent. Nothing changes until you press “Do it "
                              "now…” in the bar at the bottom.")))

        self.tabs = QTabWidget(self)
        self.obs = ResultPanel("obs", [_("Package"), _("Project"), _("Version"), _("Trust")], self)
        self.copr = ResultPanel("copr", [_("Package"), _("COPR project"), _("Built for"), _("Version"), _("Trust")],
                                self)
        self.flathub = ResultPanel("flathub", [_("App"), _("Summary"), _("Developer"), _("Trust")], self)
        self.vendor = ResultPanel("vendor", [_("Package"), _("Where it comes from"), _("Version"), _("Trust")], self)
        self.vendor.add_address_row(self)
        self.compare = ComparePanel(self, self)
        self.tabs.addTab(self.compare, icon("view-list-details", "view-choose"), _("Compare"))
        self._waiting = []
        self._failed = []  # the places of this search that could not be asked
        self.tabs.addTab(self.obs, icon("repository", "folder-download"), _("openSUSE Build Service"))
        self.tabs.addTab(self.copr, icon("fedora", "folder-download"), _("Fedora COPR"))
        self.tabs.addTab(self.flathub, icon("flatpak-discover", "application-vnd.flatpak.ref"), _("Flathub"))
        self.tabs.addTab(self.vendor, icon("internet-web-browser", "applications-internet"), _("Authors' web sites"))
        lay.addWidget(self.tabs, 1)

        # buttons of each source: the ones that only prepare a change are not green, and the grey line under them
        # says so; their labels name the selected result (_selected)
        self.b_obs_install = button(_("Add the repository and install…"), "list-add", lambda: self.obs_add(True))
        self.b_obs_repo = button(_("Only add the repository…"), "repository", lambda: self.obs_add(False))
        self.b_obs_page = button(_("Open the project page"), "internet-web-browser", self.obs_page)
        for b in (self.b_obs_page, self.b_obs_repo, self.b_obs_install):
            self.obs.buttons.addWidget(b)
        self.b_copr_add = button(_("Add the repository and install…"), "list-add", self.copr_add)
        self.b_copr_page = button(_("Open the project page"), "internet-web-browser", self.copr_page)
        for b in (self.b_copr_page, self.b_copr_add):
            self.copr.buttons.addWidget(b)
        self.b_fh_page = button(_("Open on Flathub"), "internet-web-browser", self.flathub_page)
        self.b_fh_go = button(_("Open the Flatpak page"), "go-next", self.go_flatpak)
        self.b_fh_go.setToolTip(_("Close this window and go to Flatpak, where the Flathub remote can be added."))
        self.b_fh_install = button(_("Install"), "list-add", self.flathub_install)
        for b in (self.b_fh_page, self.b_fh_go, self.b_fh_install):
            self.flathub.buttons.addWidget(b)
        self.b_fh_go.hide()
        self.b_web_page = button(_("Open the page it comes from"), "internet-web-browser", self.vendor_page)
        self.b_web_repo = button(_("Only add the repository…"), "repository", lambda: self.vendor_add(False))
        self.b_web_install = button(_("Add the repository and install…"), "list-add", lambda: self.vendor_add(True))
        for b in (self.b_web_page, self.b_web_repo, self.b_web_install):
            self.vendor.buttons.addWidget(b)

        self.notice = Notice(self)
        bottom = QHBoxLayout()
        b_help = button(_("Help"), None, lambda: show_help(self, "repos"), parent=self)
        b_help.setIcon(icon("help-contents", "help-about"))
        b_help.setFlat(True)
        b_help.setAutoDefault(False)
        b_help.setVisible(leave is None)  # (the window has its own)
        b_help.setToolTip(_("What this means, in the help, in a small window over this one. Nothing changes."))
        bottom.addWidget(b_help)
        bottom.addWidget(self.notice, 1)
        bottom.addStretch(1)
        b_close = button(_("Close"), None, self.accept)
        b_close.setVisible(leave is None)
        b_close.setToolTip(_("Closes this window. What you prepared stays in the bar at the bottom."))
        bottom.addWidget(b_close)
        lay.addLayout(bottom)

        for b in self.findChildren(QPushButton):  # Enter never presses a button of this window (see b_search)
            b.setAutoDefault(False)
            b.setDefault(False)
        for panel in (self.obs, self.copr, self.flathub, self.vendor):
            panel.tree.currentItemChanged.connect(lambda cur, _p, pn=panel: self._selected(pn))
            self._selected(panel)
        # the description of a Build Service result is asked for when the mouse reaches it (or it is selected)
        self.obs.tree.setMouseTracking(True)
        self.obs.tree.itemEntered.connect(lambda it, _c: self._obs_desc_near(it))
        self.obs.tree.currentItemChanged.connect(lambda cur, _p: self._obs_desc_near(cur))
        run_async(self._local_state, on_done=self._local_loaded)
        if term:
            self.search()

    def done(self, result):
        if self.leave is not None:  # Esc
            self.leave()
            return
        self._closed = True
        self._vendor_stop.set()  # a search of the authors' sites still running stops
        super().done(result)

    def read_again(self):
        """The repositories, the Flatpak apps and the keys of the computer, when it is shown again."""
        run_async(self._local_state, on_done=self._local_loaded)

    def _queue_changed(self, *_a):
        for panel in (self.obs, self.copr, self.flathub, self.vendor):
            self._selected(panel)

    def closeEvent(self, ev):
        self._closed = True
        self._vendor_stop.set()
        super().closeEvent(ev)

    # ------------------------------------------------------------ what is here already
    @staticmethod
    def _local_state():
        """The repositories, Flatpak remotes and apps, and the keys rpm trusts (in the worker thread: zypper, flatpak,
        rpm and gpg are asked, which takes seconds on a slow computer)."""
        repos = backend.repos()
        remotes, installed, user_apps = [], set(), set()
        if flatpak.available():
            remotes = flatpak.remotes()
            apps = flatpak.installed()
            installed = {a["application"] for a in apps}
            user_apps = {(a["application"], a.get("branch") or "") for a in apps if a.get("installation") == "user"}
        try:
            # also their subkeys: the one that signs a file is often one of them
            trusted = {x for fpr, k in keys.installed_keys().items() for x in {fpr} | k["fprs"] | k["ids"]}
        except Exception:  # keys that cannot be read: the queue offers to import them (rpm takes a known key again)
            trusted = set()
        return repos, remotes, installed, trusted, user_apps

    def _local_loaded(self, res, err):
        if self._closed:
            return
        if err or not res:
            if self._rpm_keys is None:
                self._rpm_keys = set()  # the buttons of the authors' sites must not wait for ever
            self._selected(self.vendor)
            return
        self.repos, self.flatpak_remotes, self.flatpak_installed, trusted, self.flatpak_user_apps = res
        if self._rpm_keys is None:
            self._rpm_keys = trusted
        self._mark_author_flatpaks()  # one just installed from the authors' remote is “installed” now
        for panel in (self.obs, self.copr, self.flathub, self.vendor):  # “already added” may change the buttons
            self._selected(panel)

    def _author_flatpak_installed(self, r):
        """Whether the authors' Flatpak app of this row is in the user installation already, with the same branch
        (where flatpak install --user puts it; another branch, or the system installation, is another app)."""
        return (r["app_id"], r["ref"]["branch"]) in self.flatpak_user_apps

    def _mark_author_flatpaks(self):
        """The rows of the authors' Flatpak apps say again whether each one is installed (after the apps here were
        read, or after an install)."""
        t = self.vendor.tree
        for i in range(t.topLevelItemCount()):
            it = t.topLevelItem(i)
            r = it.data(0, Qt.ItemDataRole.UserRole)
            if not r or kind_of(r) != "flatpak":
                continue
            now = self._author_flatpak_installed(r)
            if now != bool(r.get("installed")):
                r = dict(r, installed=now)
                it.setData(0, Qt.ItemDataRole.UserRole, r)
                it.setText(0, r["name"] + ("  ✓ " + _("installed") if now else ""))

    def _repo_with_url(self, url):
        """A repository with this address, on the system or already waiting in the queue."""
        want = url.rstrip("/")
        have = next((r for r in self.repos if (r.get("url") or "").rstrip("/") == want), None)
        if have:
            return have
        queued = next((a for a in self.ctx.queue.of("repo-add") if (a.opts.get("url") or "").rstrip("/") == want),
                      None)
        return {"alias": queued.target, "queued": True} if queued else None

    def _flathub_remote(self):
        """The Flathub remote to install from: the system one if there is one. Flathub's by its server
        (webrepos.on_flathub), not by a piece of text that another address may also have."""
        hub = [r for r in self.flatpak_remotes if webrepos.on_flathub(r.get("url")) and r.get("enabled", True)]
        hub.sort(key=lambda r: r.get("installation") != "system")
        return hub[0] if hub else None

    # ------------------------------------------------------------ searching
    def search(self):
        term = self.term.text().strip()
        if not term:
            return
        self.generation += 1
        gen = self.generation
        for panel, label in ((self.obs, _("openSUSE Build Service")), (self.copr, _("Fedora COPR")),
                             (self.flathub, _("Flathub")), (self.vendor, _("Authors' web sites"))):
            panel.tree.clear()
            panel.status.setText(_("Searching…"))
            self.tabs.setTabText(self.tabs.indexOf(panel), label)
        self._waiting = ["obs", "copr", "flathub", "vendor"]
        self._failed = []
        self.compare.clear(_("Searching…"))
        self.tabs.setCurrentWidget(self.compare)
        pkg = online.package_term(term)  # 'obs studio' is looked for as 'obs-studio'
        self._pkg_term = pkg if pkg != term else None
        if pkg:
            run_async(online.search_obs, pkg, on_done=lambda r, e: self._got(gen, self.obs, r, e))
            run_async(online.search_copr, pkg, on_done=lambda r, e: self._got(gen, self.copr, r, e))
            self.vendor.status.setText(_("Looking for the program's web site and reading it: it takes a few "
                                         "seconds…"))
            self._start_vendor(pkg, None)
        else:
            msg = _("Type a package name: letters, digits and . _ + - only.")
            self.obs.status.setText(msg)
            self.copr.status.setText(msg)
            self.vendor.status.setText(msg)
            self._waiting = ["flathub"]
            self.vendor_gen += 1  # an older search of the authors' sites must not show up now
            self._vendor_stop.set()
            self._vendor_timer.stop()
        run_async(self._search_flatpak, term, on_done=lambda r, e: self._got(gen, self.flathub, r, e))

    def search_address(self):
        """The authors' web sites, at the address the user wrote."""
        term = online.package_term(self.term.text().strip())
        site = self.vendor.address.text().strip()
        if not term or not site:
            self.vendor.status.setText(_("Type the program's name above and its web address here."))
            return
        self.vendor.tree.clear()
        self.vendor.status.setText(_("Reading {site}…").format(site=site))
        self._start_vendor(term, site)

    def _start_vendor(self, term, site):
        """One search of the authors' web sites at a time: the one running stops, its answer is dropped."""
        self._vendor_stop.set()
        self._vendor_stop = stop = threading.Event()
        self.vendor_gen += 1
        vgen = self.vendor_gen
        self._vendor_said = said = [""]
        self._vendor_timer.start()
        run_async(self._vendor_search, term, site, said, stop, on_done=lambda r, e: self._got_vendor(vgen, r, e))

    def _vendor_progress(self):
        if self._vendor_said[0] and not self._closed:
            self.vendor.status.setText(self._vendor_said[0])

    @staticmethod
    def _vendor_search(term, site=None, said=None, stop=None):
        """webrepos.search, and which of the packages found are installed (in the worker thread: rpm is asked).
        said[0] gets what the search is reading now; the window shows it every 400 ms. stop (an Event) ends it."""
        progress = (lambda text: said.__setitem__(0, text)) if said is not None else None
        res = webrepos.search(term, progress=progress, site=site, cancelled=stop.is_set if stop else None)
        rpm_names = {x["name"] for x in res.get("rpms") or []}
        names = {p["name"] for x in res["results"] for p in x["packages"]} | rpm_names
        res["installed"] = online._installed(names) if names else set()
        # the installed version of an RPM file's program (its button says when it is the one offered); the
        # files are only followed on this computer (“Programs from the web” is not there for another one)
        res["rpm_versions"] = ({} if host.is_remote() else
                               {n: websources.installed_version(n) for n in rpm_names & res["installed"]})
        # the repositories that have a package with an RPM file's name (and the one the installed version comes
        # from): following the file then fights with them (an update of the system can put theirs back)
        res["rpm_repos"] = {} if host.is_remote() or not rpm_names else FindRepoDialog._repos_having(rpm_names)
        return res

    @staticmethod
    def _repos_having(names):
        """{name: {"installed_from": repository name or "", "repos": [names of the other repositories that have it]}}
        from one zypper search (only reads); {} when zypper cannot answer."""
        try:
            root, _code = backend.xml(["search", "-t", "package", "--match-exact", "--details", "--", *sorted(names)])
        except Exception:  # zypper busy or broken: the rows only lose this note
            return {}
        out = {}
        for sv in root.iter("solvable"):
            name, repo = sv.get("name") or "", sv.get("repository") or ""
            d = out.setdefault(name, {"installed_from": "", "repos": []})
            if sv.get("status") == "installed":
                d["installed_from"] = repo
            elif repo and repo not in d["repos"]:
                d["repos"].append(repo)
        return out

    @staticmethod
    def _vendor_rows(res):
        rows = []
        installed = res.get("installed") or set()
        for x in res["results"]:
            for p in x["packages"]:
                rows.append(dict(p, kind="repo", repo=x, site=_host(x["page"]), installed=p["name"] in installed,
                                 trust=webrepos.VENDOR))
        for x in res.get("rpms") or []:
            rows.append({"kind": "rpm", "name": x["name"], "version": f"{x['version']}-{x['release']}",
                         "summary": x.get("summary") or "", "description": "", "size": x.get("size"), "rpm": x,
                         "site": _host(x["page"]), "installed": x["name"] in installed,
                         "installed_version": (res.get("rpm_versions") or {}).get(x["name"])})
        for x in res.get("flatpaks") or []:
            # its title in the .flatpakref (“Kdenlive Nightly”), else a short name from its ID: also when the title
            # is only the ID (the one flatpak's tools write by themselves, “org.kde.kdenlive from kdenlive-nightly”);
            # the branch is in the card, not in the column of versions
            title = x.get("title") or ""
            rows.append({"kind": "flatpak", "name": title if title and x["app_id"].lower() not in title.lower()
                         else webrepos.app_name(x["app_id"]),
                         "app_id": x["app_id"], "version": "", "summary": "", "description": "", "ref": x,
                         "site": _host(x["remote_url"])})
        return rows

    def _got_vendor(self, vgen, res, err):
        if self._closed or vgen != self.vendor_gen:
            return  # the dialog is closed, or an older search of this tab
        self._vendor_timer.stop()
        self.vendor_found = res
        rows = None if err else self._vendor_rows(res)
        for r in rows or []:
            if kind_of(r) == "flatpak":
                r["installed"] = self._author_flatpak_installed(r)
        self._got(self.generation, self.vendor, rows, err)

    def _search_flatpak(self, term):
        installed = self.flatpak_installed
        rows = online.search_flathub(term, installed)
        seen = {r["app_id"] for r in rows}
        # apps of other remotes configured here (Flathub is already covered by its own search)
        if flatpak.available():
            for r in flatpak.search(term):
                remotes = [x for x in r["remotes"].split(",") if x and "flathub" not in x.lower()]
                if r["application"] in seen or not remotes:
                    continue
                rows.append({"app_id": r["application"], "name": r["name"] or r["application"],
                             "summary": r["description"], "description": "", "developer": "", "icon_url": "",
                             "verified": False,
                             "installs": 0, "installed": r["application"] in installed, "remote": remotes[0],
                             "trust": online.UNVERIFIED})
        return rows

    def _got(self, gen, panel, rows, err):
        if self._closed or gen != self.generation:
            return  # the dialog is closed, or an older search
        idx = self.tabs.indexOf(panel)
        base = {"obs": _("openSUSE Build Service"), "copr": _("Fedora COPR"), "flathub": _("Flathub"),
                "vendor": _("Authors' web sites")}[panel.kind]
        if panel.kind in self._waiting:
            self._waiting.remove(panel.kind)
        if err:
            if panel.kind not in self._failed:
                self._failed.append(panel.kind)
            panel.status.setText(_("Could not search: {error}").format(error=err))
            panel.status.setStyleSheet(f"color: {RED};")
            self._compare_refresh()
            return
        panel.status.setStyleSheet("color: palette(placeholder-text);")
        rows = rows or []
        self.tabs.setTabText(idx, f"{base} ({len(rows)})")
        if panel.kind == "vendor":
            res = getattr(self, "vendor_found", None) or {}
            hosts, readmes = [], []
            for url, _how in res.get("sites", []):
                h = _host(url)
                if h == "raw.githubusercontent.com":  # a README of GitHub: named as its project, when nothing else is
                    bits = [b for b in urllib.parse.urlsplit(url).path.split("/") if b]
                    if len(bits) >= 2 and "github.com/" + "/".join(bits[:2]) not in readmes:
                        readmes.append("github.com/" + "/".join(bits[:2]))
                elif h and h not in hosts:
                    hosts.append(h)
            hosts = hosts or readmes
            repo_rows = [r for r in rows if kind_of(r) == "repo"]
            rpm_rows = [r for r in rows if kind_of(r) == "rpm"]
            app_rows = [r for r in rows if kind_of(r) == "flatpak"]
            if not hosts:  # never a sentence about “?”: the site of a row, or of a repository, found there
                hosts = list(dict.fromkeys([r["site"] for r in rows if r.get("site")]
                                           + [_host(u) for u, _w in res.get("skipped") or [] if _host(u)]))[:1]
            # “the authors” only when the site comes from a trusted reference; else “the site” (found by its name)
            authors = any(r["rpm"].get("trusted") for r in rpm_rows)
            repos = {r["repo"]["base"] for r in repo_rows}
            skipped = res.get("skipped") or []
            if repo_rows and not any(vendor_trusted(r) for r in repo_rows):
                panel.status.setText(ngettext(
                    "{n} repository found on {sites}, by the program's name only.", "{n} repositories found on "
                    "{sites}, by the program's name only.", len(repos)).format(n=len(repos), sites=", ".join(hosts)))
            elif repo_rows:
                panel.status.setText(ngettext(
                    "The authors publish {n} repository on {sites}.", "The authors publish {n} repositories on "
                    "{sites}.", len(repos)).format(n=len(repos), sites=", ".join(hosts)))
            elif rpm_rows and res.get("known"):
                panel.status.setText(_("{site} always publishes the newest RPM file at the same address: “Programs from "
                                       "the web” can follow its new versions.").format(site=", ".join(hosts)))
            elif rpm_rows and authors:
                panel.status.setText(ngettext(
                    "No RPM repository was found on {sites}, but the authors offer {n} RPM file to download: "
                    "“Programs from the web” can follow its new versions.", "No RPM repository was found on {sites}, "
                    "but the authors offer {n} RPM files to download: “Programs from the web” can follow their new "
                    "versions.", len(rpm_rows)).format(n=len(rpm_rows), sites=", ".join(hosts)))
            elif rpm_rows:
                panel.status.setText(ngettext(
                    "No RPM repository was found on {sites}, but the site offers {n} RPM file to download: "
                    "“Programs from the web” can follow its new versions.", "No RPM repository was found on {sites}, "
                    "but the site offers {n} RPM files to download: “Programs from the web” can follow their new "
                    "versions.", len(rpm_rows)).format(n=len(rpm_rows), sites=", ".join(hosts)))
            elif app_rows and not skipped:  # only the authors' own Flatpak app: the sentence after says it
                panel.status.setText(_("No RPM repository or RPM file was found on {sites}.").format(
                    sites=", ".join(hosts)))
            elif skipped:  # repositories were found, and none of them can be used: say why
                reasons = []
                for url, why in skipped:
                    t = f"{_host(url) or url}: {(why or '').rstrip('.')}"
                    if t not in reasons:
                        reasons.append(t)
                panel.status.setText(_("Repositories were found on {sites}, but none can be used here: "
                                       "{reasons}.").format(sites=", ".join(hosts),
                                                            reasons="; ".join(reasons[:3])
                                                            + (" …" if len(reasons) > 3 else "")))
            elif hosts and not res.get("pages"):
                # not one page could be read: nothing can be said about what the site has (no connection?)
                panel.status.setText(_("Could not read {sites}: maybe this computer has no connection. Search "
                                       "again when it has.").format(sites=", ".join(hosts)))
                panel.status.setStyleSheet(f"color: {RED};")
                self.tabs.setTabText(idx, base)  # not "(0)": nothing was counted
                if "vendor" not in self._failed:
                    self._failed.append("vendor")
            elif hosts and res.get("out_of_time"):
                panel.status.setText(_("The search ran out of time on {sites} before it found a repository. Search "
                                       "again, or write the address of the right page below.").format(
                    sites=", ".join(hosts)))
            elif hosts:
                panel.status.setText(_("No RPM repository was found on {sites}. Some programs only offer an .rpm "
                                       "file to download: the page “Programs from the web” can follow its new "
                                       "versions.").format(sites=", ".join(hosts)))
            else:
                panel.status.setText(_("The program's web site was not found. Write its address below."))
            if repo_rows and rpm_rows:
                panel.status.setText(panel.status.text() + " " + (ngettext(
                    "The authors also offer {n} RPM file to download.", "The authors also offer {n} RPM files to "
                    "download.", len(rpm_rows)) if authors else ngettext(
                    "This site also offers {n} RPM file to download.", "This site also offers {n} RPM files to "
                    "download.", len(rpm_rows))).format(n=len(rpm_rows)))
            if app_rows:
                trusted_app = app_rows[0]["ref"].get("trusted")
                if repo_rows or rpm_rows:
                    also = (_("The authors also offer a Flatpak app from their own server ({host}), not from Flathub.")
                            if trusted_app else
                            _("This site also offers a Flatpak app from the server {host}, not from Flathub."))
                else:
                    also = (_("The authors offer a Flatpak app from their own server ({host}), not from Flathub.")
                            if trusted_app else
                            _("This site offers a Flatpak app from the server {host}, not from Flathub."))
                panel.status.setText(panel.status.text() + " " + also.format(host=app_rows[0]["site"]))
        elif not rows:
            panel.status.setText(_("Nothing found with this name."))
        elif panel.kind == "obs":
            exact = sum(1 for r in rows if r["exact"])
            panel.status.setText(distro.here(ngettext(
                "{n} project publishes exactly this name for Tumbleweed; similar names "
                "follow.", "{n} projects publish exactly this name for Tumbleweed; similar "
                "names follow.", exact)).format(n=exact) if exact else
                                 _("No project publishes exactly this name; these names are similar."))
        elif panel.kind == "copr":
            panel.status.setText(ngettext("{n} COPR project built a package with this exact name.",
                                          "{n} COPR projects built a package with this exact name.",
                                          len(rows)).format(n=len(rows)))
        elif panel.kind == "flathub":
            panel.status.setText(ngettext("{n} app found.", "{n} apps found.", len(rows)).format(n=len(rows)))
        if self._pkg_term and panel.kind in ("obs", "copr"):
            panel.status.setText(panel.status.text() + " " + _("Looked for as the package name “{name}”.").format(
                name=self._pkg_term))
        for r in rows:
            self._add_row(panel, r)
        most = 20 * panel.tree.fontMetrics().averageCharWidth()  # one very long version leaves room for the project
        for c in range(panel.tree.columnCount()):
            panel.tree.resizeColumnToContents(c)
            if c < panel.tree.columnCount() - 1 and panel.tree.columnWidth(c) > most:
                panel.tree.setColumnWidth(c, most)
        if panel.tree.topLevelItemCount():
            panel.tree.setCurrentItem(panel.tree.topLevelItem(0))
        if panel.kind in ("obs", "copr", "vendor") and not self.ctx.icon_catalog:
            self._icon_tries = 0
            QTimer.singleShot(2000, self, self._refresh_pkg_icons)  # the dialog as context: no call once it is gone
        self._compare_refresh()
        if panel.kind == "obs":
            self._want_obs_desc([self._obs_key(r) for r in rows[:OBS_DESC_FIRST]])
        if panel.kind == "flathub":
            for r in rows[:40]:
                if r.get("icon_url"):
                    run_async(online.icon_file, r["icon_url"],
                              on_done=lambda path, e, app=r["app_id"], g=gen: self._icon(g, app, path))

    # ------------------------------------------------ the comparison
    def _installed_origin(self, name):
        """Where the installed package name came from: ("obs", project) for a package of the Build Service
        (openSUSE's own too: openSUSE:Factory), ("other", vendor) for anything else, or None when it is not
        installed. Read once per name while the window is open."""
        cache = self.__dict__.setdefault("_origins", {})
        if name not in cache:
            origin = None
            try:
                p = host.run(["rpm", "-q", "--qf", "%{VENDOR}\\t%{DISTURL}\\n", "--", name], capture_output=True,
                             text=True, errors="replace", timeout=30)
                line = p.stdout.splitlines()[0] if p.returncode == 0 and p.stdout else ""
            except (OSError, subprocess.SubprocessError):
                line = ""
            if "\t" in line:
                vendor, disturl = line.split("\t", 1)
                m = re.match(r"obs://build\.opensuse\.org/([^/]+)/", disturl)
                origin = ("obs", m.group(1)) if m else ("other", "" if vendor == "(none)" else vendor)
            cache[name] = origin
        return cache[name]

    def _installed_from(self, kind, r):
        """Whether the installed program is this very result (not only a package with the same name)."""
        if kind == "flathub":
            return bool(r.get("installed"))
        if kind == "vendor" and kind_of(r) == "flatpak":
            return bool(r.get("installed"))
        if kind == "copr" or not r.get("installed"):
            return False  # a COPR package says it is Fedora's: never taken for this one
        origin = self._installed_origin(r["name"])
        if origin is None:
            return False
        if kind == "obs" and r["trust"] == online.OFFICIAL:  # (Leap's packages come from several projects, and from SUSE)
            return bool(localrpm.OFFICIAL_RE.fullmatch(origin[1]) if origin[0] == "obs" else origin[1].startswith("SUSE "))
        if kind == "obs":
            return origin[0] == "obs" and origin[1] == r["project"]
        return origin[0] == "other"

    def _compare_entries(self):
        """The best result of each kind of place that has the program with exactly this name, safest first:
        dicts of place, panel, item, row, icon, line, pros, cons, trust_color and trust_label."""
        typed = self.term.text().strip()
        pkg = (self._pkg_term or typed).lower()
        best = {}
        for panel in (self.obs, self.copr, self.flathub, self.vendor):
            items = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
            rows = [(it, it.data(0, Qt.ItemDataRole.UserRole)) for it in items]
            rows = [(it, r) for it, r in rows if r]
            if panel.kind == "flathub":
                app, _trusted = webrepos._flathub_match(typed, [r for _it, r in rows])
                rows = [(it, r) for it, r in rows if app is not None and r["app_id"] == app["app_id"]]
            elif panel.kind == "obs":
                rows = [(it, r) for it, r in rows if r["exact"]]
            elif panel.kind == "copr":
                rows = [(it, r) for it, r in rows if r["name"].lower() == pkg]
            for it, r in rows:
                place = place_of(panel.kind, r)
                fam = sources.family(place)
                cur = best.get(fam)
                if cur is not None:
                    if sources.rank(place) > sources.rank(cur["place"]):
                        continue
                    if sources.rank(place) == sources.rank(cur["place"]) and not (
                            r.get("version") and cur["row"].get("version")
                            and backend.vercmp(sources.upstream(r["version"]),
                                               sources.upstream(cur["row"]["version"])) > 0):
                        continue
                best[fam] = {"place": place, "panel": panel, "item": it, "row": r}
        entries = sorted(best.values(), key=lambda x: sources.rank(x["place"]))
        known = [sources.upstream(x["row"].get("version")) for x in entries if x["row"].get("version")]
        newest = None
        for v in known:
            if newest is None or backend.vercmp(v, newest) > 0:
                newest = v
        differ = any(backend.vercmp(v, newest) != 0 for v in known)
        for x in entries:
            r, panel = x["row"], x["panel"]
            signed = bool(r["rpm"].get("signers")) if panel.kind == "vendor" and kind_of(r) == "rpm" else None
            pros, cons = sources.pros_cons(x["place"], signed)
            v = sources.upstream(r.get("version"))
            if v and differ:
                if backend.vercmp(v, newest) == 0:
                    pros.insert(0, _("The newest version found: {version}.").format(version=v))
                else:
                    cons.insert(0, _("An older version: {version} ({newest} elsewhere).").format(version=v,
                                                                                               newest=newest))
            x["installed"] = self._installed_from(panel.kind, r)
            color, short_, _title, _text = trust_of(r, panel.kind)
            x.update(icon=self.tabs.tabIcon(self.tabs.indexOf(panel)), line=self._compare_line(panel.kind, r),
                     pros=pros, cons=cons, trust_color=color, trust_label=short_)
        return entries

    @staticmethod
    def _compare_line(kind, r):
        v = sources.upstream(r.get("version"))
        if kind == "obs":
            return f"{r['project']} · {v}"
        if kind == "copr":
            return f"{r['project']} · {r.get('chroot', '')} · {v}"
        if kind == "flathub":
            return r["app_id"] + (f" · {r['developer']}" if r.get("developer") else "")
        k = kind_of(r)
        if k == "flatpak":
            return f"{r['site']} · " + _("Flatpak app")
        what = _("RPM file") if k == "rpm" else _("repository")
        return " · ".join(x for x in (r["site"], v, what) if x)

    def _compare_refresh(self):
        names = {"obs": _("openSUSE Build Service"), "copr": _("Fedora COPR"), "flathub": _("Flathub"),
                 "vendor": _("Authors' web sites")}
        entries = self._compare_entries()
        fh = [x for x in entries if x["panel"] is self.flathub]
        name = fh[0]["row"]["name"] if fh else self.term.text().strip()
        self.compare.show_entries(name, entries, [names[k] for k in self._waiting],
                                  [names[k] for k in self._failed])

    def _show_in_tab(self, entry):
        it = entry["item"]
        if not shiboken6.isValid(it):
            return
        self.tabs.setCurrentWidget(entry["panel"])
        entry["panel"].tree.setCurrentItem(it)
        entry["panel"].tree.scrollToItem(it)

    def _add_row(self, panel, r):
        color, short, _title, _text = trust_of(r, panel.kind)
        if panel.kind == "obs":
            vals = [r["name"], r["project"], r["version"] + ("  ✓ " + _("installed") if r["installed"] and r["exact"]
                                                              else ""), short]
            ic = self._pkg_icon(r["name"])
        elif panel.kind == "copr":
            vals = [r["name"], r["project"], r["chroot"].rsplit("-", 1)[0], r["version"], short]
            ic = self._pkg_icon(r["name"])
        elif panel.kind == "vendor":
            mark = "  ✓ " + _("installed") if r.get("installed") else ""
            if kind_of(r) == "rpm":
                vals = [r["name"] + mark, _("RPM file · {site}").format(site=r["site"]), r["version"], short]
                ic = self._pkg_icon(r["name"])
            elif kind_of(r) == "flatpak":
                vals = [r["name"] + mark, _("Flatpak · {site}").format(site=r["site"]), r["version"], short]
                ic = icon("application-vnd.flatpak.ref", "package-x-generic")
            else:
                vals = [r["name"] + mark, r["repo"]["name"], r["version"], short]
                ic = self._pkg_icon(r["name"])
        else:
            vals = [r["name"] + ("  ✓ " + _("installed") if r["installed"] else ""), r["summary"], r["developer"]
                    or r["remote"], short]
            ic = icon("application-vnd.flatpak.ref", "package-x-generic")
        it = QTreeWidgetItem(panel.tree, vals)
        it.setData(0, Qt.ItemDataRole.UserRole, r)
        it.setIcon(0, ic)
        it.setIcon(len(vals) - 1, dot(color))
        if (panel.kind == "obs" and r["exact"]) or (panel.kind == "vendor" and r["name"] == self._vendor_term()):
            f = it.font(0)
            f.setBold(True)
            it.setFont(0, f)
        self._set_tip(panel, it, r)

    def _vendor_term(self):
        return online.package_term(self.term.text().strip())

    # ------------------------------------------------------------ what each result is (its card and tooltip)
    @staticmethod
    def _obs_key(r):
        return (r["project"], r.get("package") or r["name"])

    def _about(self, kind, r):
        """(what it is, its description, notes) of a result; for the Build Service once its description is in."""
        if kind == "obs":
            key = self._obs_key(r)
            if key not in self.obs_desc:
                return _("Looking up its description…"), "", []
            d = self.obs_desc[key]
            if not d:
                return _("Its description could not be read."), "", []
            pkg = key[1].split(":", 1)[0]
            return d.get("title", ""), d.get("description", ""), [
                _("Built from the sources of {package}.").format(package=pkg) if pkg != r["name"] else ""]
        if kind == "copr":
            return _("COPR project {project}").format(project=r["project"]), r.get("description") or "", [
                _("This project has no description: it is often a test build or a rebuild of Fedora's own "
                  "packages.") if r.get("description") == "" else "",
                _("Its newest build is for Fedora {n}, which Fedora no longer keeps: the project may have been "
                  "left behind.").format(n=r["fedora"]) if r.get("stale") else ""]
        if kind == "vendor" and kind_of(r) == "flatpak":
            return r.get("summary") or _("Flatpak app {app}").format(app=r["app_id"]), "", [
                _("This is not Flathub's app: it comes from the authors' own remote ({host}), and its updates come "
                  "from there.").format(host=r["site"]),
                _("If you install it, it is for you only (user installation): no administrator password is needed."),
                file_elsewhere_note(r["ref"])]
        if kind == "vendor" and kind_of(r) == "rpm":
            x = r["rpm"]
            src = self._rpm_source(r)
            fixed = bool(x["follow"].get("fixed") and src.get("url") == x["url"])
            if fixed and not websources._same_site(_host(x["url"]), _host(x.get("page"))):
                follow = _("The address of the file has its version in it, and it is on another server than the page: "
                           "“Programs from the web” can install this version, but it will not see the newer ones by "
                           "itself.")
            elif fixed:  # the page does not link to it as “Programs from the web” reads a page (only in a script)
                follow = _("The address of the file has its version in it: “Programs from the web” can install this "
                           "version, but it will not see the newer ones by itself.")
            elif self._followed(x["name"]):
                follow = _("“Programs from the web” follows it from {where}: it says in Updates when there is a new "
                           "version.").format(where=websources.origin_text(src))
            else:
                follow = _("“Programs from the web” can follow it from {where}: then it says in Updates when there is "
                           "a new version.").format(where=websources.origin_text(src))
            notes = [follow]
            if not x.get("signers"):
                notes.append(_("The file is not signed, so rpm cannot confirm who made it: before it is prepared, "
                               "Zypp Desk asks whether to allow it."))
            elif not self._file_key_known(x) and x.get("key"):
                notes.append(_("The file is signed with the key of {owner}, which this computer does not know yet: its "
                               "import is prepared with the program.").format(owner=x["key"].get("name") or r["site"]))
            elif not self._file_key_known(x):
                notes.append(_("The file is signed with a key that this computer does not know yet: zypper refuses "
                               "it until you import the authors' key (Sources → ☰ → Import a signing key…)."))
            if x.get("distro") == "rhel":
                notes.append(_("Its name says it is made for Fedora or Red Hat: library names can differ in openSUSE, "
                               "so installing it can fail."))
            notes += [self._rpm_repo_note(r), file_elsewhere_note(x) if not fixed else ""]
            return r.get("summary", ""), "", notes
        if kind == "vendor":
            x = r["repo"]
            others = [p["name"] for p in x["packages"] if p["name"] != r["name"]]
            desc = r.get("description", "")
            if desc.strip().rstrip(".") == (r.get("summary") or "").strip().rstrip("."):
                desc = ""  # some vendors repeat the summary as the description
            return r.get("summary", ""), desc, [
                _("The same repository also has: {names}.").format(names=", ".join(others)) if others else "",
                _("This repository is added with priority 100: other packages that openSUSE also has keep coming "
                  "from openSUSE, but {name} is installed from this repository.").format(name=r["name"]),
                elsewhere_note(x)]
        return r.get("summary", ""), r.get("description", ""), []

    def _set_tip(self, panel, it, r):
        """A short tooltip, the name and what it is: the description is in the card beside the list."""
        summary, _desc, _notes = self._about(panel.kind, r)
        tip = rich_tip(r["name"], summary)
        for c in range(panel.tree.columnCount()):
            it.setToolTip(c, tip)

    @staticmethod
    def _link(url):
        if not url.startswith(("https://", "http://")):
            return ""
        return f"<a href='{html.escape(url, quote=True)}'>{html.escape(url)}</a>"

    def _show_card(self, panel, it):
        r = it.data(0, Qt.ItemDataRole.UserRole) if it is not None else None
        if not r:
            panel.card.clear(_("Choose a result from the list."))
            return
        summary, desc, notes = self._about(panel.kind, r)
        e = html.escape
        if panel.kind == "obs":
            d = self.obs_desc.get(self._obs_key(r)) or {}
            rows = [(_("Project"), e(r["project"])), (_("Version"), e(r["version"])),
                    (_("Home page"), self._link(d.get("url", "")))]
        elif panel.kind == "copr":
            rows = [(_("Built for"), e(r["chroot"])), (_("Version"), e(r["version"])),
                    (_("Home page"), self._link(r.get("homepage") or ""))]
        elif panel.kind == "vendor" and kind_of(r) == "flatpak":
            x = r["ref"]
            k = x.get("key")
            if k:
                key = e(k.get("name") or "") + "<br>" + e(keys.nice_fpr(k["fingerprint"]))
            elif x.get("key_error"):
                key = e(x["key_error"])
            else:
                key = e(_("The .flatpakref file contains no key."))
            rows = [(_("App ID"), e(r["app_id"])), (_("Branch"), e(x["branch"])),
                    (_("Remote"), e(x["remote_url"])), (_("Signing key"), key),
                    (_("Found on"), self._link(x["page"])),
                    (_("Server of the file"), e(x.get("elsewhere") or "")),
                    (_("How the site was found"), e(x.get("how") or ""))]
        elif panel.kind == "vendor" and kind_of(r) == "rpm":
            x = r["rpm"]
            # what the file says about its signature: rpm checks it when it is downloaded (a file can name any key)
            if not x.get("signers"):
                sig = _("Not signed.")
            elif self._file_key_known(x):
                sig = _("It says it is signed with the key {key}, which this computer trusts; rpm checks the "
                        "signature when it is downloaded.").format(key=signer_words(x))
            else:
                sig = _("Signed with the key {key}, which this computer does not know yet.").format(
                    key=signer_words(x))
            have = r.get("installed_version")
            rows = [(_("Version"), e(r["version"])),
                    (_("Installed"), e(have) if have else ""),
                    (_("Download"), e(human_size(x["size"])) if x.get("size") else ""),
                    (_("File"), e(x.get("file") or "")), (_("Signature"), e(sig)),
                    (found_label(x), self._link(x["page"])),
                    (_("Server of the file"), e(x.get("elsewhere") or "")),
                    (_("How the site was found"), e(x.get("how") or ""))]
        elif panel.kind == "vendor":
            x = r["repo"]
            k = x.get("key")
            if k:
                key = e(k["name"] or "") + "<br>" + e(keys.nice_fpr(k["fingerprint"]))
                if k.get("revoked") or k.get("expired"):
                    key += "<br><b>" + e(_("Its owner revoked this key: it must not be used.") if k.get("revoked")
                                         else _("This key has expired.")) + "</b>"
                signs = (_("The packages are signed with this key.") if x.get("signed_by_key") else
                         _("The packages are NOT signed with this key."))
            else:
                key = e(x.get("key_error") or "")
                signs = ""
            sig = signs + " " + (_("The list of packages is signed too.") if x.get("signed_metadata") else
                                 _("The list of packages is not signed (only the packages are)."))
            rows = [(_("Version"), e(r["version"])),
                    (_("Download"), e(human_size(r["size"])) if r.get("size") else ""),
                    (_("Repository"), e(x["base"])), (found_label(x), self._link(x["page"])),
                    (_("Signing key"), key), (_("Signatures"), e(sig.strip())),
                    (_("How the site was found"), e(x.get("how") or ""))]
        else:
            rows = [(_("Developer"), e(r.get("developer") or "")), (_("App ID"), e(r["app_id"]))]
        panel.card.show_result(it.icon(0), r["name"], summary, desc, rows, "\n\n".join(n for n in notes if n))

    def _want_obs_desc(self, keys):
        keys = [k for k in dict.fromkeys(keys) if k not in self.obs_desc and k not in self._obs_asking]
        if not keys:
            return
        self._obs_asking.update(keys)
        run_async(online.obs_descriptions, keys, on_done=lambda res, err, ks=keys: self._obs_described(ks, res))

    def _obs_desc_near(self, it):
        """The mouse reached a result (or it was selected): its description, and the next rows' ones."""
        if it is None or self._closed:
            return
        tree = self.obs.tree
        start = tree.indexOfTopLevelItem(it)
        rows = [tree.topLevelItem(i).data(0, Qt.ItemDataRole.UserRole)
                for i in range(max(0, start), min(tree.topLevelItemCount(), start + 12))]
        self._want_obs_desc([self._obs_key(r) for r in rows if r])

    def _obs_described(self, keys, res):
        if self._closed:
            return
        self._obs_asking.difference_update(keys)
        for k in keys:
            self.obs_desc[k] = (res or {}).get(k)
        tree, done = self.obs.tree, set(keys)
        for i in range(tree.topLevelItemCount()):
            it = tree.topLevelItem(i)
            r = it.data(0, Qt.ItemDataRole.UserRole)
            if r and self._obs_key(r) in done:
                self._set_tip(self.obs, it, r)
        cur = tree.currentItem()
        r = cur.data(0, Qt.ItemDataRole.UserRole) if cur else None
        if r and self._obs_key(r) in done:
            self._show_card(self.obs, cur)

    def _pkg_icon(self, name):
        found = (self.ctx.icon_catalog or {}).get(name)
        ic = QIcon()
        if found and found[0] == "file":
            ic = QIcon(found[1])
        elif found and found[0] == "theme":
            ic = QIcon.fromTheme(found[1])
        return ic if not ic.isNull() else icon("package-x-generic")

    def _refresh_pkg_icons(self):
        """The icon catalogue loads in the background when the window opens: use it once it is there."""
        if self._closed:
            return
        if not self.ctx.icon_catalog:
            self._icon_tries = getattr(self, "_icon_tries", 0) + 1
            if self._icon_tries < 15:
                QTimer.singleShot(2000, self, self._refresh_pkg_icons)
            return
        for panel in (self.obs, self.copr):
            for i in range(panel.tree.topLevelItemCount()):
                it = panel.tree.topLevelItem(i)
                it.setIcon(0, self._pkg_icon(it.data(0, Qt.ItemDataRole.UserRole)["name"]))
            if panel.tree.currentItem() is not None:
                self._show_card(panel, panel.tree.currentItem())

    def _icon(self, gen, app, path, *_):
        if self._closed or gen != self.generation or not path:
            return
        ic = QIcon(path)
        for i in range(self.flathub.tree.topLevelItemCount()):
            it = self.flathub.tree.topLevelItem(i)
            r = it.data(0, Qt.ItemDataRole.UserRole)
            if r and r["app_id"] == app:
                it.setIcon(0, ic)
                if it is self.flathub.tree.currentItem():
                    self._show_card(self.flathub, it)

    # ------------------------------------------------------------ the selected result
    def _no_selection_labels(self, panel):
        """The buttons of a source with no result selected: disabled, with what they would do."""
        pick = _("Select a result in the list first.")
        if panel.kind == "obs":
            self.b_obs_install.setText(_("Add the repository and install…"))
            self.b_obs_repo.setText(_("Only add the repository…"))
            buttons = (self.b_obs_install, self.b_obs_repo, self.b_obs_page)
        elif panel.kind == "copr":
            self.b_copr_add.setText(_("Add the repository and install…"))
            buttons = (self.b_copr_add, self.b_copr_page)
        elif panel.kind == "vendor":
            self.b_web_install.setText(_("Add the repository and install…"))
            self.b_web_repo.setText(_("Only add the repository…"))
            self.b_web_repo.show()
            buttons = (self.b_web_install, self.b_web_repo, self.b_web_page)
        else:
            self.b_fh_install.setText(_("Install"))
            buttons = (self.b_fh_install, self.b_fh_page)
        for b in buttons:
            b.setToolTip(pick)

    def _label_buttons(self, panel, r):
        """Labels and tooltips that name the selected result, say that they only prepare a change, and show the
        exact commands. “…” only when a question comes first (a personal project, a signing key to trust)."""
        try:
            self._label_buttons_of(panel, r)
        except (KeyError, TypeError, ValueError):  # a result without some field: the buttons keep plain labels
            pass

    def _label_buttons_of(self, panel, r):
        later = _("Nothing changes until you press “Do it now…”.")
        s = short(r["name"])
        if panel.kind == "obs":
            have = self._repo_with_url(r["url"])
            self.b_obs_page.setToolTip(tip_text(
                _("Open the page of {project} in the web browser.").format(project=r["project"])
                + "\n" + f"https://build.opensuse.org/package/show/{r['project']}/{r['package']}"))
            if r["trust"] == online.OFFICIAL:
                self.b_obs_install.setText(_("Prepare the installation of {name}").format(name=s) if s else
                                           _("Prepare its installation"))
                self.b_obs_install.setToolTip(tip_text(
                    _("Prepares the installation of {name} from your openSUSE repositories.").format(name=r["name"])
                    + " " + later + "\n" + "\n".join(commands_of([Action("install", r["name"], package=r["name"])]))))
                self.b_obs_repo.setText(_("Only add the repository"))
                self.b_obs_repo.setToolTip(_("It is already in your openSUSE repositories: no repository needs to be "
                                             "added."))
                return
            personal = r["trust"] == online.PERSONAL  # a question about the person comes first
            alias = have["alias"] if have else self._free_alias(online.obs_alias(r["project"]))
            add = [] if have else [Action("repo-add", alias, url=r["url"], name=r["project"], autorefresh=True,
                                          priority=99, gpg="default")]
            install = [Action("install", f"{alias}:{r['name']}", package=r["name"])]
            key = "" if have else " " + _("Then it offers to trust the signing key of the project.")
            if have:
                text = _("Install {name} from it").format(name=s) if s else _("Install it from this repository")
                tip = _("Prepares the installation of {name} from the repository you already have.").format(
                    name=r["name"])
            else:
                text = (_("Add the repository and install {name}").format(name=s) if s else
                        _("Add the repository and install it"))
                tip = _("Prepares adding the repository {project} and installing {name} from it.").format(
                    project=r["project"], name=r["name"])
            self.b_obs_install.setText(text + ("…" if personal or not have else ""))
            self.b_obs_install.setToolTip(tip + key + " " + later + "\n" + "\n".join(commands_of(add + install)))
            self.b_obs_repo.setText(_("Only add the repository") + ("" if have else "…"))
            self.b_obs_repo.setToolTip(tip_text(
                _("This repository is already added here.") if have else
                _("Prepares adding the repository {project}, without installing anything.").format(
                    project=r["project"]) + key + " " + later + "\n" + "\n".join(commands_of(add))))
        elif panel.kind == "copr":
            have = self._repo_with_url(r["url"])
            alias = have["alias"] if have else self._free_alias(online.copr_alias(r))
            add = [] if have else [Action("repo-add", alias, url=r["url"], name=f"COPR {r['project']} ({r['chroot']})",
                                          autorefresh=True, priority=99, gpg="allow-unsigned-repo")]
            install = [Action("install", f"{alias}:{r['name']}", package=r["name"])]
            self.b_copr_add.setText(_("Add the repository and install {name}…").format(name=s) if s else
                                    _("Add the repository and install it…"))
            self.b_copr_add.setToolTip(tip_text(
                _("Asks first, then prepares adding the COPR repository {project} and installing {name} from "
                  "it.").format(project=r["project"], name=r["name"]) + " " + later + "\n"
                + "\n".join(commands_of(add + install))))
            self.b_copr_page.setToolTip(tip_text(_("Open the page of {project} in the web browser.").format(
                project=r["project"]) + "\n" + (r.get("page") or "")))
        elif panel.kind == "vendor" and kind_of(r) == "rpm":
            self.b_web_page.setToolTip(_("Open in the web browser the page where the file was found.") + "\n"
                                       + r["rpm"]["page"])
            text, tip, _ok = self._rpm_button(r)
            self.b_web_install.setText(text)
            self.b_web_install.setToolTip(tip)
        elif panel.kind == "vendor" and kind_of(r) == "flatpak":
            self.b_web_page.setToolTip(_("Open in the web browser the page where the file was found.") + "\n"
                                       + r["ref"]["page"])
            if r.get("installed"):
                self.b_web_install.setText(_("{name} is installed").format(name=s) if s else _("It is installed"))
                self.b_web_install.setToolTip(_("This Flatpak app is already installed: its updates come with the "
                                                "other Flatpak apps."))
            elif not r["ref"]["signed"]:
                self.b_web_install.setText(_("Install the Flatpak app…"))
                self.b_web_install.setToolTip(trust_of(r, "vendor")[3])
            else:
                self.b_web_install.setText(_("Install the Flatpak app…"))
                self.b_web_install.setToolTip(
                    _("Asks first, with the exact command, then installs it at once for you only (it is not a "
                      "prepared change): flatpak adds the authors' remote and installs the app from it.") + "\n"
                    + self._ref_step(r).display())
        elif panel.kind == "vendor":
            x = r["repo"]
            plan = self._vendor_actions(r, install=True)
            have = self._repo_with_url(x["base"])
            self.b_web_page.setToolTip(_("Open in the web browser the page where the repository was found.") + "\n"
                                       + x["page"])
            if not vendor_ok(r):
                for b in (self.b_web_install, self.b_web_repo):
                    b.setToolTip(VENDOR_UNCHECKED[3])
                return
            self.b_web_install.setText((_("Add the repository and install {name}…").format(name=s) if s else
                                        _("Add the repository and install it…")) if not have else
                                       (_("Install {name} from it").format(name=s) if s else
                                        _("Install it from this repository")))
            self.b_web_install.setToolTip(self._vendor_tip(plan, r["name"]) + " " + later + "\n"
                                          + "\n".join(commands_of(plan)))
            if have and r.get("installed"):
                self.b_web_install.setText(_("{name} is installed").format(name=s) if s else _("It is installed"))
                self.b_web_install.setToolTip(_("This package is already installed, and the repository is already "
                                                "added here: its updates come with the others."))
            self.b_web_repo.setText(_("Only add the repository") + ("" if have else "…"))
            only = self._vendor_actions(r, install=False)
            self.b_web_repo.setToolTip(
                _("This repository is already added here.") if have else
                self._vendor_tip(only, r["name"]) + " " + later + "\n" + "\n".join(commands_of(only)))
        else:
            self.b_fh_install.setText(_("Prepare the installation of {name}").format(name=s) if s else
                                          _("Prepare its installation"))
            local_remote = r.get("remote") != "flathub"
            hub = self._flathub_remote()
            if local_remote or hub:
                if local_remote:
                    remote = r["remote"]
                    match = [x for x in self.flatpak_remotes if x["name"] == remote]
                    inst = match[0].get("installation", "system") if match else "system"
                else:
                    remote, inst = hub["name"], hub.get("installation", "system")
                self.b_fh_install.setToolTip(tip_text(
                    _("Prepares the installation of the Flatpak app {name} from {remote}.").format(
                        name=r["name"], remote=remote) + " " + later + "\n"
                    + "\n".join(commands_of([Action("flatpak-install", r["app_id"], remote=remote,
                                                    installation=inst)]))))
            else:
                self.b_fh_install.setToolTip(_("The Flathub remote is not configured here: add it in the Flatpak "
                                               "page first."))
            self.b_fh_page.setToolTip(tip_text(_("Remotes other than Flathub have no page there.") if local_remote else
                                      _("Open the page of {name} on Flathub in the web browser.").format(name=r["name"])
                                      + "\n" + f"https://flathub.org/apps/{r['app_id']}"))

    @staticmethod
    def _vendor_tip(plan, name):
        """What a button of the authors' sites prepares, from its plan (the key only when rpm does not trust
        it yet, the repository only when it is not here yet)."""
        kinds = {a.kind for a in plan}
        key, repo, inst = "key-import" in kinds, "repo-add" in kinds, "install" in kinds
        if key and repo and inst:
            return _("Asks first, then prepares trusting the signing key of the site, adding the repository and "
                     "installing {name} from it.").format(name=name)
        if repo and inst:
            return _("Asks first, then prepares adding the repository and installing {name} from it.").format(
                name=name)
        if key and repo:
            return _("Asks first, then prepares trusting the signing key of the site and adding the repository, "
                     "without installing anything.")
        if repo:
            return _("Asks first, then prepares adding the repository, without installing anything.")
        return _("Asks first, then prepares the installation of {name} from this repository.").format(name=name)

    def _selected(self, panel):
        r = panel.current()
        self._show_card(panel, panel.tree.currentItem())
        if panel.kind == "obs":
            for b in (self.b_obs_install, self.b_obs_repo, self.b_obs_page):
                b.setEnabled(bool(r))
        elif panel.kind == "copr":
            for b in (self.b_copr_add, self.b_copr_page):
                b.setEnabled(bool(r))
        elif panel.kind == "vendor" and r and kind_of(r) == "rpm":
            self.b_web_repo.hide()  # a file has no repository to add
            self.vendor.queue_lbl.show()
            self.b_web_install.setEnabled(self._rpm_button(r)[2])
            self.b_web_page.setEnabled(True)
        elif panel.kind == "vendor" and r and kind_of(r) == "flatpak":
            self.b_web_repo.hide()
            self.vendor.queue_lbl.hide()  # it runs at once after its question: it is not a prepared change
            self.b_web_install.setEnabled(not r.get("installed") and r["ref"]["signed"] and not self.ctx.runner.busy)
            self.b_web_page.setEnabled(True)
        elif panel.kind == "vendor":
            self.b_web_repo.show()
            self.vendor.queue_lbl.show()
            ok = bool(r) and vendor_ok(r) and self._rpm_keys is not None  # the plan needs the keys rpm trusts
            have = bool(r) and bool(self._repo_with_url(r["repo"]["base"]))
            self.b_web_install.setEnabled(ok and not (have and r.get("installed")))
            self.b_web_repo.setEnabled(ok and not have)
            self.b_web_page.setEnabled(bool(r))
        else:
            hub = self._flathub_remote()
            local_remote = r and r.get("remote") != "flathub"
            self.b_fh_install.setEnabled(bool(r) and (bool(hub) or bool(local_remote)))
            self.b_fh_page.setEnabled(bool(r) and not local_remote)
            self.b_fh_go.setVisible(bool(r) and not hub and not local_remote)
        if not r:
            self._no_selection_labels(panel)
            panel.about.setText("")
            panel.about.setStyleSheet("")
            return
        self._label_buttons(panel, r)
        if panel.kind == "vendor" and kind_of(r) == "repo" and self._rpm_keys is None and vendor_ok(r):
            for b in (self.b_web_install, self.b_web_repo):
                b.setToolTip(_("Wait a moment: Zypp Desk is reading the signing keys this computer trusts."))
        color, short_, title, text = trust_of(r, panel.kind)
        extra = ""
        if panel.kind == "obs":
            have = self._repo_with_url(r["url"])
            if r["trust"] == online.OFFICIAL:
                self.b_obs_repo.setEnabled(False)
            else:
                self.b_obs_repo.setEnabled(not have)
            if have:
                extra = "<br><i>" + html.escape(_("This repository is already added here as “{name}”.").format(
                    name=have.get("name") or have["alias"])) + "</i>"  # one waiting in the queue has only its alias
            if r["trust"] == online.PERSONAL:
                short_ = severity_label(WARN) + " · " + short_
        elif panel.kind == "copr":
            if not r.get("tumbleweed"):
                short_ = severity_label(SERIOUS) + " · " + short_
            extra = "<br>" + html.escape(_("Repository: {url}").format(url=r["url"]))
        elif panel.kind == "vendor" and kind_of(r) == "flatpak":
            branch = r["ref"]["branch"]
            if not r["ref"]["signed"]:
                short_ = severity_label(SERIOUS) + " · " + short_
            elif not r["ref"]["trusted"] or branch != "stable":
                short_ = severity_label(WARN) + " · " + short_
            if branch != "stable":  # also a file without Branch: flatpak then takes master
                extra = "<br>" + html.escape(_("Its branch is “{branch}”, not “stable”: it is often a development "
                                               "build, newer and less tested.").format(branch=branch))
            note = file_elsewhere_note(r["ref"])
            if note:
                extra += "<br>" + html.escape(note)
        elif panel.kind == "vendor" and kind_of(r) == "rpm":
            if not r["rpm"]["trusted"] or not r["rpm"].get("signers") or self._rpm_repo_note(r):
                short_ = severity_label(WARN) + " · " + short_
            if not r["rpm"].get("signers"):
                extra = "<br>" + html.escape(_("The file is not signed: before it is prepared, Zypp Desk asks "
                                               "whether to allow it."))
            for note in (self._rpm_repo_note(r), file_elsewhere_note(r["rpm"])):
                if note:
                    extra += "<br>" + html.escape(note)
        elif panel.kind == "vendor":
            if not vendor_ok(r):
                short_ = severity_label(SERIOUS) + " · " + short_
            elif not vendor_trusted(r):
                short_ = severity_label(WARN) + " · " + short_
            note = elsewhere_note(r["repo"])
            if note:
                extra = "<br>" + html.escape(note)
            have = self._repo_with_url(r["repo"]["base"])
            if have:
                extra += "<br><i>" + html.escape(_("This repository is already added here as “{name}”.").format(
                    name=have.get("name") or have["alias"])) + "</i>"
        else:
            if r.get("remote") != "flathub":
                extra = "<br>" + html.escape(_("From the Flatpak remote “{remote}” configured here.").format(
                    remote=r["remote"]))
            elif not self._flathub_remote():
                extra = "<br><b>" + html.escape(_("The Flathub remote is not configured here: add it in the Flatpak "
                                                  "page first.")) + "</b>"
            if r.get("installs"):
                extra += "<br>" + html.escape(ngettext("{n} installation last month", "{n} installations last month",
                                                       r["installs"]).format(
                                                           n=QLocale().toString(int(r["installs"]))))
        panel.set_about(color, short_, title, text, extra)

    # ------------------------------------------------------------ actions
    def _queued(self, text):
        self.notice.setText(text)
        self.notice.setStyleSheet(f"color: {GREEN}; font-weight: 600;")

    def obs_add(self, install):
        r = self.obs.current()
        if not r:
            return
        if r["trust"] == online.OFFICIAL:
            self._install(r["name"], r["name"])
            self._queued(_("Prepared in the bar at the bottom: install {name}.").format(name=r["name"]))
            flash_queued(self.b_obs_install, lambda: self._selected(self.obs))
            return
        if r["trust"] == online.PERSONAL and not personal_project_question(
                self, r["project"], r["url"], install=r["name"] if install else None):
            return
        have = self._repo_with_url(r["url"])
        alias = have["alias"] if have else self._free_alias(online.obs_alias(r["project"]))
        if not have:
            self.ctx.queue.add(Action("repo-add", alias, url=r["url"], name=r["project"], autorefresh=True,
                                      priority=99, gpg="default"))
        if install:
            self._install(r["name"], f"{alias}:{r['name']}")
        self._queued(_("Prepared in the bar at the bottom: the repository {project} and {name} from it.").format(
            project=r["project"], name=r["name"]) if install else
            _("Prepared in the bar at the bottom: the repository {project}.").format(project=r["project"]))
        flash_queued(self.b_obs_install if install else self.b_obs_repo, lambda: self._selected(self.obs))
        if not have:
            self._offer_key(online.obs_key_url(r), alias, r["project"])

    def copr_add(self):
        r = self.copr.current()
        if not r:
            return
        color, short, title, text = trust_of(r, "copr")
        if not confirm(
                self, _("Add the repository {project} ({chroot}) and install {name} from it?").format(
                    project=r["project"], chroot=r["chroot"], name=r["name"]), _("Prepare them"),
                window_title=_("Fedora COPR"), icon_name="dialog-warning" if r.get("tumbleweed") else "dialog-error",
                items=[(REPO_ICON, pgettext("change", "Add the repository “{name}”").format(
                            name=f"COPR {r['project']} ({r['chroot']})"), r["url"]),
                       ("application-x-rpm|package-x-generic", pgettext("change", "Install {name}").format(
                           name=r["name"]), _("From this repository."))],
                warning=title + "\n" + text,
                means=_("it is only prepared: nothing changes until you press “Do it now…”."),
                password=False, help_topic="repos", queue=True):
            return
        have = self._repo_with_url(r["url"])
        alias = have["alias"] if have else self._free_alias(online.copr_alias(r))
        if not have:
            # COPR does not sign its repository metadata, only the packages: zypper -n would refuse the
            # repository; the packages are still checked against the project's key.
            self.ctx.queue.add(Action("repo-add", alias, url=r["url"], name=f"COPR {r['project']} ({r['chroot']})",
                                      autorefresh=True, priority=99, gpg="allow-unsigned-repo"))
        self._install(r["name"], f"{alias}:{r['name']}")
        self._queued(_("Prepared in the bar at the bottom: the repository {project} and {name} from it.").format(
            project=r["project"], name=r["name"]))
        flash_queued(self.b_copr_add, lambda: self._selected(self.copr))
        if not have:
            self._offer_key(r["key_url"], alias, r["project"], packages_only=True)

    def _install(self, name, target):
        """Queue the install of a package, replacing a queued install of the same package from elsewhere.
        package= is the name: the rest of the window (Packages, solutions) finds 'alias:name' by it."""
        for a in list(self.ctx.queue.of("install")):
            if pkg_ident(a) == name or a.opts.get("package") == name:
                self.ctx.queue.discard_action(a)
        self.ctx.queue.add(Action("install", target, package=name))

    def _free_alias(self, alias):
        used = {r["alias"] for r in self.repos} | {a.target for a in self.ctx.queue.of("repo-add")}
        base, n = alias, 2
        while alias in used:
            alias, n = f"{base}-{n}", n + 1
        return alias

    def _offer_key(self, url, alias, project, packages_only=False):
        """zypper -n refuses a repository whose key it does not know: offer to put its import in the queue too."""
        run_async(self._key_info, url,
                  on_done=lambda res, err: self._key_ready(res, err, project, packages_only, alias, url))

    @staticmethod
    def _key_info(url):
        k = online.fetch_key(url)  # read with a throwaway gpg home; gpg's own copy kept for the queue
        k["known"] = k["fingerprint"] in keys.installed_keys()
        return k

    def _key_ready(self, k, err, project, packages_only=False, alias=None, url=None):
        # Only while the dialog is open and the repository is still waiting in the queue: a key for a repository
        # that was taken out again would make rpm trust it for nothing.
        if self._closed:
            return
        if alias and not any(a.target == alias for a in self.ctx.queue.of("repo-add")):
            return
        if err:
            self.notice.setText(self.notice.text() + " " + _("Its signing key could not be read ({error}): until it "
                                                             "is imported (Signing keys), zypper will refuse this "
                                                             "repository.").format(error=err))
            return
        fpr = k["fingerprint"]
        if k["known"] or self.ctx.queue.key_state(fpr) == "key-import":
            return
        if packages_only:
            lead = _("The packages of {project} are signed with this key. Prepare its import, so that they can be "
                     "checked?").format(project=project)
        else:
            lead = _("zypper must trust the signing key of {project} before it can read the repository. Prepare "
                     "its import?").format(project=project)
        detail = _("Fingerprint: {fpr}").format(fpr=keys.nice_fpr(fpr))
        if k["uids"]:
            detail += "\n" + _("Name in the key: {uid}").format(uid=k["uids"][0])
        warning = _("From then on, rpm trusts every package signed with this key.")
        if k.get("revoked") or k.get("expired"):
            warning = (_("Its owner revoked this key: it must not be used.") if k.get("revoked") else
                       _("This key has expired.")) + "\n\n" + warning
        buttons = [("no", _("Not yet"), False)]
        if not k.get("revoked"):
            buttons.append(("yes", _("Prepare it"), True))
        answer = ask_change(
            self, _("Trust the signing key of {project}?").format(project=project),
            window_title=_("Import a signing key"),
            icon_name="security-high|object-locked|dialog-password", lead=lead,
            items=[("security-high|object-locked|dialog-password",
                    pgettext("change", "Trust the signing key “{name}”").format(name=k.get("name") or project),
                    detail)],
            means=_("it is imported first when you press “Do it now…”, before the repository is added. Nothing "
                    "changes until then."),
            warning=warning, password=False, buttons=buttons, help_topic="repos", queue=True)
        if answer != "yes":
            return
        # the queue review: the repository needs this key; where it was downloaded from names it in the Apply
        # question ("the key of the project X" only for a key from that project's own address: txqueue.key_project)
        link = ({"for_repo": alias} if alias else {}) | ({"fetched_from": url} if url else {})
        self.ctx.queue.add(Action("key-import", fpr, path=k["path"], name=k.get("name") or project, **link))
        self._queued(self.notice.text() + " " + _("Its signing key too."))

    def _vendor_actions(self, r, install):
        """What adding a repository found on the authors' site puts in the queue: its key (when rpm does not trust it
        yet), the repository (priority 100; a list of packages that is not signed is allowed, the packages are still
        checked) and the package."""
        x = r["repo"]
        have = self._repo_with_url(x["base"])
        alias = have["alias"] if have else self._free_alias(webrepos.alias(x))
        out = []
        k = x.get("key")
        if not have and k and not self._key_known(k["fingerprint"]):
            out.append(Action("key-import", k["fingerprint"], path=k["path"], name=k.get("name") or x["name"],
                              for_repo=alias, fetched_from=x.get("key_url") or ""))
        if not have:
            out.append(Action("repo-add", alias, url=x["base"], name=x["name"], autorefresh=True, priority=100,
                              gpg="default" if x.get("signed_metadata") else "allow-unsigned-repo"))
        if install:
            out.append(Action("install", f"{alias}:{r['name']}", package=r["name"]))
        return out

    def _key_known(self, fpr):
        """Whether rpm trusts this key already, or its import waits in the queue. Never asks rpm here (the window
        would stop for seconds): the keys are read in a thread when the window opens (_local_state); until then
        the buttons of the authors' sites wait."""
        return fpr in (self._rpm_keys or ()) or self.ctx.queue.key_state(fpr) == "key-import"

    # ------------------------------------------------------------ an RPM file of the authors
    def _signer_known(self, signers):
        """Whether rpm trusts a key that signs the file (signers: key IDs or fingerprints; the keys are read when
        the window opens)."""
        have = [f.upper() for f in (self._rpm_keys or ())]
        return any(f.endswith(x.upper()) for x in signers for f in have)

    def _file_key_known(self, x):
        """Whether rpm trusts the key that signs an RPM file, or its import is prepared (x["key"]: the authors' key, when
        Zypp Desk knows where they publish it)."""
        return self._signer_known(x["signers"]) or bool(x.get("key")) and self._key_known(x["key"]["fingerprint"])

    def _web_page(self):
        """The page “Programs from the web”, or None where it is not (another computer)."""
        if "websources" in getattr(self.ctx, "unavailable", ()):
            return None
        return getattr(self.ctx, "pages", {}).get("websources")

    def _manual_source(self, name):
        """The source of “Programs from the web” for this package when it is marked “Do not follow it”, else None."""
        web = self._web_page()
        return next((q for q in (web.sources if web else []) if q.get("package") == name
                     and q.get("type", "github") == "manual"), None)

    def _followed(self, name):
        """Whether “Programs from the web” follows this package (a source marked “Do not follow it” does not count:
        it never downloads anything)."""
        web = self._web_page()
        return any(q.get("package") == name and q.get("type", "github") != "manual"
                   for q in (web.sources if web else []))

    def _rpm_source(self, r):
        """How “Programs from the web” follows this file: the source it already follows this package with, or a new
        one (webrepos.follow_plan) in its usual folder (the folder of a source marked “Do not follow it”, which the
        new one replaces)."""
        x = r["rpm"]
        web = self._web_page()
        have = next((s for s in (web.sources if web else []) if s.get("package") == x["name"]
                     and s.get("type", "github") != "manual"), None)
        if have:
            return have
        f = x["follow"]
        manual = self._manual_source(x["name"])
        folder = (manual or {}).get("folder") or (web.default_folder() if web else "")
        return websources.new_source(x["name"], f["type"], folder,
                                     repo=f.get("repo", ""), pattern=f.get("pattern", ""), url=f.get("url", ""),
                                     page=f.get("page", ""), tag_prefix=f.get("tag_prefix", ""))

    def _repo_named(self, name):
        """The repository with this name (or alias) here, when it is a real one: not a folder of this computer
        (the folder where “Programs from the web” keeps its files is often a local repository)."""
        for repo in self.repos:
            if name in (repo.get("name"), repo.get("alias")):
                url = (repo.get("url") or "").lower()
                return None if url.startswith(("dir:", "plaindir:", "file:", "iso:", "hd:", "/")) else repo
        return None

    def _rpm_repo_note(self, r):
        """When a repository here has a package with the name of the RPM file: where the installed one comes from,
        or which repository has it, and that an update of the system can put the repository's version back. ''
        when none does, or before the repositories are read."""
        if self._rpm_keys is None:  # the repositories here are not read yet
            return ""
        name = r["rpm"]["name"]
        state = ((self.vendor_found or {}).get("rpm_repos") or {}).get(name) or {}
        mine = state.get("installed_from") or ""
        if self._repo_named(mine):
            return _("The {name} you have comes from the repository “{repo}”. If you follow this file instead, an "
                     "update of the system can put the repository's version back.").format(name=name, repo=mine)
        other = next((x for x in state.get("repos") or [] if self._repo_named(x)), "")
        if other:
            return _("The repository “{repo}” also has {name}: an update of the system can put the repository's "
                     "version in place of this file.").format(name=name, repo=other)
        return ""

    def _rpm_button(self, r):
        """(label, tooltip, enabled) of the button of an RPM file."""
        x = r["rpm"]
        s = short(x["name"])
        web = self._web_page()
        later = _("Nothing is installed until you press “Do it now…”.")
        if web is None:
            return (_("Follow {name}…").format(name=s), _("“Programs from the web” is only on this computer: it "
                                                         "cannot install files on another one."), False)
        have = r.get("installed_version")
        if have and backend.vercmp(have, r["version"]) >= 0:
            return (_("{name} is installed").format(name=s),
                    _("You already have version {version}: “Programs from the web” says when there is a newer "
                      "one.").format(version=have) if self._followed(x["name"]) else
                    _("You already have version {version}.").format(version=have), False)
        if web._in_queue(x["name"]):
            return (_("{name} is prepared ✓").format(name=s), _("It waits in the bar at the bottom of the window, "
                                                                "where you can see it, simulate it and press “Do it "
                                                                "now…”."),
                    False)
        size = human_size(x["size"]) if x.get("size") else "?"
        if self._followed(x["name"]):
            return (_("Prepare {name}").format(name=s),
                    _("“Programs from the web” already follows {name}: it downloads the file ({size}), checks it and "
                      "prepares it in the bar at the bottom (it may ask you about the file first).").format(
                        name=x["name"], size=size)
                    + " " + later, True)
        return (_("Follow {name} and prepare it…").format(name=s),
                _("Asks first. Then “Programs from the web” follows {name}: it downloads the file ({size}), checks "
                  "it and prepares it in the bar at the bottom (it may ask you about the file first).").format(
                    name=x["name"], size=size)
                + " " + later, True)

    def rpm_follow(self, r):
        """Follow the RPM file in “Programs from the web” (after a question, when it is not followed yet; a source
        marked “Do not follow it” is replaced), and let it download, check and prepare it."""
        web = self._web_page()
        if web is None or not self._rpm_button(r)[2]:
            return
        x = r["rpm"]
        name = x["name"]
        if not self._followed(name):
            src = self._rpm_source(r)
            sig = (_("The file is not signed: before it is prepared, Zypp Desk asks whether to allow it.")
                   if not x.get("signers") else _("The file is signed; rpm checks the signature."))
            key = x.get("key") if x.get("signers") and not self._file_key_known(x) else None
            items = [key_item(key, x["key_url"], name)] if key else []
            items += [("application-x-rpm|package-x-generic", _("{name} {version}, from {site}").format(
                name=name, version=r["version"], site=r["site"]),
                (_("{file}, {size} to download.").format(file=x.get("file") or name, size=human_size(x["size"]))
                 if x.get("size") else x.get("file") or name) + "\n" + sig),
                ("folder-download|folder", _("Followed from {where}").format(where=websources.origin_text(src)),
                 _("Once it is installed, the file is kept in {folder}.").format(folder=src.get("folder") or "?")
                 + ("\n" + _("{name} is marked “Do not follow it” there now: from now on it is followed.").format(
                    name=name)
                    if self._manual_source(name) else ""))]
            warnings = [n for n in (self._rpm_repo_note(r), file_elsewhere_note(x)) if n]
            if key:
                warnings.append(_("From then on, rpm trusts every package signed with this key."))
            if not x["trusted"]:
                warnings.insert(0, RPM_BY_NAME[2] + "\n" + RPM_BY_NAME[3])
            if not confirm(self, _("Follow {name} in “Programs from the web”?").format(name=name),
                           _("Follow it and prepare it"),
                           buttons=queue_buttons(_("Follow it and prepare it")),
                           window_title=_("An RPM file from the authors"),
                           icon_name=("internet-web-browser" if len(warnings) == bool(key) else
                                      "dialog-warning|internet-web-browser"),
                           items=items, warning="\n\n".join(warnings) or None,
                           means=_("“Programs from the web” follows {name} from now on: it downloads the file, checks "
                                   "it and prepares it in the bar at the bottom, and Updates says when there is a new "
                                   "version. Nothing is installed until you press “Do it now…”.").format(name=name),
                           password=False, help_topic="web"):
                return
            web.follow_source(src)
            if key:
                web.prepare_key(name, key, x["key_url"])
        web.get_new_versions([name], on_finished=lambda: not self._closed and self._selected(self.vendor))
        self._queued(_("“Programs from the web” downloads and checks {name}; the terminal shows how it goes.").format(
            name=name))

    def vendor_add(self, install):
        r = self.vendor.current()
        if r and kind_of(r) == "rpm":
            self.rpm_follow(r)
            return
        if r and kind_of(r) == "flatpak":
            self.author_flatpak_install(r)
            return
        if not r or not vendor_ok(r) or self._rpm_keys is None:
            return
        x = r["repo"]
        site = _host(x["page"]) or x["page"]
        plan = self._vendor_actions(r, install)
        items = []
        for a in plan:
            if a.kind == "key-import":
                k = x["key"]
                detail = _("Fingerprint: {fpr}").format(fpr=keys.nice_fpr(k["fingerprint"]))
                detail += "\n" + _("Published on {url}, the address that {site} gives.").format(url=x["key_url"],
                                                                                          site=site)
                detail += "\n" + _("The packages of this repository are signed with it.")
                items.append(("security-high|object-locked|dialog-password",
                              pgettext("change", "Trust the signing key “{name}”").format(name=k.get("name") or site),
                              detail))
            elif a.kind == "repo-add":
                items.append((REPO_ICON, pgettext("change", "Add the repository “{name}”").format(name=x["name"]),
                              x["base"] + "\n" + (
                                  _("Priority 100: other packages that openSUSE also has keep coming from openSUSE; "
                                    "{name} comes from this repository.").format(name=r["name"]) if install else
                                  _("Priority 100: packages that openSUSE also has keep coming from openSUSE."))))
            elif a.kind == "install":
                size = human_size(r["size"]) if r.get("size") else ""
                items.append(("application-x-rpm|package-x-generic",
                              pgettext("change", "Install {name}").format(name=r["name"]),
                              (_("Version {version}, {size} to download.").format(version=r["version"], size=size)
                               if size else _("Version {version}.").format(version=r["version"]))))
        color, short_, title, text = trust_of(r, "vendor")
        trusted = vendor_trusted(r)
        origin, origin_name = x.get("origin") or "", x.get("origin_name") or ""
        adds = any(a.kind == "repo-add" for a in plan)
        if not adds:  # the repository is already here, or in the queue
            question = _("Install {name} from the repository of {site}?").format(site=site, name=r["name"])
        elif not trusted and origin == webrepos.GITHUB and origin_name:  # whose project it is, in the question
            question = (_("Add the repository that the GitHub project {project} points to, and install {name}?") if
                        install else _("Add the repository that the GitHub project {project} points to?")).format(
                project=origin_name, name=r["name"])
        elif install:
            question = _("Add the repository of {site} and install {name}?").format(site=site, name=r["name"])
        else:
            question = _("Add the repository of {site}?").format(site=site)
        if origin == webrepos.KNOWN:
            lead = _("Zypp Desk knows this address of {site}, and has just checked what it gives.").format(site=site)
        elif trusted or not origin_name:
            lead = _("Found on {page}").format(page=x["page"])
        elif origin == webrepos.GITHUB:
            lead = _("Found on {page}, through the GitHub project {project}, which Zypp Desk found by its name "
                     "only.").format(page=x["page"], project=origin_name)
        elif origin == webrepos.FLATHUB:
            lead = _("Found on {page}, through the Flathub app {app}, which its developers have not verified.").format(
                page=x["page"], app=origin_name)
        else:
            lead = _("Found on {page}, through a package of the repository {repo}, which is not one of "
                     "openSUSE's.").format(page=x["page"], repo=origin_name)
        warning = title + "\n" + text
        note = elsewhere_note(x)
        if note:
            warning += "\n\n" + note
        if not confirm(self, question, _("Prepare it") if len(plan) == 1 else _("Prepare them"),
                       window_title=_("Authors' web sites"),
                       icon_name=("internet-web-browser|applications-internet" if trusted else
                                  "dialog-warning|internet-web-browser"), items=items,
                       lead=lead, warning=warning, commands_=commands_of(plan),
                       means=_("it is only prepared: nothing changes until you press “Do it now…”."),
                       password=False, help_topic="repos", queue=True):
            return
        for a in plan:
            if a.kind == "install":
                self._install(r["name"], a.target)
            else:
                self.ctx.queue.add(a)
        if not adds:
            self._queued(_("Prepared in the bar at the bottom: install {name}.").format(name=r["name"]))
        elif install:
            self._queued(_("Prepared in the bar at the bottom: the repository of {site} and {name} from it.").format(
                site=site, name=r["name"]))
        else:
            self._queued(_("Prepared in the bar at the bottom: the repository of {site}.").format(site=site))
        flash_queued(self.b_web_install if install else self.b_web_repo, lambda: self._selected(self.vendor))

    @staticmethod
    def _ref_step(r):
        """The command that installs the authors' Flatpak app for the user. flatpak gets the .flatpakref that Zypp
        Desk writes (webrepos.ref_path: only the values checked and shown, in a private folder), never the address of
        the web site: what it installs is what the question said. names: what the step installs (the notice at the
        end of the job names the app by it)."""
        st = Step("flatpak", ["install", "--user", "--noninteractive", "-y", "--from", webrepos.ref_path(r["ref"])])
        st.names = [r["app_id"]]
        return st

    def author_flatpak_install(self, r):
        """Install the Flatpak app the authors offer from their own server, after the usual question with the exact
        command; it runs at once (like adding a remote in the Flatpak page), for the user only. The .flatpakref
        flatpak reads is written just before (webrepos.write_ref_file)."""
        x = r["ref"]
        if r.get("installed") or not x["signed"] or self.ctx.runner.busy:
            return
        st = self._ref_step(r)
        detail = _("From the remote {url}, with the key in its .flatpakref file.").format(url=x["remote_url"])
        k = x.get("key") or {}
        if k.get("fingerprint"):
            detail += "\n" + _("Fingerprint: {fpr}").format(fpr=keys.nice_fpr(k["fingerprint"]))
        if x.get("runtime_repo"):
            detail += "\n" + _("If your user installation has no Flathub remote, flatpak adds it there too: the runtime "
                               "the app needs comes from Flathub.")
        warnings = [n for n in ("" if x["trusted"] else FLATPAK_BY_NAME[3], file_elsewhere_note(x)) if n]
        if not confirm(
                self, _("Install {name} from the authors' remote?").format(name=r["name"]), _("Yes, install it"),
                buttons=[("no", _("Not yet"), False),
                         ("yes", _("Yes, install it"), True, _("Runs now: {command}").format(command=st.display()))],
                window_title=_("A Flatpak app from the authors"), icon_name="flatpak-discover",
                items=[("flatpak-discover", pgettext("change", "Install the Flatpak app {app}").format(app=x["app_id"]),
                        detail),
                       ("internet-web-browser", _("Found on {page}").format(page=x["page"]), x.get("how") or "")],
                warning="\n\n".join(warnings) or None,
                means=_("Flatpak adds the authors' remote to your user installation and installs the app from it; its "
                        "updates come from there. No administrator password is needed."),
                commands_=[st.display()], password=False, help_topic="programs"):
            return
        try:
            webrepos.write_ref_file(x)
        except (OSError, ValueError) as e:
            self.notice.setText(_("Could not install it: {error}").format(error=e))
            self.notice.setStyleSheet(f"color: {RED};")
            return
        self.ctx.run([st], _("Install a Flatpak app from the authors"),
                     on_done=lambda *_a: not self._closed and run_async(self._local_state, on_done=self._local_loaded))

    def vendor_page(self):
        r = self.vendor.current()
        if r and kind_of(r) == "flatpak":
            open_web(r["ref"]["page"])
        elif r and kind_of(r) == "rpm":
            open_web(r["rpm"]["page"])
        elif r:
            open_web(r["repo"]["page"])

    def flathub_install(self):
        r = self.flathub.current()
        if not r:
            return
        if r.get("remote") != "flathub":
            remote, inst = r["remote"], "system"
            match = [x for x in self.flatpak_remotes if x["name"] == remote]
            if match:
                inst = match[0].get("installation", "system")
        else:
            hub = self._flathub_remote()
            if not hub:
                self.go_flatpak()
                return
            remote, inst = hub["name"], hub.get("installation", "system")
        self.ctx.queue.add(Action("flatpak-install", r["app_id"], remote=remote, installation=inst))
        self._queued(_("Prepared in the bar at the bottom: install the Flatpak app {name}.").format(name=r["name"]))
        flash_queued(self.b_fh_install, lambda: self._selected(self.flathub))

    def obs_page(self):
        r = self.obs.current()
        if r:
            QDesktopServices.openUrl(QUrl(f"https://build.opensuse.org/package/show/{r['project']}/{r['package']}"))

    def copr_page(self):
        r = self.copr.current()
        if r:
            open_web(r["page"])

    def flathub_page(self):
        r = self.flathub.current()
        if r and r.get("remote") == "flathub":
            QDesktopServices.openUrl(QUrl(f"https://flathub.org/apps/{r['app_id']}"))

    def go_flatpak(self):
        self.accept()
        self.ctx.go("flatpak")
