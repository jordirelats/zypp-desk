# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs put in place by hand, without any installer that Zypp Desk can see: a command copied into
/usr/local/bin or ~/bin, a folder unpacked into ~/bin, a folder reached through a link in ~/bin. They are shown
on the page of own installers (pages/scripts.py) with the other programs that no package owns.

What counts:
- a loose command: an ELF program file in /usr/local/bin, /usr/local/sbin, ~/bin or ~/.local/bin that no package
  owns (not an AppImage: those are shown with the AppImages; not a text script: those are your own). The
  libraries it loads that no package owns, and the file of /etc/ld.so.conf.d that tells the computer where they
  are, go with it;
- a folder of ~/bin with an ELF program in it, and no menu entry, when the whole folder is clearly that program's
  (scripts.whole_folder: it has the program's name, and no documents or project of somebody): the archive it came from
  (the same name, next to it) and a .desktop file next to it that starts it go with it;
- a folder (anywhere a program's folder can be) reached through a link of those bin folders: the link goes with it.
  When the folder may hold more than that program (a project of yours, a folder of many tools), only the link counts:
  what it leads to stays (link_folder).
A link in those bin folders to a program found some other way goes with that program too.

The libraries are read from the program file itself (its ELF header: what it needs and where it looks), never by
running it or ldd. Nothing here deletes anything. No Qt here: plain Python, run in a thread.
"""

import glob
import os
import re
import stat
import struct
import subprocess
from pathlib import Path

from .backend import ENV_C

GO_MARK = b"\xff Go buildinf:"
GO_PATH = re.compile(rb"path\t([A-Za-z0-9._~/-]{3,200})\n")
MAX_READ = 64 << 20  # how much of a program file is read looking for its Go module, at most
MAX_TOP = 400  # entries of a bin folder looked at, at most
MAX_DEEP = 4000  # entries of a folder of ~/bin looked at for an ELF program, at most
LIB_ARCHIVES = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz2", ".tbz", ".tar.zst", ".tar", ".zip")
LIB_DIRS = ("/lib64", "/usr/lib64", "/lib", "/usr/lib")  # where the dynamic loader looks last
ARCHIVE_VERSION = re.compile(r"[-_ ]v?(\d+(?:\.\d+)+)")
# what may follow the program's name in the name of its archive (foo-1.2.tar.gz, not foo-bar-1.0.tar.gz)
ARCHIVE_REST = re.compile(r"[-_. ]+(v?\d|linux|x86|x64|amd64|i[3-6]86|aarch64|arm64|qt\d|bin\b|portable|static)")
LIBRARY = re.compile(r".\.so(\.\d+)*$")
LIBRARY_NEEDED = re.compile(r"[^/]+\.so(\.[\w.+-]+)?")
MAX_NAMES = 512  # libraries one program file may ask for, at most
VERSION_CONTROL = (".git", ".hg", ".svn", ".bzr", ".jj", "CVS")
PROJECT_FILES = ("Makefile", "CMakeLists.txt", "meson.build", "Cargo.toml", "go.mod", "package.json", "pyproject.toml",
                 "setup.py", "configure.ac", "build.gradle", "pom.xml")
BUILD_DIRS = re.compile(r"_?build(dir)?|target|dist|out|debug|release|cmake-build.*", re.I)


# ------------------------------------------------------------------ reading an ELF file

def _open_file(path):
    """An ordinary file, open to read; OSError for anything else (opening a pipe would wait for ever)."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise OSError(f"not an ordinary file: {path}")
    return os.fdopen(fd, "rb")


def elf_kind(path):
    """'elf' for an ELF program file, 'appimage' for an AppImage, None for anything else (a text script…)."""
    try:
        with _open_file(path) as f:
            head = f.read(16)
    except OSError:
        return None
    if not head.startswith(b"\x7fELF"):
        return None
    return "appimage" if head[8:10] == b"AI" and head[10:11] in (b"\x01", b"\x02") else "elf"


def elf_dynamic(path):
    """(needed, search) of an ELF file: the library names it needs (DT_NEEDED) and the folders it looks in first
    (DT_RUNPATH, or DT_RPATH), read from the file; ([], []) when it has none or cannot be read. Plain reading:
    nothing of the file runs."""
    try:
        with _open_file(path) as f:
            head = f.read(64)
            if len(head) < 52 or not head.startswith(b"\x7fELF"):
                return [], []
            bits = {1: 32, 2: 64}.get(head[4])
            end = {1: "<", 2: ">"}.get(head[5])
            if not bits or not end:
                return [], []
            if bits == 64:
                phoff, = struct.unpack_from(end + "Q", head, 32)
                phentsize, phnum = struct.unpack_from(end + "HH", head, 54)
                ph_fmt, dyn_fmt = end + "IIQQQQQQ", end + "qQ"
            else:
                phoff, = struct.unpack_from(end + "I", head, 28)
                phentsize, phnum = struct.unpack_from(end + "HH", head, 42)
                ph_fmt, dyn_fmt = end + "IIIIIIII", end + "iI"
            if not (0 < phnum <= 512) or phentsize < struct.calcsize(ph_fmt):
                return [], []
            f.seek(phoff)
            table = f.read(phentsize * phnum)
            loads, dyn = [], None
            for i in range(phnum):
                v = struct.unpack_from(ph_fmt, table, i * phentsize)
                if bits == 64:
                    p_type, _flags, off, vaddr, _paddr, filesz = v[:6]
                else:
                    p_type, off, vaddr, _paddr, filesz = v[:5]
                if p_type == 1:
                    loads.append((vaddr, off, filesz))
                elif p_type == 2:
                    dyn = (off, min(filesz, 1 << 20))
            if not dyn:
                return [], []
            f.seek(dyn[0])
            raw = f.read(dyn[1])
            size = struct.calcsize(dyn_fmt)
            needed, paths, strtab, strsz = [], [], None, 0
            for i in range(0, len(raw) - size + 1, size):
                tag, val = struct.unpack_from(dyn_fmt, raw, i)
                if tag == 0:
                    break
                if tag == 1:
                    needed.append(val)
                elif tag == 5:
                    strtab = val
                elif tag == 10:
                    strsz = val
                elif tag in (15, 29):
                    paths.append((tag, val))
            if strtab is None:
                return [], []
            base = next((off + strtab - vaddr for vaddr, off, filesz in loads if vaddr <= strtab < vaddr + filesz),
                        None)
            if base is None:
                return [], []
            f.seek(base)
            strings = f.read(min(strsz or (1 << 20), 1 << 20))
    except (OSError, struct.error, ValueError, OverflowError):  # (the last two: a damaged file with absurd places)
        return [], []

    def text(o, most):
        """The name at that place; "" when it is longer than a name can be."""
        if not 0 <= o < len(strings):
            return ""
        end = strings.find(b"\0", o, o + most + 1)
        return strings[o:end].decode("utf-8", "replace") if end >= 0 else ""

    runpath = [text(v, 4096) for t, v in paths[:8] if t == 29] or [text(v, 4096) for t, v in paths[:8] if t == 15]
    search = [d for r in runpath for d in r.split(":") if d]
    return [n for n in (text(v, 255) for v in needed[:MAX_NAMES]) if LIBRARY_NEEDED.fullmatch(n)], search


def go_module(path, limit=MAX_READ):
    """The Go module a program was built from ('github.com/someone/tool'), read from its build information; '' when
    it is not a Go program or says nothing. Only a module whose first part is a host name counts."""
    found_mark = False
    tail = b""
    try:
        with _open_file(path) as f:
            done = 0
            while done < limit:
                chunk = f.read(4 << 20)
                if not chunk:
                    break
                done += len(chunk)
                buf = tail + chunk
                found_mark = found_mark or GO_MARK in buf
                if found_mark:
                    m = GO_PATH.search(buf)
                    if m:
                        mod = m.group(1).decode("ascii")
                        first = mod.split("/")[0]
                        return mod if "." in first and "/" in mod else ""
                tail = buf[-256:]
    except OSError:
        pass
    return ""


# ------------------------------------------------------------------ where the libraries are

def ld_conf_dirs(conf):
    """[(folder, file of ld.so.conf.d that names it)] of /etc/ld.so.conf and its includes, in order."""
    out, seen = [], set()

    def read(path, depth):
        if depth > 4 or path in seen:
            return
        seen.add(path)
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return
        for line in lines:
            line = line.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("include"):
                pat = line[len("include"):].strip()
                if not os.path.isabs(pat):
                    pat = os.path.join(os.path.dirname(path), pat)
                for inc in sorted(glob.glob(pat)):
                    read(inc, depth + 1)
            elif line.startswith("/"):
                out.append((os.path.normpath(line.split()[0]), path))

    read(str(conf), 0)
    return out


def resolve_libs(path, places):
    """{library path: file of ld.so.conf.d or None} of the libraries this program loads directly, found as the
    dynamic loader finds them: its own search folders, then /etc/ld.so.conf, then the usual folders."""
    needed, search = elf_dynamic(path)
    if not needed:
        return {}
    origin = os.path.dirname(os.path.realpath(path))
    dirs = [(d.replace("$ORIGIN", origin).replace("${ORIGIN}", origin), None) for d in search]
    dirs += ld_conf_dirs(places.extra.get("ld_conf", "/etc/ld.so.conf"))
    dirs += [(str(d), None) for d in places.extra.get("lib_dirs", LIB_DIRS)]
    out = {}
    for name in needed:
        for d, conf in dirs:
            p = os.path.join(d, name)
            if elf_kind(p) == "elf":
                out[os.path.normpath(p)] = conf
                break
    return out


# ------------------------------------------------------------------ the finding

def bin_dirs(places):
    root = Path(places.local_root)
    return [root / "bin", root / "sbin", places.home / "bin", places.home / ".local" / "bin"]


def _entries(folder, limit=MAX_TOP):
    from .scripts import showable
    try:
        with os.scandir(folder) as it:
            out = []
            for e in it:
                if not e.name.startswith(".") and showable(e.path):
                    out.append(e)
                    if len(out) >= limit:
                        break
            return sorted(out, key=lambda e: e.name)
    except OSError:
        return []


def _elf_inside(folder, depth=2):
    """The ELF program files of a folder, its own first, then those one or two levels down: [path]."""
    out, seen = [], 0
    for root, dirs, files in os.walk(folder):
        level = len(Path(root).relative_to(folder).parts)
        dirs[:] = sorted(d for d in dirs if not d.startswith(".")) if level < depth else []
        for n in sorted(files):
            seen += 1
            if seen > MAX_DEEP:
                return out
            p = os.path.join(root, n)
            if LIBRARY.search(n) or not os.access(p, os.X_OK) or os.path.islink(p):
                continue
            if elf_kind(p) == "elf":
                out.append(p)
    return out


def _launcher(folder, elves):
    """The file that starts the program of a folder: a script of its own named like the folder or its program,
    else its program file."""
    top = [e for e in _entries(folder) if e.is_file() and os.access(e.path, os.X_OK)]
    stems = {Path(folder).name.lower()} | {Path(x).name.lower().replace("-bin", "") for x in elves}
    for e in top:
        stem, ext = os.path.splitext(e.name)
        if ext in (".sh", "") and stem.lower() in stems and elf_kind(e.path) is None:
            return e.path
    top_elves = [x for x in elves if os.path.dirname(x) == str(folder)]
    return (top_elves or elves or [None])[0]


def _next_to(folder, scripts, places):
    """[(path, why)] next to a folder of ~/bin that belong to it: the archive it was unpacked from (its name starts
    with the folder's), and a .desktop file that starts the program."""
    folder = Path(folder)
    name = folder.name.lower()
    out = []
    for e in _entries(folder.parent):
        if not e.is_file(follow_symlinks=False):
            continue
        low = e.name.lower()
        ext = next((x for x in LIB_ARCHIVES if low.endswith(x)), None)
        if ext and (low == name + ext or low.startswith(name) and ARCHIVE_REST.match(low[len(name):])):
            out.append((e.path, "archive"))
        elif low.endswith(".desktop"):
            d = scripts.read_desktop(e.path)
            prog = scripts.exec_program(d["exec"], places.home) if d and d.get("exec") else None
            if prog and (scripts.under(prog["real"], folder) or scripts.under(prog["written"], folder)):
                out.append((e.path, "launcher"))
    return out


def _twin(names, places, exclude):
    """(package, path) of a package that carries a program with one of these file names (in /usr/bin… or a folder of
    /opt), or None."""
    cands = []
    for n in names:
        for d in places.extra.get("system_bin_dirs", ("/usr/bin", "/usr/sbin", "/bin", "/sbin")):
            cands.append(os.path.join(d, n))
        for o in places.opt_dirs:
            cands += sorted(glob.glob(os.path.join(glob.escape(str(o)), "*", glob.escape(n))))
            cands += sorted(glob.glob(os.path.join(glob.escape(str(o)), "*", "bin", glob.escape(n))))
    for c in cands:
        if not os.path.isfile(c) or any(_under(c, x) for x in exclude):
            continue
        try:
            p = subprocess.run(["rpm", "-qf", "--qf", "%{NAME}\n", "--", c], capture_output=True, text=True,
                               errors="surrogateescape", env=ENV_C, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.split()[0], c
    return None


def _under(path, root):
    p, r = os.path.normpath(str(path)), os.path.normpath(str(root))
    return p == r or p.startswith(r.rstrip("/") + "/")


def _size(paths):
    """Bytes of these files and folders (folders with du)."""
    from . import scripts
    total = 0
    for p in paths:
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if os.path.isdir(p) and not os.path.islink(p):
            total += scripts.folder_size(p) or 0
        else:
            total += st.st_size
    return total


def _only_libraries(folder, limit=64):
    """The folder holds only shared libraries (files or links named *.so, *.so.1), no subfolders and no other files: it
    can then go whole with the program that loads them (/usr/lib/<vendor>), never a folder that holds other things too
    (~/.local/lib, with Python's packages)."""
    try:
        with os.scandir(folder) as it:
            n = 0
            for e in it:
                n += 1
                if n > limit or e.is_dir(follow_symlinks=False) or not LIBRARY.search(e.name) or e.name.startswith("."):
                    return False
            return n > 0
    except OSError:
        return False


def _related(program, folder):
    """The program and its folder have (almost) the same name: 'eina' in Eina-2.1."""
    a, b = (re.sub(r"[^a-z]", "", re.sub(r"[-_. ]v?\d.*$", "", x.lower())) for x in (program, folder))
    return min(len(a), len(b)) >= 2 and (a.startswith(b) or b.startswith(a))


def link_folder(real, places):
    """The folder of the program a link leads to, when the whole folder is that program's; None when it may hold other
    things too: a project of yours (version control, a Makefile, a build folder), a folder of tools (~/go/bin), a
    folder with documents or with another name. Up from the program only through a version (powershell/7.6) or the usual
    parts of a program (bin, lib…)."""
    from . import scripts
    found = scripts._root_of(real, places)
    if not found:
        return None
    root, containers, _scope = found
    top, versioned = Path(os.path.dirname(real)), False
    while True:
        rel = top.relative_to(root).as_posix() if scripts.under(top, root) else "."
        if rel == "." or rel in containers:
            return None
        if re.fullmatch(r"v?\d+(\.\d+)*", top.name):
            versioned = True
        elif top.name.lower() not in scripts.LAYOUT_DIRS:
            break
        top = top.parent
    if not (versioned or _related(os.path.basename(real), top.name)) or BUILD_DIRS.fullmatch(top.name):
        return None
    if scripts._has_documents(top) or any(os.path.lexists(top / x) for x in PROJECT_FILES):
        return None
    for d in (top, *top.parents):
        if d == Path(root):
            break
        if any(os.path.lexists(d / x) for x in VERSION_CONTROL):
            return None
    return top


def needed_in(folders):
    """The names of the libraries that the programs and libraries of these folders ask for."""
    out, seen = set(), 0
    for folder in folders:
        for root, dirs, files in os.walk(folder):
            dirs.sort()
            for n in sorted(files):
                seen += 1
                if seen > 5 * MAX_DEEP:
                    return None  # too many to know
                p = os.path.join(root, n)
                if not os.path.islink(p) and (os.access(p, os.X_OK) or LIBRARY.search(n)) and elf_kind(p):
                    out.update(elf_dynamic(p)[0])
    return out


def _base(scripts, name, folder, scope, **kw):
    p = {"id": str(folder or kw.get("cmd") or name), "name": name, "version": kw.pop("version", ""),
         "summary": "", "categories": [], "icon": "", "icon_file": None, "folder": str(folder) if folder else None,
         "scope": scope, "state": "ok", "entries": [], "desktop_copies": [], "icons": [], "mime_files": [],
         "recorded": None, "extra": [], "uninstaller": None, "progs": [], "with": [], "twin": None,
         "origin": "", "link_to": None}
    p.update(kw)
    return p


def find(places, known, owned):
    """The programs put in place by hand (see the module's text), and the links that go with programs already found.
    known: {folder: program dict} of what was found some other way (its "with" list gets the links). owned: the
    function that asks rpm which paths a package owns."""
    from . import scripts
    home = places.home

    # every candidate of the bin folders, and whether a package owns it
    cands = []
    for d in bin_dirs(places):
        for e in _entries(d):
            if e.is_dir(follow_symlinks=False):
                continue
            real = os.path.realpath(e.path)
            cands.append((e.path, real, e.is_symlink()))
    folders = []
    hb = home / "bin"
    for e in _entries(hb):
        if e.is_dir(follow_symlinks=False) and not any(scripts.under(e.path, k) or scripts.under(k, e.path)
                                                      for k in known):
            folders.append(e.path)
    asked = {x for w, r, _l in cands for x in (w, r)}
    mine = owned(asked) if asked else set()

    out = []
    found = dict(known)  # folder → program, also the new ones (for the links)

    # folders of ~/bin with a program in them
    for f in folders:
        elves = _elf_inside(f)
        if not elves:
            continue
        if not scripts.whole_folder(f, [os.path.basename(x) for x in elves], places, named=True):
            continue  # it may hold more than that program (a project, a folder of tools): it is not one to remove
        name = Path(f).name
        nxt = _next_to(f, scripts, places)
        version = ""
        for path, why in nxt:
            m = ARCHIVE_VERSION.search(os.path.basename(path)[len(name):])
            if why == "archive" and m:
                version = m.group(1)
                break
        version = version or (scripts.VERSION_RE.search(name).group(1) if scripts.VERSION_RE.search(name) else "")
        icon = next((str(x) for x in sorted(Path(f).glob("*.png")) if x.stem.lower() in
                     {Path(y).name.lower() for y in elves} | {name.lower()}), None)
        p = _base(scripts, f"{name} {version}" if version and version not in name else name, f, "home",
                  version=version, kind="folder", launcher=_launcher(f, elves), icon_file=icon,
                  progs=[elves[0]])
        p["with"] = [{"path": x, "why": why, "size": _size([x])} for x, why in nxt]
        p["twin"] = _twin([Path(x).name for x in elves if os.path.dirname(x) == f] or [Path(elves[0]).name],
                          places, [f])
        out.append(p)
        found[f] = p

    # links of the bin folders: to a program already found, or to a folder with a program in it
    loose = []
    for written, real, link in cands:
        if written in mine or real in mine:
            continue
        if link:
            if not os.path.exists(real):
                continue
            host = next((p for k, p in found.items() if scripts.under(real, k)), None)
            if host is not None:
                host.setdefault("with", []).append({"path": written, "why": "link", "size": 0})
                continue
            if elf_kind(real) != "elf" or any(_under(real, b) for b in bin_dirs(places)):
                continue  # not a program, or a loose command, found itself
            if scripts._root_of(real, places) is None:
                continue  # a program elsewhere: not one of these
            folder = link_folder(real, places)
            if folder is None:  # only the link is a program put in place by hand; what it leads to stays
                name, scope = os.path.basename(written), "home" if scripts.under(written, home) else "system"
                p = _base(scripts, name, None, scope, kind="command", cmd=written, progs=[written], link_to=real,
                          origin=go_module(real), icon="utilities-terminal", size=0)
                p["twin"] = _twin([name], places, [os.path.dirname(written), os.path.dirname(real)])
                out.append(p)
                continue
            folder = str(folder)
            if owned(scripts._opt_samples(folder)):
                continue  # the folder of a package
            rel = Path(real).relative_to(folder).parts[:-1] if scripts.under(real, folder) else ()
            version = next((m.group(1) for part in rel for m in [re.fullmatch(r"v?(\d+(?:\.\d+)+)", part)] if m), "")
            name = Path(folder).name
            p = _base(scripts, f"{name} {version}" if version else name, folder,
                      "home" if scripts.under(folder, home) and scripts.under(written, home) else "system",
                      version=version, kind="folder", launcher=written, launcher_is_link=True, progs=[real])
            p["with"] = [{"path": written, "why": "link", "size": 0}]
            p["twin"] = _twin([Path(real).name], places, [folder])
            out.append(p)
            found[folder] = p
            continue
        if elf_kind(written) != "elf" or not os.access(written, os.X_OK):
            continue
        loose.append(written)

    # loose commands, and the libraries that go with them
    libs = {c: resolve_libs(c, places) for c in loose}
    lib_paths = {x for d in libs.values() for x in d}
    lib_real = {x: os.path.realpath(x) for x in lib_paths}
    confs = {c for d in libs.values() for c in d.values() if c}
    owned_more = owned(lib_paths | set(lib_real.values()) | confs) if (lib_paths or confs) else set()
    users = {}
    for c, d in libs.items():
        for x in d:
            users.setdefault(x, set()).add(c)
    # the names the other programs found ask for (one of /opt may use the library of a command): those stay
    elsewhere = needed_in(sorted(found)) if any(x not in owned_more for x in lib_paths) else set()

    def used_elsewhere(name):
        return elsewhere is None or name in elsewhere
    # folders of many programs' libraries: a library there goes alone, never the folder
    shared_dirs = {os.path.normpath(str(x)) for x in places.extra.get("lib_dirs", LIB_DIRS)}
    shared_dirs |= {str(Path(places.local_root) / x) for x in ("lib", "lib64")}
    shared_dirs |= {os.path.normpath(str(b)) for b in bin_dirs(places)} | {str(places.home)}
    shared_dirs |= {str(home / x) for x in ("lib", "lib64", ".local/lib", ".local/lib64")}
    conf_dirs = {}
    for d, conf in ld_conf_dirs(places.extra.get("ld_conf", "/etc/ld.so.conf")):
        conf_dirs.setdefault(conf, set()).add(d)
    for c in loose:
        goes = []
        for x, conf in sorted(libs[c].items()):
            if x in owned_more or lib_real[x] in owned_more or len(users[x]) > 1 or used_elsewhere(os.path.basename(x)):
                continue
            if any(scripts.under(y, k) for y in (x, lib_real[x]) for k in found):
                continue  # in the folder of another program found: it is that program's
            d = os.path.dirname(x)
            others = any(c2 != c and any(os.path.dirname(y) == d for y in libs[c2]) for c2 in loose)
            if (d not in shared_dirs and not others and _only_libraries(d)
                    and not any(used_elsewhere(n) for n in os.listdir(d)) and not owned(scripts._opt_samples(d))):
                if not any(g["path"] == d for g in goes):
                    goes.append({"path": d, "why": "library", "size": _size([d])})
            else:
                for y in sorted({x, lib_real[x]}):
                    goes.append({"path": y, "why": "library", "size": _size([y])})
            gone = {g["path"] for g in goes if os.path.isdir(g["path"]) and not os.path.islink(g["path"])}
            if conf and conf not in owned_more and conf_dirs.get(conf) and conf_dirs[conf] <= gone:
                if not any(g["path"] == conf for g in goes):
                    goes.append({"path": conf, "why": "ldconf", "size": _size([conf])})
        scope = "home" if scripts.under(c, home) and all(scripts.under(g["path"], home) for g in goes) else "system"
        p = _base(scripts, os.path.basename(c), None, scope, kind="command", cmd=c, progs=[c],
                  origin=go_module(c), icon="utilities-terminal")
        p["with"] = goes
        p["size"] = _size([c]) + sum(g["size"] for g in goes)
        p["twin"] = _twin([os.path.basename(c)], places, [os.path.dirname(c)])
        out.append(p)
    return out
