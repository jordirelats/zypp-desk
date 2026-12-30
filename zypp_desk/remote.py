# SPDX-License-Identifier: GPL-3.0-or-later
"""Another computer at home, over SSH (02/12/2026): finding it, testing the connection, letting it in with your key,
and the two ways of looking after it.

 1. "Open its window": the other computer's own Zypp Desk, shown here with waypipe (waypipe ssh user@host zypp-desk).
    That window runs there; it knows it from SSH_CONNECTION (seen_from) and says so (a blue band).
 2. "Work on it from this window": a window of this computer started with --remote user@host, whose commands and
    system files go there through host.py.

Both need ssh to let you in with your key (BatchMode: no password prompt can hang a window). The first time,
copy_key() puts your key there (ssh-copy-id; your password for that computer is asked once by KDE's askpass).
A host key that changed is never accepted here: that is for a terminal and for someone who knows why.
"""

import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

from . import host

# ------------------------------------------------------------------ this window, seen from elsewhere (way 1)


def seen_from():
    """The address of the computer this window is shown on, when it runs here but is shown there over SSH (waypipe,
    or ssh -X): SSH_CONNECTION="client_ip client_port server_ip server_port". None for a window on this computer."""
    conn = os.environ.get("SSH_CONNECTION", "").split()
    if not conn:
        return None
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        return None
    return conn[0]


def this_computer():
    """The name of this computer (as hostname says it, without its domain: laptop, not
    laptop.localdomain)."""
    try:
        name = socket.gethostname()
    except OSError:
        return ""
    return name if re.fullmatch(r"[0-9.:]+", name) else name.split(".")[0]


# ------------------------------------------------------------------ the computers you know

DEST_RE = re.compile(r"^(?:[A-Za-z0-9._][A-Za-z0-9._-]*@)?[A-Za-z0-9._:\[\]-]+$")


def valid_dest(user, address):
    """True for a user and an address ssh can take as they are (no spaces, no option, no shell)."""
    if not address or address.startswith("-") or (user and user.startswith("-")):
        return False
    return bool(DEST_RE.match(f"{user}@{address}" if user else address))


def dest_of(user, address):
    return f"{user}@{address}" if user else address


def split_port(text):
    """("server.local", 2222) from "server.local:2222" or "[fe80::1]:2222"; (text, None) when it names no port (an
    IPv6 address alone has several colons, and none of them is a port)."""
    t = (text or "").strip()
    m = re.fullmatch(r"\[([^\]\s]+)\]:(\d{1,5})", t) or re.fullmatch(r"([^:\[\]\s]+):(\d{1,5})", t)
    if m and 0 < int(m.group(2)) < 65536:
        return m.group(1), int(m.group(2))
    return t, None


def with_port(address, port):
    """How an address and its port are written in one field: server.local:2222 ([fe80::1]:2222 for IPv6)."""
    if not port or int(port) == 22:
        return address
    return f"[{address}]:{int(port)}" if ":" in address else f"{address}:{int(port)}"


def known(settings):
    """The computers you connected to: [{"address", "user", "name", "way", "port", "last"}], the latest first."""
    out = [c for c in settings.get("remote_computers") or [] if isinstance(c, dict) and c.get("address")]
    return sorted(out, key=lambda c: -float(c.get("last") or 0))


def remember(settings, address, user, name, way, port=None):
    """After a connection that worked: what to offer next time (pages/remote.py)."""
    rest = [c for c in known(settings) if not (c.get("address") == address and c.get("user") == user)]
    rest.insert(0, {"address": address, "user": user, "name": name or address, "way": way, "port": port,
                    "last": time.time()})
    settings["remote_computers"] = rest[:12]
    settings.save()


def forget(settings, address, user):
    settings["remote_computers"] = [c for c in known(settings)
                                    if not (c.get("address") == address and c.get("user") == user)]
    settings.save()


def ssh_config_hosts():
    """The Host names of ~/.ssh/config that are one computer (no * or ?)."""
    out = []
    try:
        text = (Path.home() / ".ssh" / "config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and parts[0].lower() == "host":
            out += [h for h in parts[1:] if not any(c in h for c in "*?!")]
    return out


def discover(timeout=4):
    """Computers on the home network that offer SSH, as Avahi sees them (avahi-browse, when it is there):
    [{"name": "laptop", "address": "laptop.local"}]. Nothing when Avahi is not there."""
    exe = shutil.which("avahi-browse")
    if not exe:
        return []
    found = {}
    for service in ("_ssh._tcp", "_sftp-ssh._tcp", "_workstation._tcp"):
        try:
            p = subprocess.run([exe, "-t", "-r", "-p", service], capture_output=True, text=True, errors="replace",
                               timeout=timeout, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in p.stdout.splitlines():
            f = line.split(";")
            if len(f) >= 8 and f[0] == "=":
                hostname = f[6].rstrip(".")
                name = hostname.split(".")[0]
                if hostname and hostname not in found and name.lower() != this_computer().lower():
                    found[hostname] = {"name": name, "address": hostname}
    return sorted(found.values(), key=lambda c: c["name"].lower())


# ------------------------------------------------------------------ testing the connection

_PROBE = ("echo \"ZD-NAME $(cat /proc/sys/kernel/hostname 2>/dev/null)\"; "
          "echo \"ZD-ZYPPER $(command -v zypper)\"; "
          "echo \"ZD-WAYPIPE $(command -v waypipe)\"; "
          "echo \"ZD-APP $(command -v zypp-desk)\"; "
          "echo \"ZD-PY $(command -v python3)\"; "
          "for h in /usr/libexec/zypp-desk/zypp-desk-helper /usr/local/libexec/zypp-desk/zypp-desk-helper; do "
          "[ -f \"$h\" ] && echo \"ZD-HELPER $(sed -n 's/^VERSION = \"\\(.*\\)\"/\\1/p' \"$h\" | head -n1)\" "
          "&& break; done; true")


def _port_opts(port):
    return ["-p", str(int(port))] if port else []


def resolved(user, address, port=None):
    """How ssh itself reads this destination, with what ~/.ssh/config says of it (HostName, Port, ProxyJump,
    HostKeyAlias), from 'ssh -G', which connects to nothing: {"host", "port", "through": True when it is reached
    through another computer or a command (its key cannot be read from here), "known_as": the name its key has in
    ~/.ssh/known_hosts}. With no ssh, or a destination it does not take: the address and the port as they are."""
    out = {"host": address, "port": int(port) if port else 22, "through": False, "alias": ""}
    if valid_dest(user, address):
        try:
            p = subprocess.run(["ssh", "-G", *_port_opts(port), "--", dest_of(user, address)], capture_output=True,
                               text=True, errors="replace", timeout=10, stdin=subprocess.DEVNULL)
            lines = p.stdout.splitlines() if p.returncode == 0 else []
        except (OSError, subprocess.TimeoutExpired):
            lines = []
        for line in lines:
            key, _sp, value = line.partition(" ")
            value = value.strip()
            if key == "hostname" and value:
                out["host"] = value
            elif key == "port" and value.isdigit():
                out["port"] = int(value)
            elif key in ("proxyjump", "proxycommand") and value and value.lower() != "none":
                out["through"] = True
            elif key == "hostkeyalias" and value:
                out["alias"] = value
    host_, port_ = out["host"], out["port"]
    out["known_as"] = out["alias"] or (f"[{host_}]:{port_}" if port_ != 22 else host_)
    return out


def scan_host(address, port=None, timeout=6, user=None):
    """The other computer's host keys, as ssh-keyscan reads them: {"raw": the lines for known_hosts,
    "fingerprints": ["ED25519 SHA256:…", …] in the form ssh shows them}. The first time, you compare a fingerprint
    with the one that computer shows (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub there), and trust_scanned()
    keeps exactly these keys: what you saw is what ssh will check from then on."""
    # ssh-keyscan does not read ~/.ssh/config: it is asked for the computer and the port ssh itself would go to
    how = resolved(user, address, port)
    out = {"raw": "", "fingerprints": [], "through": how["through"], "known_as": how["known_as"]}
    if how["through"]:
        return out  # (reached through another computer: only ssh itself gets there)
    try:
        scan = subprocess.run(["ssh-keyscan", "-T", str(timeout), *_port_opts(how["port"] if how["port"] != 22
                                                                                else None), "--", how["host"]],
                              capture_output=True, text=True, errors="replace", timeout=timeout + 4, stdin=subprocess.DEVNULL)
        raw = ""
        for line in scan.stdout.splitlines():
            if not line or line.startswith("#"):
                continue
            if how["alias"]:  # (HostKeyAlias: ssh looks the key up under that name)
                line = how["alias"] + " " + line.split(None, 1)[-1]
            raw += line + "\n"
        if not raw:
            return out
        fp = subprocess.run(["ssh-keygen", "-l", "-f", "-"], input=raw, capture_output=True, text=True, errors="replace", timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return out
    prints = []
    for line in fp.stdout.splitlines():  # "256 SHA256:abc… host (ED25519)"
        parts = line.split()
        if len(parts) >= 4:
            prints.append(f"{parts[-1].strip('()')} {parts[1]}")
    order = {"ED25519": 0, "ECDSA": 1, "RSA": 2}
    out["raw"] = raw
    out["fingerprints"] = sorted(set(prints), key=lambda x: order.get(x.split()[0], 9))
    return out


def trust_scanned(raw):
    """Add the host keys of scan_host() to ~/.ssh/known_hosts."""
    lines = [line for line in raw.splitlines() if line.strip() and len(line.split()) >= 3]
    if not lines:
        raise ValueError("no host key")
    d = Path.home() / ".ssh"
    d.mkdir(mode=0o700, exist_ok=True)
    path = d / "known_hosts"
    old = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    with open(path, "a", encoding="utf-8") as f:
        if old and not old.endswith("\n"):
            f.write("\n")
        f.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def is_known_host(address, port=None, user=None):
    names = [resolved(user, address, port)["known_as"]]
    for n in names:
        try:
            if subprocess.run(["ssh-keygen", "-F", n], capture_output=True, timeout=10).returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            return False
    return False


def probe(user, address, port=None, timeout=12):
    """Test the connection. A dict:
      state: "ok", "new-host" (its key is not known yet: scan, from scan_host), "changed-host" (its key is not the one you
             knew: refused), "no-key" (ssh does not let you in without a password: copy_key), "no-name" (the name
             is not found), "no-ssh" (it answers, but nothing listens for SSH), "unreachable", "error" (message);
      name: its host name; zypper, waypipe_remote, app (the zypp-desk command), python: True/False there;
      helper: the version of its zypp-desk-helper ("" when there is none); waypipe_local: here."""
    res = {"state": "error", "message": "", "name": "", "zypper": False, "waypipe_remote": False, "app": False,
           "python": False, "helper": "", "waypipe_local": bool(shutil.which("waypipe")), "scan": None,
           "known_as": ""}
    if not valid_dest(user, address):
        res.update(state="no-name", message=address)
        return res
    opts = ["-o", "BatchMode=yes", "-o", f"ConnectTimeout={timeout}",
            "-o", "StrictHostKeyChecking=yes", *_port_opts(port)]
    try:
        p = subprocess.run(["ssh", *opts, "-T", dest_of(user, address), "--", _PROBE], capture_output=True,
                           text=True, errors="replace", timeout=timeout + 20, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        res.update(state="unreachable")
        return res
    except OSError as e:
        res.update(state="error", message=str(e))
        return res
    err = p.stderr or ""
    if p.returncode == 255:
        low = err.lower()
        if "remote host identification has changed" in low or ("host key for" in low and "has changed" in low):
            res["state"] = "changed-host"
            res["known_as"] = resolved(user, address, port)["known_as"]
        elif "host key verification failed" in low or "no ed25519 host key is known" in low \
                or "no matching host key" in low:
            res["state"] = "new-host"
            res["scan"] = scan_host(address, port, user=user)
        elif "permission denied" in low or "too many authentication failures" in low:
            res["state"] = "no-key"
        elif "could not resolve hostname" in low or "name or service not known" in low:
            res["state"] = "no-name"
        elif "connection refused" in low:
            res["state"] = "no-ssh"
        elif "timed out" in low or "no route to host" in low or "network is unreachable" in low:
            res["state"] = "unreachable"
        res["message"] = (err.strip().splitlines() or [""])[-1]
        return res
    for line in p.stdout.splitlines():
        key, _sp, value = line.partition(" ")
        value = value.strip()
        if key == "ZD-NAME":
            res["name"] = value
        elif key == "ZD-ZYPPER":
            res["zypper"] = bool(value)
        elif key == "ZD-WAYPIPE":
            res["waypipe_remote"] = bool(value)
        elif key == "ZD-APP":
            res["app"] = bool(value)
        elif key == "ZD-PY":
            res["python"] = bool(value)
        elif key == "ZD-HELPER":
            res["helper"] = value
    res["state"] = "ok"
    return res


# ------------------------------------------------------------------ your key, there

DEFAULT_KEYS = ("id_ed25519", "id_ecdsa", "id_rsa")


def own_key():
    """Your public key that ssh offers by itself (~/.ssh/id_ed25519.pub…), or None."""
    d = Path.home() / ".ssh"
    for k in DEFAULT_KEYS:
        if (d / k).is_file() and (d / (k + ".pub")).is_file():
            return d / (k + ".pub")
    return None


def make_key():
    """Make ~/.ssh/id_ed25519 (with no passphrase of its own). Returns the public key's path, or raises OSError."""
    d = Path.home() / ".ssh"
    d.mkdir(mode=0o700, exist_ok=True)
    key = d / "id_ed25519"
    if key.exists():
        raise FileExistsError(str(key))
    comment = f"{os.environ.get('USER') or 'user'}@{this_computer() or 'computer'} (Zypp Desk)"
    p = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(key)],
                       capture_output=True, text=True, errors="replace", timeout=60, stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise OSError(p.stderr.strip() or f"ssh-keygen: {p.returncode}")
    return d / "id_ed25519.pub"


def key_asks_password(pub=None):
    """True when your own key has a password of its own (ssh-keygen cannot read it with an empty one) and no agent
    holds it open: ssh cannot use it by itself, and from a window nobody can type that password."""
    pub = pub or own_key()
    if pub is None:
        return False
    key = Path(str(pub)[:-4]) if str(pub).endswith(".pub") else Path(pub)
    try:
        locked = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", str(key)], capture_output=True, timeout=10,
                                stdin=subprocess.DEVNULL).returncode != 0
        if not locked:
            return False
        agent = subprocess.run(["ssh-add", "-L"], capture_output=True, text=True, errors="replace", timeout=10,
                               stdin=subprocess.DEVNULL)
        mine = Path(pub).read_text(encoding="utf-8", errors="replace").split()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return not (len(mine) >= 2 and agent.returncode == 0 and mine[1] in agent.stdout)


def askpass():
    """A program that asks for a password in a window (KDE's first), for ssh-copy-id."""
    for name in ("ksshaskpass", "ssh-askpass"):
        exe = shutil.which(name)
        if exe:
            return exe
    for path in ("/usr/libexec/ssh/ksshaskpass", "/usr/libexec/ssh/ssh-askpass", "/usr/lib/ssh/ssh-askpass",
                 "/usr/libexec/ssh/gnome-ssh-askpass"):
        if os.access(path, os.X_OK):
            return path
    return None


def copy_key_command(user, address, port=None, pub=None):
    pub = pub or own_key() or Path.home() / ".ssh" / "id_ed25519.pub"
    return ["ssh-copy-id", "-i", str(pub), *_port_opts(port), "-o", "StrictHostKeyChecking=yes",
            dest_of(user, address)]


def copy_key(user, address, port=None):
    """Put your public key in the other computer's ~/.ssh/authorized_keys (ssh-copy-id), so that ssh lets you in
    without a password from now on. Your password for that computer is asked once, in a window (askpass). Returns
    (ok, message)."""
    pub = own_key()
    if pub is None:
        return False, "no key"
    ask = askpass()
    if not ask:
        return False, "no askpass"
    env = dict(os.environ, SSH_ASKPASS=ask, SSH_ASKPASS_REQUIRE="force")
    try:
        p = subprocess.run(copy_key_command(user, address, port, pub), capture_output=True, text=True, errors="replace",
                           timeout=300, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    out = (p.stdout + p.stderr).strip()
    return p.returncode == 0, (out.splitlines() or [""])[-1]


# ------------------------------------------------------------------ way 1: its window, here

def window_command(user, address, port=None, lang=None):
    """waypipe ssh … zypp-desk: the other computer's Zypp Desk, shown here. Its language is yours (LANG,
    LANGUAGE go with it, quoted for the shell there)."""
    env = []
    for k in ("LANG", "LANGUAGE", "LC_ALL"):
        v = lang if (lang and k == "LANG") else os.environ.get(k)
        if v and re.match(r"^[A-Za-z0-9_.@:-]+$", v):
            env.append(f"{k}={v}")
    # an SSH session there is not a desktop session: Qt is told to draw through waypipe (Wayland) and to look as in
    # Plasma (its platform theme, Breeze)
    env += ["QT_QPA_PLATFORM=wayland", "XDG_CURRENT_DESKTOP=KDE"]
    # no "--" after the destination: waypipe puts its own "waypipe server --" before the command, and the words are
    # plain (checked above), so ssh can join them as they are
    return ["waypipe", "ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", *_port_opts(port),
            dest_of(user, address), *(["env", *env] if env else []), "zypp-desk"]


def log_path(address):
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "zypp-desk"
    base.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", address)[:60]
    return base / f"remote-{safe}.log"


# ------------------------------------------------------------------ way 2: this window, working there

def this_window_command(user, address, name, port=None):
    """(program, arguments, environment) of a window of this computer that looks after the other one."""
    from .tray import main_command
    args = ["--remote", dest_of(user, address)]
    if name:
        args += ["--remote-name", name]
    if port:
        args += ["--remote-port", str(int(port))]
    return main_command(args)
