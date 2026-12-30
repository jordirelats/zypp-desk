# SPDX-License-Identifier: GPL-3.0-or-later
"""Locks, services, languages, maintenance and settings (History is in history.py)."""

import html
import os
import re
import shutil
import subprocess
from functools import cmp_to_key
from pathlib import Path

from PySide6.QtCore import QEvent, QLocale, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import (QGridLayout, QHBoxLayout, QLabel, QRadioButton, QScrollArea, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

from .. import APP_ID, backend, diskspace, host, question, repostate, zyppconf
from ..i18n import _, ngettext, pgettext
from ..runner import Step
from ..tasks import run_async
from ..ui import APP_LINK, Card, FlowLayout, PAGE_MARGINS, Page, button, discard, error_box, heading, mono, muted
from ..style import GREY


def kind_label(kind):
    return {"package": _("package"), "pattern": _("pattern"), "patch": _("patch"), "product": _("product"),
            "srcpackage": _("source package")}.get(kind, kind)


def ask_clean_locks(parent, step):
    """The question before 'zypper cleanlocks' (Locks and Maintenance)."""
    return question.confirm(
        parent, _("Clean the useless locks?"), _("Yes, clean them"), window_title=_("Clean useless locks"),
        icon_name="object-locked",
        items=[("object-locked", _("Remove the locks that match no package"),
                _("Neither an installed package nor one in your repositories."))],
        means=_("nothing changes in what zypper may install or update now. A lock for a package that is only "
                "missing for a while (its repository is disabled) goes too."),
        commands_=[step.display()], help_topic="problems")


def simple_tree(headers, parent):
    t = QTreeWidget(parent)
    t.setHeaderLabels(headers)
    t.setRootIsDecorated(False)
    t.setAlternatingRowColors(True)
    t.setSortingEnabled(True)
    return t


# ============================================================ services
class ServicesPage(Page):
    key = "services"
    title = _("Services")
    icon_name = "network-server"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        self.tree = simple_tree([_("Name"), _("Enabled"), _("Auto-refresh"), _("Type"), _("Repositories"),
                                 _("Address")], self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        intro = muted(_("A service is a list of repositories kept up to date by its provider (openSUSE's own "
                        "repositories come from one)."))
        intro.setMaximumWidth(800)  # short lines, as in Settings
        lay.addWidget(intro)
        lay.addWidget(self.tree, 1)
        self.repos = []
        # the header buttons live as long as the page (the window takes them away and puts them back); the second
        # one names the chosen service and what it would do with it
        args = ["-n", "-v", "refresh-services"]
        self.b_refresh = button(_("Refresh the services"), "view-refresh",
                              lambda: self.ctx.run([Step("zypper", list(args))], _("Refresh services"),
                                                   on_done=lambda ok: self.ctx.after_change()))
        self.b_refresh.setToolTip(_("Asks every service for its list of repositories again, now. It needs the "
                                    "administrator password.") + "\n" + Step("zypper", args).display())
        self.b_toggle = button(_("Enable or disable…"), "system-run", self.toggle)
        self.tree.currentItemChanged.connect(lambda _cur, _prev: self._toggle_label())
        self._toggle_label()

    def header_actions(self):
        return [self.b_refresh, self.b_toggle]

    def _toggle_label(self):
        """The second header button: 'Disable openSUSE…' or 'Enable openSUSE…' for the chosen service."""
        it = self.tree.currentItem()
        s = it.data(0, Qt.ItemDataRole.UserRole) if it is not None else None
        if not s:
            self.b_toggle.setText(_("Enable or disable…"))
            self.b_toggle.setEnabled(False)
            self.b_toggle.setToolTip(_("Choose a service in the list first."))
            return
        name = s["name"].replace("&", "&&") if len(s["name"]) <= 20 else _("the service")
        self.b_toggle.setText((_("Disable {name}…") if s["enabled"] else _("Enable {name}…")).format(name=name))
        self.b_toggle.setEnabled(True)
        st = Step("zypper", ["modifyservice", "--disable" if s["enabled"] else "--enable", "--", s["alias"]])
        self.b_toggle.setToolTip(_("Asks first, then changes it now (with its repositories).") + "\n" + st.display())

    def reload(self):
        run_async(self._load_all, on_done=self._loaded)

    @staticmethod
    def _load_all():
        items = backend.services()
        try:
            repos = backend.repos()  # to say what a service's repositories are (Tumbleweed's own?)
        except Exception:  # the services are shown anyway
            repos = []
        return items, repos

    def _loaded(self, res, err):
        if err:
            error_box(self, self.title, str(err))
            return
        items, self.repos = res
        self.tree.clear()
        for s in items:
            it = QTreeWidgetItem(self.tree, [s["name"], _("yes") if s["enabled"] else _("no"),
                                             _("yes") if s["autorefresh"] else _("no"), s["type"],
                                             str(len(s["repos"])), s["url"]])
            it.setData(0, Qt.ItemDataRole.UserRole, s)
        for c in range(5):
            self.tree.resizeColumnToContents(c)
        self._toggle_label()

    def toggle(self):
        it = self.tree.currentItem()
        if not it:
            return
        s = it.data(0, Qt.ItemDataRole.UserRole)
        flag = "--disable" if s["enabled"] else "--enable"
        st = Step("zypper", ["modifyservice", flag, "--", s["alias"]])  # '--': an alias is never read as an option
        if self._ask_toggle(s, st):
            self.ctx.run([st], _("Change a service"), on_done=lambda ok: self.ctx.after_change())

    def _ask_toggle(self, s, st):
        """The question before switching a service on or off. zypper disables a service's repositories with it,
        and enabling it again puts them back as they were at its last refresh."""
        name = s["name"]
        mine = [r for r in self.repos if r["alias"] in s["repos"]]
        if s["enabled"]:
            n = sum(1 for r in mine if r.get("enabled")) if mine else len(s["repos"])
            detail = _("A service is a list of repositories its provider keeps up to date.")
            if n:
                detail += " " + ngettext("Its repository is disabled with it.", "Its {n} repositories are disabled "
                                         "with it.", n).format(n=n)
            tw = any(repostate.is_tumbleweed(r) for r in mine if r.get("enabled")) or (
                not mine and any(repostate.is_tumbleweed({"alias": a}) for a in s["repos"]))
            means = _("you get no programs or updates from its repositories until you enable it again.")
            if tw:
                means += " " + _("It is normally left enabled.")
            return question.confirm(
                self, _("Disable the service “{name}”?").format(name=name), _("Yes, disable it"),
                window_title=_("Change a service"), icon_name="network-server",
                items=[("network-server", pgettext("change", "Stop using the service “{name}”").format(name=name),
                        detail)],
                means=means, warning=_("Without this service, Tumbleweed is not updated.") if tw else None,
                commands_=[st.display()], help_topic="repos")
        return question.confirm(
            self, _("Enable the service “{name}”?").format(name=name), _("Yes, enable it"),
            window_title=_("Change a service"), icon_name="network-server",
            items=[("network-server", pgettext("change", "Use the service “{name}” again").format(name=name),
                    _("Its repositories are enabled again as they were before."))],
            means=_("zypper refreshes the service and looks for programs and updates in its repositories again."),
            commands_=[st.display()], help_topic="repos")


# ============================================================ maintenance
MAINTENANCE = [
    ("verify", _("Check dependencies"),
     _("Looks for installed packages whose dependencies are broken and proposes how to fix them."),
     ["verify", "--dry-run"], ["-n", "verify"]),
    ("inr", _("Install new recommended packages"),
     _("Installs every package your programs recommend that is not installed: new ones, and also ones you removed. "
       "It may add many packages."),
     ["install-new-recommends", "--dry-run"], ["-n", "install-new-recommends"]),
    ("purge", _("Remove old kernels"),
     _("Keeps the kernels set in zypp.conf (multiversion.kernels; on Tumbleweed /usr/etc/zypp/zypp.conf and "
       "/etc/zypp/zypp.conf.d) and removes the rest."),
     ["purge-kernels", "--dry-run"], ["-n", "purge-kernels"]),
    ("clean", _("Clean the cache"),
     _("Deletes downloaded packages and cached metadata. They are downloaded again when needed."),
     None, ["clean", "--all"]),
    ("cleanlocks", _("Clean useless locks"),
     _("Removes locks that no longer match any package."), None, ["cleanlocks"]),
    ("ps", _("Programs using deleted files"),
     _("Programs that still use libraries replaced by an update and should be restarted."), None, ["ps", "-s"]),
    ("reboot", _("Is a restart needed?"),
     _("Asks zypper whether an update requires restarting the computer."), None, ["needs-rebooting"]),
    ("licenses", _("Licenses report"),
     _("Lists the licenses of the installed packages."), None, ["licenses"]),
]


# The two buttons of each task card: (Simulate, Run) labels and what the Run one does. Each says its own action;
# "…" when a question follows (the ones that change the system ask first; the ones that only read run at once).
MAINTENANCE_BUTTONS = {
    "verify": (_("Simulate the check"), _("Check the dependencies…"),
               _("Simulates it first, then asks. If something is missing or in conflict, zypper installs or removes "
                 "packages to fix it.")),
    "inr": (_("Simulate installing them"), _("Install the new recommended…"),
            _("Asks first, then installs everything your programs recommend that is missing, also what you removed "
              "on purpose (unless it is locked).")),
    "purge": (_("Simulate removing old kernels"), _("Remove the old kernels…"),
              _("Shows which kernels stay and which go, and asks first.")),
    "clean": (None, _("Prepare the clean-up"),
              _("Prepares cleaning zypper's cache in the bar at the bottom: the downloaded packages and the "
                "copies of the repositories' lists go, and nothing installed changes. It is done with the "
                "other prepared changes, when you press “Do it now…”, which asks first.")),
    "cleanlocks": (None, _("Clean the useless locks…"),
                   _("Asks first, then removes the locks that match no package.")),
    "ps": (None, _("Find the programs to restart"),
           _("Lists them in the terminal, now. Nothing changes.")),
    "reboot": (None, _("Ask if a restart is needed"),
               _("zypper answers in the terminal, now. Nothing changes.")),
    "licenses": (None, _("List the licenses"),
                 _("Lists the licenses of the installed packages in the terminal, now. Nothing changes.")),
}


def maintenance_step(args):
    """The command a task card's Run button runs (MaintenancePage._run)."""
    return Step("zypper", ["-v", *(["-n"] if args[0] != "-n" else []), *args])


def keep_by_rule(rule, editions, running=None):
    """The kernels zypp.conf's multiversion.kernels keeps ('latest,latest-1,running'), of these editions (sorted
    oldest first); None when the rule has a part this cannot read (an exact version)."""
    tokens = [t.strip() for t in (rule or "").split(",") if t.strip()]
    if not tokens or not editions:
        return None
    keep = set()
    for t in tokens:
        if t == "latest":
            keep.add(editions[-1])
        elif t == "oldest":
            keep.add(editions[0])
        elif t == "running":
            if running:
                keep.add(running)
        elif (m := re.fullmatch(r"latest-(\d+)", t)):
            i = len(editions) - 1 - int(m[1])
            if i >= 0:
                keep.add(editions[i])
        elif (m := re.fullmatch(r"oldest\+(\d+)", t)):
            i = int(m[1])
            if i < len(editions):
                keep.add(editions[i])
        else:
            return None
    return keep


def kernel_plan():
    """What 'zypper purge-kernels' would take away, from rpm's database and zypp.conf (as the user, no root):
    dict(installed, running, keep, remove, size) for kernel-default, or None when it cannot be told. keep and
    remove are None when the rule cannot be read. Only kernel-default is counted: the parts that belong to a
    kernel (devel, modules) go with it and are not in the size."""
    rule = (zyppconf.read_effective().get("multiversion.kernels") or {}).get("value") or ""
    p = host.run(["rpm", "-q", "--qf", "%{VERSION}-%{RELEASE} %{SIZE}[ %{PROVIDENAME}=%{PROVIDEVERSION}]\n",
                  "kernel-default"], capture_output=True, text=True, errors="replace", timeout=60, env=backend.ENV_C,
                 stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        return None
    kernels = []
    for line in p.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2 or not parts[1].isdigit():
            continue
        unames = {x.split("=", 1)[1] for x in parts[2:] if x.startswith("kernel-uname-r=")}
        kernels.append((parts[0], int(parts[1]), unames))
    if not kernels:
        return None
    kernels.sort(key=cmp_to_key(lambda a, b: backend.vercmp(a[0], b[0])))
    editions = [k[0] for k in kernels]
    release = host.info()["release"]  # the kernel running on the computer the window looks after
    running = next((k[0] for k in kernels if release in k[2]), None)
    keep = keep_by_rule(rule, editions, running)
    remove = None if keep is None else [e for e in editions if e not in keep]
    size = sum(k[1] for k in kernels if remove and k[0] in remove)
    return dict(installed=editions, running=running, keep=keep, remove=remove, size=size, rule=rule)


def zypp_cache_sizes(root="/var/cache/zypp"):
    """dict(packages, metadata) in bytes: what 'zypper clean --all' frees (the folders are readable by everyone), on
    the computer the window looks after."""
    def du(path):
        if host.is_remote():
            return _du_there(path)
        total = 0
        for base, _dirs, files in os.walk(path, onerror=lambda e: None):
            for f in files:
                try:
                    total += os.lstat(os.path.join(base, f)).st_blocks * 512
                except OSError:
                    pass
        return total
    return dict(packages=du(os.path.join(root, "packages")),
                metadata=du(os.path.join(root, "raw")) + du(os.path.join(root, "solv")))


def _du_there(path):
    """What du() of zypp_cache_sizes counts, on the other computer, in one command: the blocks of each entry that is
    not a folder nor a link to one, as os.walk lists them in files (find does not follow links either, and leaves
    out what it cannot read, as os.walk's onerror)."""
    try:
        p = host.run(["find", path, "!", "-type", "d", "!", "-xtype", "d", "-printf", "%b\n"], capture_output=True,
                     text=True, errors="replace", timeout=120, env=backend.ENV_C)
    except (OSError, subprocess.SubprocessError):
        return 0
    return sum(int(x) * 512 for x in p.stdout.split() if x.isdigit())


def nice_bytes(n):
    return QLocale().formattedDataSize(int(n), 1 if n >= 1 << 30 else 0)


class MaintenancePage(Page):
    key = "maintenance"
    title = _("Maintenance")
    icon_name = "tools"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        from .. import health
        health.set_size_format(nice_bytes)  # sizes in the findings' sentences, in the user's language
        self._health_round = 0
        self._health_checked = False
        self._health_busy = False
        self._health = None  # the last result of health.run_all
        self._room_names = []
        self._check_buttons = []
        inner = QWidget(self)
        page_lay = QVBoxLayout(inner)
        page_lay.setContentsMargins(*PAGE_MARGINS)  # (inside its own scroll area: the bar keeps to the edge)
        page_lay.setSpacing(8)
        intro = muted(_("Zypp Desk looks at the software of this computer and tells you what is worth a look, from "
                        "the most to the least important."), inner)
        intro.setMaximumWidth(800)  # short lines, as in Settings
        page_lay.addWidget(intro)
        # the findings, one row each (health_rows), then what takes most room
        self.health_box = QVBoxLayout()
        self.health_box.setSpacing(8)
        page_lay.addLayout(self.health_box)
        page_lay.addSpacing(10)
        page_lay.addWidget(heading(_("Maintenance tasks"), 1.05, inner))
        grid = QGridLayout()
        page_lay.addLayout(grid)
        page_lay.addStretch(1)
        for i, (key, title, desc, sim, run) in enumerate(MAINTENANCE):
            card = Card(title, inner)
            card.lay.addWidget(muted(desc))
            cmd = muted("zypper " + " ".join(run))
            cmd.setStyleSheet("color: palette(link); font-family: monospace;")
            card.lay.addWidget(cmd)
            # the buttons wrap: in one row each card was 430 px wide, and the two columns pushed the buttons of
            # the findings above off a 940 px window (inside the page's own scroll area)
            row = FlowLayout()
            sim_label, run_label, run_tip = MAINTENANCE_BUTTONS[key]
            if sim:
                sim_step = Step("zypper", ["-n", "-v", *sim])
                b = button(sim_label, "media-playback-start",
                           lambda _c=False, st=sim_step, t=title: self.ctx.run([Step(st.program, list(st.args))], t))
                b.setToolTip(_("Shows in the terminal what it would do, without changing anything. It needs the "
                               "administrator password.") + "\n" + sim_step.display())
                row.addWidget(b)
            if key == "clean":  # (2.0.1) one rule for the cache: it is prepared in the bar at the bottom
                b = button(run_label, "edit-clear", lambda _c=False: self._prepare_clean())
            else:
                b = button(run_label, "system-run", lambda _c=False, k=key, a=run, t=title: self._run(k, a, t))
            b.setToolTip(run_tip + "\n" + maintenance_step(run).display())
            row.addWidget(b)
            card.lay.addLayout(row)
            grid.addWidget(card, i // 2, i % 2)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(inner)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

    def _run(self, key, args, title):
        """The commands that change the system ask first, in words; the ones that only
        read (ps, needs-rebooting, licenses) run at once."""
        st = maintenance_step(args)
        if key == "purge":  # real numbers first: rpm's database, zypp.conf and snapper, read in the background
            def asked(res, err):
                plan, snapshots = res if not err and res else (None, False)
                self._ask_then_run(st, title, self._purge_question(st, plan, snapshots))
            run_async(lambda: (kernel_plan(), diskspace.snapshots_in_use()), on_done=asked)
            return
        if key == "clean":  # (the search's “Do it now…”; the page's own button prepares it: _prepare_clean)
            run_clean_cache(self, st, title)
            return
        if key == "cleanlocks":
            if ask_clean_locks(self, st):
                self._start(st, title)
            return
        if key in ("verify", "inr"):
            # they may install many packages ('inr' also what you removed on purpose) or remove some ('verify'):
            # simulated first, so that the question shows what they would do
            self._simulate_then_ask(key, st, title)
            return
        self._ask_then_run(st, title, self._question(key, st))

    def _simulate_then_ask(self, key, st, title):
        sub = st.args[-1]
        sim = Step("zypper", ["--xmlout", "-n", sub, "--dry-run"], root=True, lang="C", capture=True, cond="always")
        self.ctx.run([sim], _("Simulate: zypper {command}").format(command=sub),
                     on_done=lambda ok: self._simulated(key, sim, st, title))

    def _simulated(self, key, sim, st, title):
        from ..simulation import parse_dry_run, summary_lines
        if sim.code in (126, 127):
            return  # the password was not given: nothing was simulated, nothing to ask
        res = parse_dry_run(sim.output, source="zypper " + st.args[-1], code=sim.code)
        view = getattr(getattr(self.ctx, "terminal", None), "view", None)
        if view is not None:
            for line in summary_lines(res):
                view.note(line, "ok" if res["ok"] else "error")
        if not res["ok"]:
            question.ask_change(
                self, _("zypper found a problem. Nothing has been changed."), window_title=title,
                icon_name="dialog-warning", password=False, help_topic="problems",
                extra=[question.box("warn", "\n\n".join(res["problems"][:3]), _("Problems"))],
                commands_=[sim.display()], commands_title=_("The simulation:"), buttons=[("no", _("Close"), False)])
            return
        if not res["groups"]:
            question.ask_change(
                self, _("Nothing to do."), window_title=title, icon_name="dialog-information", password=False,
                help_topic="problems",
                lead=(_("Every installed package has what it needs: there is nothing to fix.") if key == "verify" else
                      _("Your programs recommend nothing that is missing.")),
                commands_=[sim.display()], commands_title=_("The simulation:"), buttons=[("no", _("Close"), False)])
            return
        q = self._question(key, st, res)
        if question.confirm(self, **{"help_topic": "problems", **q}):
            self._start(st, title)

    def _ask_then_run(self, st, title, q):
        if q is None or question.confirm(self, **{"help_topic": "problems", **q}):
            self._start(st, title)

    def _start(self, st, title):
        # the page in front, the others and the tray look again afterwards (old kernels gone, new packages…)
        self.ctx.run([st], title, on_done=lambda ok: self.ctx.after_change())

    @staticmethod
    def _question(key, st, sim=None):
        """The question for a maintenance command, as question.confirm's arguments; None for one that only reads.
        sim: what its simulation says it would do (simulation.parse_dry_run), shown as the changes."""
        from .expert import simulation_items
        cmds = [st.display()]
        changes = simulation_items(sim) if sim else []
        removed = len(sim["groups"].get("to-remove", [])) if sim else 0
        if key == "verify":
            q = dict(title=_("Check and fix the dependencies?"), yes=_("Yes, fix them") if sim else _("Yes, check them"),
                     icon_name="tools",
                     items=[("tools", _("Check that every installed package has what it needs"),
                             _("If something is missing or in conflict, zypper installs or removes packages to "
                               "fix it, without asking again."))] + changes,
                     means=(_("these are the changes the simulation found; zypper makes them now.") if sim else
                            _("most of the time there is nothing to fix. “Simulate the check” shows first what "
                              "it would change.")), commands_=cmds)
            if removed:
                q["warning"] = ngettext("To fix the dependencies, zypper would remove {n} package: make sure you do "
                                        "not use it.",
                                        "To fix the dependencies, zypper would remove {n} packages: make sure you do "
                                        "not use them.", removed).format(n=removed)
            return q
        if key == "inr":
            return dict(title=_("Install the new recommended packages?"), yes=_("Yes, install them"),
                        icon_name="tools",
                        items=[("package-install|system-software-install",
                                _("Install what your programs recommend now"),
                                _("Everything they recommend that is not installed: what they started to recommend "
                                  "after you installed them (translations, plugins…), and also what you removed on "
                                  "purpose, unless it is locked."))] + changes,
                        means=(_("these are the packages the simulation found. To keep one of them out, lock it "
                                 "first in Computer › Locks.") if sim else
                               _("“Simulate installing them” shows first which packages and how much space they "
                                 "take.")),
                        commands_=cmds)
        return None

    @staticmethod
    def _purge_question(st, plan, snapshots=False):
        """snapshots: snapper keeps a snapshot of / before each change, and with it the old kernels' files."""
        cmds = [st.display()]
        base = dict(title=_("Remove the old kernels?"), icon_name="tools", commands_=cmds)
        means = _("the computer starts the same. The boot menu will have fewer versions to choose from.")
        if not plan or plan["remove"] is None:
            rule = (plan or {}).get("rule")
            return dict(base, yes=_("Yes, remove them"),
                        items=[("computer", _("Remove the old Linux kernels"),
                                _("The ones zypp.conf does not keep: {rule}.").format(rule=rule) if rule else
                                _("The ones zypp.conf does not keep (multiversion.kernels)."))],
                        means=means)
        kept = sorted(plan["keep"], key=plan["installed"].index, reverse=True)
        kept_text = ", ".join(_("{version} (in use)").format(version=e) if e == plan["running"] else e for e in kept)
        n = len(plan["remove"])
        if not n:
            # nothing to do: say so, and leave running it anyway as a plain choice
            total = len(plan["installed"])
            return dict(base, title=_("No old kernel to remove"), password=False, yes=_("Run it anyway"),
                        buttons=[("no", _("Close"), False), ("yes", _("Run it anyway"), False)],
                        items=[("computer", ngettext("zypp.conf keeps your kernel", "zypp.conf keeps all your {n} "
                                                     "kernels", total).format(n=total), kept_text)],
                        means=_("nothing needs to be done. If you run it anyway, it only cleans up what is left of "
                                "kernels that are gone, and it needs the administrator password."))
        items = [("computer", ngettext("Remove {n} old Linux kernel", "Remove {n} old Linux kernels",
                                       n).format(n=n),
                  _("These stay: {list}.").format(list=kept_text), list(plan["remove"]))]
        if snapshots:
            # the snapshots keep every file a change removes
            items.append(("drive-harddisk", _("No space comes back yet"), _(
                "The snapshots of the system keep the old kernels' files. About {size} comes back when the "
                "snapshots from before this change are deleted: snapper deletes old ones by itself, and History says "
                "how to delete one.").format(size=nice_bytes(plan["size"]))))
        else:
            items.append(("drive-harddisk", _("Free about {size}").format(size=nice_bytes(plan["size"])),
                          _("On the system partition.")))
        return dict(base, yes=_("Yes, remove them"), items=items, means=means)

    @staticmethod
    def _clean_question(st, sizes):
        return clean_cache_question(st, sizes)  # Repositories → More asks the same

    # ------------------------------------------------------------ health check (health.py)
    def header_actions(self):
        b = button(_("Check the computer again"), "view-refresh", lambda: self.check_health(refresh=True))
        b.setToolTip(_("Look at the computer again: what was installed, removed or changed since. Nothing "
                       "changes."))
        self._check_buttons = [b]
        self._busy_buttons(self._health_busy)
        return [b]

    def _busy_buttons(self, busy):
        for b in self._check_buttons:
            try:
                b.setEnabled(not busy)
                b.setText(_("Checking…") if busy else _("Check the computer again"))
            except RuntimeError:  # the button of a header that is gone
                pass

    def reload(self):
        # the first look reuses what another page may have read this session; after a change, everything again
        self.check_health(refresh=self._health_checked)
        self._health_checked = True

    def check_health(self, refresh=True):
        from .. import health
        self._health_round += 1
        rnd = self._health_round
        self._health_busy = True
        self._busy_buttons(True)
        if not self.health_box.count():  # the first time: say that it is looking, where the rows will be
            self.health_box.addWidget(health_row(None, _("Looking at the computer…"),
                                                 _("It takes a few seconds: packages, repositories, keys, firmware "
                                                   "and Flatpak apps."), parent=self))
        run_async(health.run_all, self.ctx.settings, refresh,
                  on_done=lambda res, err, r=rnd: self._health_done(r, res, err))

    def _health_done(self, rnd, res, err):
        if rnd != self._health_round:
            return  # an older look, overtaken by a newer one
        self._health_busy = False
        self._busy_buttons(False)
        self._health = res
        clear_layout(self.health_box)
        if err or not res:
            self.health_box.addWidget(health_row("low", _("Zypp Desk could not look at the computer"),
                                                 str(err or ""), parent=self))
            return
        names, fine = health_check_names(), health_check_names(True)
        for f in res["findings"]:
            self.health_box.addWidget(health_row(
                f["severity"], f["title"], f["text"], f["details"],
                (f["button"], lambda _c=False, f=f: self._health_act(f), self._health_tip(f), self._health_icon(f))
                if f.get("action") and f.get("button") else None, parent=self))
        if res["clean"]:
            self.health_box.addWidget(health_row(
                "ok", _("Nothing to look at in: {checks}").format(
                    checks=", ".join(fine.get(k, k) for k in res["clean"])),
                _("Checked just now."), parent=self))
        if res["errors"]:
            self.health_box.addWidget(health_row(
                "low", _("Could not check: {checks}").format(checks=", ".join(names.get(k, k) for k in res["errors"])),
                _("Check again later; if it keeps failing, the details say why."),
                [f"{names.get(k, k)}: {v}" for k, v in res["errors"].items()], parent=self))
        if res.get("room"):
            self.health_box.addWidget(self._room_card(res["room"]))

    def _room_card(self, room):
        """What takes most room: the biggest packages, Flatpak, the downloaded packages, old kernels. Each name is a
        link to the place where it can be removed; "Show all" opens the longer list."""
        card = Card(_("What takes most room"), self)
        self._room_names = [name for name, _label, _size in room["packages"]]
        pkgs = [(f"pkg:{i}", label if label == name else f"{label} ({name})", size)
                for i, (name, label, size) in enumerate(room["packages"])]
        short = [(f"pkg:{i}", label, size) for i, (_name, label, size) in enumerate(room["packages"][:4])]
        extra = [(f"act:{it['action']}", it["label"], it["bytes"]) for it in room["items"]]

        def link(href, label, size=None):
            text = f'<a href="{href}" {PLAIN_LINK}>{html.escape(label)}</a>'
            return text if size is None else f"{text} {html.escape(nice_bytes(size))}"
        line = QLabel(card)
        line.setTextFormat(Qt.TextFormat.RichText)
        line.setWordWrap(True)
        full = QLabel(card)
        full.setTextFormat(Qt.TextFormat.RichText)
        full.setWordWrap(True)
        full.setText("<br>".join(link(*e) for e in pkgs) + ("<br><br>" + "<br>".join(link(*e) for e in extra)
                                                             if extra else ""))
        full.setVisible(False)
        line.setText(" · ".join(link(*e) for e in short + extra))
        for lbl in (line, full):
            lbl.linkActivated.connect(self._room_act)
            keyboard_links(lbl)  # each name is a stop of Tab and opens with Enter, as with a click
        # "▸ Show all" opens the longer list, as every other fold (question.More)
        toggle = question.More(_("▸ Show all"), _("▾ Show less"), full)
        card.lay.addWidget(line)
        card.lay.addWidget(toggle, 0, Qt.AlignmentFlag.AlignLeft)
        card.lay.addWidget(full)
        if room.get("snapshots"):
            snaps = QLabel(card)
            snaps.setTextFormat(Qt.TextFormat.RichText)
            snaps.setWordWrap(True)
            snaps.setText(html.escape(_("The snapshots of the system keep what you remove: its space comes back once the "
                                        "ones from before are deleted.")) + " " + link("act:snapshots", _("Snapshots ›")))
            snaps.linkActivated.connect(self._room_act)
            keyboard_links(snaps)
            card.lay.addWidget(snaps)
        return card

    def _room_act(self, href):
        kind, _sep, what = href.partition(":")
        if kind == "pkg" and what.isdigit() and int(what) < len(self._room_names):
            self._show_package(self._room_names[int(what)])
        elif href == "act:flatpak":
            self.ctx.go("flatpak")
        elif href == "act:clean":
            self._prepare_clean()
        elif href == "act:purge":
            self._maintenance("purge")
        elif href == "act:snapshots":
            self.ctx.go("history")
            self.ctx.pages["history"].set_filter("snapshots")

    def _prepare_clean(self):
        """(2.0.1) Cleaning zypper's cache is prepared in the bar at the bottom, as Computer and the search do: it
        runs with the other prepared changes, after “Do it now…” and its question."""
        from ..txqueue import Action
        if not any(a.target == "clean" for a in self.ctx.queue.of("maintenance")):
            self.ctx.queue.add(Action("maintenance", "clean"))

    def _maintenance(self, key):
        """Run one of the maintenance commands above, with its question."""
        for k, title, _desc, _sim, run in MAINTENANCE:
            if k == key:
                self._run(k, run, title)
                return

    def _show_package(self, name):
        if hasattr(self.ctx, "show_program"):
            self.ctx.show_program(name)
            return
        page = self.ctx.pages.get("packages")
        self.ctx.go("packages")
        if page is not None and hasattr(page, "term"):
            page.term.setText(name)
            page.search()

    def _show_app(self, name):
        if hasattr(self.ctx, "show_program"):
            self.ctx.show_program(name)
            return
        page = self.ctx.pages.get("apps")
        self.ctx.go("apps")
        if page is None:
            return
        if hasattr(page, "_switch") and getattr(page, "b_mine", None) is not None:
            page.b_mine.setChecked(True)
            page._switch(0)
        if getattr(page, "mine_search", None) is not None:
            page.mine_search.setText(name)

    def _health_tip(self, f):
        """The tooltip of a finding's button: where it goes, or what it asks."""
        action, data = f.get("action"), f.get("data") or {}
        if action == "firmware":
            if "drivers" in getattr(self.ctx, "pages", {}):
                return _("Opens Drivers: under “Not needed for this computer”, the firmware no device here uses, to "
                         "prepare its removal.")
            return _("Asks first, then prepares the removal of the firmware this computer does not use.")
        if action in ("show-app", "duplicates"):
            return _("Opens Programs, searched for {name}.").format(
                name=data.get("name") or (data.get("names") or [""])[0])
        if action == "vendor":
            return _("Shows which packages can go back to their repository's vendor, and asks before preparing "
                     "the change.")
        if action == "repos":
            return _("Opens Repositories, where each repository says how its signatures are checked.")
        if action == "keys":
            return _("Opens Signing keys, where each key says which repositories use it.")
        if action == "unused-repos":
            return _("Opens Sources, where each repository says what it has and can be disabled or removed.")
        if action == "leftovers":
            return _("Shows each folder with its size, to choose which ones go to the trash. Nothing is deleted.")
        if action == "new-config":
            return _("Shows your file and the new one, with what differs. Nothing changes.")
        if action == "orphans":
            return _("Opens Programs with the packages that no repository has (zypper packages --orphaned).")
        if action == "verify":
            return MAINTENANCE_BUTTONS["verify"][2] + "\n" + maintenance_step(["-n", "verify"]).display()
        return ""

    def _health_icon(self, f):
        """The icon of a finding's button: the arrow of every button that takes you to another place of the app, when
        it opens one; its own when it asks first or runs a task."""
        action = f.get("action")
        if action == "firmware" and "drivers" not in getattr(self.ctx, "pages", {}):
            return "cpu"  # its own question, about the firmware of the hardware
        if action == "vendor":
            return "package-x-generic"  # its own question, about packages from another vendor
        if action == "leftovers":
            return "user-trash"  # its own question
        if action == "new-config":
            return "document-preview"
        if action in ("firmware", "show-app", "duplicates", "repos", "keys", "orphans", "unused-repos"):
            return "go-next"  # it opens Drivers, Programs, Repositories or Keys
        return "system-run"  # it runs a maintenance task (verify), as the task cards' buttons

    def _health_act(self, f):
        """A finding's button: it opens the right place, or asks and prepares the changes."""
        action, data = f.get("action"), f.get("data") or {}
        if action == "firmware":
            if "drivers" in getattr(self.ctx, "pages", {}):
                self.ctx.go("drivers")  # the page of the hardware shows it with the other drivers
            else:
                self._ask_firmware(data["plan"])
        elif action in ("show-app", "duplicates"):
            self._show_app(data.get("name") or (data.get("names") or [""])[0])
        elif action == "vendor":
            self._ask_vendor(data.get("packages") or [])
        elif action == "repos":
            self.ctx.go("repos")
        elif action == "keys":
            self.ctx.go("keys")
        elif action == "orphans" and hasattr(self.ctx, "show_list"):
            self.ctx.show_list("orphaned")
        elif action == "orphans":
            page = self.ctx.pages.get("packages")
            self.ctx.go("packages")
            if page is not None and hasattr(page, "search"):
                page.search(special="orphaned")
        elif action == "verify":
            self._maintenance("verify")
        elif action == "unused-repos":
            self.ctx.go("sources")
            page = self.ctx.pages["sources"]
            page.set_filter("repos")
            page.choose("repo:" + data["aliases"][0])
        elif action == "leftovers":
            from .leftoversdlg import ask
            ask(self, data["apps"])
        elif action == "new-config":
            from .newconfdlg import show
            show(self, data["files"])

    def _ask_firmware(self, plan):
        from .. import health
        from ..txqueue import Action
        changes = health.firmware_changes(plan)
        if not question.confirm(self, **firmware_question(plan, changes)):
            return
        with self.ctx.queue.batch():
            for kind, target, opts in changes:
                self.ctx.queue.add(Action(kind, target, **opts))

    def _ask_vendor(self, packages):
        from ..txqueue import Action
        q = vendor_question(packages)
        if q is None:
            info_text = _("Your repositories only have older versions of them: leave them as they are for now.")
            question.confirm(self, _("Packages from another vendor"), _("Close"), password=False,
                             buttons=[("no", _("Close"), True)],
                             items=[("package-x-generic", _("Nothing to switch"), info_text,
                                     [vendor_line(p) for p in packages])])
            return
        if not question.confirm(self, **q):
            return
        with self.ctx.queue.batch():
            for p in packages:
                if not p.get("downgrade"):
                    # the same program version with a lower release (rebuilt by another vendor) needs --oldpackage
                    opts = {"oldpackage": True} if p.get("older") else {}
                    self.ctx.queue.add(Action("install", f"{p['alias']}:{p['name']}", **opts))


def clean_cache_question(st, sizes):
    """The question before 'zypper clean --all', as question.confirm's arguments (Maintenance, and Repositories →
    More: one question for the same command). sizes: zypp_cache_sizes(), or None."""
    items = [("package-x-generic|application-x-rpm", _("Delete the downloaded packages"),
              _("The packages zypper keeps: those of repositories set to keep them, and those downloaded ahead for "
                "the next update.")),
             ("view-refresh", _("Delete the lists of packages of every repository"),
              _("zypper downloads them again the next time it refreshes."))]
    if sizes and (sizes["packages"] or sizes["metadata"]):
        parts = []
        if sizes["packages"]:
            parts.append(_("Downloaded packages: {size}.").format(size=nice_bytes(sizes["packages"])))
        if sizes["metadata"]:
            parts.append(_("Repositories' information: {size}.").format(size=nice_bytes(sizes["metadata"])))
        items.append(("drive-harddisk", _("Free about {size}").format(
            size=nice_bytes(sizes["packages"] + sizes["metadata"])), " ".join(parts)))
    return dict(title=_("Clean the cache?"), yes=_("Yes, clean it"), icon_name="edit-clear",
                window_title=_("Clean the cache"), items=items,
                means=_("nothing installed changes. The next refresh downloads every repository's information "
                        "again, which takes a while."), commands_=[st.display()], password=st.root,
                help_topic="problems")


def run_clean_cache(page, st=None, title=None):
    """Measure the cache (in the background), ask, and run 'zypper clean --all' (Maintenance, Repositories)."""
    st = st or Step("zypper", ["-v", "-n", "clean", "--all"])
    title = title or _("Clean the cache")

    def ask(sizes, err):
        if question.confirm(page, **clean_cache_question(st, None if err else sizes)):
            page.ctx.run([st], title, on_done=lambda ok: page.ctx.after_change())
    run_async(zypp_cache_sizes, on_done=ask)


# ============================================================ settings
RPM_MIME = "application/x-rpm"
DESKTOP_ID = f"{APP_ID}.desktop"


def _desktop_file(desktop_id):
    """The menu entry with this id in the folders where the desktop looks for them, or None."""
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    dirs = [home] + [d for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    for d in dirs:
        f = Path(d) / "applications" / desktop_id
        if f.is_file():
            return f
    return None


def _desktop_name(desktop_id):
    """The name a menu entry shows, in the user's language when it has one ('Ark'), or the id itself."""
    f = _desktop_file(desktop_id)
    if f is None:
        return desktop_id
    lang = (os.environ.get("LANGUAGE") or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES")
            or os.environ.get("LANG") or "").split(":")[0].split(".")[0]
    wanted = [f"Name[{lang}]", f"Name[{lang.split('_')[0]}]", "Name"] if lang else ["Name"]
    found, section = {}, None
    try:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if line.startswith("["):
                section = line
                continue
            if section == "[Desktop Entry]" and "=" in line:
                k, v = line.split("=", 1)
                found.setdefault(k.strip(), v.strip())
    except OSError:
        return desktop_id
    return next((found[k] for k in wanted if found.get(k)), desktop_id)


RPM_MIMES = (RPM_MIME, "application/x-redhat-package-manager")  # the second is an alias of the first


def _desktops():
    return [d.strip().lower() for d in (os.environ.get("XDG_CURRENT_DESKTOP") or "").split(":") if d.strip()]


def _mimeapps_files():
    """The mimeapps.list files, most important first, as the freedesktop.org specification orders them (the
    desktop's own "kde-mimeapps.list" before the common one in each folder)."""
    home = Path.home()
    config = [os.environ.get("XDG_CONFIG_HOME") or str(home / ".config")] + \
        [d for d in (os.environ.get("XDG_CONFIG_DIRS") or "/etc/xdg").split(":") if d]
    data = [os.environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")] + \
        [d for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    names = [f"{d}-mimeapps.list" for d in _desktops()] + ["mimeapps.list"]
    return [Path(d) / n for d in config for n in names] + [Path(d) / "applications" / n for d in data for n in names]


def _ini_sections(path):
    """{section: {key: value}} of a small .ini-like file (mimeapps.list, a menu entry); {} when it cannot be read."""
    out, section = {}, None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("[") and line.endswith("]"):
                    section = out.setdefault(line[1:-1], {})
                elif section is not None and "=" in line:
                    k, v = line.split("=", 1)
                    section.setdefault(k.strip(), v.strip())
    except OSError:
        return {}
    return out


def mime_choice(mimes, files=None):
    """The program chosen for these MIME types in the mimeapps.list files: the first installed entry of
    [Default Applications] (what 'xdg-mime default' and the desktop's settings write), else of [Added Associations];
    '' when nobody chose one. Only what is written counts: 'xdg-mime query' on Plasma 6 has no method of its own
    and answers with the first menu entry in alphabetical order, which is not what Plasma opens."""
    parsed = [_ini_sections(f) for f in (files if files is not None else _mimeapps_files())]
    removed = set()
    for sec in parsed:
        for m in mimes:
            removed.update(x for x in sec.get("Removed Associations", {}).get(m, "").split(";") if x)
    for group in ("Default Applications", "Added Associations"):
        for sec in parsed:
            for m in mimes:
                for app in sec.get(group, {}).get(m, "").split(";"):
                    app = app.strip()
                    if app and (group == "Default Applications" or app not in removed) and _desktop_file(app):
                        return app
    return ""


def kde_preferred(mimes, removed=()):
    """What Plasma opens when nobody chose a program: the menu entry for the type with the highest
    InitialPreference (1 when it has none), or ''."""
    home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    dirs = [home] + [d for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    seen, best, best_pref = set(), "", None
    for d in dirs:
        base = Path(d) / "applications"
        for root, _dirs, files in os.walk(base, onerror=lambda e: None):
            for fn in sorted(files):
                if not fn.endswith(".desktop"):
                    continue
                full = Path(root) / fn
                app = str(full.relative_to(base)).replace(os.sep, "-")
                if app in seen:
                    continue  # a menu entry of the same id in a folder that comes first hides it
                seen.add(app)
                entry = _ini_sections(full).get("Desktop Entry", {})
                types = [t.strip() for t in entry.get("MimeType", "").split(";")]
                if entry.get("Hidden", "").lower() == "true" or app in removed or not any(m in types for m in mimes):
                    continue
                try:
                    pref = int(entry.get("InitialPreference", "1"))
                except ValueError:
                    pref = 1
                if best_pref is None or pref > best_pref:
                    best, best_pref = app, pref
    return best


def rpm_opener():
    """Which program opens .rpm files now, as the desktop decides: dict(available, current, name, ours, chosen).
    chosen: someone chose it (mimeapps.list); else, on Plasma, the one with the highest InitialPreference, and
    elsewhere '' (the desktop picks one). available: xdg-mime is there to change it."""
    xdg = shutil.which("xdg-mime")
    current = mime_choice(RPM_MIMES)
    chosen = bool(current)
    if not current and "kde" in _desktops():
        current = kde_preferred(RPM_MIMES)
    return dict(available=bool(xdg), current=current, name=_desktop_name(current) if current else "",
                ours=_desktop_file(DESKTOP_ID) is not None, chosen=chosen)


def set_rpm_opener():
    """Make Zypp Desk open .rpm files, for this user only (xdg-mime writes ~/.config/mimeapps.list)."""
    p = subprocess.run(["xdg-mime", "default", DESKTOP_ID, RPM_MIME], capture_output=True, text=True, errors="replace", timeout=60,
                       stdin=subprocess.DEVNULL)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip() or _("xdg-mime ended with exit code {code}.").format(
            code=p.returncode))
    return rpm_opener()


class RpmFilesCard(Card):
    """Which program opens an .rpm file you double-click (Ark, until you choose Zypp Desk here)."""

    def __init__(self, parent=None):
        super().__init__(_(".rpm files"), parent)
        self.state = muted(_("Looking which program opens them…"), self)
        self.state.setTextFormat(Qt.TextFormat.PlainText)  # a program's name comes from its menu entry
        self.lay.addWidget(self.state)
        row = QHBoxLayout()
        self.btn = button(_("Open .rpm files with Zypp Desk"), "document-open", self._set, parent=self)
        self.btn.setToolTip(_("Makes Zypp Desk the program that opens .rpm files, for your user only, now.") + "\n"
                            + f"xdg-mime default {DESKTOP_ID} {RPM_MIME}")
        self.btn.setEnabled(False)
        row.addWidget(self.btn)
        row.addStretch(1)
        self.lay.addLayout(row)
        self.cmd = QLabel(f"xdg-mime default {DESKTOP_ID} {RPM_MIME}", self)
        self.cmd.setFont(mono())
        self.cmd.setWordWrap(True)
        self.cmd.setTextFormat(Qt.TextFormat.PlainText)
        self.cmd.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.cmd.setStyleSheet("color: palette(placeholder-text);")
        self.lay.addWidget(self.cmd)

    def reload(self):
        run_async(rpm_opener, on_done=self._shown)

    def _set(self):
        self.btn.setEnabled(False)
        run_async(set_rpm_opener, on_done=self._done)

    def _done(self, st, err):
        if err is not None:
            error_box(self, _(".rpm files"), _("The default could not be changed: {error}").format(error=err))
            self.reload()
            return
        self._shown(st, None)

    def _shown(self, st, err):
        if err is not None or st is None:
            self.state.setText(_("Could not find out which program opens them: {error}").format(error=err))
            self.btn.setEnabled(False)
            return
        if not st["available"]:
            self.state.setText(_("xdg-mime (the xdg-utils package) is not installed, so the program that opens "
                                 "them cannot be chosen from here."))
            self.btn.setEnabled(False)
            return
        if st["current"] == DESKTOP_ID:
            text = _("A double click on an .rpm file opens it with Zypp Desk: it shows what is inside and can "
                     "install it.")
        elif st["current"]:
            text = _("A double click on an .rpm file opens it with {program}. With Zypp Desk, you see what is "
                     "inside, who signed it, and you can install it.").format(program=st["name"])
        else:
            text = _("No program is chosen to open .rpm files. With Zypp Desk, you see what is inside, who signed "
                     "it, and you can install it.")
        if not st["ours"]:
            text += "\n" + _("Zypp Desk's menu entry is not installed (install.sh or the zypp-desk package adds it), "
                             "so it cannot be chosen yet.")
        self.state.setText(text)
        self.btn.setEnabled(st["ours"] and st["current"] != DESKTOP_ID)


class SettingsPage(Page):
    """Settings (redesign 2.0, ⚙ at the top right): the routine at the top, then the cards Notifications,
    Installing and removing, Downloads, The terminal, Another computer and For experts. Each option of Zypp Desk is
    only here. The pills of the header take you to a card. The cards are in settings_routine.py and
    settings_cards.py."""
    key = "settings"
    title = _("Settings")
    icon_name = "configure"

    def __init__(self, ctx, parent=None):
        super().__init__(ctx, parent)
        from .settings_cards import (AnotherCard, DownloadsCard, ExpertsCard, InstallCard, LanguageCard, NotificationsCard,
                                     PasswordCard, TerminalCard)
        from .settings_parts import AdvancedLine, CardGrid, pill, small
        from .settings_routine import RoutineCard
        # a window that looks after another computer (host.py): the tray icon, its notifications, the timer, the
        # test of the servers and the program that opens .rpm files belong to this computer, so they are left out
        here = not host.is_remote()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(*PAGE_MARGINS)
        lay.setSpacing(12)
        self.routine_card = RoutineCard(ctx, self)
        lay.addWidget(self.routine_card)
        self.grid = CardGrid(min_width=330, spacing=12, parent=self)
        # what hardly anybody touches, folded under a line at the end ("Advanced"); the search finds it all the same
        self.more_grid = CardGrid(min_width=330, spacing=12, parent=self)
        self.notify_card = NotificationsCard(ctx, here, self.grid)
        self.notify = self.notify_card if here else None  # the tray's part: None from afar
        self.install = InstallCard(ctx, here, self.grid)
        self.password_card = PasswordCard(ctx, self.grid)
        self.downloads = DownloadsCard(ctx, self.more_grid) if here else None
        self.mirrors_card = self.downloads  # (the name of 1.3.1)
        self.terminal_card = TerminalCard(ctx, self.more_grid)
        self.another = AnotherCard(ctx, self.grid)
        self.language = LanguageCard(ctx, self.grid)
        self.experts = ExpertsCard(ctx, self.more_grid)
        self.zconf = self.experts.zconf
        self.media_card = self.install.media_row
        self.rpm = self.install.rpm_row
        for card in (self.password_card, self.notify_card, self.install, self.another, self.language):
            self.grid.add(card)
        self.advanced = [c for c in (self.downloads, self.terminal_card, self.experts) if c is not None]
        for card in self.advanced:
            self.more_grid.add(card)
        lay.addWidget(self.grid)
        self.b_advanced = AdvancedLine([c.title_text for c in self.advanced], self)
        self.b_advanced.toggled.connect(self.more_grid.setVisible)
        lay.addWidget(self.b_advanced)
        lay.addWidget(self.more_grid)
        self.more_grid.hide()
        lay.addStretch(1)

        # the header: a pill per card (one for the folded ones), and at the right that each option is only here
        self.places = [(self.routine_card, _("The routine"))] + [
            (c, c.title_text) for c in (self.password_card, self.notify_card, self.install, self.downloads,
                                        self.terminal_card, self.another, self.language, self.experts) if c is not None]
        self.pills = []
        for card, text in [x for x in self.places if x[0] not in self.advanced] + [(self.b_advanced, _("Advanced"))]:
            p = pill(text, _("Shows the card “{card}”.").format(card=text), None, self)
            p.clicked.connect(lambda _c=False, w=card, p=p: self.show_card(w, keyboard=p.hasFocus()))
            self.pills.append(p)
        self.only_here = small(muted(_("Each option is only here"), self, wrap=False))
        self.only_here.setToolTip(_("Each option of Zypp Desk is on this page, and only here."))

        self.install.sw_rec.toggled.connect(self._recommends)
        self.routine_card.changed.connect(self._show_recommends)
        if self.downloads is not None:
            self.downloads.ahead_done = self.notify_card._timer_tip if here else (lambda: None)
        self._show_recommends()

    def header_filters(self):
        return self.pills

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        # "Each option is only here" gives way when the pills would need a second line for it
        need = sum(p.sizeHint().width() + 6 for p in self.pills) + self.only_here.sizeHint().width() + 40
        self.only_here.setVisible(self.width() >= need)

    def header_actions(self):
        return [self.only_here]

    def show_card(self, card, keyboard=False):
        """A pill: the page scrolls so that the card is at the top, and the card says "here" for a moment. keyboard: the
        pill was pressed with it, and it goes on from the first control of the card."""
        if card in self.advanced or card is self.b_advanced:
            if not self.b_advanced.isChecked():
                self.b_advanced.setChecked(True)
                QTimer.singleShot(0, self, lambda: self.show_card(card, keyboard))  # once they are laid out
                return
        sa = self.parentWidget()
        while sa is not None and not isinstance(sa, QScrollArea):
            sa = sa.parentWidget()
        if sa is not None and sa.widget() is not None:
            # the card's top where the first card's is (the page's top margin): the routine scrolls back to 0
            y = card.mapTo(sa.widget(), QPoint(0, 0)).y() - self.layout().contentsMargins().top()
            sa.verticalScrollBar().setValue(max(0, y))
        if card is self.b_advanced:
            pass  # (it says itself that it is open)
        elif hasattr(card, "flash"):
            card.flash()
        else:  # the routine's card
            from .settings_parts import FLASH_STYLE
            card.setStyleSheet(FLASH_STYLE)
            QTimer.singleShot(1300, lambda: card.setStyleSheet(""))
        if keyboard:
            where_to = self.more_grid if card is self.b_advanced else card
            stops = [w for w in where_to.findChildren(QWidget) if w.isVisible() and w.isEnabled()
                     and w.focusPolicy() & Qt.FocusPolicy.TabFocus
                     and (not isinstance(w, QRadioButton) or w.isChecked())]  # (of a group, the chosen one)
            if stops:
                def where(w):
                    at = w.mapTo(where_to, QPoint(0, 0))
                    return at.y() // 16, at.x()
                min(stops, key=where).setFocus(Qt.FocusReason.TabFocusReason)

    def activated(self):
        super().activated()
        # every time: the routine may have changed (Updates, a .zdesk), a download may have tested the servers,
        # and "Show the terminal" may have been pressed
        self.routine_card.refresh()
        self._show_recommends()
        self.terminal_card.sync()
        if self.downloads is not None:
            self.downloads.refresh()

    def reload(self):
        self.notify_card.reload()
        self.install.reload()
        if self.downloads is not None:
            self.downloads.reload()
        self.zconf.reload()
        run_async(_only_requires, on_done=self._only_requires_read)

    def _only_requires_read(self, value, err):
        self.install.only_requires = value if err is None else None
        self._show_recommends()

    # ------------------------------------------------------------------ recommended packages: one option
    def _recommends(self, on):
        """Recommended packages too (on) or not, for everything Zypp Desk installs: the prepared changes, the
        window of "Simulate updating everything" and the routine's steps (--no-recommends)."""
        s = self.ctx.settings
        s["apply_no_recommends"] = not on
        s["dup_no_recommends"] = not on
        s.save()
        self.routine_card.set_recommends(on)
        self.install.show_tips()
        self._show_recommends()

    def _show_recommends(self):
        from .settings_routine import items_of
        self.install.show_recommends(items_of(self.routine_card.text()))


def _only_requires():
    """zypp.conf's solver.onlyRequires as libzypp reads it now ("true": recommended packages are never installed)."""
    return zyppconf.Snapshot().effective()["solver.onlyRequires"]["value"]


# ============================================================ health check rows (Maintenance)
HEALTH_GREY = GREY
PLAIN_LINK = APP_LINK  # links in a sentence, to another place of the app: without the underline
LINK_KEYS = Qt.TextInteractionFlag.LinksAccessibleByMouse | Qt.TextInteractionFlag.LinksAccessibleByKeyboard


class _LinkFocus(QObject):
    """Tab into a label of links lands on its first link (Shift+Tab on its last): a QLabel alone first stops on
    itself, with no link chosen, where Enter does nothing."""

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.FocusIn and ev.reason() in (Qt.FocusReason.TabFocusReason,
                                                                Qt.FocusReason.BacktabFocusReason):
            forward = ev.reason() == Qt.FocusReason.TabFocusReason
            QTimer.singleShot(0, obj, lambda: obj.hasFocus() and obj.focusNextPrevChild(forward))
        return False


_link_focus = None


def keyboard_links(label, on=True):
    """The links of a rich-text label as stops of Tab, opened with Enter (as with a click). on=False: only the
    mouse, and no stop of Tab (a label whose text has no link now)."""
    global _link_focus
    if not on:
        label.setTextInteractionFlags(Qt.TextInteractionFlag.LinksAccessibleByMouse)
        return label
    if _link_focus is None:
        _link_focus = _LinkFocus()
    label.setTextInteractionFlags(LINK_KEYS)
    if not label.property("keyboard_links"):
        label.setProperty("keyboard_links", True)
        label.installEventFilter(_link_focus)
    return label


def health_check_names(fine=False):
    from .. import health
    return health.check_names(fine)


def clear_layout(lay):
    while lay.count():
        it = lay.takeAt(0)
        w = it.widget()
        if w is not None:
            discard(w)


def health_row(severity, title, text="", details=(), action=None, parent=None):
    """One finding: a coloured dot (its importance), the title, one plain sentence, "▸ Details" when there are
    some, and a button on the right. action: (text, slot), (text, slot, tooltip) or (text, slot, tooltip, icon
    name), or None. Every text is plain text (package and repository names come from outside)."""
    from PySide6.QtWidgets import QFrame
    from ..style import GREEN, ORANGE, RED
    row = QFrame(parent)
    row.setObjectName("card")
    row.setFrameShape(QFrame.Shape.StyledPanel)
    h = QHBoxLayout(row)
    h.setContentsMargins(14, 10, 12, 10)
    h.setSpacing(12)
    dot = QLabel(row)
    dot.setFixedSize(10, 10)
    color = {"high": RED, "medium": ORANGE, "low": HEALTH_GREY, "ok": GREEN}.get(severity)
    dot.setStyleSheet(f"background: {color}; border-radius: 5px;" if color else "background: transparent;")
    dot_box = QVBoxLayout()
    dot_box.setContentsMargins(0, 5, 0, 0)
    dot_box.addWidget(dot)
    dot_box.addStretch(1)
    h.addLayout(dot_box)
    v = QVBoxLayout()
    v.setSpacing(2)
    t = QLabel(row)
    t.setTextFormat(Qt.TextFormat.PlainText)
    t.setWordWrap(True)
    t.setText(title)
    f = t.font()
    f.setBold(True)
    t.setFont(f)
    v.addWidget(t)
    if text:
        m = muted("", row)
        m.setTextFormat(Qt.TextFormat.PlainText)
        m.setText(text)
        v.addWidget(m)
    if details:
        lines = list(details)
        body = muted("", row)
        body.setTextFormat(Qt.TextFormat.PlainText)
        body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        body.setText("\n".join(lines[:400] + (["…"] if len(lines) > 400 else [])))
        body.setVisible(False)
        # the same fold as everywhere else (question.More): blue, and the keyboard focus shows
        v.addWidget(question.More(_("▸ Details"), _("▾ Hide the details"), body), 0, Qt.AlignmentFlag.AlignLeft)
        v.addWidget(body)
    # short lines also in a wide window (B10): the text is at most 800 px wide, the button stays at the right
    col = QWidget(row)
    col.setLayout(v)
    col.setMaximumWidth(800)
    h.addWidget(col, 1)
    h.addStretch(0)
    if action:
        label, slot = action[0], action[1]
        # '&' in a name: not a mnemonic. The icon: the one of the page it leads to
        b = button(label.replace("&", "&&"), action[3] if len(action) > 3 else None, slot, parent=row)
        if len(action) > 2 and action[2]:
            b.setToolTip(action[2])
        # beside the title and its sentence, also when the details are open
        h.addWidget(b, 0, Qt.AlignmentFlag.AlignTop if details else Qt.AlignmentFlag.AlignVCenter)
    return row


def firmware_question(plan, changes, snapshots=None):
    """The question before the removal of the firmware this computer does not use is prepared (question.confirm's
    arguments). changes: health.firmware_changes(plan). snapshots: snapper keeps a snapshot of / before each change
    (None: look now), and with it the files removed: the space comes back only when those snapshots go."""
    from .. import health
    if snapshots is None:
        snapshots = diskspace.snapshots_in_use()
    what = health.firmware_for()
    sizes = plan.get("sizes") or {}
    remove = plan["remove"]
    n = len(remove)
    lines = [f"{name} ({nice_bytes(sizes.get(name, 0))})" + (f": {what[name]}" if name in what else "")
             for name, _why in remove]
    items = [("package-remove|edit-delete",
              ngettext("Remove {n} firmware package", "Remove {n} firmware packages", n).format(n=n),
              (_("No device of this computer uses them. About {size} comes back once the snapshots from before this "
                 "change are deleted.") if snapshots else
               _("No device of this computer uses them. Frees about {size}.")).format(
                  size=nice_bytes(plan["size_freed"])), lines)]
    locks = [target for kind, target, _opts in changes if kind == "lock"]
    if locks:
        items.append(("object-locked", pgettext("change", "Lock {name}").format(name=locks[0]), _(
            "The kernel recommends it: without the lock, the next kernel update would install it again, and all the "
            "firmware with it. The lock appears in Computer › Locks, where you can remove it.")))
    kept = list(plan["keep"]) + list(plan["unsure"])
    items.append(("dialog-ok-apply|emblem-ok",
                  ngettext("Keep {n} firmware package", "Keep {n} firmware packages", len(kept)).format(n=len(kept)),
                  _("What the devices of this computer use, and what a dock or an adapter may need."),
                  [f"{name}: {why}" for name, why in kept]))
    warning = None
    if plan.get("lock") and not locks:
        warning = _("Zypp Desk could not tell which repository has kernel-firmware-all, so it is not locked: the "
                    "next kernel update may install all the firmware again. Lock it in Computer › Locks once the changes are "
                    "done.")
    return dict(title=_("Keep only the firmware this computer needs?"), yes=_("Prepare it"),
                icon_name="cpu|computer", window_title=_("Firmware"),
                lead=_("Nothing changes yet: the bar at the bottom shows the exact zypper commands, and “Simulate” "
                       "there shows what they would do."),
                items=items, warning=warning, password=False, help_topic="drivers",
                means=_("the devices of this computer keep working. A device you plug in later may need firmware "
                        "that is gone: each firmware package says which devices it is for, so “Install new "
                        "recommended packages” (zypper inr) puts the right one back once the device is plugged in "
                        "(simulate it first: it also installs anything else your programs recommend)."),
                queue=True)


def vendor_line(p):
    line = _("{name}: {vendor} → “{repo}” {version}").format(
        name=p["name"], vendor=p.get("vendor") or _("no vendor"), repo=p["repo"], version=p["cand_edition"])
    return line + ("  " + _("(an older version)") if p.get("downgrade") else "")


def vendor_question(packages):
    """The question before packages left from another vendor go back to the vendor of their repository
    (question.confirm's arguments), or None when no package can switch (only older versions)."""
    switch = [p for p in packages if not p.get("downgrade")]
    if not switch:
        return None
    n = len(switch)
    repos = sorted({p["repo"] for p in switch})
    items = [("package-install|system-software-install",
              ngettext("Install {n} package again from its repository",
                       "Install {n} packages again from their repositories", n).format(n=n),
              ngettext("From {repos}. From then on zypper updates it from there.",
                       "From {repos}. From then on zypper updates them from there.", n).format(repos=", ".join(repos)),
              [vendor_line(p) for p in switch])]
    left = [p for p in packages if p.get("downgrade")]
    if left:
        items.append(("package-x-generic",
                      ngettext("Leave {n} package as it is", "Leave {n} packages as they are", len(left)).format(
                          n=len(left)),
                      _("Your repositories only have older versions of them."), [vendor_line(p) for p in left]))
    return dict(title=_("Switch these packages to their repository's vendor?"), yes=_("Prepare it"),
                icon_name="system-software-update", items=items, password=False, help_topic="health",
                lead=_("Nothing changes yet: Simulate shows what else would change with them."),
                means=_("the programs stay; only the place their updates come from changes. The version of the "
                        "repository may be built differently (with other codecs, for example)."), queue=True)
