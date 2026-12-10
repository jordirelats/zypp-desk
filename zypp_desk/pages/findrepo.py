# SPDX-License-Identifier: GPL-3.0-or-later
"""Find software on line: openSUSE Build Service, Fedora COPR, Flathub and the authors' own web sites.

Type a program name and see who publishes it, with how much each source can be trusted. The
buttons only put changes in the queue (add a repository, install a package or a Flatpak app, import
the signing key of a repository that was just queued, after its own question); nothing runs until
Apply. The queue imports keys first, so zypper already trusts the key when it adds the repository.

As in the other pages, the list is on the left and the card of the selected result on the right: what it
is, its description and its details. Flathub and COPR send the description with the results; for the Build
Service it is asked for after (the first rows at once, the others when the mouse reaches them or they are
selected).

The authors' web sites (webrepos.py): the repository that the authors of a program publish on their own site, found
from the package's address, Flathub or GitHub, and checked (its packages must be signed with the key the site
publishes). Adding it puts three things in the queue, after one question: trust the key, add the repository with
priority 100 (the other packages that openSUSE also has stay openSUSE's; the package chosen comes from it), and
install the package. "Authors" (blue) only when the site comes from a trusted reference (webrepos.TRUSTED_ORIGINS);
a site found by its name only is "Found by name" (orange). Each search of the authors' sites stops the one before
it, and closing the window stops it too. The same tab also shows the RPM file the authors offer to download
(row kind "rpm": "Programs from the web" follows it, downloads it, checks it and puts it in the queue) and a Flatpak
app they offer from their own server, not from Flathub (kind "flatpak": a .flatpakref, installed for the user with
flatpak install --from, after a question); the Flathub app is only in the Flathub tab. Repository rows are kind
"repo".
"""

import html
import threading
import urllib.parse

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QIcon
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea, QTabWidget,
                               QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import backend, flatpak, host, keys, online, webrepos, websources
from ..explain import SERIOUS, WARN, severity_label
from ..i18n import _, ngettext, pgettext
from ..style import BLUE, GREEN, ORANGE, RED, dot
from ..simulation import human_size
from ..tasks import run_async
from ..txqueue import Action, pkg_ident
from ..question import ask_change, confirm, show_help
from ..runner import Step
from ..ui import button, icon, muted, rich_tip
from .apps import Details
from .bridges import queue_buttons
from .markbar import flash_queued, queue_label
from .repotools import REPO_ICON, commands_of, personal_project_question, short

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
            "web” follows it: it downloads each new version and checks it before it goes to the queue, and Updates "
            "says when there is one."))
FLATPAK_OK = (BLUE, _("Authors"), _("Flatpak app from the authors' own server"),
              _("The authors offer this Flatpak app from their own server, not from Flathub. Installing it adds "
                "their remote, with the key that the file brings, to your user installation: its updates then come "
                "from there."))
FLATPAK_BY_NAME = (ORANGE, _("Found by name"), _("Site found by its name only"),
                   _("Zypp Desk found this site by the program's name, and nobody checked that it belongs to the "
                     "authors of the program. Installing it adds their remote, with the key that the file brings: "
                     "do it only if you know that this is the program's own site."))
FLATPAK_UNSIGNED = (RED, _("Not checked"), _("The file brings no signing key"),
                    _("Flatpak checks every app with the key of its remote, and this file does not bring one. Zypp "
                      "Desk does not install it."))
RPM_BY_NAME = (ORANGE, _("Found by name"), _("Site found by its name only"),
               _("Zypp Desk found this site by the program's name, and nobody checked that it belongs to the authors "
                 "of the program: anybody can publish a file with this name. Install it only if you know that this "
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


def trust_of(row, kind):
    if kind == "vendor" and kind_of(row) == "flatpak":
        x = row["ref"]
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
        return color, _("Tumbleweed build"), title, text
    return TRUST[row["trust"]]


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
        lay.setContentsMargins(0, 8, 0, 0)
        self.status = muted("", self)
        lay.addWidget(self.status)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels(columns)
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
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
        self.queue_lbl = queue_label(self)  # in front of the buttons that only put something in the queue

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
        self.about.setStyleSheet(f"QLabel {{ border-left: 4px solid {color}; padding: 6px 10px; "
                                 "background: palette(base); border-radius: 6px; }")


class FindRepoDialog(QDialog):
    def __init__(self, ctx, term="", parent=None):
        super().__init__(parent or ctx)
        self.ctx = ctx
        # Freed when closed; answers that arrive later (searches, icons, keys) see _closed and do nothing.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self._closed = False
        self.setWindowTitle(_("Find software on line"))
        self.resize(1120, 720)  # the list and, beside it, the card of the selected result
        self.generation = 0
        self.repos = []
        self.flatpak_remotes = []
        self.flatpak_installed = set()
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
                              "own web site. Only the name you type is sent. Nothing changes until you press “Apply "
                              "the queue…” in the queue bar.")))

        self.tabs = QTabWidget(self)
        self.obs = ResultPanel("obs", [_("Package"), _("Project"), _("Version"), _("Trust")], self)
        self.copr = ResultPanel("copr", [_("Package"), _("COPR project"), _("Built for"), _("Version"), _("Trust")],
                                self)
        self.flathub = ResultPanel("flathub", [_("App"), _("Summary"), _("Developer"), _("Trust")], self)
        self.vendor = ResultPanel("vendor", [_("Package"), _("Where it comes from"), _("Version"), _("Trust")], self)
        self.vendor.add_address_row(self)
        self.tabs.addTab(self.obs, icon("repository", "folder-download"), _("openSUSE Build Service"))
        self.tabs.addTab(self.copr, icon("fedora", "folder-download"), _("Fedora COPR"))
        self.tabs.addTab(self.flathub, icon("flatpak-discover", "application-vnd.flatpak.ref"), _("Flathub"))
        self.tabs.addTab(self.vendor, icon("internet-web-browser", "applications-internet"), _("Authors' web sites"))
        lay.addWidget(self.tabs, 1)

        # buttons of each source: the ones after “To the queue:” only put changes in the queue, so none is green;
        # their labels name the selected result (_selected)
        self.b_obs_install = button(_("Add the repository and install…"), "list-add", lambda: self.obs_add(True))
        self.b_obs_repo = button(_("Only add the repository…"), "repository", lambda: self.obs_add(False))
        self.b_obs_page = button(_("Open the project page"), "internet-web-browser", self.obs_page)
        for b in (self.b_obs_page, self.obs.queue_lbl, self.b_obs_repo, self.b_obs_install):
            self.obs.buttons.addWidget(b)
        self.b_copr_add = button(_("Add the repository and install…"), "list-add", self.copr_add)
        self.b_copr_page = button(_("Open the project page"), "internet-web-browser", self.copr_page)
        for b in (self.b_copr_page, self.copr.queue_lbl, self.b_copr_add):
            self.copr.buttons.addWidget(b)
        self.b_fh_page = button(_("Open on Flathub"), "internet-web-browser", self.flathub_page)
        self.b_fh_go = button(_("Open the Flatpak page"), "go-next", self.go_flatpak)
        self.b_fh_go.setToolTip(_("Close this window and go to Flatpak, where the Flathub remote can be added."))
        self.b_fh_install = button(_("Install"), "list-add", self.flathub_install)
        for b in (self.b_fh_page, self.b_fh_go, self.flathub.queue_lbl, self.b_fh_install):
            self.flathub.buttons.addWidget(b)
        self.b_fh_go.hide()
        self.b_web_page = button(_("Open the page it comes from"), "internet-web-browser", self.vendor_page)
        self.b_web_repo = button(_("Only add the repository…"), "repository", lambda: self.vendor_add(False))
        self.b_web_install = button(_("Add the repository and install…"), "list-add", lambda: self.vendor_add(True))
        for b in (self.b_web_page, self.vendor.queue_lbl, self.b_web_repo, self.b_web_install):
            self.vendor.buttons.addWidget(b)

        self.notice = muted("", self)
        bottom = QHBoxLayout()
        b_help = button(_("Help"), None, lambda: show_help(self, "repos"), parent=self)
        b_help.setIcon(icon("help-contents", "help-about"))
        b_help.setFlat(True)
        b_help.setAutoDefault(False)
        b_help.setToolTip(_("What this means, in the help, in a small window over this one. Nothing changes."))
        bottom.addWidget(b_help)
        bottom.addWidget(self.notice, 1)
        b_close = button(_("Close"), None, self.accept)
        b_close.setToolTip(_("Close this window. What you put in the queue stays there."))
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
        self._closed = True
        self._vendor_stop.set()  # a search of the authors' sites still running stops
        super().done(result)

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
        remotes, installed = [], set()
        if flatpak.available():
            remotes = flatpak.remotes()
            installed = {a["application"] for a in flatpak.installed()}
        try:
            trusted = set(keys.installed_keys())
        except Exception:  # keys that cannot be read: the queue offers to import them (rpm takes a known key again)
            trusted = set()
        return repos, remotes, installed, trusted

    def _local_loaded(self, res, err):
        if self._closed:
            return
        if err or not res:
            if self._rpm_keys is None:
                self._rpm_keys = set()  # the buttons of the authors' sites must not wait for ever
            self._selected(self.vendor)
            return
        self.repos, self.flatpak_remotes, self.flatpak_installed, trusted = res
        if self._rpm_keys is None:
            self._rpm_keys = trusted
        for panel in (self.obs, self.copr, self.flathub, self.vendor):  # “already added” may change the buttons
            self._selected(panel)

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
        """The Flathub remote to install from: the system one if there is one."""
        hub = [r for r in self.flatpak_remotes if "flathub.org" in (r.get("url") or "") and r.get("enabled", True)]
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
        return res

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
            rows.append({"kind": "flatpak", "name": webrepos.app_name(x["app_id"]), "app_id": x["app_id"],
                         "version": x["branch"], "summary": x["title"], "description": "", "ref": x,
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
                r["installed"] = r["app_id"] in self.flatpak_installed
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
        if err:
            panel.status.setText(_("Could not search: {error}").format(error=err))
            panel.status.setStyleSheet(f"color: {RED};")
            return
        panel.status.setStyleSheet("color: palette(placeholder-text);")
        rows = rows or []
        self.tabs.setTabText(idx, f"{base} ({len(rows)})")
        if panel.kind == "vendor":
            res = getattr(self, "vendor_found", None) or {}
            hosts = []
            for url, _how in res.get("sites", []):
                h = _host(url)
                if h and h not in hosts and h != "raw.githubusercontent.com":
                    hosts.append(h)
            repo_rows = [r for r in rows if kind_of(r) == "repo"]
            rpm_rows = [r for r in rows if kind_of(r) == "rpm"]
            app_rows = [r for r in rows if kind_of(r) == "flatpak"]
            for r in repo_rows:  # a README of GitHub is shown as its project
                x = r["repo"]
                if not hosts and x.get("origin_name") and "raw.githubusercontent.com" in (x.get("page") or ""):
                    hosts.append("github.com/" + x["origin_name"])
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
            elif rpm_rows:
                panel.status.setText(ngettext(
                    "No RPM repository was found on {sites}, but the authors offer {n} RPM file to download: "
                    "“Programs from the web” can follow its new versions.", "No RPM repository was found on {sites}, "
                    "but the authors offer {n} RPM files to download: “Programs from the web” can follow their new "
                    "versions.", len(rpm_rows)).format(n=len(rpm_rows), sites=", ".join(hosts) or "?"))
            elif app_rows and not skipped:  # only the authors' own Flatpak app: the sentence after says it
                panel.status.setText(_("No RPM repository or RPM file was found on {sites}.").format(
                    sites=", ".join(hosts) or "?"))
            elif skipped:  # repositories were found, and none of them can be used: say why
                reasons = []
                for url, why in skipped:
                    t = f"{_host(url) or url}: {(why or '').rstrip('.')}"
                    if t not in reasons:
                        reasons.append(t)
                panel.status.setText(_("Repositories were found on {sites}, but none can be used here: "
                                       "{reasons}.").format(sites=", ".join(hosts) or "?",
                                                            reasons="; ".join(reasons[:3])
                                                            + (" …" if len(reasons) > 3 else "")))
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
                panel.status.setText(panel.status.text() + " " + ngettext(
                    "They also offer {n} RPM file to download.", "They also offer {n} RPM files to download.",
                    len(rpm_rows)).format(n=len(rpm_rows)))
            if app_rows:
                also = (_("The authors also offer a Flatpak app from their own server ({host}), not from Flathub.")
                        if repo_rows or rpm_rows else
                        _("The authors offer a Flatpak app from their own server ({host}), not from Flathub."))
                panel.status.setText(panel.status.text() + " " + also.format(host=app_rows[0]["site"]))
        elif not rows:
            panel.status.setText(_("Nothing found with this name."))
        elif panel.kind == "obs":
            exact = sum(1 for r in rows if r["exact"])
            panel.status.setText(ngettext("{n} project publishes exactly this name for Tumbleweed; similar names "
                                          "follow.", "{n} projects publish exactly this name for Tumbleweed; similar "
                                          "names follow.", exact).format(n=exact) if exact else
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
        for c in range(panel.tree.columnCount()):
            panel.tree.resizeColumnToContents(c)
        if panel.tree.columnWidth(1) > 380:
            panel.tree.setColumnWidth(1, 380)
        if panel.tree.topLevelItemCount():
            panel.tree.setCurrentItem(panel.tree.topLevelItem(0))
        if panel.kind in ("obs", "copr", "vendor") and not self.ctx.icon_catalog:
            self._icon_tries = 0
            QTimer.singleShot(2000, self, self._refresh_pkg_icons)  # the dialog as context: no call once it is gone
        if panel.kind == "obs":
            self._want_obs_desc([self._obs_key(r) for r in rows[:OBS_DESC_FIRST]])
        if panel.kind == "flathub":
            for r in rows[:40]:
                if r.get("icon_url"):
                    run_async(online.icon_file, r["icon_url"],
                              on_done=lambda path, e, app=r["app_id"], g=gen: self._icon(g, app, path))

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
                _("It is not the app of Flathub: it comes from the authors' own remote ({host}), and its updates come "
                  "from there.").format(host=r["site"]),
                _("It is installed for you only (user installation): no administrator password is needed.")]
        if kind == "vendor" and kind_of(r) == "rpm":
            x = r["rpm"]
            src = self._rpm_source(r)
            notes = [_("The address of the file has its version in it, and it is on another server than the page: "
                       "“Programs from the web” can install this version, but it will not see the newer ones by "
                       "itself.") if x["follow"].get("fixed") and src.get("url") == x["url"] else
                     _("“Programs from the web” follows it from {where}: it says in Updates when there is a new "
                       "version.").format(where=websources.origin_text(src))]
            if not x.get("signers"):
                notes.append(_("The file is not signed, so rpm cannot confirm who made it: zypper installs it only "
                               "after you allow it, in a question."))
            elif not self._signer_known(x["signers"]):
                notes.append(_("The file is signed with a key that this computer does not know yet: zypper refuses "
                               "it until you import the authors' key (Signing keys → Import a key…)."))
            if x.get("distro") == "rhel":
                notes.append(_("Its name says it is made for Fedora or Red Hat: library names can differ in openSUSE, "
                               "so installing it can fail."))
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
            rows = [(_("App ID"), e(r["app_id"])), (_("Branch"), e(x["branch"])),
                    (_("Remote"), e(x["remote_url"])),
                    (_("Signature"), e(_("The file brings the remote's key.") if x["signed"] else
                                       _("The file brings no key."))),
                    (_("Found on"), self._link(x["page"])),
                    (_("How the site was found"), e(x.get("how") or ""))]
        elif panel.kind == "vendor" and kind_of(r) == "rpm":
            x = r["rpm"]
            if not x.get("signers"):
                sig = _("Not signed.")
            elif self._signer_known(x["signers"]):
                sig = _("Signed with a key that this computer trusts ({key}).").format(key=", ".join(x["signers"]))
            else:
                sig = _("Signed with the key {key}, which this computer does not know yet.").format(
                    key=", ".join(x["signers"]))
            have = r.get("installed_version")
            rows = [(_("Version"), e(r["version"])),
                    (_("Installed"), e(have) if have else ""),
                    (_("Download"), e(human_size(x["size"])) if x.get("size") else ""),
                    (_("File"), e(x.get("file") or "")), (_("Signature"), e(sig)),
                    (_("Found on"), self._link(x["page"])),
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
                    (_("Repository"), e(x["base"])), (_("Found on"), self._link(x["page"])),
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
        """Labels and tooltips that name the selected result, say that they only fill the queue, and show the
        exact commands. “…” only when a question comes first (a personal project, a signing key to trust)."""
        try:
            self._label_buttons_of(panel, r)
        except (KeyError, TypeError, ValueError):  # a result without some field: the buttons keep plain labels
            pass

    def _label_buttons_of(self, panel, r):
        later = _("Nothing changes until you apply the queue.")
        s = short(r["name"])
        if panel.kind == "obs":
            have = self._repo_with_url(r["url"])
            self.b_obs_page.setToolTip(
                _("Open the page of {project} in the web browser.").format(project=r["project"])
                + "\n" + f"https://build.opensuse.org/package/show/{r['project']}/{r['package']}")
            if r["trust"] == online.OFFICIAL:
                self.b_obs_install.setText(_("Install {name}").format(name=s) if s else _("Install it"))
                self.b_obs_install.setToolTip(
                    _("Puts in the queue: install {name} from your openSUSE repositories.").format(name=r["name"])
                    + " " + later + "\n" + "\n".join(commands_of([Action("install", r["name"], package=r["name"])])))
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
                tip = _("Puts in the queue: install {name} from the repository you already have.").format(
                    name=r["name"])
            else:
                text = (_("Add the repository and install {name}").format(name=s) if s else
                        _("Add the repository and install it"))
                tip = _("Puts in the queue: add the repository {project} and install {name} from it.").format(
                    project=r["project"], name=r["name"])
            self.b_obs_install.setText(text + ("…" if personal or not have else ""))
            self.b_obs_install.setToolTip(tip + key + " " + later + "\n" + "\n".join(commands_of(add + install)))
            self.b_obs_repo.setText(_("Only add the repository") + ("" if have else "…"))
            self.b_obs_repo.setToolTip(
                _("This repository is already added here.") if have else
                _("Puts in the queue: add the repository {project}, without installing anything.").format(
                    project=r["project"]) + key + " " + later + "\n" + "\n".join(commands_of(add)))
        elif panel.kind == "copr":
            have = self._repo_with_url(r["url"])
            alias = have["alias"] if have else self._free_alias(online.copr_alias(r))
            add = [] if have else [Action("repo-add", alias, url=r["url"], name=f"COPR {r['project']} ({r['chroot']})",
                                          autorefresh=True, priority=99, gpg="allow-unsigned-repo")]
            install = [Action("install", f"{alias}:{r['name']}", package=r["name"])]
            self.b_copr_add.setText(_("Add the repository and install {name}…").format(name=s) if s else
                                    _("Add the repository and install it…"))
            self.b_copr_add.setToolTip(
                _("Asks first, then puts in the queue: add the COPR repository {project} and install {name} from "
                  "it.").format(project=r["project"], name=r["name"]) + " " + later + "\n"
                + "\n".join(commands_of(add + install)))
            self.b_copr_page.setToolTip(_("Open the page of {project} in the web browser.").format(project=r["project"])
                                        + "\n" + (r.get("page") or ""))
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
                self.b_web_install.setToolTip(FLATPAK_UNSIGNED[3])
            else:
                self.b_web_install.setText(_("Install the Flatpak app…"))
                self.b_web_install.setToolTip(
                    _("Asks first, with the exact command, then installs it at once for you only (it does not go "
                      "through the queue): flatpak adds the authors' remote and installs the app from it.") + "\n"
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
            self.b_fh_install.setText(_("Install {name}").format(name=s) if s else _("Install it"))
            local_remote = r.get("remote") != "flathub"
            hub = self._flathub_remote()
            if local_remote or hub:
                if local_remote:
                    remote = r["remote"]
                    match = [x for x in self.flatpak_remotes if x["name"] == remote]
                    inst = match[0].get("installation", "system") if match else "system"
                else:
                    remote, inst = hub["name"], hub.get("installation", "system")
                self.b_fh_install.setToolTip(
                    _("Puts in the queue: install the Flatpak app {name} from {remote}.").format(
                        name=r["name"], remote=remote) + " " + later + "\n"
                    + "\n".join(commands_of([Action("flatpak-install", r["app_id"], remote=remote,
                                                    installation=inst)])))
            else:
                self.b_fh_install.setToolTip(_("The Flathub remote is not configured here: add it in the Flatpak "
                                               "page first."))
            self.b_fh_page.setToolTip(_("Remotes other than Flathub have no page there.") if local_remote else
                                      _("Open the page of {name} on Flathub in the web browser.").format(name=r["name"])
                                      + "\n" + f"https://flathub.org/apps/{r['app_id']}")

    @staticmethod
    def _vendor_tip(plan, name):
        """What a button of the authors' sites puts in the queue, from its plan (the key only when rpm does not trust
        it yet, the repository only when it is not here yet)."""
        kinds = {a.kind for a in plan}
        key, repo, inst = "key-import" in kinds, "repo-add" in kinds, "install" in kinds
        if key and repo and inst:
            return _("Asks first, then puts in the queue: trust the signing key of the site, add the repository and "
                     "install {name} from it.").format(name=name)
        if repo and inst:
            return _("Asks first, then puts in the queue: add the repository and install {name} from it.").format(
                name=name)
        if key and repo:
            return _("Asks first, then puts in the queue: trust the signing key of the site and add the repository, "
                     "without installing anything.")
        if repo:
            return _("Asks first, then puts in the queue: add the repository, without installing anything.")
        return _("Asks first, then puts in the queue: install {name} from this repository.").format(name=name)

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
            self.vendor.queue_lbl.hide()  # it runs at once after its question: it does not go to the queue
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
            if branch != "stable":
                extra = "<br>" + html.escape(_("Its branch is “{branch}”, not “stable”: it is often a development "
                                               "build, newer and less tested.").format(branch=branch))
        elif panel.kind == "vendor" and kind_of(r) == "rpm":
            if not r["rpm"]["trusted"] or not r["rpm"].get("signers"):
                short_ = severity_label(WARN) + " · " + short_
            if not r["rpm"].get("signers"):
                extra = "<br>" + html.escape(_("The file is not signed: before it goes to the queue, Zypp Desk asks "
                                               "whether to allow it."))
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
                                                       r["installs"]).format(n=r["installs"]))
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
            self._queued(_("Added to the queue: install {name}.").format(name=r["name"]))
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
        self._queued(_("Added to the queue: the repository {project} and {name} from it.").format(
            project=r["project"], name=r["name"]) if install else
            _("Added to the queue: the repository {project}.").format(project=r["project"]))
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
                    project=r["project"], chroot=r["chroot"], name=r["name"]), _("Add them to the queue"),
                window_title=_("Fedora COPR"), icon_name="dialog-warning" if r.get("tumbleweed") else "dialog-error",
                items=[(REPO_ICON, pgettext("change", "Add the repository “{name}”").format(
                            name=f"COPR {r['project']} ({r['chroot']})"), r["url"]),
                       ("application-x-rpm|package-x-generic", pgettext("change", "Install {name}").format(
                           name=r["name"]), _("From this repository."))],
                warning=title + "\n" + text,
                means=_("it only goes to the queue: nothing changes until you apply it."),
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
        self._queued(_("Added to the queue: the repository {project} and {name} from it.").format(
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
            lead = _("The packages of {project} are signed with this key. Add its import to the queue, so that they "
                     "can be checked?").format(project=project)
        else:
            lead = _("zypper must trust the signing key of {project} before it can read the repository. Add its "
                     "import to the queue?").format(project=project)
        detail = _("Fingerprint: {fpr}").format(fpr=keys.nice_fpr(fpr))
        if k["uids"]:
            detail += "\n" + _("Name in the key: {uid}").format(uid=k["uids"][0])
        warning = _("From then on, rpm trusts every package signed with this key.")
        if k.get("revoked") or k.get("expired"):
            warning = (_("Its owner revoked this key: it must not be used.") if k.get("revoked") else
                       _("This key has expired.")) + "\n\n" + warning
        buttons = [("no", _("Not yet"), False)]
        if not k.get("revoked"):
            buttons.append(("yes", _("Add to the queue"), True))
        answer = ask_change(
            self, _("Trust the signing key of {project}?").format(project=project),
            window_title=_("Import a signing key"),
            icon_name="security-high|object-locked|dialog-password", lead=lead,
            items=[("security-high|object-locked|dialog-password",
                    pgettext("change", "Trust the signing key “{name}”").format(name=k.get("name") or project),
                    detail)],
            means=_("it is imported first when you apply the queue, before the repository is added. Nothing changes "
                    "until then."),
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

    def _web_page(self):
        """The page “Programs from the web”, or None where it is not (another computer)."""
        if "websources" in getattr(self.ctx, "unavailable", ()):
            return None
        return getattr(self.ctx, "pages", {}).get("websources")

    def _rpm_source(self, r):
        """How “Programs from the web” follows this file: the source it already has for this package, or a new
        one (webrepos.follow_plan) in its usual folder."""
        x = r["rpm"]
        web = self._web_page()
        have = next((s for s in (web.sources if web else []) if s.get("package") == x["name"]), None)
        if have:
            return have
        f = x["follow"]
        return websources.new_source(x["name"], f["type"], web.default_folder() if web else "",
                                     repo=f.get("repo", ""), pattern=f.get("pattern", ""), url=f.get("url", ""),
                                     page=f.get("page", ""), tag_prefix=f.get("tag_prefix", ""))

    def _rpm_button(self, r):
        """(label, tooltip, enabled) of the button of an RPM file."""
        x = r["rpm"]
        s = short(x["name"])
        web = self._web_page()
        later = _("Nothing is installed until you apply the queue.")
        if web is None:
            return (_("Follow {name}…").format(name=s), _("“Programs from the web” is only on this computer: it "
                                                         "cannot install files on another one."), False)
        have = r.get("installed_version")
        if have and backend.vercmp(have, r["version"]) >= 0:
            return (_("{name} is installed").format(name=s),
                    _("You already have version {version}: “Programs from the web” says when there is a newer "
                      "one.").format(version=have) if any(q.get("package") == x["name"] for q in web.sources) else
                    _("You already have version {version}.").format(version=have), False)
        if web._in_queue(x["name"]):
            return (_("{name} is in the queue ✓").format(name=s), _("It waits in the queue: review, simulate and "
                                                                    "apply the queue at the bottom of the window."),
                    False)
        size = human_size(x["size"]) if x.get("size") else "?"
        if any(q.get("package") == x["name"] for q in web.sources):
            return (_("Put {name} in the queue").format(name=s),
                    _("“Programs from the web” already follows {name}: it downloads the file ({size}), checks it and "
                      "puts it in the queue (it may ask first).").format(name=x["name"], size=size) + " " + later,
                    True)
        return (_("Follow {name} and put it in the queue…").format(name=s),
                _("Asks first. Then “Programs from the web” follows {name}: it downloads the file ({size}), checks "
                  "it and puts it in the queue (it may ask first).").format(name=x["name"], size=size) + " " + later,
                True)

    def rpm_follow(self, r):
        """Follow the RPM file in “Programs from the web” (after a question, when it is not followed yet), and
        let it download, check and queue it."""
        web = self._web_page()
        if web is None or not self._rpm_button(r)[2]:
            return
        x = r["rpm"]
        name = x["name"]
        followed = any(q.get("package") == name for q in web.sources)
        if not followed:
            src = self._rpm_source(r)
            sig = (_("The file is not signed: before it goes to the queue, Zypp Desk asks whether to allow it.")
                   if not x.get("signers") else _("The file is signed; rpm checks the signature."))
            items = [("application-x-rpm|package-x-generic", _("{name} {version}, from {site}").format(
                name=name, version=r["version"], site=r["site"]),
                (_("{file}, {size} to download.").format(file=x.get("file") or name, size=human_size(x["size"]))
                 if x.get("size") else x.get("file") or name) + "\n" + sig),
                ("folder-download|folder", _("Followed from {where}").format(where=websources.origin_text(src)),
                 _("The file is kept in {folder} once you accept it.").format(folder=src.get("folder") or "?"))]
            if not confirm(self, _("Follow {name} in “Programs from the web”?").format(name=name),
                           _("Follow it and put it in the queue"),
                           buttons=queue_buttons(_("Follow it and put it in the queue")),
                           window_title=_("An RPM file of the authors"), icon_name="internet-web-browser",
                           items=items,
                           means=_("“Programs from the web” follows {name} from now on: it downloads the file, checks "
                                   "it and puts it in the queue, and Updates says when there is a new version. "
                                   "Nothing is installed until you apply the queue.").format(name=name),
                           password=False, help_topic="web"):
                return
            web.follow_source(src)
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
        if trusted or not origin_name:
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
        if not confirm(self, question, _("Add it to the queue") if len(plan) == 1 else _("Add them to the queue"),
                       window_title=_("Authors' web sites"),
                       icon_name=("internet-web-browser|applications-internet" if trusted else
                                  "dialog-warning|internet-web-browser"), items=items,
                       lead=lead, warning=warning, commands_=commands_of(plan),
                       means=_("it only goes to the queue: nothing changes until you apply it."),
                       password=False, help_topic="repos", queue=True):
            return
        for a in plan:
            if a.kind == "install":
                self._install(r["name"], a.target)
            else:
                self.ctx.queue.add(a)
        if not adds:
            self._queued(_("Added to the queue: install {name}.").format(name=r["name"]))
        elif install:
            self._queued(_("Added to the queue: the repository of {site} and {name} from it.").format(
                site=site, name=r["name"]))
        else:
            self._queued(_("Added to the queue: the repository of {site}.").format(site=site))
        flash_queued(self.b_web_install if install else self.b_web_repo, lambda: self._selected(self.vendor))

    @staticmethod
    def _ref_step(r):
        """The command that installs the authors' Flatpak app for the user: flatpak reads the .flatpakref, adds its
        remote with the key it brings and installs the app."""
        return Step("flatpak", ["install", "--user", "--noninteractive", "-y", "--from", r["ref"]["ref_url"]])

    def author_flatpak_install(self, r):
        """Install the Flatpak app the authors offer from their own server, after the usual question with the exact
        command; it runs at once (like adding a remote in the Flatpak page), for the user only."""
        x = r["ref"]
        if r.get("installed") or not x["signed"] or self.ctx.runner.busy:
            return
        st = self._ref_step(r)
        if not confirm(
                self, _("Install {name} from the authors' remote?").format(name=r["name"]), _("Yes, install it"),
                buttons=[("no", _("Not yet"), False),
                         ("yes", _("Yes, install it"), True, _("Runs now: {command}").format(command=st.display()))],
                window_title=_("A Flatpak app of the authors"), icon_name="flatpak-discover",
                items=[("flatpak-discover", pgettext("change", "Install the Flatpak app {app}").format(app=x["app_id"]),
                        _("From the remote {url}, with the key that the file brings.").format(url=x["remote_url"])),
                       ("internet-web-browser", _("Found on {page}").format(page=x["page"]), x.get("how") or "")],
                warning=None if x["trusted"] else FLATPAK_BY_NAME[3],
                means=_("Flatpak adds the authors' remote to your user installation and installs the app from it; its "
                        "updates come from there. No administrator password is needed."),
                commands_=[st.display()], password=False, help_topic="programs"):
            return
        self.ctx.run([st], _("Install a Flatpak app of the authors"),
                     on_done=lambda *_a: not self._closed and run_async(self._local_state, on_done=self._local_loaded))

    def vendor_page(self):
        r = self.vendor.current()
        if r and kind_of(r) == "flatpak":
            QDesktopServices.openUrl(QUrl(r["ref"]["page"]))
        elif r and kind_of(r) == "rpm":
            QDesktopServices.openUrl(QUrl(r["rpm"]["page"]))
        elif r:
            QDesktopServices.openUrl(QUrl(r["repo"]["page"]))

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
        self._queued(_("Added to the queue: install the Flatpak app {name}.").format(name=r["name"]))
        flash_queued(self.b_fh_install, lambda: self._selected(self.flathub))

    def obs_page(self):
        r = self.obs.current()
        if r:
            QDesktopServices.openUrl(QUrl(f"https://build.opensuse.org/package/show/{r['project']}/{r['package']}"))

    def copr_page(self):
        r = self.copr.current()
        if r:
            QDesktopServices.openUrl(QUrl(r["page"]))

    def flathub_page(self):
        r = self.flathub.current()
        if r and r.get("remote") == "flathub":
            QDesktopServices.openUrl(QUrl(f"https://flathub.org/apps/{r['app_id']}"))

    def go_flatpak(self):
        self.accept()
        self.ctx.go("flatpak")
