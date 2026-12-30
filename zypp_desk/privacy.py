# SPDX-License-Identifier: GPL-3.0-or-later
"""What says who or where you are, covered in a text that somebody else will read (a report of a problem: report.py).

cover() takes out the user's name, the folders of a person and of their disks, the names of the computers, e-mail
addresses, the addresses of the home network, and the passwords and keys in addresses. When it cannot be sure where
something ends (a folder with spaces, a password with an @), it covers more rather than less: a word lost from a
message can be asked for again, a password on a public page cannot be taken back.
"""

import os
import pwd
import re
import subprocess
import unicodedata

from . import host
from .i18n import _

LINE = 4000  # of a longer line, only the beginning is read (nobody shows more than a few hundred letters of it)

# the name of a computer or a user that is nobody's: covering it would only spoil the text
_COMMON_HOSTS = {"localhost", "linux", "opensuse", "tumbleweed", "suse", "leap"}
_COMMON_NAMES = {"root", "user", "guest", "admin", "linux", "opensuse", "suse"}

# ------------------------------------------------------------------ who and where
_ssh = {}  # what ssh's settings say about an address: {(address, port): {"user", "hostname"}}


def _ssh_settings(dest, port):
    """The user and the real address behind a name of ~/.ssh/config ("ssh -G" reads the settings; it connects nowhere)."""
    if (dest, port) not in _ssh:
        found = {}
        try:
            r = subprocess.run(["ssh", "-G", *(["-p", str(port)] if port else []), "--", dest], capture_output=True,
                               text=True, errors="replace", timeout=5, stdin=subprocess.DEVNULL)
            for line in r.stdout.splitlines() if r.returncode == 0 else ():
                key, _sep, value = line.partition(" ")
                if key in ("user", "hostname", "hostkeyalias") and value:
                    found[key] = value.strip()
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        _ssh[dest, port] = found
    return _ssh[dest, port]


def people():
    """Who and where: {"names", "homes", "computers"} of this computer and of the one the window looks after. It never
    waits for the other computer: what it said before is enough (and /home/anybody is covered anyway)."""
    me = pwd.getpwuid(os.getuid())
    home = os.path.expanduser("~")
    names, homes, computers = {me.pw_name}, {me.pw_dir, home}, {os.uname().nodename}
    homes |= {os.path.realpath(h) for h in list(homes) if h}
    full = (me.pw_gecos or "").split(",")[0].strip()
    if len(full) > 3:
        names |= {full, *(word for word in full.split() if len(word) > 3)}
    if host.is_remote():
        there = host.target()
        user, at, address = there["dest"].rpartition("@")
        says = _ssh_settings(there["dest"], there.get("port"))
        names |= {user if at else "", says.get("user", "")}
        computers |= {address, there["name"], says.get("hostname", ""), says.get("hostkeyalias", "")}
        info = host.known_info()
        if info:
            homes.add(info["home"])
            names.add(info["home"].rstrip("/").rpartition("/")[2])
            computers.add(info["node"])
    computers |= {c.split(".")[0] for c in computers if c and not c.replace(".", "").isdigit() and ":" not in c}
    return {"names": {n for n in names if n and n.lower() not in _COMMON_NAMES},
            "homes": {h.rstrip("/") for h in homes if h and h.rstrip("/") not in ("", "/root")},
            "computers": {c for c in computers if c and len(c) > 1 and c.lower() not in _COMMON_HOSTS}}


# ------------------------------------------------------------------ how a text is read
# colours and titles of a terminal, and marks that are not seen (writing backwards among them)
_ESCAPES = re.compile(r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)?|\[[0-?]*[ -/]*[@-~]|[ -/]*[0-~])")
_UNSEEN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2060\u2066-\u2069\ue000-\uf8ff\ufeff]")
_QUOTED = re.compile(r"(?<!\w)(['\"])([^\n]+?)\1(?!\w)")
_URL = re.compile(r"(?<![\w+.-])(?:([a-z][a-z0-9+.-]{0,20})://|(plugin|iso|hd|cd|dvd):)", re.I)
_LOCAL = {"file", "dir", "plaindir", "iso", "hd", "cd", "dvd"}
_PORT = re.compile(r"(?:\[[^\]\s]*\]|[^:]*)(?::\d*)?[^\w:]*")
_NAMED_KEY = re.compile(r"(?i)\b((?:proxypass|proxyuser|username|contrasenya|contraseña|passwort|kennwort|mot de passe|(?:\w*[_-])?(?:pass(?:word|wd|phrase)?|token|secret|api[ _-]?key))"
                        r"[\"']?\s*(?:=\s*|:\s*(?!//)))(\"[^\"\n]*\"|'[^'\n]*'|(?<=[=\s])(?<!:\s)[^\s&]+|(?<=[:\s])[^\n]+)")
_CODED_PATH = re.compile(r"(?i)(?:%2F)+(?:(?:var%2F)?home|run%2Fmedia|media|mnt)(?:%2F)[^\s/'\"&?#]+")  # /home/… in an address
_HEADER = re.compile(r"(?i)\b((?:proxy-)?authorization|(?:set-)?cookie|x-[\w-]*(?:key|token))(\s*:\s*)\S.*")
_KNOWN_KEY = re.compile(r"(?i:(?<=\bbearer )[^\s\"']{8,})|\b(?:gh[a-z]_|github_pat_|glpat-|sk-)[\w-]{16,}")
_BARE_LOGIN = re.compile(r"(?<![\w:.])[^\s/@:'\"]+:[^\s/@:]+@(?=[\w-]+\.[\w.-]+)")
_MAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.(xn--[\w-]+|[^\W\d_]{2,})(?![\w-])")
_NOT_MAIL = {"service", "socket", "timer", "target", "mount", "automount", "path", "slice", "scope", "device", "swap",
             "rpm", "noarch"}
_AT = re.compile(r"(?<![\w.+/-])[\w.+-]+@(?=[^\W\d][\w-]*(?![\w.@-])|\d{1,3}(?:\.\d{1,3}){3}(?![\w.]))")
_NETWORK = re.compile(
    r"(?<![\w.-])(?:10\.\d{1,3}|192\.168|169\.254|172\.(?:1[6-9]|2\d|3[01])|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))"
    r"\.\d{1,3}\.\d{1,3}(?![\w-]|\.\d)"
    r"|(?i:(?<![\w:.-])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![\w:-]))"                             # of a network card
    r"|(?i:(?<![\w:.])(?=[0-9a-f:]*\d)(?=[0-9a-f:]*::|(?:[0-9a-f]{1,4}:){7}[0-9a-f])[0-9a-f:]{4,}(?:%\w+)?(?![\w:]))"  # IPv6
    r"|(?i:(?:(?<=//)|(?<![\w./-]))[\w-]+(?:\.[\w-]+)*\.(?:local|lan|home|internal|home\.arpa)(?![\w-]|\.\w))")
# a file of a program, by its name: it says what the problem is about (any other last part of a path is a folder, or
# something of yours)
_FILE = (r"\.(?:rpm|deb|repo|flatpak(?:ref|repo)?|appimage|zdesk|key|asc|gpg|sig|sha256|zip|tar|tgz|gz|xz|bz2|zst|run|sh|"
         r"py|pyc|so|json|xml|solv|desktop|conf|cfg|ini|log|iso|bin)(?![\w/-])")
_FILE_END, _FIRST_FILE = re.compile(_FILE + r"$", re.I), re.compile(r".*?" + _FILE, re.I)
# the folders of the system, and those of a repository or of a package: any other at the top is a disk of yours
_SYSTEM = (r"usr|etc|var|run|tmp|opt|boot|dev|proc|sys|lib\w*|s?bin|srv|root|app|newroot|home|mnt|media|media\.\d+|repodata|"
           r"suse|noarch|x86_64\w*|i[3-6]86|aarch64|armv\w+|ppc64\w*|s390x|riscv64|(?:no)?src|boot|EFI|docu")
# where a path stops when nothing marks its end (a folder may have commas and brackets in its name: "Taxes (2024), old")
_STOP = re.compile(r"\s[(\[](?=\d+[/ )\]%])|\s[\[|→]|[:;.](?=\s|$)|,(?=\s+\d|\s*[/~]|\s*$)|[)\]>\"](?=\W|$)|\s+(?:--?[a-z]|&&|\|)")
_PAIRS = {")": "(", "]": "[", ">": "<", '"': '"'}

_GOES_ON = re.compile(r"[:;,.] (?=[^\s/])[^/]*[^\s/]/(?=[^\s\d]|$)")  # (not "failed, 1/3", nor another path after it)


def _roots(homes):
    known = "|".join(re.escape(h) for h in sorted(homes, key=len, reverse=True))
    return re.compile((rf"(?P<known>(?<![\w.~-])(?:{known})(?![\w.-]))|" if known else "")
                      + r"(?P<home>(?:(?<![\w.~-])|(?<=\s-[a-zA-Z]))/(?:var/)?home/[^/\s'\":;,()]+|\$\{?HOME\b\}?|"
                        r"(?:(?<![\w.~/-])|(?<=\s-[a-zA-Z]))~(?:[a-z_][\w-]*)?(?=/))"
                        r"|(?P<disk>(?<![\w.~-])/(?:run/media|media|mnt)(?=/[^\s/]))"
                      + rf"|(?P<other>(?:(?<![\w.~:/›…%-])|(?<=[^/]:)|(?<=:///)|(?<=://))/(?!(?:{_SYSTEM})/)(?=[^\s/'\"]+/))", re.ASCII)


def _file_in(rest, spaces):
    """What is left of a path after its root: /Documents/Taxes/x.rpm → /…/x.rpm; a folder → /…"""
    parts = [p for p in rest.split("/") if p]
    if not parts:
        return rest
    if parts[0].startswith(".") and "zypp-desk" in parts[:4]:  # its own settings and cache
        return "/" + "/".join(_("‹hidden›") if "@" in p else p for p in parts)
    first = [parts.pop(0)] if parts[0].startswith(".") and len(parts) > 1 else []  # ~/.config says nothing
    last = parts[-1]
    if not _FILE_END.search(last):
        return "/".join(["", *first, "…"])
    if len(parts) > 1 and not spaces:  # "Acme x.rpm": which part is the folder is not known
        last = last.split()[-1]
    return "/".join(["", *first, *(["…"] if len(parts) > 1 else []), last])


def _paths(line, roots, shell):
    """The line with the folders of people and of their disks shortened. shell: a command, where a space ends a path that
    has no quotes."""
    out, at = [], 0
    quoted = [(m.start(2), m.end(2)) for m in _QUOTED.finditer(line)]
    m = roots.search(line)
    while m:
        begin, p = m.span()
        after = roots.search(line, p)
        limit = after.start() if after else len(line)
        end = next((e for s, e in quoted if s <= begin < e), None)
        if end is not None:
            end = min(end, limit)
        else:
            space = re.compile(r"(?<!\\)[\s'\"]|$").search(line, p).start()  # (Taxes\ 2024/x.rpm is one path)
            inner = line[p:space].split("/")
            # (what follows ": " may still be of the path: "Letters: 2024/x.rpm")
            # (and a ")" ends it only when its "(" is before the path)
            stop = None if shell else next(
                (s for s in _STOP.finditer(line, p) if not _GOES_ON.match(line, s.start())
                 and _PAIRS.get(s.group(0), "") in line[:begin]), None)
            end = min(limit, space if shell or "zypp-desk" in inner[:5] else stop.start() if stop else len(line))
            first = _FIRST_FILE.match(line[p:end])
            if first:
                end = p + first.end()
        rest = line[p:end]
        tail = re.search(r"[\s:;,.(\[]*$", rest).group(0)  # what separates it from the next one
        rest = rest[:len(rest) - len(tail)] if tail else rest
        spaces = any(s <= begin < e for s, e in quoted)
        kind = m.lastgroup
        if kind in ("known", "home"):
            new = "~" + _file_in(rest, spaces)
        elif kind == "disk":
            new = m.group(0) + _file_in(rest, spaces)
        else:
            new = _file_in("/" + rest, spaces)
        out += [line[at:begin], new + tail]
        at = end
        m = roots.search(line, max(end, p))
    return "".join(out) + line[at:]


def _code(part):
    """A long part of an address with letters and digits mixed: the key of a private download."""
    return (len(part) >= 20 and re.fullmatch(r"[\w-]+", part, re.ASCII) is not None
            and len(re.findall(r"[a-zA-Z]\d|\d[a-zA-Z]", part)) >= 2)


def _address(rest, hidden):
    """What follows "https://": without its user and password, what is asked (?…, #…) and the keys in the path."""
    top = rest.split("/", 1)[0]
    # a password may have any sign in it, also one that ends the name of the server: then nothing says where it ends,
    # and all until the last @ is covered
    if "@" in top or not _PORT.fullmatch(re.split(r"[?#]", top)[0]):
        last = rest.rfind("@")
        rest = hidden + (rest[last:] if last >= 0 else rest[len(top):])
    # a computer without a dot in its name is one of the home network
    name = re.match(r"(?:.*@)?([^\W\d_][\w-]*)(?=(?::\d+)?(?:/|$))", rest.split("/", 1)[0])
    if name and name.group(1).lower() != "localhost":
        rest = rest[:name.start(1)] + hidden + rest[name.end(1):]
    m = re.search(r"[?#](?=[^\s])", rest)
    if m:
        rest = rest[:m.end()] + hidden
    return "/".join(hidden if _code(p) else p for p in rest.split("/"))


def cover(text, who):
    """(the text without what says who or where you are, the set of kinds of things covered)."""
    hidden, kinds = _("‹hidden›"), set()
    roots = _roots(who["homes"])

    def swap(kind, pattern, new, s, flags=0):
        def once(m):
            out = new(m) if callable(new) else new
            if out != m.group(0):
                kinds.add(kind)
            return out
        return re.sub(pattern, once, s, flags=flags)

    def one(line):
        if len(line) > LINE:
            line = line[:LINE].rpartition(" ")[0] or line[:LINE]
        shell = line.startswith("$ ")
        line = line.replace("'\"'\"'", "’")  # how a shell writes an apostrophe between apostrophes
        line = re.sub(r"(?<=[\w.~-])/{2,}", "/", line)
        kept = []  # the addresses of the web, already covered: their paths are not of this computer

        def url(m):
            begin, p = m.span()
            if begin < url.end:
                return
            end = next((e for s, e in quoted if s <= begin < e), None)
            if end is None:
                end = re.compile(r"\s|$").search(line, p).start()
            scheme = (m.group(1) or m.group(2)).lower()
            rest = line[p:end]
            new = _address(rest, hidden) if m.group(1) and scheme not in _LOCAL else swap(
                "keys", r"([?#])\S.*", lambda x: x.group(1) + hidden, rest)
            if new != rest:
                kinds.add("keys")
            pieces.append(line[url.end:begin])
            if scheme in _LOCAL:
                pieces.append(m.group(0) + new)
            else:
                kept.append(m.group(0) + new)
                pieces.append(chr(0xE000 + len(kept) - 1) if len(kept) < 6000 else kept.pop())
            url.end = end

        quoted = [(m.start(2), m.end(2)) for m in _QUOTED.finditer(line)]
        pieces, url.end = [], 0
        for m in _URL.finditer(line):
            url(m)
        line = "".join(pieces) + line[url.end:]
        line = swap("keys", _NAMED_KEY, lambda m: m.group(1) + hidden, line)
        line = swap("keys", _HEADER, lambda m: m.group(1) + m.group(2) + hidden, line)
        line = swap("home", _CODED_PATH, hidden, line)
        new = _paths(line, roots, shell)
        if new != line:
            kinds.add("home")
        line = re.sub("[\ue000-\uf8ff]", lambda m: kept[ord(m.group(0)) - 0xE000], new)
        line = swap("keys", _KNOWN_KEY, hidden, line)
        line = swap("keys", _BARE_LOGIN, hidden + "@", line)
        return swap("mail", _MAIL, lambda m: m.group(0) if m.group(1).lower() in _NOT_MAIL else hidden, line)

    text = _UNSEEN.sub("", _ESCAPES.sub("", text.encode("utf-8", "replace").decode("utf-8")))
    text = unicodedata.normalize("NFC", text)
    text = "\n".join(one(line) for line in text.split("\n"))
    # the longest first: "Ann Smith" before "ann". Next to a letter, a digit or a "-" it is another word
    for kind, words in (("computer", who["computers"]), ("user", who["names"])):
        for n in sorted(words, key=len, reverse=True):
            n = unicodedata.normalize("NFC", n)
            # (a name of two or three letters is also a word: only as it is written, Like This or LIKE THIS)
            w = r"\s+".join(map(re.escape, n.split())) if len(n) > 3 or kind == "computer" else (
                f"(?:{re.escape(n)}|{re.escape(n.capitalize())}|{re.escape(n.upper())})")
            text = swap(kind, rf"(?<![^\W_])(?<!-){w}(?![^\W_]|-)", hidden, text,
                        re.I if kind == "computer" or len(n) > 3 else 0)
    text = swap("user", _AT, hidden + "@", text)
    return swap("network", _NETWORK, hidden, text), kinds


def covered_words(kinds):
    """What was covered, in words, for the window."""
    words = (("user", _("your user name")), ("home", _("your folders")), ("computer", _("the computer's name")),
             ("mail", _("e-mail addresses")), ("network", _("addresses of your network")),
             ("keys", _("passwords and keys in addresses")))
    return [w for k, w in words if k in kinds]
