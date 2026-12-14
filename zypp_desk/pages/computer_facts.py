# SPDX-License-Identifier: GPL-3.0-or-later
"""What the Computer page shows, read as the user: nothing changes, nothing runs as root, and no widgets here (each
function is meant for a thread). Everything is read on the computer the window looks after (host.py).

quick() is what is cheap and shows at once: the disks (statvfs), zypper's package cache (its folder is readable by
everyone; two rpm queries tell which of its files are installed), the kernels (one rpm query and zypp.conf), the snapshots (a few files), the locks (/etc/zypp/locks and one
rpm query), the languages (/var/lib/zypp/RequestedLocales) and the parts of the computer with their drivers (one
lspci). restart() is one 'zypper needs-rebooting'. slow() is the health check of Maintenance (health.py) and the
firmware plan it reads anyway; extra() what is no longer needed (unneeded.py: one zypper, then libsolv) and fwupd's
list. Each part fails on its own: a part that cannot be read is None, and its error is in errors.
"""

import re
import subprocess

from .. import backend, diskspace, distro, drivers, host, langcheck, snapper
from .system import kernel_plan

LOCKS_FILE = "/etc/zypp/locks"
# drivers that are not part of the kernel (lspci's "Kernel driver in use")
PROPRIETARY = ("nvidia", "wl")
# the parts worth a line on the card, in this order
KINDS = ("graphics", "wifi", "network", "bluetooth", "sound", "camera", "reader")


# ------------------------------------------------------------------ disks
def _disk(kind, fs):
    total = fs.get("total") or 0
    used = fs.get("used") or 0
    return dict(kind=kind, path=fs.get("mount") or fs.get("path") or "/", fstype=fs.get("fstype") or "", total=total,
                free=fs.get("free") or 0, used=used, pct=round(100 * used / total) if total else 0)


def disks(home=None):
    """[dict(kind, path, fstype, total, free, used, pct)]: the system disk ('root', /) and, when the home folder is on
    a filesystem of its own, that one ('home'). pct as 'df' and the status line count it: used of the whole size."""
    root = diskspace.fs_info("/")
    out = [_disk("root", root)] if root else []
    if home is None:
        home = host.info().get("home") or "/home"
    h = diskspace.fs_info(home)
    # a Btrfs subvolume mounted on /home takes its room from the same place as /: one line says it all
    if h and root and h["mount"] != root["mount"] and not diskspace.same_fs(root, h):
        out.append(_disk("home", h))
    return out


# ------------------------------------------------------------------ zypper's package cache
def split_nvra(stem):
    """'ghc-xml-1.3.14-14.1.x86_64' → ('ghc-xml', '1.3.14-14.1'): a cached package's file name without '.rpm'."""
    base = stem.rsplit(".", 1)[0]
    parts = base.rsplit("-", 2)
    if len(parts) != 3:
        return base, ""
    return parts[0], f"{parts[1]}-{parts[2]}"


def _rpm_lines(args, items, chunk=400):
    """rpm -q ARGS -- items, 400 at a time: the lines of its output, or None when rpm cannot say."""
    items = sorted({n for n in items if n and not n.startswith("-")})
    out = []
    for i in range(0, len(items), chunk):
        try:
            p = host.run(["rpm", "-q", *args, "--", *items[i:i + chunk]], capture_output=True, text=True,
                         errors="replace", env=backend.ENV_C, timeout=60, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            return None
        if backend.unanswered(p):
            return None
        out += p.stdout.splitlines()
    return out


def sort_cache(files, nvras, versions):
    """The bytes of the cached files: dict(installed, ahead, older, absent). nvras: the 'name-version-release.arch'
    that are installed; versions: {name: [installed 'version-release']}. ahead: a newer version than the installed
    one (what an update downloaded ahead); older: a version older than the installed one (left from an earlier
    download); absent: a package that is not installed (left over, or new in the next update: it cannot be told)."""
    out = dict(installed=0, ahead=0, older=0, absent=0)
    for name, size in files:
        if not name.endswith(".rpm"):
            continue
        stem = name[:-4]
        if stem in nvras:
            out["installed"] += size
            continue
        pkg, vr = split_nvra(stem)
        have = versions.get(pkg) or []
        if not have:
            out["absent"] += size
        elif vr and all(backend.vercmp(vr, h) < 0 for h in have):
            out["older"] += size
        else:
            out["ahead"] += size
    return out


def cache(root=diskspace.PKG_CACHE):
    """dict(bytes, files, installed, ahead, older, absent, readable): what zypper's package cache holds, and how much
    of it is of packages installed now, of newer versions downloaded ahead for an update, of versions older than the
    installed ones, or of packages that are not installed (sort_cache; None when rpm cannot say). Two rpm queries for
    all the files."""
    files, readable = diskspace._walk_sizes(root)
    out = dict(bytes=sum(size for _name, size in files), files=len(files), installed=None, ahead=None, older=None,
               absent=None, readable=readable)
    stems = {name[:-4] for name, _size in files if name.endswith(".rpm")}
    if not stems:
        out.update(installed=0, ahead=0, older=0, absent=0)
        return out
    lines = _rpm_lines(["--qf", "%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}\n"], stems)
    if lines is None:
        return out
    # an installed one prints itself; one that is not prints "package X is not installed"
    nvras = {ln.strip() for ln in lines if ln.strip() and " " not in ln.strip()}
    names = {split_nvra(st)[0] for st in stems if st not in nvras}
    versions = {}
    if names:
        lines = _rpm_lines(["--qf", "%{NAME}\t%{VERSION}-%{RELEASE}\n"], names) or []
        for ln in lines:
            n, sep, vr = ln.partition("\t")
            if sep:
                versions.setdefault(n, []).append(vr.strip())
    out.update(sort_cache(files, nvras, versions))
    return out


# ------------------------------------------------------------------ kernels
def kernels():
    """dict(plan, release): system.kernel_plan() (None when it cannot be told: no kernel-default) and the release
    of the kernel that runs ('7.3.8-1-default')."""
    try:
        release = host.info()["release"]
    except (OSError, KeyError):
        release = ""
    return dict(plan=kernel_plan(), release=release)


def newer_kernel(k):
    """The newest installed kernel when it is not the one that runs (it starts after a restart), else ''."""
    plan = (k or {}).get("plan")
    if not plan or not plan.get("installed") or not plan.get("running"):
        return ""
    newest = plan["installed"][-1]
    return newest if backend.vercmp(newest, plan["running"]) > 0 else ""


def restart():
    """True when zypper says that a restart is needed (exit code 102), False when not, None when it cannot say."""
    code = backend.run_c(["needs-rebooting"]).returncode
    return True if code == 102 else False if code == 0 else None


# ------------------------------------------------------------------ snapshots
def snapshots():
    """dict(fstype, in_use, installed, root_config): / and snapper. in_use: snapper takes a snapshot of / before each
    change (diskspace.snapshots_in_use)."""
    root = diskspace.fs_info("/")
    return dict(fstype=(root or {}).get("fstype") or "", in_use=diskspace.snapshots_in_use(root),
                installed=snapper.snapper_installed(), root_config=snapper.has_root_config())


# ------------------------------------------------------------------ locks
def is_pattern(name):
    return any(c in name for c in "*?[")


def parse_locks(text):
    """The locks of /etc/zypp/locks as libzypp writes them (one block each, 'key: value' lines): dict(name, comment,
    type, repo, version). Readable by everyone, and it keeps the comment that 'zypper locks' does not show."""
    out = []
    for block in re.split(r"\n\s*\n", text or ""):
        f = {}
        for line in block.splitlines():
            if line.lstrip().startswith("#"):
                continue
            k, sep, v = line.partition(":")
            if sep:
                f.setdefault(k.strip(), v.strip())
        name = f.get("solvable_name") or f.get("global_string") or f.get("query_string") or ""
        if not name:
            continue
        out.append(dict(name=name, comment=f.get("comment", ""), type=f.get("type") or "package",
                        repo=f.get("repo", ""), version=f.get("version", "")))
    return out


def locks():
    """parse_locks() of the computer, each with installed (True when a package of that name is installed now: a
    lock keeps it as it is; False: the lock keeps it out)."""
    try:
        text = host.read_text(LOCKS_FILE, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        text = ""  # no lock was ever made
    items = parse_locks(text)
    names = [lk["name"] for lk in items if lk["type"] == "package" and not is_pattern(lk["name"])]
    there = backend.installed_among(names) if names else set()
    for lk in items:
        lk["installed"] = lk["name"] in there
    return items


# ------------------------------------------------------------------ languages
def languages():
    """dict(requested (a set of codes, None when the file cannot be read), system (the computer's language, or
    None), missing (the computer's language when zypper was not asked for it, else None))."""
    return dict(requested=langcheck.requested(), system=langcheck.system_language(),
                missing=langcheck.missing_system_language())


# ------------------------------------------------------------------ the parts of the computer
def device_kind(d):
    """'graphics', 'wifi', 'network', 'bluetooth', 'sound', 'camera', 'reader' or None (a bridge, a USB controller…)."""
    cc, drv, dev = d.get("cc") or "", d.get("driver") or "", d.get("device") or ""
    if cc.startswith("03"):
        return "graphics"
    if cc == "0280" or drv in drivers.WIFI_DRIVERS:
        return "wifi"
    if cc.startswith("02"):
        return "network"
    if cc == "0d11":
        return "bluetooth"
    if cc.startswith("04") and cc != "0480":
        return "sound"
    if cc == "0480" and re.search(r"image|ipu|camera", dev, re.I):
        return "camera"
    if cc == "0805" or drv.startswith("rtsx") or re.search(r"card ?reader", dev, re.I):
        return "reader"
    return None


def device_rows(pci):
    """[dict(kind, name, driver, vid, proprietary)] of the PCI devices worth a line, in the order of KINDS."""
    out = []
    for d in pci:
        kind = device_kind(d)
        if kind is None:
            continue
        name = drivers.device_name(d) or f"{d.get('vid', '')}:{d.get('did', '')}"
        drv = d.get("driver") or ""
        out.append(dict(kind=kind, name=name, driver=drv, vid=d.get("vid") or "", proprietary=drv in PROPRIETARY))
    out.sort(key=lambda r: KINDS.index(r["kind"]))
    return out


def lspci_text():
    exe = drivers._which("lspci")
    if not exe:
        return ""
    try:
        p = host.run([exe, "-vmmnnk"], capture_output=True, text=True, errors="replace", env=backend.ENV_C,
                     timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout or ""


def devices():
    """device_rows() of this computer: lspci (one process), or sysfs without names when pciutils is not there."""
    text = lspci_text()
    return device_rows(drivers.parse_lspci(text) if text.strip() else drivers.pci_from_sysfs())


# ------------------------------------------------------------------ all the cheap ones together
PARTS = ("distro", "disks", "cache", "kernels", "snapshots", "locks", "languages", "devices")


def quick(home=None):
    """Every cheap part: dict(<part>: value or None, errors={part: text})."""
    out, errors = {}, {}
    calls = {"distro": lambda: distro.current().get("name") or "", "disks": lambda: disks(home),
             "cache": cache, "kernels": kernels, "snapshots": snapshots, "locks": locks,
             "languages": languages, "devices": devices}
    for part in PARTS:
        try:
            out[part] = calls[part]()
        except Exception as e:  # one part that cannot be read must not hide the others
            out[part] = None
            errors[part] = str(e) or type(e).__name__
    out["errors"] = errors
    return out


def slow(settings, refresh):
    """The health check of Maintenance (health.run_all), and the firmware plan it has just read (kept for the
    session, so asking again costs nothing): dict(health, fw_plan)."""
    from .. import health
    res = health.run_all(settings, refresh)
    try:
        plan = health.firmware_plan()
    except Exception:
        plan = None
    return dict(health=res, fw_plan=plan)


def extra(settings):
    """What is no longer needed (unneeded.plan) and the firmware updates fwupd knows: dict(unneeded, unneeded_error,
    fw_updates (None when fwupd is not there or does not answer), fw_error)."""
    from .. import firmware, unneeded
    out = dict(unneeded=None, unneeded_error="", fw_updates=None, fw_error="")
    try:
        out["unneeded"] = unneeded.plan(dict(settings or {}))
    except Exception as e:
        out["unneeded_error"] = str(e) or type(e).__name__
    try:
        if firmware.available():
            out["fw_updates"] = firmware.updates()
    except Exception as e:
        out["fw_error"] = str(e) or type(e).__name__
    return out
