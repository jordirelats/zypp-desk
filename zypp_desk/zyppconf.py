# SPDX-License-Identifier: GPL-3.0-or-later
r"""How libzypp reads zypp.conf, and the few settings Zypp Desk lets you change (no widgets here).

libzypp (17.36 and later) merges its configuration as the UAPI.6 Configuration Files Specification says
(/etc/zypp/zypp.conf.README and the FILES section of 'man 5 zypp.conf'):

  vendor files:  /usr/etc/zypp/zypp.conf  and  /usr/etc/zypp/zypp.conf.d/*.conf
  system files:  /etc/zypp/zypp.conf      and  /etc/zypp/zypp.conf.d/*.conf

- A system file replaces the vendor file with the same name, even when it is empty or a link to /dev/null:
  /etc/zypp/zypp.conf replaces /usr/etc/zypp/zypp.conf, and /etc/zypp/zypp.conf.d/x.conf replaces
  /usr/etc/zypp/zypp.conf.d/x.conf.
- The main file is read first, then the drop-ins of both folders together, in lexical order of their file
  names. A later value wins (also inside one file).

Each line is read as libzypp 17.38 reads it (checked with ZYPP_CONF and ZYPP_LOGFILE): the line is trimmed;
'#' or ';' at the start makes it a comment; '[name]' opens a section (the text up to the first ']', exactly,
case included); 'key = value' is split at the first '=', and both sides are trimmed. There are no comments
after a value: 'true # yes' is the value 'true # yes'. A line without '=' (or a key holding one of :/?|,\)
is "garbage": zypper stops with an error, so it is reported as a problem. Only the [main] section counts.

Zypp Desk writes only its own drop-in, /etc/zypp/zypp.conf.d/50-zypp-desk.conf, through the root helper
(verb 'zypp-conf'), and only with the keys and values validate() accepts. openSUSE's file is never touched.

The files are those of the computer this window looks after (host.py). When the other computer does not answer,
reading them raises host.Unreachable (an OSError) instead of seeing no file at all: a drop-in worked out from
"nothing is set" would be wrong.
"""

import os
import re
import stat
from dataclasses import dataclass

from . import backend, host

ETC = "/etc/zypp"
USR = "/usr/etc/zypp"
STEM = "zypp.conf"
DROPIN_NAME = "50-zypp-desk.conf"
DROPIN = ETC + "/" + STEM + ".d/" + DROPIN_NAME

_WS = " \t\r\n\v\f"
MIN_SPEED = "download.min_download_speed"
MIN_SPEEDS = ("0", "20000", "50000", "100000", "200000", "500000")  # bytes per second
_BAD_KEY_CHARS = set(":/?|,\\")


@dataclass(frozen=True)
class Spec:
    key: str
    kind: str  # "bool", "choice" or "int" (an int is a choice among its allowed numbers)
    default: str  # libzypp's built-in value ('man 5 zypp.conf')
    choices: tuple = ()  # the values Zypp Desk may write (bool: "true", "false")
    expert: bool = False  # the manual marks it "[Expert Only!]"
    # read (and kept when it is set), but no row of the card: Zypp Desk sets it by itself (the minimum download
    # speed: mirrors.automatic_minimum, for each download after the servers' test)
    hidden: bool = False


SETTINGS = [
    Spec("solver.onlyRequires", "bool", "false", ("true", "false")),
    # built-in: empty, so no kernel is removed; openSUSE's vendor file sets latest,latest-1,running
    Spec("multiversion.kernels", "choice", "",
         ("latest,running", "latest,latest-1,running", "latest,latest-1,latest-2,running", "oldest,latest,running")),
    Spec("download.max_concurrent_connections", "int", "5", tuple(str(n) for n in range(1, 11))),
    Spec("download.max_download_speed", "choice", "0",
         ("0", "1000000", "2000000", "5000000", "10000000", "20000000", "50000000")),
    # a server that stays slower than this for download.min_download_speed_time (60 s) is left for the next one of
    # its list; when every server is, the download stops and nothing is installed (zypper-gui/servidor-lent). No row
    # since 1.3.0: Zypp Desk sets it for each download after the servers' test (mirrors.automatic_minimum); one set
    # in zypp.conf by hand is read, and then Zypp Desk sets none
    Spec("download.min_download_speed", "choice", "0", MIN_SPEEDS, hidden=True),
    Spec("solver.dupAllowVendorChange", "bool", "false", ("true", "false"), expert=True),
    Spec("solver.cleandepsOnRemove", "bool", "false", ("true", "false"), expert=True),
]
SPECS = {s.key: s for s in SETTINGS}

# What the root helper accepts for 'zypp-conf key=value' (helper/zypp-desk-helper, ZYPP_CONF). The helper runs
# as root and imports nothing from here, so it keeps its own copy of these rules: keep both the same.
_ASCII_NUM = re.compile(r"[0-9]+")


def validate(key, value):
    """True if Zypp Desk may write 'key = value' (the same rules as the root helper)."""
    if not isinstance(key, str) or not isinstance(value, str) or key not in SPECS:
        return False
    if key == "download.max_concurrent_connections":
        return bool(_ASCII_NUM.fullmatch(value)) and 1 <= int(value) <= 10
    if key in ("download.max_download_speed", MIN_SPEED):  # any speed, though the card offers only a few
        return bool(_ASCII_NUM.fullmatch(value)) and len(value) <= 10 and int(value) <= 1_000_000_000
    return value in SPECS[key].choices


# ------------------------------------------------------------------ how libzypp understands a value
def _strtoll_nonzero(text):
    """C's strtoll(text, NULL, 10) != 0: leading spaces, a sign, then digits (the rest is ignored)."""
    m = re.match(r"[ \t\n\v\f\r]*[+-]?(\d+)", text)
    return bool(m) and int(m.group(1)) != 0


def to_bool(raw):
    """libzypp's str::strToBool(value, false), used for the solver.* switches (their default is false):
    true only for 1, yes, true, always, on, + (any case) or a number that is not 0."""
    return raw.lower() in ("1", "yes", "true", "always", "on", "+") or _strtoll_nonzero(raw)


def normalize(key, raw):
    """The value as Zypp Desk shows and compares it: "true"/"false" for switches, plain numbers for numbers."""
    spec = SPECS.get(key)
    if spec is None:
        return raw
    if spec.kind == "bool":
        return "true" if to_bool(raw) else "false"
    if spec.kind == "int" or spec.key in ("download.max_download_speed", MIN_SPEED):
        if re.fullmatch(r"[+-]?\d+", raw):
            return str(int(raw))
    return raw


# ------------------------------------------------------------------ one file
def parse(text):
    """The [main] section of one file: (dict key -> raw value, problems [(line number, line)]).
    Garbage lines (zypper refuses the whole file) are reported, not raised."""
    main, problems = {}, []
    section = None
    for n, line in enumerate(text.split("\n"), 1):
        t = line.strip(_WS)
        if not t or t[0] in "#;":
            continue
        if t[0] == "[":
            end = t.find("]")
            if end == -1:
                problems.append((n, t))
            else:
                section = t[1:end]
            continue
        eq = t.find("=")
        key = t[:eq].rstrip(_WS) if eq != -1 else ""
        if eq == -1 or _BAD_KEY_CHARS & set(key):
            problems.append((n, t))
            continue
        if section == "main":
            main[key] = t[eq + 1:].lstrip(_WS)
    return main, problems


def _present(path):
    """The name exists (a file, an empty file, a link to /dev/null, even a broken link): it hides the vendor one."""
    if not host.is_remote():
        return os.path.lexists(path) and not os.path.isdir(path)
    try:
        st = host.stat(path, follow_symlinks=False)
    except host.Unreachable:
        raise
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        try:
            return not stat.S_ISDIR(host.stat(path).st_mode)
        except host.Unreachable:
            raise
        except OSError:
            return True  # a broken link
    return not stat.S_ISDIR(st.st_mode)


def _read(path):
    """(dict, problems) for one file; a file that cannot be read counts as empty and is a problem."""
    try:
        text = backend.read_head(path, 1 << 20).decode("utf-8", errors="replace")
    except host.Unreachable:
        raise
    except OSError as exc:
        return {}, [(None, exc.strerror or str(exc))]
    return parse(text)


def _dropins_in(folder):
    """The names of the drop-ins in a folder that count: '*.conf' and _present(). Raises OSError when the folder
    cannot be read (host.Unreachable when the other computer does not answer)."""
    if not host.is_remote():
        return [n for n in os.listdir(folder) if n.endswith(".conf") and _present(os.path.join(folder, n))]
    # one call for the whole folder: a broken link cannot be followed (is_dir False), so it counts, as in _present
    return [e.name for e in host.entries(folder) if e.name.endswith(".conf") and not e.is_dir]


def _read_all(paths):
    """{path: _read(path)} (on another computer, every file in one call)."""
    if not host.is_remote():
        return {p: _read(p) for p in paths}
    got = host.read_many(paths)
    return {p: (parse(got[p][:1 << 20].decode("utf-8", errors="replace")) if got.get(p) is not None else _read(p))
            for p in paths}  # one that cannot be read: _read says why


# ------------------------------------------------------------------ every file, merged
ON_DISK = object()  # 'ours' argument: our drop-in as it is now


class Snapshot:
    """Every configuration file read once; the merge can then be computed with our drop-in as it is,
    missing, or holding other values (what the queue would write) without reading the disk again."""

    def __init__(self, etc=ETC, usr=USR):
        self.etc, self.usr = etc, usr
        self.dropin = os.path.join(etc, STEM + ".d", DROPIN_NAME)
        self.parsed = {}  # path -> (dict, problems)
        self.main = None  # the main file libzypp reads, or None
        for path in (os.path.join(etc, STEM), os.path.join(usr, STEM)):
            if _present(path):
                self.main = path
                break
        self.dropins = {}  # file name -> path (the /etc one replaces the /usr/etc one)
        self.vendor_dropins = {}  # file name -> path in /usr/etc (for "our drop-in is missing")
        for base in (usr, etc):
            folder = os.path.join(base, STEM + ".d")
            try:
                names = _dropins_in(folder)
            except host.Unreachable:
                raise
            except OSError:
                continue
            for name in names:
                path = os.path.join(folder, name)
                self.dropins[name] = path
                if base == usr:
                    self.vendor_dropins[name] = path
        self.parsed.update(_read_all([p for p in [self.main, *self.dropins.values()] if p]))
        self.ours_raw = dict(self.parsed[self.dropin][0]) if self.dropins.get(DROPIN_NAME) == self.dropin else {}
        self.ours_exists = self.dropins.get(DROPIN_NAME) == self.dropin

    # ---------------------------------------------------------- the files libzypp would read, in order
    def files(self, ours=ON_DISK):
        """[(path, dict)] in reading order. ours: ON_DISK, None (our drop-in missing) or a dict (our drop-in
        holding exactly these values; an empty dict means it is deleted, as the helper does)."""
        dropins = dict(self.dropins)
        virtual = None
        if ours is not ON_DISK:
            if ours:
                dropins[DROPIN_NAME] = self.dropin
                virtual = dict(ours)
            elif DROPIN_NAME in self.vendor_dropins:
                dropins[DROPIN_NAME] = self.vendor_dropins[DROPIN_NAME]
            else:
                dropins.pop(DROPIN_NAME, None)
        out = []
        if self.main:
            out.append((self.main, self.parsed[self.main][0]))
        for name in sorted(dropins):
            path = dropins[name]
            if virtual is not None and path == self.dropin:
                out.append((path, virtual))
            else:
                out.append((path, self.parsed[path][0]))
        return out

    def problems(self):
        """[(path, line number or None, text)] for the files libzypp reads now: lines it refuses (zypper
        stops) and files that could not be read."""
        out = []
        for path, _values in self.files():
            for n, text in self.parsed[path][1]:
                out.append((path, n, text))
        return out

    def source(self, path):
        if path is None:
            return "default"
        if path == self.dropin:
            return "yours"
        if path.startswith(self.usr.rstrip("/") + "/"):
            return "openSUSE"
        return "system"

    def effective(self, ours=ON_DISK):
        """key -> {"value", "raw", "source", "file", "later"} for every key in SETTINGS.
        value: normalized ("true"/"false" for switches); raw: the text in the file (None for the default);
        source: "default", "openSUSE" (/usr/etc), "yours" (Zypp Desk's drop-in) or "system" (another /etc
        file); later: the file is read after Zypp Desk's drop-in, so Zypp Desk cannot change this value."""
        out = {s.key: {"value": s.default, "raw": None, "source": "default", "file": None, "later": False}
               for s in SETTINGS}
        for path, values in self.files(ours):
            for key, raw in values.items():
                if key in out:
                    out[key] = {"value": normalize(key, raw), "raw": raw, "source": self.source(path),
                                "file": path, "later": self._after_ours(path)}
        return out

    def _after_ours(self, path):
        if path == self.main:
            return False
        name = os.path.basename(path)
        return name > DROPIN_NAME

    # ---------------------------------------------------------- what to write
    def desired(self, wanted):
        """The content of our drop-in that gives the wanted values: only the keys that differ from what
        applies without it (so going back to a default removes the key; {} means delete the drop-in).
        Values set in a file read after ours cannot be changed and are left out."""
        for key, value in wanted.items():
            if key not in SPECS:
                raise ValueError("unknown zypp.conf setting: " + str(key))
        base = self.effective(ours=None)
        out = {k: v for k, v in wanted.items() if v != base[k]["value"] and not base[k]["later"]}
        # A vendor drop-in with our file name is hidden while ours exists: repeat what it set, if wanted.
        for _round in range(3):
            eff = self.effective(ours=out)
            missing = {k: v for k, v in wanted.items() if eff[k]["value"] != v and not eff[k]["later"]}
            if not missing:
                break
            out.update(missing)
        return {s.key: out[s.key] for s in SETTINGS if s.key in out}  # in the order of SETTINGS


# ------------------------------------------------------------------ the minimum download speed
SAFE_MARGIN = 4  # a minimum this many times below the speed the server test measured leaves room


def minimum_speed(etc=ETC, usr=USR):
    """The minimum download speed libzypp uses now, in bytes per second (0: none). 0 when it cannot be read: this
    is only used to warn."""
    try:
        v = Snapshot(etc, usr).effective()[MIN_SPEED]["value"]
    except Exception:  # noqa: BLE001 - a warning that cannot be given is no reason to stop anything
        return 0
    return int(v) if re.fullmatch(r"[0-9]{1,10}", v) else 0


def connections(etc=ETC, usr=USR):
    """How many files libzypp downloads at once (download.max_concurrent_connections; 5 when it cannot be read)."""
    try:
        v = Snapshot(etc, usr).effective()["download.max_concurrent_connections"]["value"]
    except Exception:  # noqa: BLE001 - libzypp's default
        return 5
    return max(1, int(v)) if re.fullmatch(r"[0-9]{1,4}", v) else 5


def safe_minimum(best):
    """The highest minimum of the card that leaves room when the fastest server of the test gave best (bytes per
    second), or None when even the lowest one does not."""
    ok = [v for v in MIN_SPEEDS if v != "0" and int(v) * SAFE_MARGIN <= best]
    return ok[-1] if ok else None


# ------------------------------------------------------------------ the API used by the card
def read_effective(etc=ETC, usr=USR):
    """key -> {"value", "source", "file", …}: what libzypp uses now (see Snapshot.effective)."""
    return Snapshot(etc, usr).effective()


def ours(etc=ETC):
    """What Zypp Desk's drop-in sets now: [main] key -> raw value ({} if it does not exist)."""
    path = os.path.join(etc, STEM + ".d", DROPIN_NAME)
    if not _present(path):
        return {}
    return dict(_read(path)[0])


def without_ours(etc=ETC, usr=USR):
    """The effective values if Zypp Desk's drop-in did not exist."""
    return Snapshot(etc, usr).effective(ours=None)


def desired_dropin(wanted, etc=ETC, usr=USR):
    """What to write in Zypp Desk's drop-in to get the wanted values (key -> str); {} = delete it."""
    return Snapshot(etc, usr).desired(wanted)
