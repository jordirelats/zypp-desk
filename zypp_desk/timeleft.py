# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""How long a download still takes, for the band (“about 4 minutes left”). Only for the download: how long an installation
takes depends on each package, and a wrong promise is worse than none.

zypper says how much it is going to download before it begins, and what has arrived is seen in the folder where libzypp
keeps the packages (it gives no figures while it downloads). Nothing is said until the speed is known, nor while nothing
arrives, nor for another computer.
"""

import math
import os

FOLDER = "/var/cache/zypp/packages"
FIRST_S = 6        # before that, the speed is a guess
WINDOW_S = 25      # the speed is the one of the last seconds
MARGIN_S = 12      # the minutes said change only when they are clearly others: "4… 5… 4…" helps nobody


def on_disk(folder=FOLDER):
    """The bytes of the packages in the folder, also of the ones that are arriving; None when it cannot be read."""
    total, todo = 0, [folder]
    while todo:
        try:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            todo.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            total += min(st.st_size, st.st_blocks * 512)  # (a file may be given its size beforehand)
                    except OSError:
                        pass
        except OSError:
            if not total and not todo:
                return None
    return total


class TimeLeft:
    """total: the bytes to download; have: on_disk() when it began."""

    def __init__(self, total, have, now):
        self.total, self.first, self.start = total, have, now
        self.samples = [(now, 0)]
        self.minutes = None  # the ones said now; 0: less than one

    def add(self, have, now):
        done = max(0, have - self.first)
        if done < self.samples[-1][1]:  # packages were taken away from there: what came before does not count any more
            self.samples = self.samples[-1:]
            self.first = have - self.samples[0][1]
            done = self.samples[0][1]
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[1][0] >= WINDOW_S:
            self.samples.pop(0)

    def left(self):
        """The minutes that are left, rounded up; 0 for less than one; None when it is not known."""
        (t0, b0), (t1, b1) = self.samples[0], self.samples[-1]
        if t1 - self.start < FIRST_S or b1 <= b0 or t1 <= t0:
            self.minutes = None
            return None
        seconds = max(0, self.total - b1) * (t1 - t0) / (b1 - b0)
        said = self.minutes
        same = said is not None and (seconds < 60 + MARGIN_S if said == 0 else
                                     (said - 1) * 60 - MARGIN_S < seconds <= said * 60 + MARGIN_S)
        if not same:
            self.minutes = 0 if seconds < 50 else math.ceil(seconds / 60)
        return self.minutes
