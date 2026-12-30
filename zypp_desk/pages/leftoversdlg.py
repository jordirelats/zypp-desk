# SPDX-License-Identifier: GPL-3.0-or-later
"""The question about what Flatpak apps that are gone left in the home folder (leftovers.py): which folders go to the
trash."""

import shutil

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from .. import health, leftovers, question, scripts
from ..i18n import _, ngettext
from ..tasks import run_async
from ..ui import LinkButton, error_box


def _mover():
    from .scripts import _qt_trash
    return scripts.gio_trash if shutil.which("gio") else _qt_trash


class Chosen(QWidget):
    """A box for each app, ticked, with its size and a link that opens its folder."""

    def __init__(self, apps):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)
        self.boxes = {}
        for a in apps:
            h = QHBoxLayout()
            h.setSpacing(10)
            box = QCheckBox(a["id"].replace("&", "&&"))
            box.setChecked(True)
            self.boxes[a["id"]] = box
            h.addWidget(box, 1)
            h.addWidget(QLabel(health.size_text(a["bytes"])))
            link = LinkButton(_("Look at it"), lambda p=a["path"]: QDesktopServices.openUrl(QUrl.fromLocalFile(p)),
                              _("Opens its folder in the file manager."))
            link.setAccessibleName(_("Look at it") + " " + a["id"])
            h.addWidget(link)
            v.addLayout(h)

    def ids(self):
        return [k for k, b in self.boxes.items() if b.isChecked()]


def ask(page, apps):
    """The window, then the move, as the user; the page looks again afterwards."""
    chosen = Chosen(apps)
    dlg = question.Question(
        page, ngettext("Move what this app left to the trash?", "Move what these apps left to the trash?", len(apps)),
        icon_name="user-trash", password=False,
        lead=_("These apps are not installed any more, but their settings and files are still in your folder. If you "
               "install one again, it finds them."),
        extra=[chosen], means=_("they go to the trash, and you can take them back from it. The room comes back when you "
                                "empty the trash."),
        buttons=[
            ("no", _("Leave them"), False, _("Nothing changes.")),
            ("yes", _("Move them to the trash"), True, _("Moves the ticked folders to the trash, at once."))])
    yes = dlg.buttons["yes"]
    for b in chosen.boxes.values():
        b.toggled.connect(lambda _on: yes.setEnabled(bool(chosen.ids())))
    ok = dlg.exec() == "yes"
    ids = chosen.ids()
    dlg.deleteLater()
    if ok and ids:
        run_async(leftovers.to_trash, ids, _mover(), on_done=lambda res, err: _moved(page, res, err))


def _moved(page, res, err):
    _done, failed = res or ([], [("", str(err or ""))])
    if failed:
        error_box(page, _("Move to the trash"), _("Some folders could not be moved to the trash:") + "\n" + "\n".join(
            f"{i}: {why or _('it is in use again')}" for i, why in failed))
    page.ctx.after_change()
