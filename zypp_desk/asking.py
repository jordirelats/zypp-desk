# SPDX-License-Identifier: GPL-3.0-or-later
"""While "Look for new updates" asks the repositories: how many have answered, and since when.

They are asked by a service that runs as root (zypp-desk-check.service) and says nothing until it ends: usually a few
seconds, but one repository that is slow to answer keeps it waiting for minutes, and then a line that never changes
looks as if the program had stopped. zypper asks one repository after another and touches the index of each one that
answers (backend.repo_refresh_times), which everyone may read: that is what is counted here, on this computer only.
Used by the band of the window (workstrip.look) and by the tray icon; without the widgets, so that the tray stays small."""

import time

from . import backend, host
from .i18n import _, ngettext

SLOW_S = 15  # without a new answer for so long: it says that one is slow
FRESH_S = 600  # zypper's own idea of lists that need not be asked for again (zypp.conf: repo.refresh.delay)


def duration(seconds):
    """'45 s', '4 min 05 s', '1 h 02 min'."""
    s = max(0, int(seconds))
    if s < 60:
        return _("{sec} s").format(sec=s)
    m, s = divmod(s, 60)
    if m < 60:
        return _("{min} min {sec} s").format(min=m, sec=f"{s:02d}")
    h, m = divmod(m, 60)
    return _("{hours} h {min} min").format(hours=h, min=f"{m:02d}")


def fresh(within=FRESH_S):
    """Whether every enabled repository has answered so lately that there is no need to ask them again for a simulation.
    False when it cannot be told, and on another computer (it would have to be asked, over the network)."""
    if host.is_remote():
        return False
    folders, times = set(backend.enabled_repos().values()), backend.repo_refresh_times()
    now = time.time()
    return bool(folders and times) and all(0 <= now - times.get(f, 0) <= within for f in folders)


class Progress:
    """Made just before they are asked; line() is what to say now."""

    def __init__(self):
        self.t0 = self._moved = time.monotonic()
        self.answered = 0
        self.total = len(set(backend.enabled_repos().values()))
        self._before = backend.repo_refresh_times()

    def seconds(self):
        return time.monotonic() - self.t0

    def count(self):
        """How many have answered since it was made, or None when it cannot be told."""
        now = backend.repo_refresh_times() if self.total and self._before is not None else None
        if now is None:
            return None
        n = min(self.total, sum(1 for name, at in now.items() if at > self._before.get(name, 0)))
        if n > self.answered:
            self.answered, self._moved = n, time.monotonic()
        return self.answered

    def slow(self):
        """For how long nobody else has answered (seconds), when that is long; else 0."""
        quiet = time.monotonic() - self._moved
        return quiet if self.answered < self.total and quiet >= SLOW_S else 0

    def line(self):
        n, time_text = self.count(), duration(self.seconds())
        if n is None:
            return _("Asking the repositories for what is new…") + " · " + time_text
        text = ngettext("Asking the repositories for what is new: {n} of {total} has answered",
                        "Asking the repositories for what is new: {n} of {total} have answered", self.total).format(
            n=n, total=self.total) + " · " + time_text
        if self.slow():
            text += " · " + _("one is slow to answer")
        return text
