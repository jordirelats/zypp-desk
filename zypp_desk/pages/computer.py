# SPDX-License-Identifier: GPL-3.0-or-later
"""Computer (redesign 2.0): how this computer is — disk, cache, kernels, restart, what is no longer needed, snapshots — and cards for drivers and firmware, locks and languages. Being made (phase 2)."""

from PySide6.QtWidgets import QVBoxLayout

from ..i18n import _
from ..ui import Page, muted


class ComputerPage(Page):
    key = "computer"
    title = _("How this computer is")
    icon_name = "computer"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        lay = QVBoxLayout(self)
        lay.addWidget(muted("…"))
        lay.addStretch(1)
