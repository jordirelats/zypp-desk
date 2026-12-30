#!/usr/bin/python3 -I
# SPDX-License-Identifier: GPL-3.0-or-later
"""The checks of the root helper (helper/zypp-desk-helper), without root and without running zypper: its functions
are loaded from the file and its commands are replaced. The RPM's %check runs it.

- the mode comes first (run or trust: polkit's action, exec.argv1); nothing else is accepted;
- run takes the usual changes and refuses everything else, among it the ways to reach root through zypper's
  arguments (plugin:, iso:, nfs: and other addresses, paths, .rpm files, options that lower the signature checks,
  joined short options, new repositories and services, keys, undoing snapshots);
- trust takes those, but never what the helper refuses anywhere (--root, --config, --plus-repo…);
- the window's copy of the rule (zypp_desk/trust.py) has the same tables and the same answers;
- files (--file SHA256:PATH, only through trust, only files the command names) are copied by root and checked; a
  changed file, a FIFO, a link, a folder or a file that was not named this way are refused, unless only root can
  change it (zypper rm /usr/bin/x);
- the helper works with umask 022, from '/', and says it started when it is on a terminal;
- a session (the third mode) takes its orders only from an unnamed socket or a terminal, runs each step as this helper
  again with the same checks, passes "stop" on once, and closes with the window, when told, or when it is idle;
- a window from before 1.0.0 is told to open again; zypp-desk-check-now counts the time the computer slept;
- Flatpak names that flatpak would read as files are refused; zypp-desk-check-now takes no arguments;
- mirrors-drop only takes entries out of libzypp's mirror lists (never adds one, never follows a link, leaves a list
  that is not libzypp's as it is), and keep_mirror_lists keeps only the lists it wrote fresh, for two hours;
- web-keep puts a package file in the repository of the programs from the web only when it is, bit by bit, the package
  that is installed (a changed bit, or other contents after the same header, are refused), under the package's own
  name, as a copy of root's; web_tidy takes out everything else, and nothing when rpm cannot be asked.

Run: python3 -I tests/test_helper.py"""
import contextlib
import hashlib
import importlib.machinery
import io
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

TOP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOP)
from zypp_desk import trust  # noqa: E402  (no Qt: only gettext)


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


H = load("zypp_desk_helper", os.path.join(TOP, "helper", "zypp-desk-helper"))

USUAL = [
    ["-n", "install", "--", "vlc"],
    ["-v", "ref"],
    ["-v", "dup", "-d", "-l"],
    ["-v", "dup", "-dl"],
    ["-v", "--no-refresh", "dup"],
    ["--xmlout", "-n", "install", "--dry-run", "--", "vlc"],
    ["-n", "install", "--oldpackage", "--", "libfoo1=9.1.0-1.7", "!bar"],
    ["-n", "install", "--", "perl(Foo::Bar)", "pattern:kde_plasma", "patch:openSUSE-2026-1"],
    ["-n", "remove", "--no-clean-deps", "--", "vlc"],
    ["-n", "update", "--download-in-advance", "--", "a", "b"],
    ["-n", "install", "--from", "packman", "--", "vlc"],
    ["-n", "addlock", "-m", "kept for now", "--", "kernel-firmware-all"],
    ["-n", "removerepo", "x"],
    ["-n", "modifyrepo", "-e", "-p", "90", "packman"],
    ["-n", "addlocale", "ca_ES"],
    ["-n", "purge-kernels"],
    ["ps", "-s"],
    ["-n", "modifyservice", "--disable", "--", "openSUSE"],
    ["-n", "modifyrepo", "-d", "x"],
    ["-n", "renamerepo", "--", "x-zdnew", "x"],
]
TRUST_ONLY = [
    ["-n", "addrepo", "https://download.opensuse.org/repositories/X/", "x"],
    ["-n", "addrepo", "https://example.org/home:x.repo"],
    ["-n", "addrepo", "-G", "dir:///home/u/repo", "evil"],
    ["-n", "addrepo", "--repo", "/etc/shadow"],
    ["-n", "addservice", "https://example.org/ris", "s"],
    ["-n", "modifyservice", "--ar-to-enable", "x", "s"],
    ["-n", "modifyservice", "-e", "-a"],
    ["-n", "modifyrepo", "-g", "x"],
    ["-n", "modifyrepo", "--gpgcheck-strict", "x"],
    ["-n", "modifyrepo", "-a", "-e"],
    ["-n", "removerepo", "-a"],
    ["-n", "renamerepo", "x", ".x"],
    ["-n", "renamerepo", "x", ".."],
    ["-n", "install", "vlc", "-D"],
    ["-n", "addlock", "x", "-m", "a/b"],
    ["-n", "install", "--allow-unsigned-rpm", "--", "/home/u/evil.rpm"],
    ["-n", "install", "/home/u/x.rpm"],
    ["-n", "install", "x.rpm"],
    ["-n", "install", "--", "../x"],
    ["-n", "install", "plugin:../../../../../home/u/evil/x.rpm"],
    ["-n", "install", "iso:/x.rpm?iso=/home/u/e.img&filesystem=ext4&z=.rpm"],
    ["-n", "install", "nfs://attacker/export/x.rpm"],
    ["-n", "install", "SMB://server/share/x"],
    ["-n", "install", "--from", "plugin:x", "vlc"],
    ["-n", "install", "--from=dir:/home/u", "vlc"],
    ["-n", "install", "-r", "/tmp", "vlc"],
    ["-n", "install", "--from", "--", "--allow-unsigned-rpm", "/tmp/x.rpm"],
    ["-n", "install", "--allow-unsigned", "--", "vlc"],
    ["-n", "modifyrepo", "-p", "1", "--no-gpgcheck", "repo-oss"],
    ["-n", "modifyrepo", "-eG", "x"],
    ["-n", "modifyrepo", "-p1", "x"],
    ["-n", "install", "--details=1", "vlc"],
    ["-n", "dup", "--debug-solver"],
    ["-n", "source-download", "-d", "/etc/cron.d"],
    ["-n", "source-install", "vlc"],
]
NEVER = [
    ["--root", "/x", "-n", "install", "--", "vlc"],
    ["-n", "--config", "/tmp/zypp.conf", "install", "--", "vlc"],
    ["--plus-repo", "plugin:x", "-n", "search", "x"],
    ["--gpg-auto-import-keys", "-n", "refresh"],
    ["-n", "install", "--plus-content", "x", "vlc"],
    ["-n", "shell"],
]


def running(path):
    """The processes whose command line has that path. From /proc: pgrep is not in every build environment."""
    out = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                if os.fsencode(path) in f.read():
                    out.append(int(pid))
        except OSError:  # it has just ended
            pass
    return out


class Helper(unittest.TestCase):
    def setUp(self):
        self.ran = []
        self.saved = (H.run_child, H.rpm_import, H.os.geteuid, H.copies_folder, H.keep_output, H.root_safe)
        H.keep_output = lambda: None  # this process keeps its own output (see Session)
        H.run_child = lambda cmd, env: self.ran.append(list(cmd))
        H.rpm_import = lambda path, fpr, lang: self.ran.append(["rpm-import", path, fpr])
        H.os.geteuid = lambda: 0  # main()'s checks as if root: every command is replaced above
        self.tmp = tempfile.mkdtemp(prefix="zypp-desk-test-")
        self.copies = os.path.join(self.tmp, "copies")
        os.mkdir(self.copies, 0o700)
        H.copies_folder = lambda: self.copies

        self.cwd = os.getcwd()

    def tearDown(self):
        H.run_child, H.rpm_import, H.os.geteuid, H.copies_folder, H.keep_output, H.root_safe = self.saved
        os.chdir(self.cwd)  # main() works from '/'
        shutil.rmtree(self.tmp, ignore_errors=True)

    def main(self, argv):
        self.ran.clear()
        try:
            H.main(argv)
            return 0
        except SystemExit as e:
            return e.code

    def refused(self, argv):
        self.assertNotEqual(self.main(argv), 0, argv)
        self.assertEqual(self.ran, [], argv)

    def test_mode_first(self):
        self.refused(["zypper", "-n", "install", "--", "vlc"])
        self.refused(["root", "zypper", "-n", "install", "--", "vlc"])
        self.refused(["--lang", "C", "run", "zypper", "-n", "install", "--", "vlc"])
        self.refused([])

    def test_run_takes_the_usual_changes(self):
        for args in USUAL:
            self.assertEqual(self.main(["run", "--lang", "C", "zypper", *args]), 0, args)
            self.assertEqual(self.ran[0][1:], args)
        for argv in (["history"], ["key-remove", "A" * 40], ["download-ahead", "on"], ["snapper-create", "x"]):
            self.assertIsNone(H.quick_reason(argv[0], argv[1:]), argv)

    def test_run_refuses_the_rest(self):
        for args in TRUST_ONLY:
            self.refused(["run", "zypper", *args])
        self.refused(["run", "rpm-import", "/tmp/key.asc", "A" * 40])
        self.refused(["run", "snapper-undo", "1", "2"])
        self.refused(["run", "snapper-rollback"])

    def test_trust_takes_them(self):
        H.root_safe = lambda path: True  # /home and /tmp of the computer that runs this (see test_files, test_gone)
        for args in TRUST_ONLY:
            if any(a.startswith("/") for a in args) and any(os.path.isfile(a) for a in args):
                continue  # a file of this computer: only with --file (test_files)
            self.assertEqual(self.main(["trust", "zypper", *args]), 0, args)
        self.assertEqual(self.main(["trust", "rpm-import", "/tmp/key.asc", "A" * 40]), 0)

    def test_never(self):
        for mode in ("run", "trust"):
            for args in NEVER:
                self.refused([mode, "zypper", *args])

    def test_window_rule_is_the_same(self):
        for name in ("QUICK", "SUBCOMMAND_NAMES", "URL_SCHEMES", "LOWER_CHECKS"):
            self.assertEqual(getattr(H, name), getattr(trust, name), name)
        for args in USUAL:
            self.assertIsNone(trust.kind("zypper", args), args)
        for args in TRUST_ONLY:
            self.assertIsNotNone(trust.kind("zypper", args), args)

    def test_files(self):
        data = b"not a real package\n" * 50
        pkg = os.path.join(self.tmp, "a package.rpm")
        with open(pkg, "wb") as f:
            f.write(data)
        good = hashlib.sha256(data).hexdigest()
        seen = []

        def run_child(cmd, env):
            seen.append(list(cmd))
            with open(cmd[-1], "rb") as f:
                seen.append(f.read() == data)
        H.run_child = run_child
        self.assertEqual(self.main(["trust", "--file", f"{good}:{pkg}", "zypper", "-n", "install", "--", pkg]), 0)
        self.assertTrue(seen[0][-1].startswith(self.copies + os.sep) and seen[0][-1].endswith(".rpm"), seen)
        self.assertNotIn(pkg, seen[0])
        self.assertTrue(seen[1])
        self.assertEqual(os.listdir(self.copies), [])
        seen.clear()
        fifo = os.path.join(self.tmp, "fifo.rpm")
        os.mkfifo(fifo)
        link = os.path.join(self.tmp, "link.rpm")
        os.symlink(pkg, link)
        for argv in (["trust", "--file", f"{'0' * 64}:{pkg}", "zypper", "-n", "install", "--", pkg],
                     ["trust", "zypper", "-n", "install", "--", pkg],
                     ["trust", "zypper", "-n", "install", f"--from={pkg}", "vlc"],
                     ["trust", "--file", f"{good}:{link}", "zypper", "-n", "install", "--", link],
                     ["trust", "--file", f"{good}:{self.tmp}", "zypper", "-n", "install", "--", self.tmp],
                     ["trust", "--file", f"{good}:a.rpm", "zypper", "-n", "install", "--", "a.rpm"],
                     ["trust", "--file", f"{good}:{pkg}", "rpm-import", pkg, "A" * 40]):
            self.assertNotEqual(self.main(argv), 0, argv)
            self.assertEqual(seen, [], argv)
        start = time.monotonic()
        self.assertNotEqual(self.main(["trust", "--file", f"{good}:{fifo}", "zypper", "-n", "install", "--", fifo]), 0)
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual(os.listdir(self.copies), [])

    def test_gone(self):
        """A file the window checked, moved away before the helper looks, may come back changed while zypper works."""
        gone = os.path.join(self.tmp, "gone.rpm")
        folder = os.path.join(self.tmp, "folder.rpm")
        os.mkdir(folder)
        for name in (gone, folder, os.path.join(self.tmp, "no", "such", "x.rpm"), os.path.relpath(gone, "/")):
            for args in (["install", "--allow-unsigned-rpm", "--", name], ["install", f"--from={name}", "vlc"],
                         ["remove", "--", name], ["addrepo", f"-r{name}"]):
                self.refused(["trust", "zypper", "-n", *args])
        self.refused(["trust", "zypper", "-n", "addrepo", gone, "mine"])
        self.assertEqual(self.main(["trust", "zypper", "-n", "addrepo", folder, "mine"]), 0)  # a repository
        for name in ("no-such-package", "/no-such-folder/x"):  # only root can make them
            self.assertEqual(self.main(["trust", "zypper", "-n", "install", "--", name]), 0)

    def test_limits(self):
        """What the caller's limits and signals do to zypper: nothing (own_limits)."""
        code = ("import importlib.machinery as m, importlib.util as u, resource, signal\n"
                f"l = m.SourceFileLoader('h', {os.path.join(TOP, 'helper', 'zypp-desk-helper')!r})\n"
                "h = u.module_from_spec(u.spec_from_loader('h', l)); l.exec_module(h)\n"
                "resource.setrlimit(resource.RLIMIT_FSIZE, (4096, resource.getrlimit(resource.RLIMIT_FSIZE)[1]))\n"
                "signal.signal(signal.SIGCHLD, signal.SIG_IGN); signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
                "signal.pthread_sigmask(signal.SIG_BLOCK, [signal.SIGTERM])\n"
                "h.own_limits()\n"
                "print(resource.getrlimit(resource.RLIMIT_FSIZE)[0] != 4096, signal.getsignal(signal.SIGCHLD).name,\n"
                "      signal.getsignal(signal.SIGINT) is signal.default_int_handler,\n"
                "      len(signal.pthread_sigmask(signal.SIG_BLOCK, [])))\n")
        out = subprocess.run([sys.executable, "-B", "-I", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.split(), ["True", "SIG_DFL", "True", "0"], out.stderr)

    def test_flatpak_names(self):
        base = ["run", "flatpak-system", "install", "--system", "--noninteractive", "-y", "--", "flathub"]
        for name in ("x.flatpakref", "org.example.App.flatpak", "r.flatpakrepo"):
            self.refused([*base, name])
        self.assertEqual(self.main([*base, "org.kde.kate"]), 0)

    def test_more_files(self):
        data = b"x" * 100
        pkg = os.path.join(self.tmp, "b.rpm")
        with open(pkg, "wb") as f:
            f.write(data)
        good = hashlib.sha256(data).hexdigest()
        other = os.path.join(self.tmp, "c.rpm")
        shutil.copy(pkg, other)
        for argv in (["run", "--file", f"{good}:{pkg}", "zypper", "-n", "install", "--", pkg],  # never through run
                     ["trust", "--file", f"{good}:{other}", "zypper", "-n", "install", "--", pkg],  # not its file
                     ["trust", "--file", f"{good}:{pkg}", "--file", f"{good}:{pkg}", "zypper", "-n", "install",
                      "--", pkg],  # twice
                     ["trust", "zypper", "-n", "install", "--", os.path.relpath(pkg, "/")]):  # relative, from '/'
            self.refused(argv)
        many = []
        for n in range(H.MAX_FILES + 1):
            many += ["--file", f"{good}:{self.tmp}/{n}.rpm"]
        self.refused(["trust", *many, "zypper", "-n", "install", "--", *[f"{self.tmp}/{n}.rpm" for n in range(33)]])
        # a file only root can change is taken as it is (its realpath), without a copy: 'zypper rm /usr/bin/x'
        exe = os.path.realpath(sys.executable)
        if not H.root_safe(exe):
            self.skipTest(f"{exe} is not a file only root can change here")
        self.assertEqual(self.main(["trust", "zypper", "-n", "remove", "--", exe]), 0)
        self.assertEqual(self.ran[0][-1], exe)
        self.assertFalse(H.root_safe(pkg))
        self.assertTrue(trust.root_safe(exe))
        self.assertFalse(trust.root_safe(pkg))

    def test_releasever_only_through_trust(self):
        saved = H.check_releasever
        H.check_releasever = lambda value: None  # as on Leap, with a newer release
        try:
            args = ["--releasever=16.1", "-n", "-v", "refresh"]
            self.assertIsNotNone(H.quick_reason("zypper", args))
            self.assertEqual(trust.kind("zypper", args), "release")
            self.refused(["run", "zypper", *args])
            self.assertEqual(self.main(["trust", "zypper", *args]), 0)
        finally:
            H.check_releasever = saved

    def test_umask_folder_mark(self):
        old = os.umask(0o077)
        try:
            self.assertEqual(self.main(["run", "zypper", "-n", "refresh"]), 0)
            self.assertEqual(os.umask(0o077), 0o022)
            self.assertEqual(os.getcwd(), "/")
        finally:
            os.umask(old)
        out = io.StringIO()
        saved = H.os.isatty
        H.os.isatty = lambda fd: fd == 0  # ssh -tt: the input is a terminal, the output a pipe
        try:
            with contextlib.redirect_stdout(out):
                self.main(["run", "zypper", "-n", "refresh"])
        finally:
            H.os.isatty = saved
        self.assertIn(H.HELPER_MARK, out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.main(["run", "zypper", "-n", "refresh"])
        self.assertNotIn(H.HELPER_MARK, out.getvalue())

    def test_old_window(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.refused(["--lang", "ca_ES.UTF-8", "zypper", "-n", "refresh"])
        self.assertIn("open it again", err.getvalue())

    def test_batch_arguments(self):
        mark = "ab" * 8
        one = ["--step", "4", "zypper", "-n", "refresh", "--force"]
        two = ["--step", "6", "--lang", "C", "zypper", "-n", "install", "vlc"]
        got_mark, steps = H.parse_batch([mark, *one, *two])
        self.assertEqual(got_mark, mark)
        self.assertEqual(steps, [one[2:], two[2:]])
        self.assertEqual([H.step_verb(s) for s in steps], ["zypper", "zypper"])
        self.assertEqual(H.step_verb(["--lang", "C", "--file", "x:y", "rpm-import", "k", "f"]), "rpm-import")
        for bad in ([mark, *one],  # one step: not a batch
                    ["AB" * 8, *one, *two], ["ab" * 4, *one, *two], [mark],  # the mark
                    [mark, *one, "--step", "9", "zypper"], [mark, *one, "--step", "0"],  # counts
                    [mark, *one, "--step", "²", "zypper"], [mark, *one, "--stepx", "1", "history"],
                    [mark, *one, "--step", "4", "trust", "zypper", "-n", "refresh"],  # a mode inside
                    [mark, *one, "--step", "3", "--batch", mark, "x"],
                    [mark] + one * (H.MAX_STEPS + 1)):
            with contextlib.redirect_stderr(io.StringIO()):
                self.refused(["trust", "--batch", *bad])
        os.environ[H.IN_BATCH] = "1"
        try:
            with contextlib.redirect_stderr(io.StringIO()):
                self.refused(["trust", "--batch", mark, *one, *two])  # a step of a batch is one command
        finally:
            del os.environ[H.IN_BATCH]

    def test_check_now_counts_sleep(self):
        prog = os.path.join(TOP, "helper", "zypp-desk-check-now")
        c = load("zypp_desk_check_now", prog)
        self.assertTrue(c.fresh(1000, 1000 + 300))
        self.assertFalse(c.fresh(1000, 1000 + 9 * 3600))  # the computer slept since
        self.assertFalse(c.fresh(2000, 1000))  # the clock was set back
        self.assertFalse(c.fresh(None, 1000))

    def test_check_now_answered(self):
        """A refresh that no repository answered leaves their lists untouched: one may ask again at once."""
        c = load("zypp_desk_check_now", os.path.join(TOP, "helper", "zypp-desk-check-now"))
        with tempfile.TemporaryDirectory() as raw:
            self.assertTrue(c.answered(1000, raw))  # no list at all: nothing to compare with
            self.assertTrue(c.answered(1000, os.path.join(raw, "none")))
            for name, rel, when in (("oss", "repodata/repomd.xml", 500), ("folder", "cookie", 600)):
                path = os.path.join(raw, name, rel)
                os.makedirs(os.path.dirname(path))
                open(path, "w").close()
                os.utime(path, (when, when))
            self.assertFalse(c.answered(1000, raw))
            os.utime(path, (1000, 1000))
            self.assertTrue(c.answered(1000, raw))

    def test_check_now_stamp(self):
        """systemd unloads the unit after a good run: the start time is kept in a file of root's (here, of whoever
        runs the tests) and only read back from a safe folder, never through a link."""
        prog = os.path.join(TOP, "helper", "zypp-desk-check-now")
        c = load("zypp_desk_check_now", prog)
        me = os.getuid()
        top = tempfile.mkdtemp(prefix="zypp-desk-stamp-")
        try:
            stamp = os.path.join(top, "run", "check-now.last")
            self.assertIsNone(c.read_stamp(stamp, owner=me))
            self.assertTrue(c.write_stamp(1000.7, stamp, owner=me))
            self.assertEqual(c.read_stamp(stamp, owner=me), 1000)
            self.assertEqual(oct(os.stat(os.path.dirname(stamp)).st_mode & 0o777), "0o755")
            self.assertIsNone(c.read_stamp(stamp, owner=me + 1))  # not the owner's
            self.assertEqual(c.newest(None, 1000, 900), 1000)
            self.assertIsNone(c.newest(None, None))
            os.chmod(os.path.dirname(stamp), 0o777)  # a folder others may write to: neither read nor written
            self.assertIsNone(c.read_stamp(stamp, owner=me))
            self.assertFalse(c.write_stamp(2000, stamp, owner=me))
            os.chmod(os.path.dirname(stamp), 0o755)
            os.unlink(stamp)
            other = os.path.join(top, "other")
            with open(other, "w") as f:
                f.write("5000\n")
            os.symlink(other, stamp)  # never through a link
            self.assertIsNone(c.read_stamp(stamp, owner=me))
            self.assertTrue(c.write_stamp(3000, stamp, owner=me))  # replaces the link itself
            self.assertFalse(os.path.islink(stamp))
            with open(other) as f:
                self.assertEqual(f.read(), "5000\n")
            self.assertEqual(c.read_stamp(stamp, owner=me), 3000)
            with open(stamp, "w") as f:
                f.write("soon\n")
            self.assertIsNone(c.read_stamp(stamp, owner=me))
        finally:
            shutil.rmtree(top, ignore_errors=True)

    def test_zypp_conf_minimum_speed(self):
        written = []
        saved = H.write_root_file
        H.write_root_file = lambda path, text, *a: written.append((path, text))
        try:
            H.zypp_conf(["download.min_download_speed=200000", "download.max_download_speed=0"])
            for bad in ("download.min_download_speed=2e5", "download.min_download_speed=-1",
                        "download.min_download_speed=" + "9" * 11, "download.min_download_speed_time=5"):
                with self.assertRaises(SystemExit, msg=bad):
                    H.zypp_conf([bad])
        finally:
            H.write_root_file = saved
        self.assertEqual(len(written), 1)
        self.assertEqual(written[0][0], H.ZYPP_DROPIN)
        self.assertIn("download.min_download_speed = 200000\n", written[0][1])

    def test_min_speed_only_while_zypper_runs(self):
        """--min-speed N: the drop-in is written just before zypper starts and deleted when it ends, also when it
        fails; only with a subcommand that downloads, and only a number in range."""
        events = []
        saved = H.write_root_file, H.remove_root_file, H.run_child, H.keep_mirror_lists
        H.write_root_file = lambda path, text, *a: events.append(("write", path, text))
        H.remove_root_file = lambda path: events.append(("remove", path))
        H.keep_mirror_lists = lambda: None

        def child(cmd, env):
            events.append(("zypper", cmd[1:]))
            sys.exit(8)
        H.run_child = child
        try:
            with self.assertRaises(SystemExit) as cm:
                H.run_zypper(["-n", "dup", "-d", "-l"], "C", 50000)
            self.assertEqual(cm.exception.code, 8)
            self.assertEqual([e[0] for e in events], ["write", "zypper", "remove"])
            self.assertEqual(events[0][1], H.SPEED_DROPIN)
            self.assertIn("download.min_download_speed = 50000\n", events[0][2])
            self.assertEqual(events[2][1], H.SPEED_DROPIN)
            events.clear()
            with self.assertRaises(SystemExit):
                H.run_zypper(["-n", "install", "--", "vim"], "C")
            self.assertEqual([e[0] for e in events], ["zypper"])  # none without --min-speed
            events.clear()
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    H.run_zypper(["-n", "refresh"], "C", 50000)  # it downloads no package
            self.assertEqual(events, [])
            for bad in ("0", "999", "10000001", "5e4", "-1", "５００００", ""):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit, msg=bad):
                    H.check_min_speed(bad)
            self.assertEqual(H.check_min_speed("200000"), 200000)
        finally:
            H.write_root_file, H.remove_root_file, H.run_child, H.keep_mirror_lists = saved
        self.assertEqual(H.step_verb(["--lang", "C", "--min-speed", "50000", "zypper", "dup"]), "zypper")
        self.assertTrue(H.SPEED_DROPIN.startswith("/etc/zypp/zypp.conf.d/99-"))

    def test_keep_auto(self):
        """--keep-auto: the names that were in libzypp's list before zypper ran, that it took out of it and that are
        still installed go back; nothing else joins it, and only install and update take the option."""
        folder = tempfile.mkdtemp(prefix="zypp-desk-test-")
        path, me = os.path.join(folder, "AutoInstalled"), os.getuid()
        saved = H.auto_names, H.run_child, H.keep_mirror_lists, H.still_installed, H.write_root_file, H.keep_auto
        real_names, real_keep = H.auto_names, H.keep_auto
        try:
            with open(path, "w") as f:
                f.write("# generated\n#\nliba1\nlibb2\nlibgone3\n")
            H.still_installed = lambda names: set(names) - {"libgone3"}
            H.auto_names = lambda p=path, owner=me: real_names(p, owner)
            H.keep_auto = lambda before: real_keep(before, path, me)
            H.keep_mirror_lists = lambda: None

            def child(cmd, env):  # what libzypp does: the names of the command leave the list
                with open(path, "w") as f:
                    f.write("# generated later\n#\nnewdep9\n")
                sys.exit(0)
            H.run_child = child
            with self.assertRaises(SystemExit) as cm:
                H.run_zypper(["-n", "update", "-l", "--", "liba1", "libb2", "libgone3", "mine"], "C", keep=True)
            self.assertEqual(cm.exception.code, 0)
            with open(path) as f:
                self.assertEqual(f.read(), "# generated later\n#\nliba1\nlibb2\nnewdep9\n")
            with self.assertRaises(SystemExit):  # without the option: as libzypp leaves it
                H.run_zypper(["-n", "update", "--", "liba1"], "C")
            with open(path) as f:
                self.assertEqual(f.read(), "# generated later\n#\nnewdep9\n")
            for args in (["-n", "dup"], ["-n", "remove", "--", "liba1"], ["refresh"]):
                with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit, msg=args) as cm:
                    H.run_zypper(args, "C", keep=True)
                self.assertEqual(cm.exception.code, 2)
            os.symlink(path, path + ".link")  # never through a link, never a file of somebody else
            self.assertEqual(real_names(path + ".link", me), (None, set()))
            self.assertEqual(real_names(path, me + 1), (None, set()))
        finally:
            (H.auto_names, H.run_child, H.keep_mirror_lists, H.still_installed, H.write_root_file,
             H.keep_auto) = saved
            shutil.rmtree(folder, ignore_errors=True)
        self.assertEqual(H.step_verb(["--lang", "C", "--keep-auto", "zypper", "update"]), "zypper")
        self.assertEqual(H.still_installed({"rpm", "zz-not-a-package"}), {"rpm"})

    def test_check_now_tidies_the_web_repository(self):
        """Only when there is a repository of root's with something in it, with no word of the caller's, and whatever
        the helper answers."""
        c = load("zypp_desk_check_now", os.path.join(TOP, "helper", "zypp-desk-check-now"))
        top = tempfile.mkdtemp(prefix="zypp-desk-tidy-")
        try:
            folder, said = os.path.join(top, "web-programs"), os.path.join(top, "said")
            helper = os.path.join(top, "helper")
            with open(helper, "w") as f:
                f.write(f'#!/bin/sh\nprintf "%s|" "$@" "$PATH" "$(pwd)" > {said}\nexit 3\n')
            os.chmod(helper, 0o755)
            me = os.getuid()
            self.assertFalse(c.tidy(helper, folder, me))  # no repository
            os.mkdir(folder, 0o755)
            os.chmod(folder, 0o755)
            self.assertFalse(c.tidy(helper, folder, me))  # nothing in it
            with open(os.path.join(folder, "a-1-1.noarch.rpm"), "w") as f:
                f.write("x")
            os.chmod(folder, 0o777)
            self.assertFalse(c.tidy(helper, folder, me))  # others can write it: not the protected repository
            os.chmod(folder, 0o755)
            self.assertFalse(c.tidy(helper, folder, me + 1))  # not root's
            self.assertFalse(os.path.exists(said))
            self.assertTrue(c.tidy(helper, folder, me))
            with open(said) as f:
                self.assertEqual(f.read().split("|")[:3], ["run", "web-keep", c.ENV["PATH"]])
            self.assertFalse(c.tidy(os.path.join(top, "nothing"), folder, me))  # no helper: the refresh goes on
        finally:
            shutil.rmtree(top, ignore_errors=True)
        self.assertEqual(c.WEB_REPO, H.WEB_REPO)
        self.assertEqual(os.path.basename(c.HELPER), "zypp-desk-helper")

    def test_check_now_takes_no_arguments(self):
        prog = os.path.join(TOP, "helper", "zypp-desk-check-now")
        p = subprocess.run([sys.executable, "-I", prog, "--now"], capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


class Session(unittest.TestCase):
    """zypp-desk-helper session, "as root" through a small driver that loads the real helper (geteuid 0, a zypper that
    only writes what it was asked). Each step of the session is that driver again, as a child."""
    MARK = "0123456789abcdef" * 2
    silence = 300

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="zypp-desk-test-")
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.zypper, self.journal, self.slept, self.wrote, self.looked = (os.path.join(self.dir, n) for n in (
            "zypper", "journal", "slept", "wrote", "looked"))
        with open(self.zypper, "w") as f:
            f.write(f"""#!/usr/bin/python3 -I
import signal, sys, time
hits = []
if "talks" in sys.argv:  # like zypper in the middle of its packages: a line now and then, and SIGPIPE and SIGHUP end it
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    for i in range(10):
        print("package", i, flush=True)
        time.sleep(0.1)
    open({self.wrote!r}, "w").write("to the end")
    sys.exit(0)
signal.signal(signal.SIGINT, lambda *_: hits.append(1))
print("FAKE", *sys.argv[1:], flush=True)
if "slow" in sys.argv:
    end = time.monotonic() + 20
    while not hits and time.monotonic() < end:
        time.sleep(0.02)
    time.sleep(0.6)
    print("SIGINT", len(hits), flush=True)
    sys.exit(105)
sys.exit(4 if "fails" in sys.argv else 0)
""")
        os.chmod(self.zypper, 0o755)
        self.driver = os.path.join(self.dir, "driver.py")
        with open(self.driver, "w") as f:
            f.write(f"""import importlib.machinery, importlib.util, sys
loader = importlib.machinery.SourceFileLoader("h", {os.path.join(TOP, 'helper', 'zypp-desk-helper')!r})
H = importlib.util.module_from_spec(importlib.util.spec_from_loader("h", loader))
loader.exec_module(H)
H.os.geteuid = lambda: 0
H.ZYPPER, H.__file__, H.SESSION_IDLE = {self.zypper!r}, {self.driver!r}, (1, 86400)
H.forget_speed_dropin = H.keep_mirror_lists = lambda *a, **k: None
import os, syslog, time
syslog.syslog = lambda _level, text: open({self.journal!r}, "a").write(text + "\\n")  # not in this computer's journal
H.SESSION_SILENCE = {self.silence}
clock = time.clock_gettime

def clock_gettime(c):
    now = clock(c) + (3600 if os.path.exists({self.slept!r}) else 0)  # the computer slept an hour
    open({self.looked!r}, "w").close()
    return now

time.clock_gettime = clock_gettime
H.main(sys.argv[1:])
""")

    def start(self, *args, stdin=None):
        import socket
        ours, theirs = (None, stdin) if stdin is not None else socket.socketpair()
        p = subprocess.Popen([sys.executable, "-I", self.driver, "session", *args], stdin=theirs,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        if ours is not None:
            theirs.close()
            self.addCleanup(ours.close)
        return p, ours

    def say(self, sock, *orders):
        import json
        for o in orders:
            sock.sendall(json.dumps(o).encode() + b"\n")

    def until(self, p, word):
        """The lines up to the helper's line that says word."""
        lines = []
        for raw in p.stdout:
            lines.append(raw.decode().rstrip())
            if lines[-1] == f"==== ZYPP DESK {self.MARK} {word} ====":
                return lines
        self.fail(f"{word} never came: {lines}")

    def test_steps_one_by_one(self):
        p, s = self.start()
        self.say(s, self.MARK)
        self.until(p, "READY")
        self.say(s, ["run", "--lang", "C", "zypper", "-n", "install", "--", "vlc"])
        self.assertTrue(any(line.startswith("FAKE") and line.endswith("install -- vlc")
                            for line in self.until(p, "DONE 0")))
        self.say(s, ["run", "zypper", "-n", "install", "--", "fails"])
        self.until(p, "DONE 4")  # its own exit code, and the session goes on
        # the usual path refuses here too what it refuses alone, and trust what is never accepted
        self.say(s, ["run", "zypper", "-n", "addrepo", "https://example.org/x", "x"])
        self.assertTrue(any("refused through the quick path" in line for line in self.until(p, "DONE 2")))
        self.say(s, ["trust", "zypper", "--root", "/x", "-n", "install", "vlc"])
        self.assertFalse(any(line.startswith("FAKE") for line in self.until(p, "DONE 2")))
        names = [f"package-{i}" for i in range(20000)]  # an update of the whole system, by name
        self.say(s, ["run", "zypper", "-n", "install", "--", *names])
        self.assertTrue(any(line.endswith("package-19999") for line in self.until(p, "DONE 0")))
        self.say(s, "end")
        self.assertEqual(p.wait(10), 0)

    def test_closes_with_the_window(self):
        p, s = self.start()
        self.say(s, self.MARK)
        self.until(p, "READY")
        self.say(s, ["run", "zypper", "-n", "refresh"])
        s.close()  # the step that runs ends, and then the session
        self.until(p, "DONE 0")
        self.assertEqual(p.wait(10), 0)

    def test_stop_reaches_the_step_once(self):
        p, s = self.start()
        self.say(s, self.MARK)
        self.until(p, "READY")
        self.say(s, ["run", "zypper", "-n", "install", "--", "slow"])
        for raw in p.stdout:
            if raw.startswith(b"FAKE"):
                break
        self.say(s, "stop", "stop", "stop")  # a second SIGINT would make zypper give up half-way
        self.assertIn("SIGINT 1", self.until(p, "DONE 105"))
        self.say(s, "stop", ["run", "zypper", "-n", "refresh"])  # with nothing running it stops nothing
        self.until(p, "DONE 0")

    def test_idle(self):
        p, s = self.start("--idle", "1")
        self.say(s, self.MARK)
        self.until(p, "CLOSED")
        self.assertEqual(p.wait(10), 0)

    def test_idle_counts_sleep(self):
        """The computer slept longer than --idle: the first order after it does not run."""
        p, s = self.start("--idle", "900")
        self.say(s, self.MARK)
        self.until(p, "READY")
        self.assertTrue(self.wait_for(self.looked))  # it counts the time from here: slept before that would not count
        open(self.slept, "w").close()
        self.say(s, ["run", "zypper", "-n", "refresh"])
        self.assertFalse(any("FAKE" in line for line in self.until(p, "CLOSED")))
        self.assertEqual(p.wait(10), 0)

    def test_journal_has_every_command_whole(self):
        p, s = self.start()
        self.say(s, self.MARK)
        self.until(p, "READY")
        names = [f"package-{i}" for i in range(400)]
        self.say(s, ["run", "zypper", "-n", "install", "--", *names], ["run", "zypper", "-n", "install", "--", "fails"])
        self.until(p, "DONE 4")
        self.say(s, "end")
        self.assertEqual(p.wait(10), 0)
        with open(self.journal) as f:
            lines = [line.rstrip("\n").split(": ", 1)[1] for line in f]
        self.assertEqual((lines[0], lines[-1]), ("administrator session opened", "administrator session closed"))
        parts = [line for line in lines if " of " in line.split("=")[0]]
        self.assertGreater(len(parts), 1)
        self.assertTrue(parts[0].startswith(f"COMMAND (1 of {len(parts)})=run zypper"))
        self.assertEqual("".join(line.split("=", 1)[1] for line in parts),
                         " ".join(["run zypper -n install --", *names]))
        self.assertEqual([line for line in lines if line.startswith("it ended")],
                         ["it ended with exit code 0", "it ended with exit code 4"])

    def wait_for(self, path, seconds=10):
        end = time.monotonic() + seconds
        while not os.path.exists(path) and time.monotonic() < end:
            time.sleep(0.05)
        return os.path.exists(path)

    def test_window_killed_in_the_middle(self):
        """Nobody reads the output any more: the step goes on to its end, and then the session closes."""
        p, s = self.start()
        self.say(s, self.MARK)
        self.until(p, "READY")
        self.say(s, ["run", "zypper", "-n", "install", "--", "talks"])
        for raw in p.stdout:
            if raw.startswith(b"package 1"):
                break
        p.stdout.close()
        s.close()
        self.assertTrue(self.wait_for(self.wrote))
        self.assertEqual(p.wait(10), 0)
        with open(self.journal) as f:
            self.assertIn("administrator session closed", f.read())

    def test_connection_cut_in_the_middle(self):
        """From afar, when the connection is cut the terminal there goes away: SIGHUP to everything in it. Alone and
        in a session, the step goes on to its end."""
        import json
        import pty
        for alone in (True, False):
            argv = [sys.executable, "-I", self.driver] + (["run", "zypper", "-n", "install", "--", "talks"] if alone
                                                          else ["session"])
            r, w = os.pipe()
            pid, tty = pty.fork()
            if not pid:
                os.dup2(w, 1)
                os.dup2(w, 2)
                os.execv(argv[0], argv)
            os.close(w)
            with os.fdopen(r, "rb") as out:
                self.assertEqual(out.readline().decode().rstrip(), H.HELPER_MARK)
                if not alone:
                    os.write(tty, json.dumps(self.MARK).encode() + b"\n")
                    self.assertIn(b"READY", out.readline())
                    os.write(tty, json.dumps(["run", "zypper", "-n", "install", "--", "talks"]).encode() + b"\n")
                for raw in out:
                    if raw.startswith(b"package 1"):
                        break
                self.assertFalse(os.path.exists(self.wrote))
                os.close(tty)  # the terminal is gone: the kernel sends SIGHUP
            self.assertTrue(self.wait_for(self.wrote), "alone" if alone else "session")
            self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 0)
            os.unlink(self.wrote)

    def test_stop_at_any_moment(self):
        """"Stop now" in the first instants of a step: it ends (105, or 130 when zypper had not started), and no zypper
        is left alone."""
        # a shell: Python says 1 when SIGINT comes while it starts. No $(…) in it: bash loses a SIGINT that comes then
        with open(self.zypper, "w") as f:
            f.write("#!/bin/sh\ntrap 'exit 105' INT\ni=0\nwhile [ $i -lt 200 ]; do sleep 0.05; i=$((i+1)); done\n")
        p, s = self.start()
        self.say(s, self.MARK)
        self.until(p, "READY")
        for i in range(40):
            self.say(s, ["run", "zypper", "-n", "install", "--", "slow"])
            time.sleep(0.03 + i * 0.001)
            self.say(s, "stop")
            for raw in p.stdout:
                self.assertNotIn(b"Traceback", raw)
                if b" DONE " in raw:
                    self.assertIn(raw.split()[-2], (b"105", b"130"))
                    break
            self.assertEqual(running(self.zypper), [])

    def test_refuses(self):
        r, w = os.pipe()  # any program of the user could write to it: /proc/<pid>/fd
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        p, _s = self.start(stdin=r)
        self.assertIn(b"other programs can write", p.stdout.read())
        self.assertEqual(p.wait(10), 2)
        for args in (["--idle"], ["--idle", "0"], ["--idle", "x"], ["--idle", "999999"], ["zypper", "-n", "ref"]):
            p, _s = self.start(*args)
            self.assertEqual(p.wait(10), 2, args)
        p, s = self.start()  # no mark first
        self.say(s, ["run", "zypper", "-n", "refresh"])
        self.assertEqual(p.wait(10), 2)
        self.assertNotIn(b"FAKE", p.stdout.read())
        for bad in ("other", 3, [], ["run"], ["zypper", "-n", "refresh"], ["session", "x"], ["run", "trust", "history"],
                    ["trust", "--batch", self.MARK], ["trust", "session"], ["run", "zypper", 1], {"a": 1}):
            p, s = self.start()
            self.say(s, self.MARK, bad)
            self.assertEqual(p.wait(10), 2, bad)
            self.assertNotIn(b"FAKE", p.stdout.read())

    def test_socket_cannot_be_opened_from_outside(self):
        """What private_input counts on: /proc/<pid>/fd/<n> of a socket cannot be opened, that of a pipe can."""
        import socket
        a, b = socket.socketpair()
        r, w = os.pipe()
        try:
            with self.assertRaises(OSError):
                os.open(f"/proc/self/fd/{a.fileno()}", os.O_WRONLY)
            os.close(os.open(f"/proc/self/fd/{w}", os.O_WRONLY))
        finally:
            a.close(), b.close(), os.close(r), os.close(w)

    def test_terminal(self):
        """From afar its input is a terminal: a long order arrives whole, and nothing is shown back."""
        import json
        import pty
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        p, _s = self.start(stdin=theirs)
        os.close(theirs)
        lines = [p.stdout.readline()]
        self.assertEqual(lines[0].decode().rstrip(), H.HELPER_MARK)
        # the window writes its mark only after that line
        os.write(ours, json.dumps(self.MARK).encode() + b"\n")
        self.until(p, "READY")
        data = json.dumps(["run", "zypper", "-n", "install", "--", *(f"package-{i}" for i in range(1500))]).encode()
        self.assertGreater(len(data), 4096)
        data += b"\n"
        while data:
            data = data[os.write(ours, data[:1024]):]
        self.assertTrue(any(line.endswith("package-1499") for line in self.until(p, "DONE 0")))

    def test_terminal_without_a_word(self):
        """From afar the end of the window does not reach the terminal: silence is its end, unless it says "here"."""
        import json
        import pty
        with open(self.driver) as f:
            text = f.read()
        with open(self.driver, "w") as f:
            f.write(text.replace("SESSION_SILENCE = 300", "SESSION_SILENCE = 1.5"))
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        p, _s = self.start(stdin=theirs)
        os.close(theirs)
        p.stdout.readline()
        os.write(ours, json.dumps(self.MARK).encode() + b"\n")
        self.until(p, "READY")
        for _i in range(5):
            time.sleep(0.5)
            os.write(ours, b'"here"\n')
        self.assertIsNone(p.poll())
        self.assertEqual(p.wait(10), 0)


class MirrorsDrop(unittest.TestCase):
    """mirrors-drop and keep_mirror_lists in a scratch folder, owned by whoever runs the tests (owner=)."""

    OSS = "http://mirror.waft.cc/tumbleweed/repo/oss/"
    GOOD = "http://mirror.rtin.bz/opensuse/tumbleweed/repo/oss/"

    def setUp(self):
        self.top = tempfile.mkdtemp(prefix="zypp-desk-mirrors-")
        self.raw = os.path.join(self.top, "raw")
        self.kept = os.path.join(self.top, "cache", "mirrorlists.json")
        os.makedirs(os.path.join(self.top, "cache"))
        self.me = os.getuid()

    def tearDown(self):
        shutil.rmtree(self.top, ignore_errors=True)

    def lst(self, alias, urls):
        folder = os.path.join(self.raw, alias)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, "mirrorlist")
        with open(path, "w") as f:
            f.write("[" + ",".join('{"prio":%d,"url":"%s"}' % (i, u.replace("/", "\\/"))
                                   for i, u in enumerate(urls)) + "]")
        with open(path + ".cookie", "w") as f:
            f.write("cookie")
        return path

    def drop(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            H.mirrors_drop(list(args), raw=self.raw, kept=self.kept, owner=self.me)
        return out.getvalue()

    def urls(self, path):
        import json
        with open(path) as f:
            return [it["url"] for it in json.load(f)]

    def test_takes_out_only_what_is_named(self):
        p = self.lst("openSUSE:repo-oss", [self.GOOD, self.OSS, self.GOOD + "x/"])
        said = self.drop("openSUSE:repo-oss", self.OSS)
        self.assertEqual(self.urls(p), [self.GOOD, self.GOOD + "x/"])
        self.assertIn("without mirror.waft.cc", said)
        with open(p + ".cookie") as f:
            self.assertEqual(f.read(), "cookie")  # libzypp's cookie stays: the list is still the one of its URL
        self.assertEqual(os.stat(p).st_mode & 0o777, 0o644)

    def test_never_adds_and_leaves_a_list_without_them(self):
        p = self.lst("KDE-Extra", [self.GOOD])
        before = pathlib.Path(p).read_text()
        said = self.drop("KDE-Extra", self.OSS)
        self.assertEqual(pathlib.Path(p).read_text(), before)
        self.assertIn("not in its list now", said)
        self.assertFalse(os.path.exists(self.kept))

    def test_every_mirror_out_leaves_an_empty_list(self):
        p = self.lst("home_fstrba", [self.GOOD, self.OSS])
        self.drop("home_fstrba", self.GOOD, "home_fstrba", self.OSS)
        self.assertEqual(self.urls(p), [])  # zypper then uses the repository's own address only

    def test_refuses_bad_arguments(self):
        self.lst("a", [self.OSS])
        for bad in ([], ["a"], ["../etc", self.OSS], ["a/b", self.OSS], [".hidden", self.OSS], ["a", "file:///etc/x"],
                    ["a", "http://x y/"], ["a", "plugin:/x"], ["a", self.OSS, "b"],
                    ["a", self.OSS] * (H.MAX_DROPS + 1)):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                H.mirrors_drop(bad, raw=self.raw, kept=self.kept, owner=self.me)

    def test_leaves_what_is_not_libzypps_list(self):
        folder = os.path.join(self.raw, "linked")
        os.makedirs(folder)
        target = os.path.join(self.top, "elsewhere.json")
        with open(target, "w") as f:
            f.write('[{"url":"%s"}]' % self.OSS)
        os.symlink(target, os.path.join(folder, "mirrorlist"))
        said = self.drop("linked", self.OSS)
        self.assertIn("stays as it is", said)
        self.assertEqual(pathlib.Path(target).read_text(), '[{"url":"%s"}]' % self.OSS)  # never written through the link
        bad = self.lst("notjson", [self.OSS])
        with open(bad, "w") as f:
            f.write('{"url": "%s"}' % self.OSS)
        self.assertIn("stays as it is", self.drop("notjson", self.OSS))
        self.assertIn("stays as it is", self.drop("missing", self.OSS))

    def test_its_record_keeps_the_copies_folder_closed(self):
        """The record goes in COPIES, which take_files refuses when others can open it (review of 1.2.0): made 0700
        when missing, closed again when it was left open."""
        os.rmdir(os.path.join(self.top, "cache"))
        self.lst("a", [self.GOOD, self.OSS])
        self.drop("a", self.OSS)
        self.assertEqual(os.stat(os.path.dirname(self.kept)).st_mode & 0o777, 0o700)
        os.chmod(os.path.dirname(self.kept), 0o755)
        self.lst("a", [self.GOOD, self.OSS])
        self.drop("a", self.OSS)
        self.assertEqual(os.stat(os.path.dirname(self.kept)).st_mode & 0o777, 0o700)

    def test_a_list_nested_too_deep_stays_as_it_is(self):
        p = self.lst("deep", [self.OSS])
        with open(p, "w") as f:
            f.write("[" * 100000 + "]" * 100000)
        self.assertIn("stays as it is", self.drop("deep", self.OSS))

    def test_keeps_its_lists_fresh_for_two_hours(self):
        p = self.lst("openSUSE:repo-oss", [self.GOOD, self.OSS])
        self.drop("openSUSE:repo-oss", self.OSS)
        old = time.time() - 3600
        os.utime(p, (old, old))
        H.keep_mirror_lists(raw=self.raw, kept=self.kept, owner=self.me)
        self.assertGreater(os.stat(p).st_mtime, time.time() - 60)  # fresh again
        # zypper downloaded the list again meanwhile: not ours any more, left alone and forgotten
        self.lst("openSUSE:repo-oss", [self.OSS, self.GOOD])
        os.utime(p, (old, old))
        H.keep_mirror_lists(raw=self.raw, kept=self.kept, owner=self.me)
        self.assertLess(os.stat(p).st_mtime, time.time() - 1800)
        self.assertFalse(os.path.exists(self.kept))
        # two hours later: forgotten, even if it is still ours
        self.drop("openSUSE:repo-oss", self.OSS)
        import json
        with open(self.kept) as f:
            rec = json.load(f)
        rec["openSUSE:repo-oss"]["until"] = time.time() - 1
        with open(self.kept, "w") as f:
            json.dump(rec, f)
        os.utime(p, (old, old))
        H.keep_mirror_lists(raw=self.raw, kept=self.kept, owner=self.me)
        self.assertLess(os.stat(p).st_mtime, time.time() - 1800)

    def test_quick_path(self):
        self.assertIsNone(H.quick_reason("mirrors-drop", ["openSUSE:repo-oss", self.OSS]))
        self.assertIsNone(trust.kind("mirrors-drop", ["openSUSE:repo-oss", self.OSS]))


class WebKeep(unittest.TestCase):
    """web-keep and web_tidy in a scratch folder, owned by whoever runs the tests (owner=), with real package files
    (written by zypp_desk/rpmwrite.py, read by the real rpm) and a made-up answer of what is installed."""

    def setUp(self):
        from zypp_desk import rpmwrite
        self.top = tempfile.mkdtemp(prefix="zypp-desk-web-")
        self.repo = os.path.join(self.top, "web-programs")
        self.mine = os.path.join(self.top, "mine")
        os.makedirs(self.repo, 0o755)
        os.chmod(self.repo, 0o755)
        self.me = os.getuid()
        self.a1 = rpmwrite.write(self.mine, name="alpha", version="1.0", release="1", summary="a", description="a")
        self.a2 = rpmwrite.write(self.mine, name="alpha", version="2.0", release="1", summary="a", description="a")
        self.b1 = rpmwrite.write(self.mine, name="beta", version="1.0", release="1", summary="b", description="b")
        self.have = {}

    def tearDown(self):
        shutil.rmtree(self.top, ignore_errors=True)

    def sha(self, path):
        return H.package_row(path, True)[1]

    def installed(self, names):
        return None if self.have is None else {n: set(v) for n, v in self.have.items() if n in names}

    def keep(self, *paths):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            H.web_keep({p: p for p in paths}, self.repo, self.me, installed=self.installed)
        return out.getvalue()

    def tidy(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return H.web_tidy(self.repo, self.me, installed=self.installed)

    def files(self):
        return sorted(os.listdir(self.repo))

    def test_reads_a_package_file(self):
        name, sha, file_name = H.package_row(self.a1, True)
        self.assertEqual((name, file_name), ("alpha", "alpha-1.0-1.noarch.rpm"))
        self.assertRegex(sha, "^[0-9a-f]{64}$")
        self.assertNotEqual(sha, self.sha(self.a2))
        self.assertIsNone(H.package_row(os.path.join(self.mine, "nothing.rpm"), True))
        text = os.path.join(self.mine, "text.rpm")
        with open(text, "w") as f:
            f.write("not a package\n")
        self.assertIsNone(H.package_row(text, True))
        self.assertIsNone(H.package_row(text, False))

    def test_what_rpm_must_say_of_the_digests(self):
        name = "/x/a-1-1.noarch.rpm:\n"
        self.assertTrue(H.sound(name + "    Header SHA256 digest: OK\n    Payload SHA256 digest: OK\n"))
        self.assertTrue(H.sound(name + "    Header SHA256 digest: OK\n    Header SHA1 digest: OK\n"
                                       "    Payload SHA256 digest: OK\n    MD5 digest: OK\n"))
        self.assertTrue(H.sound(name + "    Header SHA3-256 digest: OK\n    Payload SHA512 ALT digest: OK\n"))
        for said in (None, "", name,
                     name + "    Header SHA1 digest: OK\n    MD5 digest: OK\n",  # a package from before rpm 4.14
                     name + "    Header SHA256 digest: OK\n    MD5 digest: OK\n",  # nothing strong on the contents
                     name + "    Header SHA1 digest: OK\n    Payload SHA256 digest: OK\n",
                     name + "    Header SHA256 digest: OK\n    Payload SHA256 digest: BAD (Expected a Got b)\n",
                     name + "    Header SHA256 digest: OK\n    Payload SHA256 digest: OK\n    MD5 digest: BAD\n",
                     name + "    Header SHA256 digest: OK\n    Payload SHA256 digest: OK\n    something new\n",
                     name + "    Header SHA256 digest: NOTFOUND\n    Payload SHA256 digest: OK\n",
                     name + "    x Header SHA256 digest: OK\n    Payload SHA256 digest: OK x: OK\n"):
            self.assertFalse(H.sound(said), said)

    def test_a_changed_file_is_not_the_package(self):
        """The header of the installed package with other contents, or with one bit changed anywhere: refused."""
        with open(self.a1, "rb") as f:
            good = f.read()
        with open(self.a2, "rb") as f:
            other = f.read()
        self.have = {"alpha": {self.sha(self.a1)}}
        for n, at in enumerate((len(good) - 1, len(good) // 2, 200)):
            bad = bytearray(good)
            bad[at] ^= 0x01
            path = os.path.join(self.mine, f"changed-{n}.rpm")
            with open(path, "wb") as f:
                f.write(bad)
            self.assertIsNone(H.package_row(path, True), at)
            self.assertIn("not kept", self.keep(path))
        # the first package's lead, signature header and header, and then the contents of the other one
        import struct

        def end_of_headers(data):
            pos = 96
            for pad in (True, False):
                n, size = struct.unpack(">II", data[pos + 8:pos + 16])
                pos += 16 + 16 * n + size
                if pad:
                    pos += -pos % 8
            return pos

        mixed = os.path.join(self.mine, "mixed.rpm")
        with open(mixed, "wb") as f:
            f.write(good[:end_of_headers(good)] + other[end_of_headers(other):] + b"more")
        self.assertIsNone(H.package_row(mixed, True))
        self.assertIn("not kept", self.keep(mixed))
        self.assertEqual(self.files(), [])

    def test_only_what_is_installed_goes_in(self):
        self.have = {"alpha": {self.sha(self.a1)}}
        said = self.keep(self.a1, self.a2, self.b1)
        self.assertEqual(self.files(), ["alpha-1.0-1.noarch.rpm"])
        self.assertIn("not the package of alpha that is installed", said)
        self.assertIn("not the package of beta that is installed", said)
        with open(self.a1, "rb") as f, open(os.path.join(self.repo, "alpha-1.0-1.noarch.rpm"), "rb") as g:
            self.assertEqual(f.read(), g.read())
        st = os.lstat(os.path.join(self.repo, "alpha-1.0-1.noarch.rpm"))
        self.assertEqual(st.st_mode & 0o777, 0o644)
        self.assertEqual(st.st_nlink, 1)  # a copy of root's, never another name of the user's file

    def test_the_name_in_the_repository_is_the_packages_own(self):
        self.have = {"alpha": {self.sha(self.a1)}}
        odd = os.path.join(self.mine, "..beta-9.9-9.noarch.rpm")
        shutil.copy(self.a1, odd)
        self.keep(odd)
        self.assertEqual(self.files(), ["alpha-1.0-1.noarch.rpm"])

    def test_an_update_takes_the_old_file_out(self):
        self.have = {"alpha": {self.sha(self.a1)}, "beta": {self.sha(self.b1)}}
        self.keep(self.a1, self.b1)
        self.assertEqual(self.files(), ["alpha-1.0-1.noarch.rpm", "beta-1.0-1.noarch.rpm"])
        self.have = {"alpha": {self.sha(self.a2)}}  # alpha was updated outside, beta removed
        self.assertEqual(list(self.tidy()), [])
        self.assertEqual(self.files(), [])
        self.keep(self.a2)
        self.assertEqual(self.files(), ["alpha-2.0-1.noarch.rpm"])

    def test_tidy_takes_out_what_is_not_a_package_of_ours(self):
        self.have = {"alpha": {self.sha(self.a1)}}
        self.keep(self.a1)
        for name, data in (("notes.txt", b"x"), (".alpha-1.0-1.noarch.rpm.part", b"half"), ("fake-1-1.noarch.rpm", b"x")):
            with open(os.path.join(self.repo, name), "wb") as f:
                f.write(data)
        shutil.copy(self.b1, os.path.join(self.repo, "renamed-1.0-1.noarch.rpm"))  # (not under its own name)
        os.symlink(self.a2, os.path.join(self.repo, "alpha-2.0-1.noarch.rpm"))
        os.mkdir(os.path.join(self.repo, "folder"))
        self.tidy()
        self.assertEqual(self.files(), ["alpha-1.0-1.noarch.rpm", "folder"])
        self.assertTrue(os.path.exists(self.a2))  # the link went, not what it named

    def test_nothing_is_touched_when_rpm_cannot_be_asked(self):
        self.have = {"alpha": {self.sha(self.a1)}}
        self.keep(self.a1)
        self.have = None
        self.tidy()
        self.assertEqual(self.files(), ["alpha-1.0-1.noarch.rpm"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.keep(self.b1)
        self.assertEqual(self.files(), ["alpha-1.0-1.noarch.rpm"])

    def test_rpm_that_answers_nothing_is_no_answer(self):
        """The real question: rpm is asked for itself too, and no word about it means that it could not be asked."""
        real = subprocess.run

        def silent(cmd, **kw):
            if cmd[:2] == [H.RPM, "-q"]:
                return subprocess.CompletedProcess(cmd, 1, "", "error: cannot open Packages database")
            return real(cmd, **kw)

        H.subprocess.run = silent
        try:
            self.assertIsNone(H.installed_headers({"alpha"}))
        finally:
            H.subprocess.run = real

    def test_zypper_sees_the_change(self):
        """The folder's time, in whole seconds, moves on with every change."""
        self.have = {"alpha": {self.sha(self.a1)}}
        os.utime(self.repo, (2_000_000_000, 2_000_000_000))  # read by zypper "now", in a second that is not over
        self.keep(self.a1)
        self.assertGreater(int(os.lstat(self.repo).st_mtime), 2_000_000_000)
        os.utime(self.repo, (2_000_000_100, 2_000_000_100))
        self.have = {}
        self.tidy()
        self.assertGreater(int(os.lstat(self.repo).st_mtime), 2_000_000_100)

    def test_the_folder_must_be_closed_to_the_others(self):
        os.chmod(self.repo, 0o777)
        with self.assertRaises(OSError):
            H.web_folder(self.repo, self.me)
        os.chmod(self.repo, 0o755)
        self.assertEqual(H.web_folder(self.repo, self.me), self.repo)
        link = os.path.join(self.top, "link")
        os.symlink(self.repo, link)
        with self.assertRaises(OSError):
            H.web_folder(link, self.me)
        new = os.path.join(self.top, "new", "web-programs")
        self.assertEqual(H.web_folder(new, self.me), new)
        self.assertEqual(os.lstat(new).st_mode & 0o777, 0o755)

    def test_files_only_with_their_sha_and_only_through_trust(self):
        self.assertIsNone(H.quick_reason("web-keep", []))
        self.assertIsNone(trust.kind("web-keep", []))
        self.assertTrue(H.quick_reason("web-keep", [self.a1]))
        self.assertEqual(trust.kind("web-keep", [self.a1]), "file")
        with open(self.a1, "rb") as f:
            sha = hashlib.sha256(f.read()).hexdigest()
        real, cwd, mask = H.os.geteuid, os.getcwd(), os.umask(0o022)
        H.os.geteuid = lambda: 0  # main()'s checks as if root: each of these is refused before anything is done
        try:
            for argv, why in (
                    (["run", "--file", f"{sha}:{self.a1}", "web-keep", self.a1], "only goes with trust"),
                    (["trust", "web-keep", self.a1], "named with its SHA-256"),  # a file without its SHA-256
                    (["trust", "--file", f"{sha}:{self.a1}", "web-keep", self.a1, self.a2], "named with its SHA-256"),
                    (["trust", "--file", f"{sha}:{self.a1}", "web-keep"], "the command does not use"),
                    (["trust", "--file", f"{sha}:{self.a1}", "web-keep", self.a1, self.a1], "named with its SHA-256"),
                    (["trust", "--file", f"{sha}:{self.a1}", "mirrors-drop", self.a1], "only goes with zypper and")):
                err = io.StringIO()
                with self.assertRaises(SystemExit) as died, contextlib.redirect_stderr(err), \
                        contextlib.redirect_stdout(io.StringIO()):
                    H.main(argv)
                self.assertEqual(died.exception.code, 2, argv)
                self.assertIn(why, err.getvalue(), argv)
        finally:
            H.os.geteuid = real
            os.chdir(cwd)
            os.umask(mask)


if __name__ == "__main__":
    unittest.main()
