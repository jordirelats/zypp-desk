# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs from the web: programs installed from RPM files downloaded from the web, and their new versions.

Under the list, "Bridge packages" (pages/bridges.py): the packages Zypp Desk made so that programs made for
Fedora could be installed, and whether each one is still needed. A new version of a program from the web is
looked at before it goes to the queue: when it asks for things by their Fedora names, the question of the
bridge comes first, and the bridge (new, or a new release of it) goes to the queue with the program.
"""

import html
import json
import os
import re
import threading
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

from PySide6.QtCore import QFile, QLocale, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QTextBrowser, QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from .. import appicons, backend, bridge, keys, question, webkeep, websources
from ..i18n import _, ngettext, pgettext
from ..style import BLUE, GREEN, GREY, ORANGE, RED
from ..tasks import run_async
from ..txqueue import Action, Needs
from ..wheelguard import guard as wheel_guard
from ..ui import web_link  # noqa: I001
from ..ui import tip_text  # noqa: I001
from ..ui import Card, PAGE_MARGINS, Page, RoomSplitter, button, error_box, heading, icon, info_box, muted
from .bridges import RPM_ICON, BridgesBox, ask_bridge, ask_unmapped, queue_bridge, queue_buttons

SIG_TEXT = {
    "verified": _("signed, and rpm verified the signature"),
    "unsigned": _("not signed"),
    "bad": _("the signature does NOT verify"),
}
KINDS = [
    ("github", _("GitHub releases")),
    ("url", _("A fixed download address")),
    ("page", _("A download page")),
    ("manual", _("Do not follow it")),
]
KIND_SHORT = {"github": _("GitHub"), "url": _("Address"), "page": _("Page"), "manual": _("Not followed")}


KEY_ICON = "security-high|object-locked|dialog-password"


def key_item(k, url, name):
    """The row of a question that says which key is going to be trusted (k: webrepos.vendor_key)."""
    return (KEY_ICON, pgettext("change", "Trust the signing key “{name}”").format(name=k.get("name") or name),
            _("Fingerprint: {fpr}").format(fpr=keys.nice_fpr(k["fingerprint"])) + "\n"
            + _("Published on {url}. Zypp Desk checked that {name} is signed with it.").format(url=url, name=name))


def selectable_in_question(text):
    """The label with this text (a key's fingerprint) in the question that opens next can be selected with the mouse, to
    copy it or to compare it with the one on the authors' site."""
    def go():
        w = QApplication.activeModalWidget()
        for lbl in (w.findChildren(QLabel) if w is not None else ()):
            if text in lbl.text():
                lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    QTimer.singleShot(0, go)


def sig_text(sig):
    if sig and sig.startswith("nokey:"):
        return _("signed with a key rpm does not know ({key})").format(key=sig[6:])
    return SIG_TEXT.get(sig, sig or "")


def home_short(path):
    home = str(Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home + "/") else path


NAME_IN_LABEL = 20  # a longer program name does not go into a button: the button says "it" or "the selected one"


def short_name(name, version=None):
    """The name (and version) of a program for a button label, or "" when it would make the button too wide."""
    if not name:
        return ""
    if version and len(name) + len(version) < NAME_IN_LABEL + 4:
        return f"{name} {version}"
    return name if len(name) <= NAME_IN_LABEL else ""


def local_packages():
    """Installed packages that came from a local folder (plaindir) repository: the usual web downloads."""
    return local_state()["packages"]


def local_state():
    """The local folder repositories ({folder: repo}) and the installed packages that come from them."""
    folders, packages, aliases = {}, {}, set()
    for r in backend.repos():
        aliases.add(r["alias"])
        if r["type"] != "plaindir" or not r["url"].startswith("dir:") or webkeep.is_ours(r["url"]):
            continue
        folder = urllib.parse.unquote(r["url"][4:]).rstrip("/") or "/"
        folders[folder] = r
        try:
            root, _code = backend.xml(["search", "--installed-only", "--details", "--repo", r["alias"]])
        except backend.ZypperError:
            continue
        for s in root.iter("solvable"):
            if s.get("status") == "installed":
                packages[s.get("name")] = folder
    return {"folders": folders, "packages": packages, "aliases": aliases}


def github_guess(name):
    """The most starred GitHub project with this name, as a suggestion the user confirms."""
    q = urllib.parse.quote(f"{name} in:name")
    req = urllib.request.Request(f"https://api.github.com/search/repositories?q={q}&sort=stars&per_page=3",
                                 headers={"Accept": "application/vnd.github+json",
                                          "User-Agent": websources.USER_AGENT})
    with websources.https_open(req, timeout=20) as r:
        items = json.load(r).get("items", [])
    return [i["full_name"] for i in items]


def _confirm_alone(parent, title, yes, **kw):
    """A question nobody has just pressed a button for (it comes after a download or a look at the web): it waits
    while you write, and takes no key at first (question.comes_alone)."""
    return question.confirm(parent, title, yes, alone=True, **kw)


class SourceDialog(QDialog):
    """Where a program is published: GitHub, a fixed address, a download page, or not followed.

    One form: the rows that do not belong to the chosen kind are hidden. The patterns that choose the file
    are filled in from the package name and kept under “Advanced”, because they are regular expressions."""

    def __init__(self, local, source=None, default_folder="", package=None, parent=None):
        super().__init__(parent)
        self._closed = False  # set when it closes: the answer of “Look for it on GitHub” may come later
        self.local = local
        # what the button that opens it says: "Follow a program…", "Follow {name}…" or "Edit {name}…"
        if source:
            self.setWindowTitle(_("Edit where {name} is published").format(name=source["package"]))
        elif package:
            self.setWindowTitle(_("Follow {name}").format(name=package))
        else:
            self.setWindowTitle(_("Follow a program"))
        self.setMinimumWidth(640)
        lay = QVBoxLayout(self)
        title = heading(self.windowTitle(), 1.3, self)
        title.setTextFormat(Qt.TextFormat.PlainText)  # a package name
        lay.addWidget(title)
        self.form = form = QFormLayout()
        lay.addLayout(form)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.package = QComboBox(self)
        self.package.setEditable(True)
        self.package.addItems(sorted(local))
        self.kind = QComboBox(self)
        for k, label in KINDS:
            self.kind.addItem(label, k)
        wheel_guard(self.package, self.kind)  # (the wheel over them, passing by, changes nothing)
        form.addRow(_("Installed package:"), self.package)
        form.addRow(_("Where it is published:"), self.kind)

        # GitHub
        self.repo = QLineEdit(self)
        self.repo.setPlaceholderText(_("owner/project on github.com"))
        find = QPushButton(_("Look for it on GitHub"), self)
        find.setToolTip(_("Search github.com for a project with the name of the installed package, and fill in the "
                          "one with most stars. Check it before saving."))
        find.clicked.connect(self._find)
        self.r_repo = self._row(_("GitHub project:"), self._hbox(self.repo, find))
        # fixed address
        self.url = QLineEdit(self)
        self.r_url = self._row(_("Download address:"), self.url)
        # download page
        self.page = QLineEdit(self)
        self.page.setPlaceholderText("https://…")
        self.r_page = self._row(_("Download page:"), self.page)
        # not followed
        self.note = QLineEdit(self)
        self.note.setPlaceholderText(_("for example: made on this computer"))
        self.r_note = self._row(_("Note:"), self.note)
        self.mpage = QLineEdit(self)
        self.mpage.setPlaceholderText("https://…")
        self.r_mpage = self._row(_("Page to look at by hand:"), self.mpage)
        # what Zypp Desk does with it, in plain words
        self.help = muted("", self)
        form.addRow(self.help)
        self.r_help = form.rowCount() - 1
        # where new versions go
        self.folder = QLineEdit(self)
        pick = QPushButton(_("Choose a folder…"), self)
        pick.setToolTip(_("The folder where the new versions of this program are saved"))
        pick.clicked.connect(self._pick)
        self.r_folder = self._row(_("Download into:"), self._hbox(self.folder, pick))
        # the patterns, for those who want them
        self.adv = QToolButton(self)
        self.adv.setText(_("Advanced"))
        self.adv.setCheckable(True)
        self.adv.setAutoRaise(True)
        self.adv.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.adv.setArrowType(Qt.ArrowType.RightArrow)
        self.adv.setToolTip(_("Show or hide the regular expression that chooses the file to download"))
        self.adv.toggled.connect(self._update_rows)
        form.addRow(self.adv)
        self.r_adv = form.rowCount() - 1
        self.gpattern = QLineEdit(self)
        self.r_gpat = self._row(_("File to take (regular expression):"), self.gpattern)
        # projects that publish several programs, each with tags of its own ("web-v…", "desktop-v…")
        self.tprefix = QLineEdit(self)
        self.tprefix.setPlaceholderText(_("empty: the latest release, whatever its tag"))
        self.tprefix.setToolTip(_("For a project that publishes several programs, each with tags of its own "
                                  "(for example “desktop-v2026.11.0”): Zypp Desk takes the newest release whose "
                                  "tag starts with this text, and the version is what follows it."))
        self.r_tpre = self._row(_("Only tags that start with:"), self.tprefix)
        self.ppattern = QLineEdit(self)
        self.r_ppat = self._row(_("Link to take (regular expression):"), self.ppattern)

        # Cancel, then the action at the right end (as in every question); the action stays the default (Enter):
        # it only saves where the program is published, nothing is downloaded or installed
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = button(_("Cancel"), None, self.reject, parent=self)
        cancel.setToolTip(_("Close this window without saving anything"))
        cancel.setAutoDefault(False)
        btns.addWidget(cancel)
        ok = button(_("Save the changes") if source else _("Follow this program"),
                    "document-save" if source else "list-add", self._ok, parent=self)
        ok.setToolTip(_("Zypp Desk remembers where it is published and looks for its new versions. Nothing is "
                        "downloaded or installed now."))
        ok.setDefault(True)
        btns.addWidget(ok)
        lay.addLayout(btns)
        self.kind.currentIndexChanged.connect(self._update_rows)
        self.tprefix.textChanged.connect(lambda *_a: self.help.setText(self._help_text()))
        self.package.currentTextChanged.connect(self._package_changed)
        if source:
            kind = source.get("type", "github")
            self.package.setCurrentText(source["package"])
            self.kind.setCurrentIndex(max(0, [k for k, _l in KINDS].index(kind)))
            self._package_changed(source["package"], keep_folder=True)
            self.repo.setText(source.get("repo", ""))
            if kind == "github" and source.get("pattern"):
                self.gpattern.setText(source["pattern"])
            if kind == "github" and source.get("tag_prefix"):
                self.tprefix.setText(source["tag_prefix"])
                self.adv.setChecked(True)  # it changes what is followed: in sight
            self.url.setText(source.get("url", ""))
            self.page.setText(source.get("page", "") if kind == "page" else "")
            if kind == "page" and source.get("pattern"):
                self.ppattern.setText(source["pattern"])
            self.note.setText(source.get("note", ""))
            self.mpage.setText(source.get("page", "") if kind == "manual" else "")
            self.folder.setText(source.get("folder", "") or default_folder)
        else:
            if package:
                self.package.setCurrentText(package)
            self._package_changed(self.package.currentText())
            if not self.folder.text():
                self.folder.setText(default_folder)
        self._update_rows()

    def _row(self, label, widget):
        self.form.addRow(label, widget)
        return self.form.rowCount() - 1

    def _hbox(self, *widgets):
        w = QWidget(self)
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        for i, x in enumerate(widgets):
            h.addWidget(x, 1 if i == 0 else 0)
        return w

    def _update_rows(self, *_a):
        kind = self.kind.currentData()
        adv = self.adv.isChecked()
        self.adv.setArrowType(Qt.ArrowType.DownArrow if adv else Qt.ArrowType.RightArrow)
        shown = {
            self.r_repo: kind == "github", self.r_url: kind == "url", self.r_page: kind == "page",
            self.r_note: kind == "manual", self.r_mpage: kind == "manual", self.r_folder: kind != "manual",
            self.r_adv: kind in ("github", "page"), self.r_gpat: kind == "github" and adv,
            self.r_tpre: kind == "github" and adv, self.r_ppat: kind == "page" and adv,
        }
        for row, on in shown.items():
            self.form.setRowVisible(row, on)
        self.help.setText(self._help_text())
        self.adjustSize()

    def _help_text(self):
        kind = self.kind.currentData()
        prefix = self.tprefix.text().strip()
        if kind == "github" and prefix:
            return _("Zypp Desk looks at the newest release of the project whose tag starts with “{prefix}” and takes "
                     "the file of this package.").format(prefix=prefix)
        return {
            "github": _("Zypp Desk looks at the latest release of the project and takes the file of this package."),
            "url": _("An address that always gives the latest file. When it does not say the version, Zypp Desk "
                     "notices when the file changes."),
            "page": _("Zypp Desk reads the links written on the page and takes the newest one that matches. A .zip "
                      "with the RPM inside also works."),
            "manual": _("Zypp Desk will not look for new versions of this package."),
        }[kind]

    def _package_changed(self, name, keep_folder=False):
        name = name.strip()
        folder = self.local.get(name, "")
        if folder and not keep_folder:
            self.folder.setText(home_short(folder))
        example = None
        if folder and Path(folder).is_dir():
            files = sorted(f.name for f in Path(folder).glob(f"{name}-*.rpm"))
            example = files[-1] if files else None
        self.gpattern.setText(websources.guess_pattern(name, example) if name else "")
        self.ppattern.setText(websources.guess_link_pattern(name) if name else "")
        self.url.setPlaceholderText("https://…/" + (name or "program") + ".rpm")

    def _find(self):
        name = self.package.currentText().strip()
        if not name:
            return
        self.repo.setPlaceholderText(_("Searching…"))
        run_async(github_guess, name, on_done=self._found)

    def done(self, result):
        self._closed = True
        super().done(result)

    def _found(self, hits, err):
        if self._closed:
            return  # the window was closed meanwhile
        self.repo.setPlaceholderText(_("owner/project on github.com"))
        if err:
            error_box(self, self.windowTitle(), str(err)[:300])
            return
        if hits:
            self.repo.setText(hits[0])
            self.repo.setToolTip(tip_text(_("Other matches: {list}").format(list=", ".join(hits[1:]))))

    def _pick(self):
        d = QFileDialog.getExistingDirectory(self, _("Download into:"), os.path.expanduser(self.folder.text()))
        if d:
            self.folder.setText(home_short(d))

    def _ok(self):
        kind = self.kind.currentData()
        name = self.package.currentText().strip()
        if kind == "github" and not self.gpattern.text().strip():
            self.gpattern.setText(websources.guess_pattern(name))
        if kind == "page" and not self.ppattern.text().strip():
            self.ppattern.setText(websources.guess_link_pattern(name))
        need = {
            "github": "/" in self.repo.text(),
            "url": self.url.text().strip().startswith("https://"),
            "page": self.page.text().strip().startswith("https://"),
            "manual": True,
        }[kind]
        if not name or not need or (kind != "manual" and not self.folder.text().strip()):
            error_box(self, self.windowTitle(), _("Fill in every field. Addresses must start with https://."))
            return
        prefix = self.tprefix.text().strip()
        if kind == "github" and prefix and websources.clean_tag_prefix(prefix) != prefix:
            self.adv.setChecked(True)
            error_box(self, self.windowTitle(), _("The beginning of the tags can only have letters, numbers and the "
                                                  "signs . _ - / + @, and it starts with a letter or a number."))
            return
        if kind in ("github", "page"):
            pattern = self.gpattern.text() if kind == "github" else self.ppattern.text()
            try:
                re.compile(pattern)
            except re.error as e:
                self.adv.setChecked(True)
                error_box(self, self.windowTitle(), _("The regular expression is not valid: {error}").format(error=e))
                return
            if not websources.usable_pattern(pattern.strip()):
                self.adv.setChecked(True)
                error_box(self, self.windowTitle(), _(
                    "This regular expression could take too long on some names, and Zypp Desk would stop "
                    "meanwhile. Write a simpler one: without a repeated group such as (…)+ or (…)*, without a back "
                    "reference, and with only a few * or +."))
                return
        self.accept()

    def source(self):
        kind = self.kind.currentData()
        name = self.package.currentText().strip()
        folder = self.folder.text().strip()
        if kind == "github":
            return websources.new_source(name, kind, folder, repo=self.repo.text().strip(),
                                         pattern=self.gpattern.text().strip(), tag_prefix=self.tprefix.text().strip())
        if kind == "url":
            return websources.new_source(name, kind, folder, url=self.url.text().strip())
        if kind == "page":
            return websources.new_source(name, kind, folder, page=self.page.text().strip(),
                                         pattern=self.ppattern.text().strip())
        return websources.new_source(name, "manual", folder, note=self.note.text().strip(),
                                     page=self.mpage.text().strip())


def fmt_size(n):
    """A size the way the user's language writes it (63,7 MiB in Catalan)."""
    return QLocale().formattedDataSize(int(n or 0))


class TidyDialog(QDialog):
    """Old versions that pile up in the folder of programs from the web, to move to the trash."""

    def __init__(self, files, parent=None):
        super().__init__(parent)
        self.setWindowTitle(_("Tidy up old versions"))
        self.resize(940, 560)
        lay = QVBoxLayout(self)
        lay.addWidget(heading(self.windowTitle(), 1.3, self))
        lay.addWidget(muted(_("Every new version you download stays in the folder. The ticked files are moved to the "
                              "trash, so you can still get them back. The version you have installed always stays.")))
        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels([_("File"), _("Version"), _("You have"), _("Size")])
        groups = [
            ("older", _("Older than the version you have"), True),
            ("not-installed", _("Programs you no longer have installed"), False),
        ]
        for state, label, ticked in groups:
            rows = [f for f in files if f["state"] == state]
            if not rows:
                continue
            top = QTreeWidgetItem(self.tree, [f"{label} ({len(rows)})"])
            top.setFirstColumnSpanned(True)
            top.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsAutoTristate)
            for f in sorted(rows, key=lambda r: (r["name"], r["path"])):
                it = QTreeWidgetItem(top, [Path(f["path"]).name, f["version"], f["installed"] or "—",
                                           fmt_size(f["size"])])
                it.setData(0, Qt.ItemDataRole.UserRole, f)
                it.setToolTip(0, f["path"])
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Checked if ticked else Qt.CheckState.Unchecked)
            top.setExpanded(True)
        for c in range(4):
            self.tree.resizeColumnToContents(c)
        lay.addWidget(self.tree, 1)
        self.total = QLabel(self)
        lay.addWidget(self.total)
        self.tree.itemChanged.connect(lambda *_a: self._update_total())  # once the list is filled
        # Cancel, then the action at the right end (as in every question)
        btns = QHBoxLayout()
        btns.addStretch(1)
        cancel = button(_("Cancel"), None, self.reject, parent=self)
        cancel.setToolTip(_("Close this window without moving anything"))
        cancel.setDefault(True)
        btns.addWidget(cancel)
        self.go = button(_("Move to the trash"), "user-trash", self.accept, parent=self)
        self.go.setAutoDefault(False)  # Enter must never throw files away: it presses Cancel
        self.go.setToolTip(_("Moves the ticked files to the trash at once, as you: it is not a prepared change. You "
                             "can get them back from the trash."))
        btns.addWidget(self.go)
        lay.addLayout(btns)
        self._update_total()

    def ticked(self):
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                it = top.child(j)
                if it.checkState(0) == Qt.CheckState.Checked:
                    out.append(it.data(0, Qt.ItemDataRole.UserRole))
        return out

    def _update_total(self):
        files = self.ticked()
        size = sum(f["size"] for f in files)
        self.total.setText(ngettext("{n} file ticked, {size}.", "{n} files ticked, {size}.", len(files)).format(
            n=len(files), size=fmt_size(size)))
        self.go.setText(ngettext("Move the ticked file to the trash", "Move the {n} ticked to the trash",
                                 len(files)).format(n=len(files)) if files else _("Move to the trash"))
        self.go.setEnabled(bool(files))


class WebSourcesPage(Page):
    # what is known about the programs from the web changed (a file was remembered, a source edited,
    # a new version queued): the Updates and Applications pages look again
    sources_changed = Signal()
    key = "websources"
    title = _("Programs from the web")
    icon_name = "internet-web-browser"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.sources = websources.load()
        self.found = {}
        self.downloading = False
        self._dl_queue = []
        self.lost = {}  # {package: (why it was not prepared, kind)}: _lose()
        self._dl_stop = threading.Event()  # "Stop now" (stop_downloads)
        self._dl_current = None
        self._dl_finished = []
        self._keys_put = {}  # {package: the import of its key, prepared for it}: it goes when the program does not come
        self.aliases = set()
        self.local = {}
        self.folders = {}
        self._round = 0      # each check of every source is a round: late answers of an older one are dropped
        self._inst = {}      # installed version of the packages that are not checked (filled in a thread)
        self._inst_round = 0

        self.folder_lbl = QLabel(self)
        self.folder_lbl.setTextFormat(Qt.TextFormat.RichText)
        self.folder_lbl.setWordWrap(True)
        self.folder_lbl.setStyleSheet("color: palette(placeholder-text);")  # grey, as the introduction above it
        self.folder_lbl.setMaximumWidth(800)  # short lines, as in Settings
        fbar = QHBoxLayout()
        fbar.addWidget(self.folder_lbl, 1)
        fbar.addStretch()  # (what the line does not take: the button stays at the right)
        self.folder_btn = button(_("Change the folder…"), "folder-open", self.change_folder)
        self.folder_btn.setToolTip(_("Choose another folder for the new versions of the programs from the web. If it "
                                     "is not a zypper repository yet, Zypp Desk offers to prepare adding it in the "
                                     "bar at the bottom."))
        fbar.addWidget(self.folder_btn)
        # next to the folder it tidies (in the page header it made the window wider in German and French)
        self.tidy_btn = button(_("Tidy up old versions…"), "edit-clear-history", lambda: self.tidy())
        self.tidy_btn.setToolTip(_("Look in the folder for old versions of the programs and choose which files to move "
                                   "to the trash, as you, at once: it is not a prepared change. The version you have "
                                   "installed always stays."))
        fbar.addWidget(self.tidy_btn)

        self.tree = QTreeWidget(self)
        self.tree.setHeaderLabels([_("Program"), _("Status"), _("Installed"), _("Latest"),
                                   _("Where it is published")])
        self.tree.setRootIsDecorated(False)
        self.tree.setIconSize(QSize(22, 22))
        self.tree.setAlternatingRowColors(True)
        self.tree.currentItemChanged.connect(lambda cur, _p: self._show(cur))
        self.details = QTextBrowser(self)
        self.details.setOpenExternalLinks(True)
        self.follow_btn = button(_("Follow it…"), "list-add", self.follow)
        # it only prepares the new version (after downloading and checking it): never the green button
        self.get_btn = button(_("Prepare it"), "download", self.download)
        self.get_btn.setToolTip(_("Choose a program that has a new version."))
        self.follow_btn.hide()
        self.get_btn.setEnabled(False)
        # the header buttons live as long as the page (their labels follow the selected program); without a parent
        # until the window shows them
        self.h_add = button(_("Follow a program…"), "list-add", lambda: self.add())
        self.h_add.setToolTip(_("Choose an installed program and say where it is published (GitHub, a fixed address "
                                "or a download page): Zypp Desk then looks for its new versions. Nothing is "
                                "downloaded or installed now."))
        self.h_edit = button(_("Edit…"), "document-edit", self.edit)
        self.h_remove = button(_("Stop following…"), "list-remove", self.remove)
        self.h_check = button(_("Check all now"), "view-refresh", lambda: self.check_all(force=True))
        self.h_check.setToolTip(_("Look again for new versions of every program you follow (GitHub, the addresses and "
                                  "the pages), without the answers kept from the last minutes. Nothing is downloaded."))
        queue = getattr(ctx, "queue", None)
        if queue is not None:  # "Prepare it" becomes "Prepared ✓", and back
            queue.changed.connect(self._update_get_btn)
        left = QWidget(self)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        lv.addWidget(self.tree, 1)
        brow = QHBoxLayout()
        brow.addStretch(1)
        brow.addWidget(self.follow_btn)
        brow.addWidget(self.get_btn)
        lv.addLayout(brow)
        # the list and the program's card, each in a card, as in Updates (B1)
        self.tree.setFrameShape(QFrame.Shape.NoFrame)
        lc = Card(None, self)
        lc.lay.setContentsMargins(12, 10, 12, 10)
        lc.lay.addWidget(left)
        dc = Card(None, self)
        dc.lay.setContentsMargins(12, 10, 12, 10)
        self.details.setFrameShape(QFrame.Shape.NoFrame)
        self.details.viewport().setAutoFillBackground(False)
        self.details.setStyleSheet("QTextBrowser { background: transparent; }")
        dc.lay.addWidget(self.details)
        split = RoomSplitter(Qt.Orientation.Horizontal, self)
        split.addWidget(lc)
        split.addWidget(dc)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 3)
        split.setSizes([640, 380])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        intro = muted(_("zypper cannot know about new versions of programs you installed from a file "
                        "downloaded from the web. Here are all of them: say where each one is published "
                        "(GitHub, a fixed address or a download page) and Zypp Desk looks for new versions, "
                        "downloads them, checks them and prepares them in the bar at the bottom."))
        intro.setMaximumWidth(800)  # short lines, as in Settings
        top = QHBoxLayout()
        top.addWidget(intro, 1)
        top.addStretch(0)
        lay.addLayout(top)
        lay.addLayout(fbar)
        lay.addWidget(split, 1)
        self.bridges = BridgesBox(ctx, self)  # hidden while there is no bridge
        lay.addWidget(self.bridges)
        self._show_folder()
        self._update_header()

    def header_actions(self):
        return [self.h_add, self.h_edit, self.h_remove, self.h_check]

    def _update_header(self):
        """Edit… and Stop following… name the selected program (they act on it), or wait for one."""
        name = self._current_name()
        s = self._current()
        short = short_name(name)
        if s is not None:
            self.h_edit.setText(_("Edit {name}…").format(name=short) if short else _("Edit the selected one…"))
            self.h_edit.setToolTip(_("Change where {name} is published and the folder its new versions go to.")
                                   .format(name=name))
            if s.get("type") == "manual":  # not followed already: what goes is what you wrote about it
                self.h_remove.setText(_("Forget {name}…").format(name=short) if short
                                      else _("Forget the selected one…"))
                self.h_remove.setToolTip(_("Zypp Desk forgets what you wrote about {name} (not followed, its note), "
                                           "after a question. Nothing is uninstalled.").format(name=name))
            else:
                self.h_remove.setText(_("Stop following {name}…").format(name=short) if short
                                      else _("Stop following the selected one…"))
                self.h_remove.setToolTip(_("Zypp Desk stops looking for new versions of {name}, after a question. "
                                           "Nothing is uninstalled.").format(name=name))
        else:
            self.h_edit.setText(_("Edit…"))
            self.h_remove.setText(_("Stop following…"))
            tip = (_("{name} is not followed yet: follow it with the button under the list.").format(name=name)
                   if name else _("Choose a program in the list first."))
            self.h_edit.setToolTip(tip)
            self.h_remove.setToolTip(tip)
        self.h_edit.setEnabled(s is not None)
        self.h_remove.setEnabled(s is not None)

    def reload(self):
        self.sources = websources.load()
        self._inst = {}  # after an Apply the installed versions change
        self._fill()
        self.check_all()
        self._load_installed()
        run_async(local_state, on_done=self._local_loaded)
        self.bridges.load()

    def _load_installed(self):
        """rpm -q for the rows that are not checked (not followed, or made here), never on the GUI thread."""
        names = sorted(set(self.local) | {s["package"] for s in self.sources})
        self._inst_round += 1
        rnd = self._inst_round

        def query():
            return {n: websources.installed_version(n) or "" for n in names}
        run_async(query, on_done=lambda res, err: self._installed_loaded(rnd, res, err))

    def _installed_loaded(self, rnd, res, err):
        if rnd != self._inst_round or err or res is None:
            return
        self._inst = res
        self._fill()

    def _local_loaded(self, res, err):
        if err or not res:
            return
        # the bridge packages live in the same folder, but they are not programs: they have their own list
        self.local = {k: v for k, v in res["packages"].items() if not k.startswith(bridge.PREFIX)}
        self.folders = res["folders"]
        self.aliases = res.get("aliases", set())
        self._show_folder()
        self._fill()
        if set(self.local) - set(self._inst):
            self._load_installed()

    # ------------------------------------------------------------ folder
    def default_folder(self):
        chosen = self.ctx.settings.get("web_folder") or ""
        if chosen:
            return chosen
        counts = Counter(self.local.values())
        if counts:
            return home_short(counts.most_common(1)[0][0])
        used = Counter(s.get("folder") for s in self.sources if s.get("folder"))
        return used.most_common(1)[0][0] if used else "~/RPM"

    def _repo_of(self, folder):
        path = os.path.expanduser(folder).rstrip("/")
        return self.folders.get(path)

    def _show_folder(self):
        folder = self.default_folder()
        repo = self._repo_of(folder)
        if repo:
            where = _("zypper uses it as the repository “{name}” ({alias}), so every version stays together and zypper "
                      "sees them.").format(name=html.escape(repo["name"]), alias=html.escape(repo["alias"]))
        else:
            where = ""
        if webkeep.usable():
            where = (where + " " if where else "") + _(
                "Zypp Desk also keeps the version you have of each one in the zypper repository “{name}”, so that no "
                "update takes them away.").format(name=webkeep.name())
        self.folder_lbl.setText(_("New versions are saved in <b>{folder}</b>.").format(folder=html.escape(folder))
                                + (" " + where if where else ""))

    def change_folder(self):
        cur = os.path.expanduser(self.default_folder())
        d = QFileDialog.getExistingDirectory(self, _("Folder for the programs from the web"), cur)
        if not d:
            return
        short = home_short(d)
        self.ctx.settings["web_folder"] = short
        self.ctx.settings.save()
        followed = [s for s in self.sources if s.get("type") != "manual" and s.get("folder") != short]
        if followed and question.ask_change(
                self, ngettext("Save the new version of the program you follow there too?",
                               "Save the new versions of the {n} programs you follow there too?",
                               len(followed)).format(n=len(followed)),
                window_title=self.title, icon_name="folder-download|folder",
                items=[("folder-download|folder", short, _("The folder for the programs from the web."))],
                means=ngettext("the next version of {list} is saved there too. The files you already have stay where "
                               "they are.", "the next versions of {list} are saved there too. The files you already "
                               "have stay where they are.", len(followed)).format(
                    list=", ".join(x["package"] for x in followed)),
                password=False, help_topic="web",
                buttons=[("no", _("Only for new programs"), False), ("yes", _("Yes, for all"), True)]) == "yes":
            for s in self.sources:
                if s.get("type") != "manual":
                    s["folder"] = short
            websources.save(self.sources)
        self._show_folder()
        self._fill()

    # ------------------------------------------------------------ table
    def _status(self, s, f):
        """(text, colour) of a row."""
        if s is None:
            return _("not followed yet"), GREY
        if s.get("type") == "manual":
            return _("not followed"), GREY
        if f.get("error"):
            return _("could not check: {error}").format(error=f["error"]), RED
        if not f:
            return _("checking…"), None
        if f.get("no_file"):
            return _("no file yet"), ORANGE
        if not f.get("installed"):
            return _("not installed"), None
        if f.get("newer"):
            return _("new version"), BLUE
        if f.get("newer") is None:
            if f.get("changed"):
                return _("file changed"), ORANGE
            return _("same file as last time"), GREEN
        return _("up to date"), GREEN

    def _fill(self):
        cur = self.tree.currentItem()
        cur_pkg = cur.data(0, Qt.ItemDataRole.UserRole + 1) if cur else None
        self.tree.clear()
        followed = {s["package"] for s in self.sources}
        rows = [(s["package"], s) for s in self.sources] + [(p, None) for p in self.local if p not in followed]
        order = {"github": 0, "url": 0, "page": 0, "manual": 2}
        rows.sort(key=lambda r: (1 if r[1] is None else order.get(r[1].get("type", "github"), 0), r[0].lower()))
        for name, s in rows:
            f = self.found.get(name, {}) if s else {}
            text, color = self._status(s, f)
            installed = f.get("installed") or self._inst.get(name, "")
            origin = ""
            if s and s.get("type") != "manual":
                where = websources.origin_text(s)
                origin = KIND_SHORT.get(s.get("type", "github"), "") + " · " + where.removeprefix("github.com/")
            it = QTreeWidgetItem(self.tree, [name, text, installed, f.get("version") or "", origin])
            it.setIcon(0, self._program_icon(name))
            it.setData(0, Qt.ItemDataRole.UserRole, s)
            it.setData(0, Qt.ItemDataRole.UserRole + 1, name)
            it.setToolTip(1, (s or {}).get("note") or text)
            it.setToolTip(4, websources.origin_text(s) if s else "")
            if color:
                it.setForeground(1, QBrush(QColor(color)))
            if s is None or s.get("type") == "manual":
                for c in (0, 2, 3, 4):
                    it.setForeground(c, QBrush(QColor(GREY)))
            if name == cur_pkg:
                self.tree.setCurrentItem(it)
        self._load_icons([name for name, _s in rows])
        for c in range(4):
            self.tree.resizeColumnToContents(c)
        if self.tree.columnWidth(1) > 240:  # a long error stays in the tooltip
            self.tree.setColumnWidth(1, 240)
        if not rows:
            empty = QTreeWidgetItem(self.tree, [_("No program from the web yet. Use “Follow a program…”.")])
            empty.setFirstColumnSpanned(True)
            empty.setFlags(Qt.ItemFlag.NoItemFlags)
        elif self.tree.currentItem() is None:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))

    # ------------------------------------------------ icons
    def _program_icon(self, name):
        found = getattr(self, "_icons", {}).get(name)
        if found:
            ic = QIcon(found) if found.startswith("/") else QIcon.fromTheme(found)
            if not ic.isNull():
                return ic
        return icon("application-x-rpm", "package-x-generic")

    def _load_icons(self, names):
        if not hasattr(self, "_icons"):
            self._icons = {}
        missing = sorted(set(names) - set(self._icons))
        if missing:
            run_async(appicons.desktop_icons, missing, on_done=self._icons_loaded)

    def _icons_loaded(self, found, err):
        if found:
            self._icons.update(found)
            for i in range(self.tree.topLevelItemCount()):
                it = self.tree.topLevelItem(i)
                name = it.data(0, Qt.ItemDataRole.UserRole + 1)
                if name:
                    it.setIcon(0, self._program_icon(name))

    def _current(self):
        it = self.tree.currentItem()
        return it.data(0, Qt.ItemDataRole.UserRole) if it else None

    def _current_name(self):
        it = self.tree.currentItem()
        return it.data(0, Qt.ItemDataRole.UserRole + 1) if it else None

    def _show(self, item):
        name = item.data(0, Qt.ItemDataRole.UserRole + 1) if item else None
        s = item.data(0, Qt.ItemDataRole.UserRole) if item else None
        self.follow_btn.setVisible(bool(name) and s is None)
        self._update_header()
        if name and s is None:
            short = short_name(name)
            self.follow_btn.setText(_("Follow {name}…").format(name=short) if short else _("Follow it…"))
            self.follow_btn.setToolTip(_("Say where {name} is published, so that Zypp Desk looks for its new "
                                         "versions. Nothing is downloaded or installed now.").format(name=name))
        if not name:
            self.details.setHtml("")
            self._update_get_btn()
            return
        e = html.escape
        if s is None:
            folder = self.local.get(name, "")
            self.details.setHtml(
                f"<h3>{e(name)}</h3><p>" + e(_("Installed from {folder}. Zypp Desk does not know yet where it is "
                                               "published.").format(folder=home_short(folder))) + "</p><p>"
                + e(_("Use “{button}” to say where (GitHub, a fixed address or a download page), or choose “Do "
                      "not follow it” there if it does not come from the web.").format(
                    button=self.follow_btn.text())) + "</p>")
            self._update_get_btn()
            return
        f = self.found.get(name, {})
        kind = s.get("type", "github")

        def link(url, text=None):  # (a source may come from a file of another computer: only web addresses open)
            return web_link(url, text) if url else ""

        rows = []
        if kind == "github":
            rows.append((_("GitHub project"), link(f"https://github.com/{s['repo']}", s["repo"])))
            if s.get("tag_prefix"):
                rows.append((_("Only tags that start with"), f"<code>{e(s['tag_prefix'])}</code>"))
        elif kind == "url":
            rows.append((_("Download address"), link(s["url"])))
        elif kind == "page":
            rows.append((_("Download page"), link(s["page"])))
        else:
            rows += [(_("Note"), e(s.get("note") or "")), (_("Page to look at by hand"), link(s.get("page", "")))]
        if kind != "manual":
            if f.get("url") and kind != "github":
                rows.append((_("File found"), link(f["url"], f.get("asset"))))
            else:
                rows.append((_("File"), e(f.get("asset") or (_("no file of the latest release matches")
                                                             if f and not f.get("error") else ""))))
            rows.append((_("Size"), e(fmt_size(f["size"])) if f.get("size") else ""))
            rows.append((_("Published"), e(f.get("published") or "")))
            if kind == "github":
                rows.append((_("SHA-256 published by GitHub"), f"<code>{e(str(f['sha256']))}</code>" if f.get("sha256") else
                             _("none: the download cannot be checked")))
            if f.get("version") is None and f and not f.get("error"):
                rows.append((_("Version"), e(_("the address does not say it: Zypp Desk compares the file with the "
                                               "one seen last time"))))
            rows.append((_("Download into"), e(s.get("folder", ""))))
            if kind == "github" and f.get("page"):
                rows.append((_("Release page"), link(f["page"], f.get("tag"))))
        advanced = ""
        if kind in ("github", "page") and s.get("pattern"):
            advanced = (f"<p style='color:{GREY}'>{e(_('Advanced'))} · {e(_('pattern that chooses the file'))}: "
                        f"<code>{e(s['pattern'])}</code></p>")
        self.details.setHtml(f"<h3>{e(name)}</h3><table>" + "".join(
            f"<tr><td style='color:{GREY};padding-right:12px'>{k}</td><td>{v}</td></tr>" for k, v in rows if v)
            + "</table>" + advanced)
        self._update_get_btn()

    def _worth_downloading(self, s, f):
        """A newer version, a changed file whose version is unknown, or a program that is not installed: an
        up-to-date program is not downloaded again (some are well over 100 MiB)."""
        if not s or s.get("type", "github") == "manual" or not f or f.get("error") or not f.get("url"):
            return False
        return self.counts_as_new(f) or not f.get("installed") and not f.get("no_file")

    def _in_queue(self, name):
        queue = getattr(self.ctx, "queue", None)
        return bool(name) and queue is not None and any(
            a.kind == "install" and a.opts.get("package") == name for a in queue.actions)

    def _update_get_btn(self):
        """The button under the list says which program and version it puts in the queue (it downloads and checks
        the file first), and what is happening to it."""
        s = self._current()
        name = s["package"] if s else self._current_name()
        f = self.found.get(s["package"], {}) if s else {}
        worth = self._worth_downloading(s, f)
        unknown = bool(f) and f.get("newer") is None and bool(f.get("changed"))
        short = short_name(name)
        short_v = short_name(name, f.get("version") if not unknown else None)
        if name and self.downloading and self._dl_current == name:
            text = _("Downloading {name}").format(name=short_v) if short_v else _("Downloading it")
            tip = _("Zypp Desk is downloading and checking the file. The terminal below shows how it goes.")
        elif self._in_queue(name):
            text = _("{name} is prepared ✓").format(name=short) if short else _("Prepared ✓")
            tip = _("The new version of {name} is prepared in the bar at the bottom: look at it, simulate it and "
                    "press “Do it now…” there.").format(name=name)
            worth = False
        elif unknown:
            text = _("Download {name} to see its version").format(name=short) if short else \
                _("Download it to see its version")
            tip = _("The address does not say the version, and the file changed since last time. Zypp Desk downloads "
                    "it ({size}) and reads its version: if it is not the one you have, it checks it and prepares "
                    "it; if it is, the file is deleted.").format(size=fmt_size(f.get("size")) if f.get("size")
                                                                       else "?")
        else:
            # what it would do; when there is nothing to do, a disabled button that says why (the state)
            text = _("Prepare {name}").format(name=short_v) if short_v else _("Prepare it")
            if s and s.get("type") == "manual":
                text = _("{name} is not followed").format(name=short) if short else text
                tip = _("Zypp Desk does not follow {name}: it does not look for its new versions.").format(name=name)
            elif f.get("error"):
                text = _("{name} could not be checked").format(name=short) if short else text
                tip = _("Zypp Desk could not check it: {error}").format(error=f["error"])
            elif s and not f:
                text = _("Checking {name}").format(name=short) if short else text
                tip = _("Zypp Desk is looking for its latest version.")
            elif s and f and not f.get("url"):
                text = _("No file found for {name}").format(name=short) if short else text
                tip = (_("No file of its latest release matches. Check where it is published with “Edit {name}…”.")
                       .format(name=short) if short else
                       _("No file of its latest release matches. Check where it is published."))
            elif s and f and not worth:
                text = _("{name} is up to date").format(name=short) if short else text
                tip = _("You already have the latest version.")
            elif worth:
                tip = (_("Downloads {file} ({size}) from {where}, checks its SHA-256 and its signature, and "
                         "prepares it in the bar at the bottom. Nothing is installed until you confirm it.")
                       if f.get("sha256") else
                       _("Downloads {file} ({size}) from {where}, checks its signature and prepares it in the bar at "
                         "the bottom (it may ask first). Nothing is installed until you confirm it.")).format(
                    file=f.get("asset") or name, size=fmt_size(f.get("size")) if f.get("size") else "?",
                    where=websources.origin_text(s))
            else:
                tip = _("Choose a program that has a new version.")
            if worth and self.downloading and self._dl_current:
                tip = _("Wait until the download of {other} ends.").format(other=self._dl_current)
        # a program that is not followed yet has “Follow it…” in its place
        self.get_btn.setVisible(not (name and s is None))
        self.get_btn.setText(text)
        self.get_btn.setToolTip(tip)
        self.get_btn.setEnabled(worth and not self.ctx.runner.busy and not self.downloading)

    # ------------------------------------------------------------ checking
    def check_all(self, force=False):
        self._round += 1
        rnd = self._round
        self.found = {}
        self._fill()
        for s in self.sources:  # the manual ones too: they only ask rpm, but never on the GUI thread
            run_async(websources.check, s, force,
                      on_done=lambda res, err, p=s["package"]: self._checked(rnd, p, res, err))

    def _checked(self, rnd, package, res, err):
        if rnd != self._round:
            return  # an answer of an older round (the source was edited, or checked again meanwhile)
        self.found[package] = res if not err else {"error": str(err)}
        self._fill()
        self._show(self.tree.currentItem())
        self.set_badge_from(list(self.found.values()))

    @staticmethod
    def counts_as_new(found):
        """What every page counts as news from the web: a newer version, or a changed file whose version is
        not written in its address."""
        return bool(found) and not found.get("error") and bool(
            found.get("newer") or (found.get("newer") is None and found.get("changed")))

    def set_badge_from(self, results):
        """The number after “Web sources” in the sidebar, from a list of dicts returned by websources.check
        (the Home and Updates pages call it after their own checks, so it shows before a visit here)."""
        n = sum(1 for f in results if self.counts_as_new(f))
        self.ctx.set_badge("websources", str(n) if n else "")

    # ------------------------------------------------------------ editing
    def _save_source(self, s, old_name=None, check=True):
        self.sources = [x for x in self.sources if x["package"] not in (s["package"], old_name)] + [s]
        websources.save(self.sources)
        self.sources_changed.emit()
        if check:
            self.check_all()
        else:  # only this one is new: what was found for the others stays (GitHub counts every question)
            self.found.pop(s["package"], None)
            self._fill()

    def follow_source(self, source):
        """Follow a new source made elsewhere (the authors' web sites in “Find software on line”), in place of one
        for the same package (one marked “Do not follow it”). Nothing is asked of the web here: the download that
        comes next (get_new_versions) looks at this source only, once."""
        self._save_source(source, check=False)

    def add(self, package=None):
        dlg = SourceDialog(self.local, default_folder=self.default_folder(), package=package, parent=self)
        if dlg.exec():
            self._save_source(dlg.source())
        dlg.deleteLater()

    def follow(self):
        name = self._current_name()
        if name:
            self.add(name)

    def edit(self):
        s = self._current()
        if not s:
            if self._current_name():
                self.follow()
            return
        dlg = SourceDialog(self.local, s, default_folder=self.default_folder(), parent=self)
        if dlg.exec():
            new = dlg.source()
            new["seen"] = s.get("seen", "") if new.get("type") == s.get("type") else ""
            if not new["seen"]:
                new.pop("seen")
            # Qt gives back copies of the stored dicts: compare by package name
            self._save_source(new, s["package"])
        dlg.deleteLater()

    def remove(self):
        """Stop following the selected program (or forget a "not followed" one), after the usual question: "Not yet"
        (Enter) and a button that says what it does. Only Zypp Desk's list changes: nothing is uninstalled."""
        s = self._current()
        if not s:
            return
        name = s["package"]
        if s.get("type") == "manual":
            window_title, title = _("Forget"), _("Forget what you wrote about {name}?").format(name=name)
            yes = _("Forget it")
            change = (_("Forget the note about {name}").format(name=name), s.get("note") or "")
        else:
            window_title, title = _("Stop following"), _("Stop following {name}?").format(name=name)
            yes = _("Stop following it")
            change = (_("Stop looking for new versions of {name}").format(name=name),
                      _("Zypp Desk forgets where it is published and the folder its new versions go to."))
        tip = _("Changes only Zypp Desk's list, now. Nothing is uninstalled.")
        if question.confirm(
                self, title, yes, buttons=[("no", _("Not yet"), False), ("yes", yes, True, tip)],
                window_title=window_title, icon_name="internet-web-browser",
                items=[("list-remove", *change)],
                means=_("nothing is uninstalled: {name} stays as it is now.").format(name=name),
                password=False, help_topic="web"):
            self.sources = [x for x in self.sources if x["package"] != s["package"]]
            websources.save(self.sources)
            self._fill()
            self.sources_changed.emit()

    def _remember_file(self, package, fingerprint):
        """Remember the file seen, for addresses that do not say the version."""
        if not fingerprint:
            return
        for x in self.sources:
            if x["package"] == package:
                x["seen"] = fingerprint
        websources.save(self.sources)
        self.sources_changed.emit()

    # ------------------------------------------------------------ old versions
    def tidy(self, packages=None):
        """Offer to move old versions to the trash. With packages (after installing new versions of them), only
        their older versions are offered, and nothing is shown when there are none."""
        if getattr(self, "_tidying", False):
            return
        self._tidying = True
        folders = {s.get("folder") for s in self.sources if s.get("folder")} | {self.default_folder()}

        def scan():
            folders.update(local_state()["folders"])
            return websources.folder_versions(sorted(folders))
        if packages is None:
            self.ctx.terminal.view.note(_("Looking for old versions in {folders}…").format(
                folders=", ".join(sorted(home_short(os.path.expanduser(f)) for f in folders))), "info")
        run_async(scan, on_done=lambda res, err: self._tidy_found(res, err, packages))

    def _tidy_found(self, files, err, packages):
        self._tidying = False
        if err:
            error_box(self, _("Tidy up old versions"), str(err))
            return
        files = files or []
        if packages is not None:
            files = [f for f in files if f["name"] in packages and f["state"] == "older"]
            if not files:
                return
        if not any(f["state"] in ("older", "not-installed") for f in files):
            info_box(self, _("Tidy up old versions"), _("There are no old versions to throw away."))
            return
        dlg = TidyDialog(files, self)
        accepted = dlg.exec()
        ticked = dlg.ticked()
        dlg.deleteLater()
        if not accepted:
            return
        moved, failed = 0, []
        for f in ticked:
            if f["state"] == "installed":
                continue  # never the version you have
            if QFile.moveToTrash(f["path"])[0]:
                moved += 1
            else:
                failed.append(f["path"])
        view = self.ctx.terminal.view
        view.note(ngettext("{n} old file moved to the trash.", "{n} old files moved to the trash.", moved)
                  .format(n=moved), "ok")
        if failed:
            error_box(self, _("Tidy up old versions"), _("These files could not be moved to the trash:") + "\n"
                      + "\n".join(failed))

    # ------------------------------------------------------------ download
    def download(self):
        s = self._current()
        if s:
            self.get_new_versions([s["package"]])

    def job_busy(self):
        """A program from the web is being downloaded and checked, or waits for it (then it goes to the queue)."""
        return bool(self.downloading or self._dl_queue)

    def get_new_versions(self, names, on_finished=None):
        """Download, check and queue the new version of these programs, one after the other.

        Used by the button here and by the Updates and Applications pages. Each file goes through the same
        checks and questions as always; only one download runs at a time. on_finished() is called once
        nothing is waiting or downloading any more (the Updates page then simulates the queue).
        """
        if not self.job_busy():
            self._dl_stop.clear()
        if on_finished:
            self._dl_finished.append(on_finished)
        queued = {x["package"] for x in self._dl_queue} | ({self._dl_current} if self._dl_current else set())
        for n in names:
            src = next((x for x in self.sources if x["package"] == n and x.get("type", "github") != "manual"), None)
            if src and n not in queued:
                self._dl_queue.append(src)
                queued.add(n)
        self._next_download()

    def stop_downloads(self):
        """"Stop now" of an update: the download under way ends where it is, the ones after it do not start, and nothing
        of them is prepared."""
        self._dl_stop.set()
        waited = [s["package"] for s in self._dl_queue]
        self._dl_queue.clear()
        for name in waited:
            self._drop_key(name)

    def _next_download(self):
        if self.downloading or not self._dl_queue:
            self._update_get_btn()
            if not self.downloading and not self._dl_queue:
                done, self._dl_finished = self._dl_finished, []
                for fn in done:
                    fn()
            return
        s = self._dl_queue.pop(0)
        self.lost.pop(s["package"], None)
        self.downloading = True
        self._dl_current = s["package"]
        self._update_get_btn()  # "Downloading …", disabled
        f = self.found.get(s["package"]) or {}
        if f.get("url"):
            self._start_download(s, f)
        else:  # not looked at yet (the page was never opened): look first
            run_async(websources.check, s, on_done=lambda res, err: self._checked_for_download(s, res, err))

    def _checked_for_download(self, s, res, err):
        if self._dl_stop.is_set():
            self._download_done()
            return
        if err or not (res or {}).get("url"):
            why = _("It could not be looked for: {error}").format(error=err) if err else websources.no_file_text(
                (res or {}).get("version"))
            self.ctx.terminal.view.note(f"{s['package']}: {why}", "error")
            if res:
                self.found[s["package"]] = res
                self._fill()
            # an update says it at its end, with what it did; from the other pages nobody else would say it
            alone = not self._in_update()
            self._lose(s, why, "box" if alone else "")
            if alone:
                info_box(self, self.title, f"{s['package']}: {why}")
            self._drop_key(s["package"])
            self.downloading = False
            self._dl_current = None
            self._next_download()
            return
        self.found[s["package"]] = res
        self._fill()  # its row says what was found
        self._start_download(s, res)

    # ------------------------------------------------ the key that signs it, before the download
    def prepare_key(self, package, key, url):
        """Prepare the import of the key that signs this program (key: webrepos.vendor_key), for the program: if it is
        not prepared in the end, the key goes too."""
        if self.ctx.queue.key_state(key["fingerprint"]) == "key-import":
            return
        a = Action("key-import", key["fingerprint"], path=key["path"], name=key.get("name") or package, fetched_from=url)
        self.ctx.queue.add(a)
        self._keys_put[package] = a

    def _drop_key(self, package):
        """The key prepared for this program goes, unless the program (or something else) that needs it is prepared."""
        a = self._keys_put.pop(package, None)
        actions = self.ctx.queue.actions
        if a is not None and any(x is a for x in actions) and not Needs(actions).users.get(id(a)):
            self.ctx.queue.discard_actions([a])

    def _start_download(self, s, f):
        """Look first at the key that signs the file: some are hundreds of MiB, and zypper refuses a file signed with a
        key that this computer does not know."""
        view = self.ctx.terminal.view
        self.ctx.show_terminal()
        self.ctx.terminal.set_title(_("Download {file}").format(file=f.get("asset") or s["package"]))
        view.note(_("Looking at the key that signs {file}…").format(file=f.get("asset") or s["package"]), "info")
        waiting = [(a.target, a.opts["path"]) for a in self.ctx.queue.of("key-import") if a.opts.get("path")]
        run_async(websources.missing_key, s, f, waiting, on_done=lambda res, err: self._key_looked(s, f, res))

    def _key_looked(self, s, f, res):
        if self._dl_stop.is_set():
            self.ctx.terminal.view.note(_("Stopped as you asked: nothing of the download stays."), "info")
            self._download_done()
            return
        if not res:
            self._really_download(s, f)
        elif res["waiting"]:
            self._really_download(s, f, res["waiting"])
        elif res["key"]:
            if self._ask_key(s, f, res):
                self.prepare_key(s["package"], res["key"], res["key_url"])
                self._really_download(s, f, res["key"]["path"])
            else:
                self._key_refused(s)
        elif self._ask_unknown_key(s, f, res):
            self._start_download(s, f)  # is the key that you prepared the one that signs it?
        else:
            self._key_refused(s)

    def _key_refused(self, s):
        why = _("It is signed with a key that this computer does not know yet.")
        self.ctx.terminal.view.note(why + " " + _("Nothing was downloaded."), "info")
        self._lose(s, why, "you")
        self._download_done()

    def _in_update(self):
        """Whether an update is what downloads: it installs the program at once, so the questions say that."""
        return bool(getattr(self.ctx.pages.get("updates"), "_webbing", False))

    def _file_item(self, s, f):
        version = f.get("version") or ""
        size = fmt_size(f["size"]) if f.get("size") else ""
        return (RPM_ICON, f"{s['package']} {version}".strip(),
                _("From {where}, {size} to download.").format(where=websources.origin_text(s), size=size) if size else
                _("From {where}.").format(where=websources.origin_text(s)))

    def _ask_key(self, s, f, res):
        """The question before the download, when the authors publish the key that signs the file."""
        k, now = res["key"], self._in_update()
        yes = _("Import the key and install it") if now else _("Prepare the key and download it")
        selectable_in_question(keys.nice_fpr(k["fingerprint"]))
        return _confirm_alone(
            self, _("Trust the key that signs {name}?").format(name=s["package"]),
            yes, buttons=[("no", _("Not yet"), False), ("yes", yes, True)] if now else queue_buttons(yes),
            window_title=_("Import a signing key"), icon_name=KEY_ICON,
            lead=_("{name} is signed with a key that this computer does not know yet, and zypper refuses it until the key "
                   "is imported.").format(name=s["package"]),
            items=[key_item(k, res["key_url"], s["package"]), self._file_item(s, f)],
            warning=_("From then on, rpm trusts every package signed with this key."),
            means=_("it is part of this update: {name} is downloaded now, the key is imported, and then {name} is "
                    "installed.").format(name=s["package"]) if now else
            _("the key and the program are prepared in the bar at the bottom, the key first. Nothing changes until "
              "you press “Do it now…”."),
            password=False, help_topic="web", queue=not now)

    def _ask_unknown_key(self, s, f, res):
        """The question before the download, when Zypp Desk does not know where the authors publish their key: True when
        you prepared the import of one."""
        from .keys import open_import_dialog
        name = s["package"]
        signer = res["signers"][0]
        shown = keys.nice_fpr(signer) if len(signer) == 40 else signer
        selectable_in_question(shown)
        # why the key at the authors' address, when one is known, is not offered
        why = {"unread": _("The authors' key should be at {url}, but nothing could be read there."),
               "other": _("At {url} there is a key, but it is not the one that signs this file: the authors may have "
                          "changed their key."),
               "old": _("The key at {url} has expired or was revoked.")}.get(res.get("key_problem") or "", "")
        look = _("Look for it on the official web site of whoever makes {name}, and compare it there.").format(name=name)
        # the key whose import was prepared for this program a moment ago does not sign the file
        put = self._keys_put.get(name)
        wrong = put.target[-8:] if put is not None and put.target in (res.get("others") or ()) else ""
        if not _confirm_alone(
                self, _("The key that signs {name} is missing").format(name=name), _("Import a signing key…"),
                buttons=queue_buttons(_("Import a signing key…")),
                window_title=_("Import a signing key"), icon_name=KEY_ICON,
                lead=_("{name} is signed with a key that this computer does not know yet, and zypper refuses it until the "
                       "key is imported.").format(name=name),
                items=[(KEY_ICON, _("The key that signs it: {key}").format(key=shown),
                        (why.format(url=res.get("key_url") or "?") + "\n" + look) if why else look),
                       self._file_item(s, f)],
                warning=_("The key you prepared ({key}) is not the one that signs this file.").format(
                    key=wrong) if wrong else None,
                means=_("the window that imports a key opens. When its import is prepared, {name} is downloaded.").format(
                    name=name),
                password=False, help_topic="web", queue=True):
            return False
        before = set(map(id, self.ctx.queue.of("key-import")))
        if not open_import_dialog(self.ctx, self, hint=name):
            return False
        new = [a for a in self.ctx.queue.of("key-import") if id(a) not in before]
        if new:
            self._keys_put[name] = new[-1]
        return True

    def _really_download(self, s, f, key=""):
        view = self.ctx.terminal.view
        view.prompt(f"$ curl -LO {f['url']}")
        view.note(_("Downloading {size}…").format(size=fmt_size(f["size"])) if f.get("size") else _("Downloading…"),
                  "info")
        run_async(websources.download, s, f, None, self._dl_stop, key,
                  on_done=lambda res, err: self._downloaded(s, f, res, err, key))

    def _downloaded(self, s, f, res, err, key=""):
        pending = False
        try:
            pending = self._handle_download(s, f, res, err, key)
        finally:
            if not pending:  # else the look at what it needs ends it (_bridge_checked)
                self._download_done()

    def _download_done(self):
        if self._dl_current:
            self._drop_key(self._dl_current)
        self.downloading = False
        self._dl_current = None
        self._next_download()

    def _lose(self, s, why, kind=""):
        """This program was not prepared, and why (the update that asked for it says it at its end). kind: "box" when a
        window has said it already, "you" when you did not accept it, "same" when you had that version."""
        self.lost[s["package"]] = (why, kind)

    def _handle_download(self, s, f, res, err, key=""):
        """Check a finished download and, when it is accepted, look at what it needs (in a thread) before it
        goes to the queue. True while that look runs: it ends the download itself."""
        view = self.ctx.terminal.view
        if self._dl_stop.is_set():
            if res and res.get("path"):
                self._drop(res["path"])
            view.note(_("Stopped as you asked: nothing of the download stays."), "info")
            return
        if err:
            view.note(_("Download failed: {error}").format(error=err), "error")
            self._lose(s, _("Download failed: {error}").format(error=err), "box")
            error_box(self, self.title, str(err))
            return
        view.note(_("Downloaded to {path}").format(path=res["path"]), "ok")
        view.note(_("Version in the file: {version}").format(version=res["version"]), "ok")
        if res["same"]:
            self._drop(res["path"])
            self._remember_file(s["package"], f.get("had") if f.get("version") else f.get("fingerprint"))
            view.note(_("You already have this version: the file was deleted."), "info")
            self._lose(s, _("You already have this version: the file was deleted."), "same")
            info_box(self, self.title, _("{name}: you already have version {version}.").format(
                name=s["package"], version=res["version"]))
            self.check_all()
            return
        if res["sha256_checked"]:
            view.note(_("SHA-256 matches the one GitHub publishes: {sum}").format(sum=res["sha256"]), "ok")
        elif s.get("type", "github") == "github":
            view.note(_("GitHub publishes no SHA-256 for this file: it could not be checked."), "error")
        else:
            view.note(_("The web publishes no SHA-256 for this file: SHA-256 {sum}").format(sum=res["sha256"]), "info")
        sig = res["signature"]
        view.note(_("Signature: {text}").format(text=sig_text(sig)), "ok" if sig == "verified" else "error")
        allow_unsigned = False
        if sig == "bad":
            self._drop(res["path"])
            self._lose(s, _("The signature of the file does not verify: it was deleted."), "box")
            error_box(self, self.title, _("The signature of the file does not verify: it was deleted."))
            return
        if sig.startswith("nokey:"):
            # signed, but with a key rpm does not know: zypper refuses it (--allow-unsigned-rpm is only for
            # packages without any signature). The vendor's key must be imported first.
            self._drop(res["path"])
            self._lose(s, _("It is signed with a key that this computer does not know yet."), "box")
            error_box(self, self.title, _(
                "{name} {version} is signed with the key {key}, which this computer does not know yet, so zypper "
                "would refuse to install it. Get the vendor's public key from its official web site, check the "
                "fingerprint there, import it (Sources → ☰ → Import a signing key…) and download it "
                "again. The downloaded file was deleted.").format(name=s["package"], version=res["version"], key=sig[6:]))
            return
        pinned = s.get("signer")
        if sig == "verified" and pinned and res.get("signer") and res["signer"] != pinned:
            # the same program, signed now by another key that rpm also trusts: it may be a renewed key, or not
            if not _confirm_alone(
                    self, _("{name} {version} is signed with a different key").format(
                        name=s["package"], version=res["version"]), _("Prepare it anyway"),
                    buttons=queue_buttons(_("Prepare it anyway")),
                    window_title=_("A different signing key"), icon_name="security-low|dialog-warning",
                    items=[(RPM_ICON, "{name} {version}".format(name=s["package"], version=res["version"]),
                            _("Signed now with the key {new}; until now it came signed with {old}.").format(
                                new=res["signer"], old=pinned))],
                    warning=_("A vendor sometimes renews its key, but a different key can also mean that the file "
                              "does not come from the vendor. Check the vendor's web site before going on."),
                    means=_("it is prepared in the bar at the bottom, and from now on the new key is the one "
                            "expected for this program. Nothing is installed until you confirm it."),
                    password=False, help_topic="web"):
                self._drop(res["path"])
                self._lose(s, _("You did not accept the file."), "you")
                view.note(_("Not accepted: the downloaded file was deleted."), "info")
                return
        if sig not in ("verified", "unsigned"):
            # anything else (a damaged or bad signature, an answer rpm never gave before) is never offered
            self._drop(res["path"])
            self._lose(s, _("The signature of the file does not verify: it was deleted."), "box")
            error_box(self, self.title, _("The signature of the file does not verify: it was deleted."))
            return
        pending = {"version": res["version"], "fingerprint": f.get("fingerprint"), "unsigned": ""}
        if sig == "unsigned":
            # asked once, after the look at what it needs: in the bridge's question when it needs one, else in a
            # question of its own
            if res["sha256_checked"]:
                why = _("The file is exactly the one GitHub publishes (SHA-256 checked), but rpm cannot confirm who "
                        "made it.")
            elif s.get("type", "github") == "github":
                why = _("Nothing confirms that the file is the original.")
            else:
                why = _("It was downloaded over https from {host}, but nothing else confirms that the file is the "
                        "original.").format(host=urllib.parse.urlsplit(f["url"]).netloc)
            pending["unsigned"] = why
            allow_unsigned = True
        if sig == "verified" and res.get("signer") and res["signer"] != pinned:
            for x in self.sources:  # remember which key signs this program
                if x["package"] == s["package"]:
                    x["signer"] = res["signer"]
            websources.save(self.sources)
        # The file stays in the private download folder until it is installed, and the queue keeps its
        # SHA-256: Apply checks it again, and only then it moves to your folder (which a cloud may sync).
        path = res["path"]
        action = Action("install", path, package=s["package"], allow_unsigned=allow_unsigned,
                        sha256=res["file_sha256"], move_to=s["folder"], signer=res.get("signer") or "")
        if key and sig == "verified":  # what the key is called in the changes prepared (a subkey may have signed it)
            action.opts["keyid"] = Path(key).stem[-16:]
        # a program made for Fedora may ask for things by their Fedora names (a bridge package, new or a new
        # release of it): look before it goes to the queue
        view.note(_("Looking at what it needs…"), "info")
        run_async(bridge.analyse_file, path, os.path.expanduser(s["folder"]),
                  on_done=lambda plan, e: self._bridge_checked(s, action, plan, e, pending))
        return True

    @staticmethod
    def _drop(path):
        """Delete a download that was not accepted (it may already be gone)."""
        try:
            os.unlink(path)
        except OSError:
            pass

    def _bridge_checked(self, s, action, plan, err, pending):
        try:
            self._queue_download(s, action, plan, err, pending)
        finally:
            self._download_done()

    def _ask_unsigned(self, s, pending):
        """The question before a file without a signature goes to the queue (when no bridge question says it)."""
        now = self._in_update()
        yes = _("Install it anyway") if now else _("Prepare it anyway")
        return _confirm_alone(
            self, _("{name} {version} is not signed").format(name=s["package"], version=pending["version"]),
            yes, buttons=[("no", _("Not yet"), False), ("yes", yes, True)] if now else queue_buttons(yes),
            window_title=_("Package not verified by rpm"),
            icon_name="security-low|dialog-warning",
            items=[(RPM_ICON, "{name} {version}".format(name=s["package"], version=pending["version"]),
                    _("From {where}.").format(where=websources.origin_text(s)))],
            warning=pending["unsigned"],
            means=_("it is part of this update: {name} is installed as soon as the downloads finish.").format(
                name=s["package"]) if now else
            _("it is only prepared in the bar at the bottom: nothing is installed until you confirm it."),
            password=False, help_topic="web")

    def _queue_download(self, s, action, plan, err, pending):
        view = self.ctx.terminal.view
        path = action.target
        if self._dl_stop.is_set():
            self._drop(path)
            view.note(_("Stopped as you asked: nothing of the download stays."), "info")
            return
        warnings = [" ".join((_("It is not signed."), _("From {where}.").format(where=websources.origin_text(s)),
                              pending["unsigned"]))] if pending["unsigned"] else []
        if err or not plan:
            # the look failed (rpm or zypper): the program goes to the queue as before, Simulate tells the rest
            view.note(_("Could not look at what it needs: {error}").format(error=err or "?"), "error")
        elif plan.get("needs_bridge") or plan.get("unmapped"):
            info = plan.get("file") or {"name": s["package"]}
            if plan.get("unmapped"):
                if not ask_unmapped(self, plan, info, warnings=warnings, alone=True):
                    self._drop(path)
                    self._lose(s, _("You did not accept the file."), "you")
                    view.note(_("Not accepted: the downloaded file was deleted."), "info")
                    return
            elif not ask_bridge(self, plan, info, action, self.ctx.settings, s["folder"], warnings=warnings,
                                now=self._in_update(), alone=True):
                self._drop(path)
                self._lose(s, _("You did not accept the file."), "you")
                view.note(_("Not accepted: the downloaded file was deleted."), "info")
                return
            else:
                try:
                    written = queue_bridge(self.ctx, plan, action, os.path.expanduser(s["folder"]))
                except (OSError, ValueError) as e:
                    self._drop(path)
                    self._lose(s, _("The bridge package could not be written: {error}").format(error=e), "box")
                    error_box(self, self.title, _("The bridge package could not be written: {error}").format(
                        error=e))
                    return
                self._remember_file(s["package"], pending["fingerprint"])
                view.note(_("Bridge package written: {path}").format(path=written), "ok")
                self.sources_changed.emit()
                view.note(_("Prepared with its bridge. Simulate it, then press “Do it now…”."), "info")
                return
            warnings = []  # said in the question above
        if warnings and not self._ask_unsigned(s, pending):
            self._drop(path)
            self._lose(s, _("You did not accept the file."), "you")
            view.note(_("Not accepted: the downloaded file was deleted."), "info")
            return
        self._remember_file(s["package"], pending["fingerprint"])
        view.note(_("Ready to install: {path}. After installing, it moves to {folder}.").format(
            path=path, folder=s["folder"]), "ok")
        self.ctx.queue.add(action)
        self.sources_changed.emit()
        view.note(_("Prepared. Simulate it, then press “Do it now…”."), "info")
