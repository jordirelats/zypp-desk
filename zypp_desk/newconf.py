# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Jordi Relats and contributors
"""The configuration files that an update brought and did not put in place: when you had changed yours, rpm keeps it
and leaves the new one beside it, with .rpmnew at the end. find() gives the ones that differ and compare() what
differs, line by line. They only read, as you: nothing here changes, moves or removes a file."""

import difflib
import subprocess

from . import host

SUFFIX = ".rpmnew"
FOLDER = "/etc"
BIGGEST = 400_000  # bytes of a file that is compared here: a longer one is not a file to read by eye
ENDS = 2           # lines around each difference


def find(folder=FOLDER):
    """[dict(path, new, state)] sorted by path. state: "differs"; "closed", when only the administrator may read one of
    the two. A new file equal to yours, or with none of yours beside it, has nothing to compare and is left out."""
    try:
        p = host.run(["find", folder, "-xdev", "-type", "f", "-name", "*" + SUFFIX, "-print0"], stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return []
    news = sorted(x.decode("utf-8", "surrogateescape") for x in p.stdout.split(b"\0") if x)
    out = []
    small = [n for n in news if _size(n) <= BIGGEST and _size(n[:-len(SUFFIX)]) <= BIGGEST]
    data = host.read_many([p for n in small for p in (n, n[:-len(SUFFIX)])])
    for new in news:
        path = new[:-len(SUFFIX)]
        if not host.isfile(path):
            continue
        if new not in small:
            out.append(dict(path=path, new=new, state="big"))
        elif data.get(new) is None or data.get(path) is None:
            out.append(dict(path=path, new=new, state="closed"))
        elif data[new] != data[path]:
            text = b"\0" not in data[new] and b"\0" not in data[path]
            out.append(dict(path=path, new=new, state="differs" if text else "binary"))
    return out


def _size(path):
    try:
        return host.getsize(path)
    except OSError:
        return 0


def compare(item):
    """[(kind, text)] of a file that "differs": kind "yours" (a line only yours has), "new" (only the new one has it),
    "same" (around them) or "gap" (lines equal in both, left out). None when it cannot be read any more."""
    data = host.read_many([item["path"], item["new"]])
    mine, new = (data.get(item[k]) for k in ("path", "new"))
    if mine is None or new is None:
        return None
    a, b = (x.decode("utf-8", "replace").splitlines() for x in (mine, new))
    out = []
    for n, group in enumerate(difflib.SequenceMatcher(None, a, b, autojunk=False).get_grouped_opcodes(ENDS)):
        if n or group[0][1]:
            out.append(("gap", ""))
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out += [("same", x) for x in a[i1:i2]]
            else:
                out += [("yours", x) for x in a[i1:i2]] + [("new", x) for x in b[j1:j2]]
    return out


def command(item):
    """What compares the two in a terminal, for a file only the administrator may read."""
    import shlex
    return "sudo diff -u " + shlex.join([item["path"], item["new"]])
