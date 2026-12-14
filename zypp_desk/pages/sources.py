# SPDX-License-Identifier: GPL-3.0-or-later
"""Sources (redesign 2.0): one list of the repositories by kind, the Flatpak remotes and the programs from the web, and a card for the one chosen. Being made (phase 2)."""

from PySide6.QtWidgets import QVBoxLayout

from ..i18n import _
from ..ui import Page, muted


class SourcesPage(Page):
    key = "sources"
    title = _("Sources")
    icon_name = "repository"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)
        lay.addWidget(muted("…"))
        lay.addStretch(1)
