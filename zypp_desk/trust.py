# SPDX-License-Identifier: GPL-3.0-or-later
"""Which root steps go through the helper's trust mode, where polkit asks for the administrator password every
time (io.github.jordirelats.ZyppDesk.trust), and which through its quick path, run, where the password is
remembered a few minutes for the user at the computer (io.github.jordirelats.ZyppDesk.run).

The root helper decides (helper/zypp-desk-helper, quick_reason): through run it refuses everything outside a strict
list of zypper subcommands and options, with names that zypper cannot read as a file or an address. This is the
window's copy of that rule, to pick the mode and to say why the password is asked again: keep both the same
(proves-0.5.0/factory/t_trust.py compares the tables and the answers). The tables below are a copy of the helper's.

trust: importing a signing key, adding a repository or a service, an RPM file or any file or address, lowered
signature checks, undoing a snapshot, an option or a command outside the usual ones, and whatever is written by
hand in Expert (Step.trust).
"""

import re

from .i18n import _, ngettext

MODES = ("run", "trust")


def _table(spec):
    """'-d|--download-only -r|--repo=V -m|--comment=T' -> {option: kind}. FLAG takes no value; VALUE takes one,
    checked like a name (plain); TEXT takes free text (one line); OPTIONAL is a flag or '--option=value'."""
    out = {}
    for item in spec.split():
        names, _eq, kind = item.partition("=")
        for n in names.split("|"):
            out[n] = {"": FLAG, "V": VALUE, "T": TEXT, "O": OPTIONAL}[kind]
    return out


FLAG, VALUE, TEXT, OPTIONAL = "flag", "value", "text", "optional"
# The quick path (run): for each zypper subcommand, exactly the options it may carry there (from 'zypper help
# SUBCOMMAND', zypper 1.14), none that lowers the signature checks, takes a file or an address, or writes
# anywhere else. Short options may be joined (-dl) only when each one is a flag here. Anything else goes through
# trust.
_SOLVER = ("--details --force-resolution -R|--no-force-resolution --solver-focus=V --recommends --no-recommends "
           "--allow-downgrade --no-allow-downgrade --allow-name-change --no-allow-name-change --allow-arch-change "
           "--no-allow-arch-change --allow-vendor-change --no-allow-vendor-change")
_DOWNLOAD = "-d|--download-only --download=V --download-in-advance --download-in-heaps --download-as-needed"
_COMMIT = "-D|--dry-run -y|--no-confirm -l|--auto-agree-with-licenses --auto-agree-with-product-licenses --replacefiles"
_INSTALL = (f"{_SOLVER} {_DOWNLOAD} {_COMMIT} -t|--type=V -n|--name -C|--capability -f|--force --oldpackage "
            "-r|--repo=V --from=V")
QUICK = {
    "install": _table(_INSTALL),
    "removeptf": _table(_INSTALL),
    "remove": _table("--details --force-resolution -R|--no-force-resolution --solver-focus=V -D|--dry-run "
                     "-y|--no-confirm -t|--type=V -n|--name -C|--capability -r|--repo=V -u|--clean-deps "
                     "-U|--no-clean-deps"),
    "dist-upgrade": _table(f"{_SOLVER} {_DOWNLOAD} {_COMMIT} -r|--repo=V --from=V --remove-orphaned"),
    "update": _table(f"{_SOLVER} {_DOWNLOAD} {_COMMIT} -t|--type=V -r|--repo=V --best-effort --with-interactive "
                     "--skip-interactive"),
    "patch": _table(f"{_SOLVER} {_DOWNLOAD} {_COMMIT} -r|--repo=V -g|--category=V --severity=V --date=V "
                    "-b|--bugzilla=V --cve=V --updatestack-only --skip-not-applicable-patches --with-update "
                    "--with-optional --without-optional --with-interactive --skip-interactive"),
    "list-patches": _table("-a|--all -r|--repo=V -g|--category=V --severity=V --date=V -b|--bugzilla=O --cve=O "
                           "--issue=O --with-optional --without-optional"),
    "list-updates": _table("-t|--type=V -a|--all -r|--repo=V --best-effort --allow-downgrade --no-allow-downgrade "
                           "--allow-name-change --no-allow-name-change --allow-arch-change --no-allow-arch-change "
                           "--allow-vendor-change --no-allow-vendor-change"),
    "patch-check": _table("-r|--repo=V --updatestack-only --with-optional --without-optional"),
    "verify": _table(f"{_SOLVER} {_DOWNLOAD} -D|--dry-run -y|--no-confirm -r|--repo=V"),
    "install-new-recommends": _table(f"{_SOLVER} {_DOWNLOAD} -D|--dry-run -r|--repo=V"),
    "refresh": _table("-f|--force -b|--force-build -d|--force-download -B|--build-only -D|--download-only "
                      "--include-all-archs -r|--repo=V -s|--services"),
    "refresh-services": _table("-f|--force -r|--with-repos -R|--restore-status"),
    "addlock": _table("-t|--type=V -r|--repo=V -m|--comment=T"),
    "removelock": _table("-t|--type=V -r|--repo=V"),
    "cleanlocks": _table("-d|--only-duplicates -e|--only-empty"),
    "addlocale": _table("-n|--no-packages"),
    "removelocale": _table("-n|--no-packages"),
    "clean": _table("-r|--repo=V -m|--metadata -M|--raw-metadata -a|--all"),
    "purge-kernels": _table("--details -D|--dry-run"),
    "ps": _table("-s|--short -ss -sss --print=T"),
    "needs-rebooting": {},
    "download": _table("--all-matches --from=V -D|--dry-run -r|--repo=V"),
    "licenses": {},
    "removerepo": _table("--loose-auth --loose-query"),
    "renamerepo": {},
    # never -g or --gpgcheck-strict (they change the signature checks), nor -a/-l/-t/-m (every repository at once)
    "modifyrepo": _table("-n|--name=T -e|--enable -d|--disable -f|--refresh -F|--no-refresh -r -R -p|--priority=V "
                         "-k|--keep-packages -K|--no-keep-packages"),
    "removeservice": _table("--loose-auth --loose-query"),
    # switching a service off or on again: its address was trusted when it was added (addservice: trust)
    "modifyservice": _table("-e|--enable -d|--disable"),
}
SUBCOMMAND_NAMES = {
    "in": "install", "rm": "remove", "dup": "dist-upgrade", "up": "update", "lp": "list-patches",
    "lu": "list-updates", "pchk": "patch-check", "ve": "verify", "inr": "install-new-recommends", "rmptf": "removeptf",
    "ref": "refresh", "refs": "refresh-services", "al": "addlock", "rl": "removelock", "cl": "cleanlocks",
    "aloc": "addlocale", "rloc": "removelocale", "cc": "clean", "rr": "removerepo", "nr": "renamerepo",
    "mr": "modifyrepo", "rs": "removeservice", "ar": "addrepo", "as": "addservice", "ms": "modifyservice",
    "si": "source-install",
}
# What libzypp takes as an address before ':' (zypp::Url's registered schemes, and zypper's own 'obs').
URL_SCHEMES = {"hd", "cd", "dvd", "dir", "iso", "plugin", "file", "nfs", "nfs4", "smb", "cifs", "http", "https",
               "ftp", "sftp", "tftp", "obs", "ssh", "rsync"}
# Options that lower the signature checks, only to say why a command goes through trust.
LOWER_CHECKS = {"--no-gpgcheck", "-G", "--gpgcheck-allow-unsigned", "--gpgcheck-allow-unsigned-repo",
                "--gpgcheck-allow-unsigned-package", "--allow-unsigned-rpm", "--no-gpg-checks", "--default-gpgcheck"}
GPGCONF = "/usr/bin/gpgconf"


def plain(arg):
    """A package name, version, pattern, alias or number: nothing zypper would read as a file or an address (a '/',
    an argument ending in .rpm, 'scheme:' of an address). Not an option either, and it does not start with a dot (an
    alias like that breaks the repository)."""
    if not arg or arg[0] in "-." or "/" in arg or arg.lower().endswith(".rpm"):
        return False
    m = re.match(r"([A-Za-z][A-Za-z0-9+.-]*):", arg)
    return not (m and m.group(1).lower() in URL_SCHEMES)


def _subcommand(args):
    """Index of zypper's subcommand: the first argument after the global options (--userdata takes a value)."""
    i = 0
    while i < len(args):
        a = args[i]
        if not a.startswith("-"):
            return i
        i += 2 if a == "--userdata" else 1
    return None


def kind(program, args):
    """None when the helper takes this step through run; else why it goes through trust: 'key', 'snapshot', 'repo',
    'service', 'release', 'checks', 'file' or 'other'. The same answers as the helper's quick_reason."""
    if program == "rpm-import":
        return "key"
    if program in ("snapper-undo", "snapper-rollback"):
        return "snapshot"
    if program == "web-keep":  # without files it only takes out what is no longer installed
        return "file" if args else None
    if program != "zypper":
        return None
    i = _subcommand(args)
    if i is None:
        return "other"
    if any(a.split("=", 1)[0] == "--releasever" for a in args[:i]):
        return "release"
    sub = SUBCOMMAND_NAMES.get(args[i], args[i])
    if sub == "addrepo":
        return "repo"
    if sub == "addservice":
        return "service"
    table = QUICK.get(sub)
    if table is None:
        return "other"
    rest, j, names = args[i + 1:], 0, False
    while j < len(rest):
        a = rest[j]
        j += 1
        if names or not a.startswith("-"):
            names = True  # zypper reads no option after the first name: the rest are names too
            if not plain(a):
                return "file"
            continue
        if a == "--":
            names = True
            continue
        if not a.startswith("--") and len(a) > 2 and all(table.get(f"-{c}") == FLAG for c in a[1:]):
            continue  # short options joined (-dl), each one a flag of the list
        name, eq, value = a.partition("=")
        k = table.get(name)
        if k is None:
            return "checks" if name in LOWER_CHECKS else "other"
        if k == FLAG:
            if eq:
                return "other"
            continue
        if not eq:
            if k == OPTIONAL:
                continue
            if j >= len(rest):
                return "other"
            value = rest[j]
            j += 1
        if k in (VALUE, OPTIONAL) and not plain(value):
            return "file"
    return None


def root_safe(path, lstat=None):
    """True when path (a realpath: no link in it) and every folder above it belong to root and only root can write
    them (or root's group: some systems have '/' at 0775): nobody else can change what it names, and the helper takes it as it is, without a copy (as the helper's
    root_safe). lstat: os.lstat, or the one of the computer this window looks after."""
    import os
    import stat
    lstat = lstat or os.lstat
    cur = path
    while True:
        try:
            st = lstat(cur)
        except OSError:
            return False
        if st.st_uid != 0 or st.st_mode & 0o002 or (st.st_mode & 0o020 and st.st_gid != 0) \
                or stat.S_ISLNK(st.st_mode):
            return False
        if cur == "/":
            return True
        cur = os.path.dirname(cur)


NOBODY = "nobody"  # Step.trust, when no key, click or touch in the window started it (presence.py)


def needed(step):
    """True when this root step goes through trust: what the helper takes only there, or a step written by hand
    (Expert)."""
    return bool(step.root) and (bool(getattr(step, "trust", False)) or kind(step.program, step.args) is not None)


def mode(step):
    """The helper's first argument for this root step: 'trust' or 'run'."""
    return "trust" if needed(step) else "run"


def note(step):
    """What the terminal says before a trust step: why the password is asked again."""
    return _("The administrator password is asked every time for this change, and never remembered: "
             "{why}.").format(why=_why(step))


def batch_note(step, n):
    """What the terminal says before n root steps that go to the helper together (runner.batch_end), one password
    for all of them: why it is asked (the first trust step among them)."""
    return ngettext("The administrator password is asked once for the next {n} command, and never remembered: "
                    "{why}.", "The administrator password is asked once for the next {n} commands, and never "
                    "remembered: {why}.", n).format(n=n, why=_why(step))


def _why(step):
    k = kind(step.program, step.args)
    why = {
        "key": _("it imports a signing key"),
        "snapshot": _("it puts files back as they were in a snapshot"),
        "repo": _("it adds a repository"),
        "service": _("it adds or changes a service, which brings repositories of its own"),
        "release": _("it moves the system to another release of the distribution"),
        "checks": _("it lowers the signature checks"),
        "file": _("it uses a file or an address, not only packages of your repositories"),
        "other": _("it is not one of the usual changes"),
    }.get(k)
    if why is None and getattr(step, "trust", False) == NOBODY:
        why = _("it was not confirmed with the keyboard or the mouse in this window")
    return why or _("you wrote it by hand in Expert")
