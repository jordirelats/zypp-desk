# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs of yours that an update of the whole system would take away because openSUSE has retired their name.

The package openSUSE-release carries a list of what openSUSE has retired (its provides weakremover(name), some 67,000
names; a new Leap has one too). Every 'zypper dup' also removes the installed packages on that list that no repository
has (libzypp: solver.upgradeRemoveDroppedPackages, on by default); the list is the one of the openSUSE-release there will
be afterwards, a new one or the one there is. That is right for the old packages of openSUSE itself, but it looks only
at the name: a program installed from its website goes too when openSUSE once had a package called the same, and nothing
says it beforehand.

forecast.py makes the same second calculation as zypper, so the window says what goes and why. Of those, the ones that
did not come from openSUSE, and the protected apps (protect.py), are kept: hold() puts a lock on them right before the
dup and takes it away right after it, in the same run. A lock does what is needed and no more: the rest of the list goes
as always, and it does not stay, since a locked package could not be updated from its website. The lock that an update
cut short leaves behind is remembered (settings["temp_locks"], with held): the end of that update, or the next one,
takes it away (unneeded.held).

The window asks about a program once: if you keep it, the next updates keep it too and only say so
(settings["kept_retired"]).

'zypper update' never looks at the list: only the dup does.
"""

import fnmatch
import re
import subprocess
import time

from . import backend, host, protect
from .i18n import _, ngettext

_OPENSUSE = ("opensuse", "suse")  # the vendors whose packages the list is about (libzypp treats both as one)
_DUP = ("dup", "dist-upgrade")


_REMOVER = re.compile(r"\s*weakremover\((?P<name>.+?)\)(?:\s+(?P<range>[<>=]+\s+\S+))?\s*")


def entry(dep):
    """(name, range) of a line of the list: ("bitwarden", "") for 'weakremover(bitwarden)', ("kernel-pae", "< 3.11") for
    the few that are only for some versions; ("", "") for anything else."""
    m = _REMOVER.fullmatch(dep)
    return (m["name"], m["range"] or "") if m else ("", "")


def from_opensuse(vendor):
    return (vendor or "").strip().lower().startswith(_OPENSUSE)


def _names_on_the_list(args):
    """The names openSUSE has retired, from the openSUSE-release that is installed and from the one in the repositories:
    the second one is what the dup installs (and with it, looks at)."""
    p = host.run(["rpm", "-q", "--whatprovides", "product()", "--qf", "[%{=NAME}\t%{PROVIDENAME}\n]"], capture_output=True,
                 text=True, errors="replace", env=backend.ENV_C, timeout=60)
    rows = [ln.partition("\t")[::2] for ln in p.stdout.splitlines()]
    out = {entry(dep)[0] for _name, dep in rows}
    products = sorted({name for name, dep in rows if dep})
    if products:
        version = [a for a in args if a.startswith("--releasever")]  # the move to a new Leap
        try:
            p = backend.run_c([*version, "--no-refresh", "info", "--provides", *products], timeout=60)
            out |= {entry(ln)[0] for ln in p.stdout.splitlines()}
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # the installed list is nearly the same
    return out - {""}


def locked_by_you(settings, names):
    """Of these names, the ones you have locked yourself, whole: nothing takes them away, and the lock is yours."""
    from . import unneeded
    own = set(unneeded.to_unlock(settings))
    pats = [lk["name"] for lk in backend.locks() if unneeded.whole_lock(lk) and lk.get("spec") not in own]
    return {n for n in names if any(fnmatch.fnmatchcase(n, p) for p in pats)}


def installed_risk(settings=None, args=()):
    """[[name, version, why]] of what the next dup could take away though it is yours, from rpm and zypper alone: for
    when there is no forecast (no python3-solv, another computer with an older Zypp Desk). why: "foreign" (it did not
    come from openSUSE), "known" (the same, and you have already said that it stays) or "protected". args: the dup's
    own: with --remove-orphaned every package that no repository has goes, because you asked for it, and only the
    protected apps are looked at. What cannot be known counts as at risk: a lock too many does no harm. To be called in
    a thread."""
    option = "--remove-orphaned" in args
    given = {a.split("=", 1)[0] for a in args}
    try:
        from .forecast import yes_or_no
        if not option and ("--from" in given or not yes_or_no("solver.upgradeRemoveDroppedPackages", True)):
            return []
        listed = set() if option else _names_on_the_list(args)
        if not option and not listed:
            return []
        p = host.run(["rpm", "-qa", "--qf", "%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{VENDOR}\n"],
                     capture_output=True, text=True, errors="replace", env=backend.ENV_C, timeout=60)
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    have = {}
    for ln in p.stdout.splitlines():
        name, _sep, rest = ln.partition("\t")
        if option or name in listed:
            have[name] = rest.partition("\t")[::2]
    shielded = set(protect.protected_rpms(settings, have)) if have else set()
    from . import unneeded
    leave = unneeded.autoinstalled() | set((settings or {}).get("auto_deps") or [])
    known = set((settings or {}).get("kept_retired") or [])
    mine = {n: "protected" if n in shielded else "known" if n in known else "foreign"
            for n, (_v, vendor) in have.items()
            if n in shielded or not option and not from_opensuse(vendor) and n not in leave}
    if mine and not given & {"-r", "--repo"}:  # (with -r, zypper reads one repository: the others' count as in none)
        try:
            alone = {d["name"] for d in backend.special_list("orphaned") if d.get("installed")}
        except Exception:  # noqa: BLE001 - it could not be asked
            alone = set()
        mine = {n: why for n, why in mine.items() if n in alone} if alone else mine
    try:
        yours = locked_by_you(settings, mine) if mine else set()
    except Exception:  # noqa: BLE001 - the locks could not be read
        yours = set()
    return [[n, have[n][0], why] for n, why in sorted(mine.items()) if n not in yours]


def risk(facts, settings=None, args=()):
    """The same, from the forecast when it says it (forecast.figures: keep), else from rpm: then the forecast is given
    what it did not say (all of them would go: whether they do is not known). To be called in a thread."""
    if facts and "keep" in facts:
        return [list(x) for x in facts["keep"]]
    keep = installed_risk(settings, args)
    if facts and facts.get("ok") and keep:
        there = {x[0] for x in facts.get("removed") or []}
        gone = [[n, v] for n, v, _why in keep]
        option = "--remove-orphaned" in args
        facts.update(keep=keep, goes=[n for n, _v in gone], retired=[], orphaned=[], broken=[], without=dict(
            removed=sorted([*(facts.get("removed") or []), *(x for x in gone if x[0] not in there)]),
            clean=list(facts.get("clean") or []), disk=facts.get("disk") or 0, broken=[],
            retired=[] if option else [n for n, _v in gone], orphaned=[n for n, _v in gone] if option else []))
        facts["removed"] = [x for x in facts.get("removed") or [] if x[0] not in set(facts["goes"])]
    return keep


def going(facts, keep):
    """Of keep (risk()), what this update would really take: all of them when it is not known."""
    if facts and "goes" in facts:
        return [x for x in keep if x[0] in set(facts["goes"])]
    return [] if facts else list(keep)  # (facts of a problem to solve first: nothing is said yet, and they are kept)


def choice(facts, keep):
    """The names that the window asks about: the ones that would go, but not a protected app, which always stays, nor
    what you have already said that stays."""
    return [n for n, _v, why in going(facts, keep) if why == "foreign"]


def remember(settings, names):
    """You were asked about these programs and kept them: the next updates do it without asking."""
    have = list(settings.get("kept_retired") or [])
    new = [n for n in names if n not in have]
    if new:
        settings["kept_retired"] = have + new
        settings.save()


def unkept(facts, keep):
    """The figures if what the window asks about is not kept."""
    other = (facts or {}).get("without")
    if not other:
        return facts
    stay = {x[0] for x in keep if x[2] != "foreign"}
    return dict(facts, **{k: [x for x in other.get(k) or [] if (x if isinstance(x, str) else x[0]) not in stay]
                          for k in ("removed", "clean", "retired", "orphaned", "broken")},
                disk=other.get("disk", facts.get("disk")), goes=[])


def look_again(settings, args=(), let_go=()):
    """What to keep (as risk() gives it), with the lists as they are now: the refresh of the update itself may bring an
    openSUSE-release that has retired one more, after the window was shown. let_go: the ones you said that may go. To be
    called in a thread."""
    from . import forecast
    facts = forecast.figures("dup", [], args, settings, None, False)
    return [x for x in risk(facts, settings, args) if x[0] not in set(let_go)]


# ------------------------------------------------------------------ the lock while the update runs
def lock_comment(now=None):
    """The comment of the lock (zypper addlock -m): Computer › Locks shows it if it ever stays behind."""
    return _("Zypp Desk, {date}: only while the update runs").format(
        date=time.strftime("%d/%m/%Y", time.localtime(int(now or time.time()))))


def why_text(names, option=False):
    """option: the update removes what no repository has (--remove-orphaned), be it on openSUSE's list or not."""
    if option:
        return ngettext("No repository has it any more, and this update removes what no repository has "
                        "(--remove-orphaned).", "No repository has them any more, and this update removes what no "
                        "repository has (--remove-orphaned).", len(names))
    return ngettext("openSUSE has retired a package with this name, and an update could take it away.",
                    "openSUSE has retired packages with these names, and an update could take them away.", len(names))


def said(st):
    """What the terminal says when this step of hold() has put the lock."""
    return stays_text(st.holds, st.option) + " " + _("The lock is only there while the update runs.")


def stays_text(names, option=False):
    from .pages.updates import join_list
    return ngettext("{names} stays.", "{names} stay.", len(names)).format(names=join_list(names)) + " " + \
        why_text(names, option)


def beforehand(steps, names):
    """What the terminal says before these steps start: the lock is not there yet while a dup only downloads, and zypper
    writes that what is kept will be removed. '' when nothing downloads that way."""
    from . import routine
    from .pages.updates import join_list
    from .runner import zypper_subcommand
    if not names or not any(st.program == "zypper" and zypper_subcommand(st.args) in _DUP and routine.is_download_only(st)
                            for st in steps):
        return ""
    return ngettext("{names} stays. While it downloads, zypper still writes that it will be removed: Zypp Desk locks it "
                    "right before the update.",
                    "{names} stay. While it downloads, zypper still writes that they will be removed: Zypp Desk locks "
                    "them right before the update.", len(names)).format(names=join_list(names))


def is_dup(st):
    """A step that really updates the whole system with dup (not a simulation, not only the download)."""
    from . import routine
    from .runner import zypper_subcommand
    return (st.program == "zypper" and zypper_subcommand(st.args) in _DUP and not st.capture
            and "--dry-run" not in st.args and not routine.is_download_only(st))


def hold(steps, names, look=None, stale=(), fresh=False):
    """The steps, with a lock on these names right before each dup and its removal right after it. The dup does not run
    if the lock could not be put. After a dup that fails, the lock stays for what comes next (the problem is solved and
    the dup runs again) and whoever ends the job takes it away.
    look(): (what to keep: look_again(), the names you have locked: locked_by_you()) as the lists are when the dup's turn
    comes. It is asked only when these steps refresh them before, or have just done it (fresh); then the two steps are
    there also without names, and are done without running if there are none.
    stale: the locks that an update cut short left behind: the ones that are not wanted now go before the dup."""
    from . import updatejob
    from .runner import Step
    names, out = list(dict.fromkeys(names or ())), []
    if any(hasattr(st, "holds") for st in steps):
        return list(steps)
    old = [n for n in dict.fromkeys(stale) if n not in names]

    def step(args, **kw):
        new = Step("zypper", ["-n", *args], **kw)
        new.option = "--remove-orphaned" in st.args
        new.phase = st.phase  # all of it is the same box of the band
        return new

    for st in steps:
        fresh = fresh or updatejob.is_refresh(st)
        if is_dup(st) and not getattr(st, "phase", None) and (names or old or look and fresh):
            st.phase = updatejob.update_name()
        if is_dup(st) and old:
            free = step(["removelock", "--", *old], cond=st.cond, optional=True)
            free.releases, free.with_next, old = old, True, []
            out.append(free)
        if not is_dup(st) or not names and not (look and fresh):
            out.append(st)
            continue
        lock = step(["addlock", "-m", lock_comment(), "--", *names], cond=st.cond)
        free = step(["removelock", "--", *names], cond="success", optional=True)
        lock.holds, free.releases, free.idle = names, names, not names
        if look and fresh:
            lock.prepare = _on_time(lock, free, look)
        lock.with_next = st.with_next = True  # one password for the three
        st.cond_alone, st.cond = st.cond, "success"
        out += [lock, st, free]
    return out


def _on_time(lock, free, look):
    """The lock's prepare() (runner.Step): the names the window said, and what the fresh lists add."""
    def prepare(_prep):
        try:
            rows, yours = look()
        except Exception:  # noqa: BLE001 - what the window said is kept all the same
            rows, yours = [], ()
        names = [n for n in dict.fromkeys([*lock.holds, *(x[0] for x in rows)]) if n not in set(yours)]
        lock.holds, free.releases, free.idle = names, names, not names
        lock.args = [*lock.args[:lock.args.index("--") + 1], *names]
        free.args = [*free.args[:free.args.index("--") + 1], *names]
        return lock.args if names else None
    prepare.anywhere = True  # it asks through host.py: also for another computer
    return prepare


def bare(steps):
    """The steps without the ones of hold(): to give what is left of a run to hold() again."""
    out = [st for st in steps if not is_ours(st)]
    for st in out:
        st.cond = getattr(st, "cond_alone", st.cond)
    return out


def is_ours(st):
    """A step that hold() put: the lock, or its removal."""
    return hasattr(st, "holds") or hasattr(st, "releases")


def step_starts(settings, st):
    """The lock is remembered before it is put: if the window or the connection dies right then, the next update takes
    it away."""
    from . import problemgroups, unneeded
    names = getattr(st, "holds", None)
    if not names:
        return
    st.new = [n for n in names if n not in unneeded.held(settings)]
    now = int(time.time())
    problemgroups.remember_temp_locks(settings, [
        dict(spec=n, type="package", repo="", added=now, tw=False, why=why_text([n], st.option), held=True) for n in names])


def step_done(settings, st, code=0):
    """A step ended. What it did not lock is not remembered, and what is unlocked neither."""
    from . import unneeded
    from .runner import PKEXEC_CANCELLED, zypper_subcommand
    if getattr(st, "new", None) and code in {1, 2, 3, 4, 5, 6, 7} | PKEXEC_CANCELLED:  # it says so: nothing was locked
        unneeded.forget(settings, unlocked=st.new)
    elif code == 0 and getattr(st, "releases", None):
        unneeded.forget(settings, unlocked=st.releases)
    elif code == 0 and st.program == "zypper" and zypper_subcommand(st.args) in ("removelock", "rl"):
        # you unlocked one of them, to solve a problem: it may go
        names = [n for n in unneeded.held(settings) if n in st.args]
        if names:
            unneeded.forget(settings, unlocked=names)
        return names
    return []


def without(res, names):
    """A simulation of the dup (simulation.parse_dry_run) that ran without the lock: what will be kept is not among what
    goes."""
    names, groups = set(names or ()), res.get("groups") or {}
    left = [x for x in groups.get("to-remove") or [] if x["name"] not in names]
    if not names or len(left) == len(groups.get("to-remove") or []):
        return res
    return dict(res, groups={k: v for k, v in dict(groups, **{"to-remove": left}).items() if v})


