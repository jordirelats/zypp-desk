# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only queries to zypper and rpm, run as the normal user.

Everything here runs zypper with LC_ALL=C so the output can be parsed, and with --xmlout
whenever the command supports it. Nothing here changes the system: changes go through the
privileged helper (see runner.py and helper/zypp-desk-helper).

Every command and every file of the system goes through host.py: on the computer this window looks after, which
is this one or another one at home (--remote). A few helpers for the other modules are here too: reading many
files of the system in one go (repo_files, read_head, decoded, stat_many).
"""

import configparser
import errno
import fnmatch
import glob
import json
import os
import re
import subprocess
import threading
import xml.etree.ElementTree as ET
from types import SimpleNamespace

from . import host
from .i18n import _

ENV_C = dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE="C")

# zypper exit codes that are not errors (see "man zypper", EXIT CODES).
OK_CODES = {0, 100, 101, 102, 103, 106, 107}
EXIT_NO_MATCH = 104
EXIT_NO_REPOS = 6  # there is no repository at all


class NoRepositories(Exception):
    """There is no repository on (or none at all): zypper answers "no updates", and nobody can know."""


class ZypperError(Exception):
    pass


# At most this many zypper processes of the window at once. Each one loads every repository into memory
# (hundreds of MB): unticking 95 rows of Updates one after the other started about 190 of them and froze the
# whole computer. The others wait their turn in their thread.
ZYPPER_SLOTS = threading.BoundedSemaphore(2)


def unanswered(p):
    """True when a command for another computer got no answer at all: ssh could not reach it (exit code 255 and
    nothing on the standard output; rpm and zypper always print something when they run). Never for a command of
    this computer. Then "nothing installed" or "no packages" would be wrong, not empty."""
    return host.is_remote() and p.returncode == 255 and not p.stdout


def check_answered(p):
    """Raise host.Unreachable (an OSError) when the other computer did not answer the command (unanswered)."""
    if unanswered(p):
        err = p.stderr.decode("utf-8", "replace") if isinstance(p.stderr, bytes) else (p.stderr or "")
        raise host.Unreachable(errno.EHOSTUNREACH, (err.strip().splitlines() or ["ssh"])[-1])
    return p


def run_c(args, timeout=600, check=False):
    with ZYPPER_SLOTS:
        # errors="replace": zypper copies what a .repo file says, and somebody else's may have an accent in Latin-1
        p = host.run(["zypper", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", env=ENV_C,
                     timeout=timeout)
    if check and p.returncode not in OK_CODES:
        raise ZypperError((p.stderr or p.stdout).strip() or _("zypper exited with code {code}.").format(code=p.returncode))
    return p


def xml_of(text):
    """Parse zypper --xmlout output. Returns (root element, list of (type, text) messages)."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        # Some commands print plain text before or after the XML stream.
        m = re.search(r"<stream>.*</stream>", text, re.S)
        if not m:
            raise ZypperError(text.strip()[:2000] or _("zypper returned no output."))
        root = ET.fromstring(m.group(0))
    msgs = [(m.get("type", "info"), (m.text or "").strip()) for m in root.iter("message")]
    return root, msgs


def xml(args, allow=(EXIT_NO_MATCH,)):
    p = run_c(["--xmlout", "--non-interactive", "--no-refresh", *args])
    root, msgs = xml_of(p.stdout)
    if p.returncode not in OK_CODES and p.returncode not in allow:
        errs = [t for k, t in msgs if k == "error"] or [p.stderr.strip()]
        raise ZypperError("\n".join(e for e in errs if e) or _("zypper exited with code {code}.").format(code=p.returncode))
    return root, p.returncode


# ------------------------------------------------------------------ files of the system, many at once
# host.py reads one file (or asks about one) per call; on another computer each call is a few hundredths of a
# second, so what reads many files does it in one go with these.

REPOS_D = "/etc/zypp/repos.d"


def decoded(data, encoding="utf-8", errors="strict"):
    """The text of a file's bytes as open(path, encoding=…, errors=…).read() gives it (universal newlines). Raises
    UnicodeDecodeError as reading it does."""
    return data.decode(encoding, errors).replace("\r\n", "\n").replace("\r", "\n")


def repo_files(folder=REPOS_D):
    """The paths of the *.repo files of a folder of the system, sorted (hidden ones and folders too, as
    Path(folder).glob("*.repo") finds them); [] when the folder cannot be read."""
    folder = os.fspath(folder)
    try:
        names = host.listdir(folder)
    except OSError:
        return []
    return [os.path.join(folder, n) for n in names if fnmatch.fnmatchcase(n, "*.repo")]


def read_head(path, limit):
    """The first `limit` bytes of a file of the system (on another computer the whole file comes and is cut)."""
    if not host.is_remote():
        with open(path, "rb") as f:
            return f.read(limit)
    return host.read_bytes(path)[:limit]


def remote_python(code, data, timeout=120):
    """Run a few lines of Python that only read on the computer this window looks after (python3 -I -c: python3 is
    always there, the root helper is Python), with `data` as JSON on its standard input; returns what it writes
    as JSON. Raises OSError when it does not answer or the lines fail. For what host.py does one file per call
    and would take seconds file by file (stat_many, the rpm database of problemgroups)."""
    p = host.run(["python3", "-I", "-c", code], input=json.dumps(data), capture_output=True, text=True,
                 errors="replace", timeout=timeout)
    if p.returncode != 0:
        raise OSError(errno.EIO, (p.stderr.strip().splitlines() or [f"python3: exit code {p.returncode}"])[-1])
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise OSError(errno.EIO, "python3: no answer") from None


_STAT_MANY = r"""
import json, os, sys
paths, follow = json.load(sys.stdin)
out = {}
for p in paths:
    try:
        s = os.stat(p, follow_symlinks=follow)
        out[p] = [s.st_mode, s.st_size, s.st_mtime, s.st_mtime_ns]
    except (OSError, ValueError):
        out[p] = None
sys.stdout.write(json.dumps(out))
"""


def stat_many(paths, follow_symlinks=True):
    """{path: os.stat result (st_mode, st_size, st_mtime, st_mtime_ns), or None when it cannot be read} of these
    files of the system: here os.stat each; on another computer, all of them in one call. Raises OSError only
    when the other computer does not answer."""
    paths = [os.fspath(p) for p in paths]
    if not host.is_remote():
        out = {}
        for p in paths:
            try:
                out[p] = os.stat(p, follow_symlinks=follow_symlinks)
            except OSError:
                out[p] = None
        return out
    got = remote_python(_STAT_MANY, [paths, follow_symlinks]) if paths else {}
    return {p: (SimpleNamespace(st_mode=v[0], st_size=v[1], st_mtime=v[2], st_mtime_ns=v[3]) if v else None)
            for p, v in got.items()}


# ------------------------------------------------------------------ versions

def vercmp(a: str, b: str) -> int:
    """Compare two editions (version-release) the way rpm does."""
    def split(ed):
        epoch = "0"
        if ":" in ed:
            epoch, ed = ed.split(":", 1)
        v, _, r = ed.partition("-")
        return epoch, v, r or None
    try:
        import rpm
        return rpm.labelCompare(split(a), split(b))
    except ImportError:
        return _vercmp_fallback(a, b)


def _vercmp_fallback(a, b):
    def seg(s):
        return [int(x) if x.isdigit() else x for x in re.findall(r"\d+|[A-Za-z]+", s)]
    sa, sb = seg(a), seg(b)
    for x, y in zip(sa, sb):
        if x == y:
            continue
        if isinstance(x, int) and isinstance(y, int):
            return 1 if x > y else -1
        if isinstance(x, int):
            return 1
        if isinstance(y, int):
            return -1
        return 1 if x > y else -1
    return (len(sa) > len(sb)) - (len(sa) < len(sb))


# ------------------------------------------------------------------ search

KINDS = ("package", "pattern", "patch", "product", "srcpackage")
SPECIAL_LISTS = ("orphaned", "unneeded", "recommended", "suggested")


def search(term="", *, kind="package", status="all", repo=None, descriptions=False, provides=False,
           requires=False, recommends=False, files=False, exact=False, case=False, special=None):
    """Search like 'zypper search'. Returns a list of dicts, one per name, with every edition found."""
    opts = ["-t", kind]
    if status == "installed":
        opts.append("--installed-only")
    elif status == "not-installed":
        opts.append("--not-installed-only")
    if repo:
        opts += ["--repo", repo]
    if descriptions:
        opts.append("--search-descriptions")
    for flag, on in (("--provides", provides), ("--requires", requires), ("--recommends", recommends),
                     ("--file-list", files), ("--match-exact", exact), ("--case-sensitive", case)):
        if on:
            opts.append(flag)
    if special in SPECIAL_LISTS:
        return special_list(special, repo=repo)
    terms = ["--", term] if term else []  # a term starting with "-" is not an option

    root, code = xml(["search", *opts, *terms])
    if code == EXIT_NO_MATCH:
        return []
    found = {}
    for s in root.iter("solvable"):
        key = (s.get("name"), s.get("kind"))
        found[key] = dict(name=key[0], kind=key[1], summary=s.get("summary", ""), status=s.get("status", ""),
                          versions=[], installed=None)
    root, _ = xml(["search", "--details", *opts, *terms])
    for s in root.iter("solvable"):
        key = (s.get("name"), s.get("kind"))
        d = found.setdefault(key, dict(name=key[0], kind=key[1], summary="", status=s.get("status", ""),
                                       versions=[], installed=None))
        v = dict(edition=s.get("edition", ""), arch=s.get("arch", ""), repo=s.get("repository", ""),
                 status=s.get("status", ""))
        d["versions"].append(v)
        if v["status"] == "installed":
            d["installed"] = v
    if any(not d["installed"] for d in found.values()):  # a program from the web just removed: its file is not there
        from . import webkeep
        ours = webkeep.repo_names()
        found = {k: d for k, d in found.items()
                 if d["installed"] or not d["versions"] or not {v["repo"] for v in d["versions"]} <= ours}
    for d in found.values():
        d["best"] = best_version(d["versions"])
        # A newer edition somewhere is not enough (another vendor, a beta that conflicts…):
        # 'updatable' is set by the caller from 'zypper list-updates', which asks the solver.
        d["updatable"] = False
    return sorted(found.values(), key=lambda d: (d["name"], d["kind"]))


def special_list(which, repo=None, repos=True):
    """'zypper packages --orphaned/--unneeded/--recommended/--suggested' (plain table, no XML). repos: False, only from
    what is installed (faster; for --unneeded)."""
    p = run_c(["--no-refresh", *([] if repos else ["--disable-repositories"]), "packages", "--" + which, *(["--repo", repo] if repo else [])])
    found = {}
    for line in p.stdout.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) < 5 or cols[0] in ("S", "") and cols[2] in ("Name", ""):
            continue
        if cols[0] and set(cols[0]) <= {"-", "+"}:  # (the first column of one you do not have is empty)
            continue
        st, rep, name, ed, arch = cols[:5]
        if st.startswith("i") and which in ("recommended", "suggested"):
            continue  # these two lists are of what you could add
        d = found.setdefault(name, dict(name=name, kind="package", summary="", status="", versions=[],
                                        installed=None))
        v = dict(edition=ed, arch=arch, repo=rep, status="installed" if st.startswith("i") else "not-installed")
        d["versions"].append(v)
        if v["status"] == "installed":
            d["installed"] = v
            d["status"] = "installed"
        elif not d["status"]:
            d["status"] = "not-installed"
    for d in found.values():
        d["best"] = best_version(d["versions"])
        d["updatable"] = False
    return sorted(found.values(), key=lambda d: d["name"])


def best_version(versions):
    best = None
    for v in versions:
        if v["repo"] in ("@System", "(System Packages)"):
            continue
        if best is None or vercmp(v["edition"], best["edition"]) > 0:
            best = v
    return best


# ------------------------------------------------------------------ package information

DEP_SECTIONS = ("Provides", "Requires", "Recommends", "Suggests", "Conflicts", "Obsoletes", "Supplements")


def info(name, kind="package"):
    """Parse 'zypper info' (plain text even with --xmlout)."""
    p = run_c(["--no-refresh", "info", "-t", kind, name])
    return _parse_info(p.stdout)


def info_deps(name, kind="package"):
    p = run_c(["--no-refresh", "info", "-t", kind, "--provides", "--requires", "--recommends", "--suggests",
               "--conflicts", "--obsoletes", "--supplements", name])
    return _parse_info(p.stdout)


def _parse_info(text):
    d, deps, key = {}, {}, None
    started = False
    for line in text.splitlines():
        if line.startswith("Information for"):
            if started:
                break  # only the first block (there may be one per kind)
            started = True
            continue
        if not started or set(line) <= {"-"}:
            continue
        m = re.match(r"^(\S[^:]*?)\s*:\s?(.*)$", line)
        if m and not line.startswith(" "):
            key, val = m.group(1).strip(), m.group(2).strip()
            if key in DEP_SECTIONS:
                deps[key] = []
            else:
                d[key] = val
            continue
        if line.startswith(" ") and key:
            if key in deps:
                deps[key].append(line.strip())
            else:
                d[key] = (d.get(key, "") + "\n" + line.strip()).strip("\n")
    d["deps"] = deps
    return d


def rpm_query(args):
    # a package's text may not be UTF-8 (some packages use Latin-1): never fail on it
    p = host.run(["rpm", *args], capture_output=True, text=True, errors="replace", env=ENV_C)
    return p.stdout if p.returncode == 0 else ""


def needed_by(names, limit=None):
    """{name: [installed packages that need it]} for these installed packages: what requires something one of them
    provides (a library's soname, its name...). "Orphaned" only means that no repository has a package any more:
    something installed may still need it (an older library that a package not updated yet still uses), and
    'zypper remove' would take that away too, without asking.

    The other packages of the list count too: removing this one alone would take them away with it. Every package
    of the list is looked at (limit: at most that many, the first ones), the provides a few hundred at a time and
    one rpm query per package for what needs it. Read-only."""
    names = [n for n in names if n and not n.startswith("-")]
    if limit:
        names = names[:limit]
    if not names:
        return {}
    provides = {}
    for i in range(0, len(names), 200):  # a long list in a few rpm calls, not one huge command line
        chunk = names[i:i + 200]
        try:
            p = host.run(["rpm", "-q", "--qf", "[%{=NAME}\t%{PROVIDENAME}\n]", "--", *chunk],
                         capture_output=True, text=True, errors="replace", env=ENV_C, timeout=120)
        except (OSError, subprocess.SubprocessError):
            continue
        for line in p.stdout.splitlines():
            name, _sep, cap = line.partition("\t")
            if cap and not cap.startswith("config("):  # config(x) is only required by x itself
                provides.setdefault(name, set()).add(cap)
    out = {}
    for name, caps in provides.items():
        try:
            q = host.run(["rpm", "-q", "--whatrequires", "--qf", "%{NAME}\n", "--", *sorted(caps)],
                         capture_output=True, text=True, errors="replace", env=ENV_C, timeout=120)
        except (OSError, subprocess.SubprocessError):
            continue
        # "no package requires X" lines have spaces; package names do not
        who = {ln.strip() for ln in q.stdout.splitlines() if ln.strip() and " " not in ln.strip()}
        who.discard(name)  # what a package needs of itself does not keep it
        if who:
            out[name] = sorted(who)
    return out


def installed_among(names):
    """The names, among these package names, of the packages that are installed (one rpm call)."""
    names = [n for n in names if n and not n.startswith("-")]
    if not names:
        return set()
    try:
        p = host.run(["rpm", "-q", "--qf", "%{NAME}\n", "--", *names], capture_output=True, text=True,
                     errors="replace", env=ENV_C, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return set(names)  # it cannot be told: as if they were all there
    if unanswered(p):
        return set(names)  # the other computer does not answer: the same
    # an installed package prints its name; one that is not prints "package X is not installed"
    return {line.strip() for line in p.stdout.splitlines()} & set(names)


def installed_versions(names):
    """{name: {"epoch:version-release", ...}} of these package names that are installed: every version (the kernel
    has several at once). One rpm call; None when rpm cannot be asked."""
    names = [n for n in names if n and not n.startswith("-")]
    if not names:
        return {}
    try:
        p = host.run(["rpm", "-q", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\n", "--", *names],
                     capture_output=True, text=True, errors="replace", env=ENV_C, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    if unanswered(p):
        return None  # the other computer does not answer: rpm cannot be asked
    want, out = set(names), {}
    for line in p.stdout.splitlines():  # "package X is not installed" has no tab
        name, sep, evr = line.strip().partition("\t")
        if sep and name in want:
            out.setdefault(name, set()).add(evr)
    return out


def files_of(name):
    return rpm_query(["-ql", name])


def changelog_of(name, max_lines=400):
    return "\n".join(rpm_query(["-q", "--changelog", name]).splitlines()[:max_lines])


def signature_of(name):
    """The signature line rpm stores for an installed package ('(none)' when unsigned)."""
    for line in rpm_query(["-qi", name]).splitlines():
        if line.startswith("Signature"):
            return line.split(":", 1)[1].strip()
    return ""


# ------------------------------------------------------------------ repositories, services, locks, locales

def repos():
    root, _ = xml(["repos"], allow=(EXIT_NO_MATCH, EXIT_NO_REPOS))
    out = []
    for r in root.iter("repo"):
        d = dict(alias=r.get("alias"), name=r.get("name") or r.get("alias"), type=r.get("type", ""),
                 priority=int(r.get("priority", 99)), enabled=r.get("enabled") == "1",
                 autorefresh=r.get("autorefresh") == "1", gpgcheck=r.get("gpgcheck") == "1",
                 repo_gpgcheck=r.get("repo_gpgcheck") == "1", pkg_gpgcheck=r.get("pkg_gpgcheck") == "1",
                 url=r.findtext("url") or "", keeppackages=False, service="")
        out.append(d)
    _add_repo_file_fields(out)
    return out


def _add_repo_file_fields(repo_list):
    """keeppackages and the owning service are only in the .repo files (readable by everyone)."""
    # The file name does not have to match the alias (vendor.repo can hold [VendorApp]): read every file
    # and find each repository by its section name.
    sections = {}
    files = repo_files()
    try:
        texts = host.read_many(files)  # all of them in one go (on another computer, one call)
    except OSError:
        texts = {}
    for f in files:
        if texts.get(f) is None:
            continue  # cannot be read: ConfigParser.read() leaves such a file out too
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read_string(decoded(texts[f], errors="replace"), source=f)
        except (configparser.Error, OSError):
            continue
        for name in cp.sections():
            sections.setdefault(name, cp[name])
    for d in repo_list:
        sec = sections.get(d["alias"])
        if sec is not None:
            d["keeppackages"] = sec.get("keeppackages", "0").strip() == "1"
            d["service"] = sec.get("service", "")


def services():
    root, _ = xml(["services"])
    return [dict(alias=s.get("alias"), name=s.get("name") or s.get("alias"), enabled=s.get("enabled") == "1",
                 autorefresh=s.get("autorefresh") == "1", url=s.get("url", ""), type=s.get("type", ""),
                 repos=[r.get("alias") for r in s.iter("repo")])
            for s in root.iter("service")]


def lock_range(rng):
    """'< 2.0', '= 1.0-1', '>= 1:3' from a <range flag="<" epoch="0" version="2.0" release=""/> of 'zypper locks'
    ('' when the lock has none)."""
    if rng is None or not rng.get("flag") or not rng.get("version"):
        return ""
    edition = rng.get("version")
    if rng.get("release"):
        edition += "-" + rng.get("release")
    if rng.get("epoch") not in (None, "", "0"):
        edition = rng.get("epoch") + ":" + edition
    return rng.get("flag") + " " + edition


def locks():
    """The locks of /etc/zypp/locks. 'name' is the name (or the pattern, like vlc-*) alone; 'spec' is what
    'zypper removelock' needs to find the lock again: the name with its version range ('tool < 2.0'). A lock
    limited to a repository ('repo') or of another kind ('type') is only found with -r / -t as well."""
    root, _ = xml(["locks"])
    out = []
    for lk in root.iter("lock"):
        name = lk.findtext("name") or ""
        rng = lock_range(lk.find("range"))
        out.append(dict(number=lk.get("number", ""), name=name, range=rng, spec=f"{name} {rng}" if rng else name,
                        type=lk.findtext("type") or "package", repo=lk.findtext("repo") or ""))
    return out


def no_lock_removed(output, lang=None):
    """True if zypper's output of 'removelock' says that it removed nothing (it still ends with exit code 0):
    the lock was not written exactly that way (a version range, a repository, another kind)."""
    texts = {"No lock has been removed."}
    if lang:
        import gettext
        code = lang.split(".")[0]
        tr = gettext.translation("zypper", languages=[code, code.split("_")[0]], fallback=True)
        texts.add(tr.gettext("No lock has been removed."))
    return any(t in (output or "") for t in texts)


def locale_requested(text):
    """The third column of 'zypper locales': "Requested" (older zypper: "Yes") for a language that was asked for;
    "Fallback" for one that only comes with it (ca with ca_ES), and nothing or "No" for the others."""
    t = (text or "").strip().lower()
    return t == "requested" or t.startswith("y")


def locales():
    """'zypper locales' has no XML output: parse its table."""
    p = run_c(["--no-refresh", "locales"])
    out = []
    for line in p.stdout.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) >= 3 and cols[0] and cols[0] != "Code" and not set(cols[0]) <= {"-", "+"}:
            out.append(dict(code=cols[0], name=cols[1], requested=locale_requested(cols[2])))
    return out


def products():
    root, _ = xml(["products", "--installed-only"])
    return [dict(name=p.get("name"), version=p.get("version"), summary=p.get("summary", ""),
                 isbase=p.get("isbase") == "true") for p in root.iter("product")]


def patterns(installed_only=False):
    root, _ = xml(["patterns", *(["--installed-only"] if installed_only else [])])
    return [dict(name=p.get("name"), summary=p.get("summary", ""), installed=p.get("installed") == "true",
                 repo=p.get("repo", ""), visible=p.get("uservisible") == "true") for p in root.iter("pattern")]


def repo_names():
    """{alias: (name, address)} of the repositories, from the .repo files (readable by everyone, no zypper): what a
    repository shows by (its name, home:someone), where zypper's lists give its alias
    (https-download.opensuse.org-38a94aa2). A name with a variable in it ($releasever) is left out (the alias says
    more)."""
    out = {}
    files = repo_files()
    try:
        texts = host.read_many(files)
    except OSError:
        return out
    for f in files:
        if texts.get(f) is None:
            continue
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read_string(decoded(texts[f], errors="replace"), source=f)
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue
        for alias in cp.sections():
            name = cp[alias].get("name", "").strip()
            url = cp[alias].get("baseurl", "").strip().split("\n")[0].strip()
            out.setdefault(alias, (name if name and "$" not in name else alias, url))
    return out


def list_updates():
    """The updates waiting (zypper list-updates): repo is the alias of the repository; repo_name and repo_url what
    its .repo file says of it."""
    root, code = xml(["list-updates"], allow=(EXIT_NO_MATCH, EXIT_NO_REPOS))
    if root.find(".//update") is None and (code == EXIT_NO_REPOS or not any(r["enabled"] for r in repos())):
        raise NoRepositories(_("no repository is enabled, so there is no way to know whether there are updates (Sources)"))
    out = [dict(name=u.get("name"), edition=u.get("edition"), old=u.get("edition-old", ""),
                arch=u.get("arch"), repo=(u.find("source").get("alias") if u.find("source") is not None else ""))
           for u in root.iter("update")]
    names = repo_names() if out else {}
    for u in out:
        u["repo_name"], u["repo_url"] = names.get(u["repo"]) or (u["repo"], "")
    return out


# ------------------------------------------------------------------ system status

def system_info():
    base = next((p for p in products() if p["isbase"]), None)
    arch = run_c(["system-architecture"]).stdout.strip()
    nr = run_c(["needs-rebooting"]).returncode
    rs = repos()
    return dict(product=(f"{base['summary']} {base['version']}" if base else ""), arch=arch,
                needs_reboot=(nr == 102), repos_enabled=sum(r["enabled"] for r in rs), repos_total=len(rs),
                locks=len(locks()), zypp_lock=zypp_lock())


def _lock_holders():
    return {"packagekitd": _("PackageKit (Discover)"), "zypper": _("zypper in a terminal"), "myrlyn": "Myrlyn",
            "y2start": "YaST", "y2base": "YaST", "yast2": "YaST", "yast": "YaST"}


def _cmd_names(pid):
    """The program names of a process, from its command line (readable for every process; 'comm' is not
    useful: libzypp names its thread 'Zypp-main' in zypper, PackageKit and Myrlyn alike)."""
    try:
        args = host.read_bytes(f"/proc/{pid}/cmdline").split(b"\0")
    except OSError:
        return []
    names = [os.path.basename(a.decode(errors="replace")) for a in args[:3] if a and not a.startswith(b"-")]
    # an interpreter (python3 script, ruby y2start…): the script tells more than the interpreter
    if len(names) > 1 and re.match(r"(python|ruby|perl|bash|sh)[\d.]*$", names[0]):
        names = names[1:] + names[:1]
    return names


def _cmd_args(pid):
    try:
        return [a.decode(errors="replace") for a in host.read_bytes(f"/proc/{pid}/cmdline").split(b"\0") if a]
    except OSError:
        return []


def _parent(pid):
    try:
        for line in host.read_text(f"/proc/{pid}/status").splitlines():
            if line.startswith("PPid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return 0


REFRESH_UNIT = "zypp-desk-refresh.service"


def _in_refresh_timer(pid):
    """True if the process runs inside Zypp Desk's own refresh service (its cgroup, readable by everyone)."""
    try:
        text = host.read_text(f"/proc/{pid}/cgroup", errors="replace")
    except OSError:
        return False
    return any(line.rstrip().endswith("/" + REFRESH_UNIT) for line in text.splitlines())


def zypp_lock():
    """Which program holds the zypp lock, if any (another zypper, PackageKit…), in words for people."""
    try:
        pid = host.read_text("/run/zypp.pid").strip()
    except OSError:  # no lock (or the other computer does not answer)
        return None
    if not pid.isdigit() or not host.exists(f"/proc/{pid}"):
        return None
    # zypper started by this window (helper → pkexec → us) is not "another program". On another computer no
    # process is this window (a number there may only look like ours); while this window runs something there, it
    # does not ask (MainWindow.update_status)
    p = int(pid)
    for _i in range(0 if host.is_remote() else 4):
        p = _parent(p)
        if p == os.getpid():
            return _("Zypp Desk itself")
        if p <= 1:
            break
    names = _cmd_names(pid)
    if _in_refresh_timer(pid):  # zypp-desk-refresh.timer: a few minutes every six hours
        if "--download-only" in _cmd_args(pid):
            return _("Zypp Desk's timer, downloading the updates ahead")
        return _("Zypp Desk's timer, refreshing the repositories")
    holders = _lock_holders()
    for n in names:
        if n in holders:
            return holders[n]
    return names[0] if names else pid


ZYPP_RAW_CACHE = "/var/cache/zypp/raw"


def enabled_repos(repos_d=REPOS_D):
    """{name or alias: alias} of the enabled repositories of this computer, from the .repo files: at once, without
    zypper."""
    out = {}
    for path in glob.glob(os.path.join(repos_d, "*.repo")):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            cp.read(path, encoding="utf-8")
        except (configparser.Error, OSError, UnicodeDecodeError):
            continue
        for alias in cp.sections():
            if cp[alias].get("enabled", "1").strip().lower() in ("1", "yes", "true", "on"):
                out[alias] = alias
                out[cp[alias].get("name", alias).strip() or alias] = alias
    return out


def repos_refreshed_at(raw=ZYPP_RAW_CACHE):
    """When the repositories were last refreshed (a Unix time), or None if it cannot be told."""
    times = repo_refresh_times(raw)
    return max(times.values()) if times else None


def repo_refresh_times(raw=ZYPP_RAW_CACHE):
    """{folder in the raw cache: when that repository was last refreshed (a Unix time)}, or None if it cannot be told.

    Every 'zypper refresh' touches each repository's index in the raw cache, even when nothing changed
    (repodata/repomd.xml, or 'cookie' for a plain folder or 'content' for the old SUSE format), and these files
    are readable by everyone. The newest one is the last refresh (one that failed for a repository leaves it
    old). The solv folder is no good for this: it changes only when a repository has something new."""
    times = {}
    try:
        entries = host.entries(raw)
    except OSError:
        return None
    paths = {os.path.join(e.path, rel): e.name for e in entries if e.is_dir and not e.is_symlink  # not following links
             for rel in ("repodata/repomd.xml", "cookie", "content")}
    try:
        stats = stat_many(list(paths))  # on another computer, one call for all of them
    except OSError:
        return None
    for path, name in paths.items():
        st = stats.get(path)
        if st is not None:
            times[name] = max(st.st_mtime, times.get(name, 0))
    return times


def processes_using_deleted_files():
    """'zypper ps -s' as the normal user (it can only see this user's processes)."""
    p = run_c(["ps", "-s"])
    procs = []
    for line in p.stdout.splitlines():
        cols = [c.strip() for c in line.split("|")]
        if len(cols) >= 5 and cols[0].isdigit():
            procs.append(dict(pid=cols[0], user=cols[3], command=cols[4], service=cols[5] if len(cols) > 5 else ""))
    core = "No core libraries or services have been updated" not in p.stdout
    # as the user zypper sees only the user's own programs, and says so: "Not running as root… might be incomplete"
    return dict(processes=procs, core_updated=core, text=p.stdout, partial="ot running as root" in p.stdout + (p.stderr or ""))


# ------------------------------------------------------------------ retracted packages (Packages › Lists)

def table_rows(text):
    """The rows of one of zypper's plain tables (LC_ALL=C: the columns are split by '|'), each a list of its
    columns, stripped; without the heading row and the rule under it."""
    rows = []
    heading = False
    for line in (text or "").splitlines():
        if "|" not in line:
            continue
        cols = [c.strip() for c in line.split("|")]
        if set(line.strip()) <= {"-", "+", "|", " "}:
            continue
        if not heading:
            heading = True  # the first row with columns is the heading (S | Name | …)
            continue
        rows.append(cols)
    return rows


def search_exact(names, kind="package"):
    """search() for these exact names, all of them in one go (a few hundred per zypper call): the same dicts."""
    names = [n for n in dict.fromkeys(names) if n and not n.startswith("-")]
    found = {}
    for i in range(0, len(names), 200):
        chunk = names[i:i + 200]
        root, code = xml(["search", "-t", kind, "--match-exact", "--", *chunk])
        if code == EXIT_NO_MATCH:
            continue
        for s in root.iter("solvable"):
            key = (s.get("name"), s.get("kind"))
            found[key] = dict(name=key[0], kind=key[1], summary=s.get("summary", ""), status=s.get("status", ""),
                              versions=[], installed=None)
        root, _code = xml(["search", "-t", kind, "--match-exact", "--details", "--", *chunk])
        for s in root.iter("solvable"):
            key = (s.get("name"), s.get("kind"))
            d = found.setdefault(key, dict(name=key[0], kind=key[1], summary="", status=s.get("status", ""),
                                           versions=[], installed=None))
            v = dict(edition=s.get("edition", ""), arch=s.get("arch", ""), repo=s.get("repository", ""),
                     status=s.get("status", ""))
            d["versions"].append(v)
            if v["status"] == "installed":
                d["installed"] = v
    for d in found.values():
        d["best"] = best_version(d["versions"])
        d["updatable"] = False
    return sorted(found.values(), key=lambda d: (d["name"], d["kind"]))


def retracted(repo=None):
    """The installed packages whose vendor retracted the version you have (an update that turned out to be bad:
    zypper then never picks it by itself). zypper marks them with an R as the second character of the status column
    of 'zypper search' ("man zypper", search); its XML output does not say it, so the plain table is read. The same
    dicts as search(), each with "retracted": the editions of it that are retracted. A locked one shows an l there
    instead (zypper gives the lock first), so it is not found. On Tumbleweed this list is almost always empty."""
    p = run_c(["--no-refresh", "search", "--installed-only", "--details", "-t", "package",
               *(["--repo", repo] if repo else [])])
    if p.returncode == EXIT_NO_MATCH:
        return []
    if p.returncode not in OK_CODES:
        raise ZypperError((p.stderr or p.stdout).strip()[-2000:] or
                          _("zypper exited with code {code}.").format(code=p.returncode))
    editions = {}
    for cols in table_rows(p.stdout):
        if len(cols) < 6:
            continue
        status, name, kind, edition = cols[:4]
        if "R" in status and kind == "package" and name:
            editions.setdefault(name, set()).add(edition)
    if not editions:
        return []
    out = [d for d in search_exact(sorted(editions)) if d["name"] in editions]
    for d in out:
        d["retracted"] = sorted(editions[d["name"]])
    return out


# ------------------------------------------------------------------ downloading a package (the package card)
# 'zypper download' runs as the normal user: it needs no password and installs nothing. It writes into a private
# folder of this user (--pkg-cache-dir), and the files are then moved to the folder the user chose.

NO_REPO_NAMES = ("(System Packages)", "@System", "")
_SOURCE_RE = re.compile(r"^(?P<name>.+)-(?P<version>[^-]+)-(?P<release>[^-]+)\.(?:no)?src(?:\.rpm)?$")


def without_epoch(edition):
    """'1:2.3-4' → '2.3-4' (zypper writes the epoch only when it is not 0; rpm's file names never have it)."""
    head, sep, rest = (edition or "").partition(":")
    return rest if sep and head.isdigit() else (edition or "")


def binary_target(name, info_dict):
    """What 'zypper download' should fetch for the package card: the version zypper info describes (the one the
    card shows, from the repository it comes from), as 'name.arch=version'. None when no enabled repository has it
    (zypper info then says @System)."""
    info_dict = info_dict or {}
    version = (info_dict.get("Version") or "").strip()
    repo = (info_dict.get("Repository") or "").strip()
    if not version or repo in NO_REPO_NAMES:
        return None
    arch = (info_dict.get("Arch") or "").strip()
    return f"{name}.{arch}={version}" if arch and arch not in ("src", "nosrc") else f"{name}={version}"


def source_package(info_dict):
    """(name, 'version-release') of the source package that zypper info names ('Source package : aha-0.5.1-1.23.src'),
    or None when it does not say."""
    text = ((info_dict or {}).get("Source package") or "").strip()
    m = _SOURCE_RE.match(text)
    if not m:
        return None
    return m.group("name"), f"{m.group('version')}-{m.group('release')}"


def source_editions(name):
    """[dict(edition, repo)] of the source packages with exactly this name in the enabled repositories, the newest
    first. Empty when none has it (usually: the repository with the sources, like repo-source, is disabled)."""
    from functools import cmp_to_key
    root, code = xml(["search", "-t", "srcpackage", "--details", "--match-exact", "--", name])
    if code == EXIT_NO_MATCH:
        return []
    out = [dict(edition=s.get("edition", ""), repo=s.get("repository", "")) for s in root.iter("solvable")
           if s.get("name") == name and s.get("kind") == "srcpackage" and s.get("edition")]
    return sorted(out, key=cmp_to_key(lambda a, b: vercmp(a["edition"], b["edition"])), reverse=True)


def disabled_repos_like(*words):
    """The names of the disabled repositories that look like one of these kinds ('debug', 'source'): the word in
    their alias or name, or as a folder of their address (…/debug/…, …/source/…). [] when they cannot be read."""
    try:
        rs = repos()
    except (ZypperError, OSError, ET.ParseError):
        return []
    out = []
    for r in rs:
        if r["enabled"]:
            continue
        text = f"{r['alias']} {r['name']}".lower()
        url = (r.get("url") or "").lower()
        if any(w in text or f"/{w}/" in url for w in words):
            out.append(r["name"])
    return out


def package_download_dir():
    """This user's private folder for the downloads of 'zypper download' (mode 0700); what an earlier run left
    there (a closed window) more than a day ago is removed."""
    import shutil
    import time
    base = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache"),
                        "zypp-desk", "package-downloads")
    os.makedirs(base, mode=0o700, exist_ok=True)
    now = time.time()
    try:
        old = [e for e in os.scandir(base) if e.name.startswith("download-") and e.is_dir(follow_symlinks=False)
               and now - e.stat(follow_symlinks=False).st_mtime > 86400]
    except OSError:
        old = []
    for e in old:
        shutil.rmtree(e.path, ignore_errors=True)
    return base


def _free_name(folder, name):
    """A name for `name` in `folder` that is not taken: 'x.rpm', then 'x (2).rpm', 'x (3).rpm'…"""
    stem, ext = (name[:-len(".src.rpm")], ".src.rpm") if name.endswith(".src.rpm") else os.path.splitext(name)
    candidate, i = name, 2
    while os.path.lexists(os.path.join(folder, candidate)):
        candidate = f"{stem} ({i}){ext}"
        i += 1
    return os.path.join(folder, candidate)


def download(targets, folder, timeout=3600):
    """Download packages without installing anything: 'zypper download' as this user (no password), into a
    private folder of this user (--pkg-cache-dir, see package_download_dir), and then moved into `folder`. targets:
    what zypper download takes ('aha.x86_64=0.5.1-1.23', 'srcpackage:aha=0.5.1-1.23'). Returns the paths of the
    files in `folder`; a file that is already there with the same content stays as it is, one with another content
    is never overwritten (the new one gets ' (2)'). Raises ZypperError with zypper's own words when nothing came.

    Only for this computer: in a window that looks after another one, zypper would download there (the window
    does not offer it)."""
    import filecmp
    import shutil
    import tempfile
    if host.is_remote():
        raise ZypperError(_("Downloading a package is only possible in a window that looks after this computer."))
    targets = [t for t in targets if t and not t.startswith("-")]
    if not targets:
        return []
    if not os.path.isdir(folder):
        raise ZypperError(_("The folder {folder} does not exist.").format(folder=folder))
    tmp = tempfile.mkdtemp(prefix="download-", dir=package_download_dir())
    try:
        with ZYPPER_SLOTS:
            p = host.run(["zypper", "--xmlout", "--non-interactive", "--no-refresh", "--pkg-cache-dir", tmp,
                          "download", "--", *targets], capture_output=True, text=True, errors="replace", env=ENV_C,
                         timeout=timeout)
        try:
            root, msgs = xml_of(p.stdout)
        except (ZypperError, ET.ParseError):
            root, msgs = None, []
        inside = os.path.realpath(tmp) + os.sep
        files = []
        if root is not None:
            for res in root.iter("download-result"):
                for el in res.iter():
                    path = el.get("path") if el.tag in ("localfile", "localpath") else None
                    if path and os.path.realpath(path).startswith(inside) and os.path.isfile(path):
                        files.append(os.path.realpath(path))
        if not files:
            errs = [t for k, t in msgs if k == "error" and t]
            raise ZypperError("\n".join(errs) or (p.stderr or "").strip()[-2000:] or
                              _("zypper exited with code {code}.").format(code=p.returncode))
        out = []
        for src in dict.fromkeys(files):
            dest = os.path.join(folder, os.path.basename(src))
            if os.path.isfile(dest) and not os.path.islink(dest) and filecmp.cmp(src, dest, shallow=False):
                out.append(dest)  # already there, the same file
                continue
            if os.path.lexists(dest):
                dest = _free_name(folder, os.path.basename(src))
            shutil.move(src, dest)
            out.append(dest)
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
