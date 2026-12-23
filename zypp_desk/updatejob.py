# SPDX-License-Identifier: GPL-3.0-or-later
"""What the green button of Updates does with what is ticked: one job, made once, that the window that asks, the
simulation and the run all use. What is said, what is simulated and what runs are the same steps.

- Everything ticked: the routine as it is (Settings › The routine), then what the routine does not update and is ticked
  (Flatpak apps, firmware), then the programs from the web.
- Some of it: the same steps with the ticked packages alone. 'zypper dup' cannot leave packages out, so they are
  updated by name ('zypper update -- names'), after looking for what is new and downloading them first, as the routine
  does. What came in as a dependency stays so (Step.keep_auto).
- At the end, in both, what nothing needs any more is removed (unneeded.py), unless Settings › The routine says no.

Each step has the name of its box in the band at the top of the window (Step.phase): what it does, in words.
"""

from . import routine
from .i18n import ngettext, pgettext
from .runner import Step, zypper_subcommand

# options of a routine's 'zypper dup' that 'zypper update' does not have, and whether they take a value
DUP_ONLY = {"--from": True, "--remove-orphaned": False}
REFRESH = {"refresh", "ref", "refresh-services", "refs"}


class PhaseName(str):
    """The name of a box of the band, with a shorter one for a narrow window ("Download 39 packages", "Download 39")."""

    short = ""

    def __new__(cls, text, short=""):
        out = super().__new__(cls, text)
        out.short = short or str(text)
        return out


def copy(st):
    """A new Step with the same command (a Step keeps its state and output: each run gets its own)."""
    out = Step(st.program, list(st.args), cond=st.cond, root=st.root, lang=st.lang, capture=st.capture,
               strict=st.strict, shown=st.shown, phase=st.phase, trust=st.trust, optional=st.optional)
    out.keep_auto = st.keep_auto
    for extra in ("band_title", "band_cmd", "actions", "extra", "notice_name"):
        if hasattr(st, extra):
            setattr(out, extra, getattr(st, extra))
    return out


def is_refresh(st):
    return st.program == "zypper" and zypper_subcommand(st.args) in REFRESH


def named_steps(steps, names):
    """The routine's own steps for these packages alone: its refresh, the download when it downloads first, and
    'zypper update -- names' with the options of its dup that update has too."""
    out = [copy(st) for st in steps if is_refresh(st)] or [Step("zypper", ["-n", "-v", "refresh"], strict=True)]
    for st in out:
        st.cond = "always"
    cut = routine.split_for_parts(steps)
    args, lic = routine.dup_arguments(cut["dup"]) if cut else (["update"], True)
    opts, skip = [], False
    for a in args:
        name = a.split("=", 1)[0]
        if skip:
            skip = False
        elif name in DUP_ONLY:
            skip = DUP_ONLY[name] and "=" not in a
        elif a not in ("dist-upgrade", "update"):
            opts.append(a)
    glob = opts[:args.index("dist-upgrade" if "dist-upgrade" in args else "update")]
    opts = opts[len(glob):]
    agree = ["--auto-agree-with-licenses"] if lic or any(routine.is_download_only(s) for s in steps) else []
    first = any(st.program == "zypper" and routine.is_download_only(st) for st in steps)
    tail = [*agree, *opts, "--", *names]
    if first:
        out.append(Step("zypper", ["-n", "-v", *glob, "update", "--download-only", *tail], cond="always"))
    out.append(Step("zypper", ["-n", "-v", *glob, "update", *tail], cond="success" if first else "always"))
    for st in out:
        st.keep_auto = not is_refresh(st)
    return out


class UpdateJob:
    """rows: the ticked rows of Updates; total: how many could be ticked; names: the packages updated by name, or None
    when the routine updates the whole system; steps: the routine's (or the named ones); extra: the ticked Flatpak apps
    and firmware the routine does not update; web: the ticked programs from the web; clean: what is no longer needed
    goes at the end."""

    def __init__(self, rows, total, names, steps, extra, web, clean):
        self.rows, self.total, self.names = list(rows), total, names
        self.steps, self.extra, self.web, self.clean = list(steps), list(extra), list(web), bool(clean)
        self.whole = bool(rows) and len(rows) == total  # every row of the list is ticked
        self.late = []  # the kinds the list had not finished looking for (words): they are not in the job
        self.facts = None  # forecast.figures(), or zypper's own simulation (from_simulation)
        self.room = None  # diskspace.update_room(): the window of a whole update shows it
        self.asked = True  # its simulation asked the repositories itself (False: they had just been asked)
        self.pick = None  # in how many parts the window starts with (None: what is best for the disk)
        self.listed = set()  # the packages of the list, ticked or not

    @property
    def repo_names(self):
        return [r["name"] for r in self.rows if r["kind"] == "repo"]

    @property
    def with_them(self):
        """The packages that are not ticked and change too, because a ticked one needs them (known with the figures).
        The window, its button, the band and the history count them: "kate and 1 more"."""
        f = self.facts or {}
        if self.names is None or not f.get("ok"):
            return []
        asked = set(self.names)
        return list(dict.fromkeys(x[0] for k in ("changed", "new") for x in f.get(k) or [] if x[0] not in asked))

    @property
    def rest(self):
        """How many rows of the list stay as they are."""
        return max(0, self.total - len(self.rows) - len(self.listed.intersection(self.with_them)))

    @property
    def zypper(self):
        """It updates packages of the repositories (not only a Flatpak app or a program from the web)."""
        return self.names is None and any(st.program == "zypper" for st in self.steps) or bool(self.names)

    def question(self):
        """(kind, names, args) for forecast.figures()."""
        st = self.final()
        args = routine.dup_arguments(st)[0] if st is not None else []
        if self.names is not None:
            return "update", list(self.names), [a for a in args[:args.index("--")] if a.startswith("-")] \
                if "--" in args else []
        return ("update-all" if args and args[0] == "update" else "dup"), [], [a for a in args if a.startswith("-")]

    def final(self):
        """The step that updates the packages."""
        return next((st for st in reversed(self.steps) if st.program == "zypper"
                     and zypper_subcommand(st.args) in ("dup", "dist-upgrade", "up", "update")
                     and not routine.is_download_only(st)), None)

    def simulation(self):
        """The steps of "Simulate": zypper looks for what is new, then the dry run of the update (the last one)."""
        st = self.final()
        if st is None:
            return []
        args = routine.dup_arguments(st)[0]
        i = args.index("--") if "--" in args else len(args)
        sim = Step("zypper", ["--xmlout", "-n", *args[:i], "--dry-run", *args[i:]], lang="C", capture=True, cond="always")
        pre = [copy(s) for s in self.steps if is_refresh(s)]
        for s in pre:
            s.cond = "always"
            s.phase = refresh_name()
        sim.phase = PhaseName(pgettext("phase", "Simulate it"))
        return pre + [sim]

    def leave_out(self, names):
        """Packages that cannot be updated on their own (forecast: stuck) leave the job: they go with the whole
        update. What the window, the button and the band count is what will be updated. The ticks do not change."""
        gone = set(names)
        if not gone or self.names is None:
            return
        self.names = [n for n in self.names if n not in gone]
        self.rows = [r for r in self.rows if r["kind"] != "repo" or r["name"] not in gone]
        self.whole = False
        for st in list(self.steps):
            if "--" not in st.args:
                continue
            i = st.args.index("--")
            st.args = st.args[:i + 1] + [a for a in st.args[i + 1:] if a not in gone]
            st.label = st.display()
            if len(st.args) == i + 1:
                self.steps.remove(st)
        if not self.names:
            self.steps = []

    def run_steps(self, refreshed=False):
        """The steps that run, in order, each with its box's name. refreshed: a simulation has just looked for what is
        new, so the run starts at the next step (it does what was simulated)."""
        out = [copy(st) for st in self.steps if not (refreshed and is_refresh(st))] + [copy(st) for st in self.extra]
        if out:
            out[0].cond = "always"
        name_phases(out, self)
        return out


def make(steps, rows, ticked, kinds, clean, extra_steps):
    """The job for the ticked rows. steps: the saved routine's; rows: every row that can be ticked; kinds: the kinds of
    rows the routine updates ('repo', 'flatpak', 'firmware'); extra_steps(rows): the commands for ticked Flatpak apps
    and firmware (the prepared changes' own)."""
    def of(which, kind):
        return [r for r in which if r["kind"] == kind]

    whole = len(ticked) == len(rows)
    # what the routine would update though it is not ticked: those steps of the routine do not run as they are
    partial = set() if whole else {k for k in kinds if len(of(ticked, k)) != len(of(rows, k)) or not of(rows, k)}
    if "repo" not in kinds and of(ticked, "repo"):  # a routine that updates no package: the ticked ones, by name
        partial.add("repo")
    covered = set(kinds) - partial
    names = [r["name"] for r in of(ticked, "repo")] if "repo" in partial else None
    if whole and names is None:
        out = [copy(st) for st in steps]
    else:
        out = [copy(st) for st in steps if st.program == "zypper"] if names is None else \
            named_steps(steps, names) if names else []
        for kind, program in (("flatpak", "flatpak"), ("firmware", "fwupdmgr")):
            if kind in covered:
                out += [copy(st) for st in steps if st.program == program]
    more = [r for r in ticked if r["kind"] in ("flatpak", "firmware") and r["kind"] not in covered]
    extra = list(extra_steps(more)) if more else []
    for st in extra:
        st.cond = "always"
        # not the update itself: when only one of these fails, the notice at the end is not red
        st.optional = True
        st.extra = True
    job = UpdateJob(ticked, len(rows), names, out, extra, [r["name"] for r in of(ticked, "web")], clean)
    job.listed = {r["name"] for r in of(rows, "repo")}
    return job


# ------------------------------------------------------------------ the figures
def from_simulation(res, forecast=None):
    """The figures of zypper's own simulation (simulation.parse_dry_run) as forecast.figures() gives them. What is
    left over afterwards, and whether a restart is needed, come from the forecast made with the same lists."""
    g = res.get("groups", {})
    out = dict(ok=bool(res.get("ok")), problems=list(res.get("problems") or []), stuck=[], zypper=True,
               new=[[x["name"], x["edition"]] for x in g.get("to-install", [])],
               changed=[[x["name"], x.get("old") or "", x["edition"]]
                        for k in ("to-upgrade", "to-downgrade", "to-reinstall", "to-change-arch", "to-change-vendor",
                                  "to-upgrade-change-arch", "to-downgrade-change-arch")
                        for x in g.get(k, [])],
               removed=[[x["name"], x["edition"]] for x in g.get("to-remove", [])])
    for k in ("download", "disk"):
        try:
            out[k] = int(float(res.get(k) or 0))
        except (TypeError, ValueError):
            out[k] = 0
    f = forecast or {}
    from .forecast import KERNEL
    out["kernel"] = next((v.split(":", 1)[-1].rsplit("-", 1)[0] for n, v in out["new"] if KERNEL.fullmatch(n)), "")
    out["restart"] = bool(out["kernel"] or f.get("restart"))
    out["clean"] = list(f.get("clean") or [])
    out["lists"] = f.get("lists") or 0
    return out


# ------------------------------------------------------------------ the names of the boxes
def _n(n):
    from PySide6.QtCore import QLocale
    return QLocale().toString(n)


def refresh_name():
    return PhaseName(pgettext("phase", "Look for what is new"), pgettext("phase-short", "What is new"))


def work_name():
    """(An update in parts: each one is simulated before anything is installed.)"""
    name = PhaseName(pgettext("phase", "Work out the parts"), pgettext("phase-short", "Work out"))
    name.lasting = True  # several runs, with Zypp Desk's own calculations between them: done when the next box starts
    return name


def download_name(n=None):
    if not n:
        return PhaseName(pgettext("phase", "Download"))
    return PhaseName(ngettext("Download {n} package", "Download {n} packages", n).format(n=_n(n)),
                     pgettext("phase-short", "Download {n}").format(n=_n(n)))


def update_name():
    """(With no number: how many it does is in the box as it counts, "14 of 39", and what is new counts there too.)"""
    return PhaseName(pgettext("phase", "Update everything"), pgettext("phase-short", "Update"))


NAME_MAX = 24  # a longer name does not fit in a button or in a box


def short_name(name):
    return name if len(name) <= NAME_MAX else name[:NAME_MAX - 1] + "…"


def and_more(name, more):
    """"kate and 2 more": what is ticked and how many packages go with it (a button, a title)."""
    return ngettext("{names} and {n} more", "{names} and {n} more", more).format(names=short_name(name), n=_n(more))


def update_words(n, name, more):
    """"Update kate and 1 more", "Update the 3 ticked and 2 more": the green button and the step of the window."""
    if n == 1:
        return pgettext("phase", "Update {name}").format(name=and_more(name, more))
    return ngettext("Update the {m} ticked and {n} more", "Update the {m} ticked and {n} more", more).format(
        m=_n(n), n=_n(more))


def ticked_name(names, more=0):
    if more:
        return PhaseName(update_words(len(names), names[0], more),
                         pgettext("phase-short", "Update {n}").format(n=_n(len(names) + more)))
    if len(names) == 1 and len(names[0]) <= NAME_MAX:
        return PhaseName(pgettext("phase", "Update {name}").format(name=names[0]), pgettext("phase-short", "Update"))
    return PhaseName(ngettext("Update the ticked one", "Update the {n} ticked", len(names)).format(n=_n(len(names))),
                     pgettext("phase-short", "Update {n}").format(n=_n(len(names))))


def web_name(names):
    if len(names) == 1 and len(names[0]) <= 24:
        return PhaseName(pgettext("phase", "{name}, from its website").format(name=names[0]), names[0])
    return PhaseName(ngettext("{n} program from the web", "{n} programs from the web", len(names)).format(
        n=_n(len(names))), pgettext("phase-short", "From the web"))


def changes_name(actions):
    """The box of a command of the prepared changes: what it does, in the words of the bar ("Update kate"), and how many
    more it does."""
    from .txqueue import describe_actions, installed_names
    words = describe_actions(actions, installed=installed_names([a.target for a in actions if a.kind == "install"]))
    if not words:
        return None
    first = words[0]["title"]
    if len(words) == 1:
        return PhaseName(first)
    return PhaseName(ngettext("{change} and {n} more", "{change} and {n} more", len(words) - 1).format(
        change=first, n=_n(len(words) - 1)), first)


def clean_name():
    return PhaseName(pgettext("phase", "Leave it clean"), pgettext("phase-short", "Clean up"))


def name_phases(steps, job):
    """Give each step the name of its box, from the job and its figures."""
    f = job.facts or {}
    down = len(f.get("new") or []) + len(f.get("changed") or []) if f.get("ok") else 0
    for st in steps:
        if getattr(st, "mirrors_test", False) or st.program != "zypper":
            continue  # their own names (workstrip.phase_name)
        sub = zypper_subcommand(st.args)
        if sub in REFRESH:
            st.phase = refresh_name()
        elif routine.is_download_only(st):
            st.phase = download_name(down) if sub != "patch" else PhaseName(pgettext("phase", "Download the patches"),
                                                                              pgettext("phase", "Download"))
        elif sub in ("dup", "dist-upgrade", "up", "update"):
            st.phase = ticked_name(job.names, len(job.with_them)) if job.names is not None else update_name()
