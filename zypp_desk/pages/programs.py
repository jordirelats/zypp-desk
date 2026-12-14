# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs (redesign 2.0): one list of what you search or have — repositories, Flatpak, the web, AppImage — and its card. Being made (phase 2)."""

from PySide6.QtWidgets import QVBoxLayout

from ..i18n import _
from ..ui import Page, muted


class ProgramsPage(Page):
    key = "programs"
    title = _("Programs")
    icon_name = "system-software-install"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)
        lay.addWidget(muted("…"))
        lay.addStretch(1)
