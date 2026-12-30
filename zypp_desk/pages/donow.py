# SPDX-License-Identifier: GPL-3.0-or-later
"""Install or remove one program now, from its card or from the search: the window that says what will happen
(pages/plan.py), and on yes exactly that. What is prepared in the bar at the bottom is not touched.

install(): the figures come from zypper's solver, without a password; "Simulate the installation…" asks zypper itself.
remove(): 'zypper remove' also takes away, without asking, every package that needs the one it removes. So zypper
simulates the removal first (with the password, which is then remembered for the real one): when exactly what the window
said would go goes, it is done; when something else would go too, the same window comes back with a red box that says
it, and asks again.
"""

from shiboken6 import isValid

from .. import cleandeps, forecast, protect, question
from ..i18n import _, ngettext
from ..simulation import (cancelled, locked_out, locked_text, merge_results, parse_dry_run, summary_lines,
                          why_not_simulated)
from ..tasks import run_async
from ..txqueue import Action, TxQueue, install_alias, pkg_ident
from ..updatejob import from_simulation
from . import plan


def full_name(name, package):
    """The name of a program in the windows that ask, with the one of its package in parentheses when nothing in it tells
    that they are the same ("GNU Image Manipulation Program (gimp)"): the commands, the end and the history say that
    one. A Flatpak app: the short name of its ID."""
    from ..webrepos import app_name
    short = app_name(package) if package.count(".") > 1 else package
    a, b = ("".join(c for c in x.casefold() if c.isalnum()) for x in (name, short))
    alike = not b or a in b or b in a or any(len(x) > 2 and x in b for x in name.casefold().split())
    return name if alike else f"{name} ({short})"


def _queue(ctx, actions):
    q = TxQueue(getattr(ctx.queue, "settings", None) or ctx.settings)
    with q.batch():
        for a in actions:
            q.add(a)
    return q


def _say(ctx, text, kind="info"):
    view = getattr(getattr(ctx, "terminal", None), "view", None)
    if view is not None:
        view.note(text, kind)


def tell_wait(parent):
    question.confirm(parent, _("Something is running now"), _("OK"), icon_name="dialog-information",
                     lead=_("Wait until the current command finishes."), password=False,
                     buttons=[("no", _("OK"), False, _("Closes this window."))])


def _wait(ctx, parent):
    """True when something runs: it says to wait."""
    if not ctx.runner.busy and not (hasattr(ctx, "working") and ctx.working()):
        return False
    tell_wait(parent)
    return True


def tell_locked(parent):
    """Another program is using zypper: it only has to wait."""
    question.confirm(parent, _("The package manager is busy"), _("OK"), icon_name="dialog-information",
                     lead=locked_text(), password=False, buttons=[("no", _("OK"), False, _("Closes this window."))])


def _simulated(ctx, parent, sims):
    """What zypper's dry runs say, with its lines in the terminal; None when they did not run (stopped, no password,
    another program using zypper: a window says this one, as nobody pressed anything to make it stop)."""
    stopped = bool(getattr(ctx.runner, "stopped", False))
    why = why_not_simulated(sims, stopped=stopped)
    if why:
        _say(ctx, why)
        if not stopped and locked_out(sims) and not cancelled(sims):
            tell_locked(parent)
        return None
    res = merge_results([parse_dry_run(st.output, source="zypper " + (st.args[2] if len(st.args) > 2 else ""),
                                       code=st.code) for st in sims])
    for line in summary_lines(res):
        _say(ctx, line, "error" if res["problems"] else "ok")
    return res


def _problem(ctx, actions, title):
    """zypper finds a problem: the changes go to the bar and are simulated there, where the ways to solve it are."""
    _say(ctx, _("zypper finds a problem with {name}: choose how to solve it in the window.").format(name=title))
    with ctx.queue.batch():
        for a in actions:
            ctx.queue.add(a)
    ctx.simulate_queue()


def _turn(ctx):
    """The last one pressed is the one that asks: never two windows, one after the other. The button of the one before
    (it may be another: the card's, the one of the ticked ones) stops saying that it is looking."""
    stop = getattr(ctx, "install_stop", None)
    ctx.install_turn, ctx.install_asking, ctx.install_stop = object(), None, None
    if stop:
        stop()
    return ctx.install_turn


def _looking(ctx, parent):
    """The button that was pressed says that it is looking, until ctx.install_stop() is called."""
    busy = getattr(parent, "set_thinking", None)
    if busy:
        busy(True)
        ctx.install_stop = lambda: isValid(parent) and busy(False)


def look_first(ctx, parent, fn, then):
    """Something has to be known before the window: fn() in a thread, then(its result, the error). It takes the turn: if
    something else is pressed meanwhile, nothing comes of this one."""
    if _wait(ctx, parent):
        return
    turn = _turn(ctx)
    _looking(ctx, parent)

    def known(res, err):
        if getattr(ctx, "install_turn", None) is turn:
            _looked(ctx)
            then(res, err)
    run_async(fn, on_done=known)


def _for_now(parent, here, still):
    """Whether the window still is for now when its figures come: not over another page (here: the button could be seen
    when it was pressed), nor when still() says no (the ticks changed: the page asks again)."""
    return (not here or isValid(parent) and parent.isVisible()) and (still is None or still())


def _solver_name(a):
    """What an install is called for zypper's solver (forecast.py): the version that repository has, for one that names its
    repository."""
    return f"{pkg_ident(a)}={a.opts['edition']}" if a.opts.get("edition") and install_alias(a) else a.target


def _looked(ctx):
    stop, ctx.install_stop, ctx.install_asking = getattr(ctx, "install_stop", None), None, None
    if stop:
        stop()


# ------------------------------------------------------------------ install
def install(ctx, parent, actions, title, source="", simulated=False, then=None, app=False, several=None, still=None,
            switch=None):
    """Install a program. actions: what the bar would hold for it; title: its name for people; source: where it comes
    from; app: it has an entry in the menu of the desktop (not just a package). simulated: zypper simulates it first,
    and the window shows what it answered. then(): after it was done. several: the ones ticked in Programs (dicts with
    title, kind, app, source and installation), all in this one window; with only one it is as if it had been
    installed from its card. switch: it is one you have, that goes to another vendor (whynot.reason()). still(): False when the window is not for now any more (_for_now)."""
    if _wait(ctx, parent):
        return
    several = several if several and len(several) > 1 else None
    if several:
        title = plan.names_of(several)
    asking = (simulated, tuple((a.kind, a.target) for a in actions))
    if getattr(ctx, "install_asking", None) == asking:
        return  # pressed twice: its window is on its way
    turn = _turn(ctx)
    q = _queue(ctx, actions)
    if simulated:
        sims = q.simulation_steps()
        if not sims:
            return

        def ran(_ok):
            res = _simulated(ctx, parent, sims)
            if res is None:
                return
            if res["problems"]:
                _problem(ctx, actions, title)
                return
            _ask_install(ctx, parent, q, actions, title, source, from_simulation(res), True, then, app, several)
        ctx.run(sims, _("Simulation of the installation of {name}").format(name=title), on_done=ran)
        return
    names = [_solver_name(a) for a in actions if a.kind == "install"]
    if not names or len(names) != len(actions) and not several:  # a Flatpak app, a file: zypper's solver does not know it
        _ask_install(ctx, parent, q, actions, title, source, None, False, then, app, several)
        return
    args = ["--no-recommends"] if ctx.settings.get("apply_no_recommends") else []
    ctx.install_asking = asking
    _looking(ctx, parent)
    here = parent.isVisible()

    def known(facts, err):
        if getattr(ctx, "install_turn", None) is not turn:
            return  # another one was pressed meanwhile: its own answer comes
        _looked(ctx)
        if not _for_now(parent, here, still) or _wait(ctx, parent):
            return
        if facts and not err and not facts.get("ok"):
            _problem(ctx, actions, title)
            return
        _ask_install(ctx, parent, q, actions, title, source, None if err else facts, False, then, app, several, switch)
    run_async(forecast.figures, "install", names, args, dict(ctx.settings), None, False, on_done=known)


def _have_already(ctx, actions):
    """What the window says first when the one program asked for is the same as one you have from another place (a
    Flatpak app of a program you have as a package, or the other way round), else ''."""
    if len(actions) != 1 or actions[0].kind not in ("install", "flatpak-install"):
        return ""
    from .. import finder
    a = actions[0]
    try:
        twin = finder.have_already(ctx, "flatpak" if a.kind == "flatpak-install" else "rpm", a.target,
                                   a.opts.get("name") or "")
    except Exception:  # noqa: BLE001 (what the window has read is not as expected: the question goes without it)
        twin = None
    if not twin:
        return ""
    return finder.twin_text(twin) + ". " + _("With this one you would have the program twice, each with its own entry "
                                             "in the menu and its own settings.")


def _ask_install(ctx, parent, q, actions, title, source, facts, simulated, then, app, several=None, switch=None):
    flat = all(a.kind == "flatpak-install" for a in actions)
    if facts and facts.get("ok") and not any(facts.get(k) for k in ("new", "changed", "removed")) and not any(
            a.kind == "flatpak-install" for a in actions):
        # it arrived meanwhile (a terminal, another window), or it is a group whose packages are all here
        question.confirm(parent, _("{name} is already installed").format(name=title), _("OK"),
                         icon_name="dialog-information", password=False,
                         lead=_("It and everything it needs are already on this computer: there is nothing to do."),
                         buttons=[("no", _("OK"), False, _("Closes this window."))])
        ctx.after_change()
        return
    steps = q.steps()
    if several:
        p = plan.several_plan(several, steps, facts)
    elif switch:
        p = plan.switch_plan(title, steps, facts, source, switch)
    else:
        p = plan.install_plan(title, steps, facts, source, flatpak=flat, app=app or flat)
        twice = _have_already(ctx, actions)
        if twice:
            p["lead"] = twice + " " + p["lead"]
    dlg = plan.PlanDialog(parent, p, simulated)
    key = dlg.exec()
    dlg.deleteLater()
    if key == "yes":
        # (a Flatpak app is in no list of packages: nothing to compare)
        ctx.apply_only(actions, (_("Switching {name}") if switch else _("Installing {name}")).format(name=title),
                       on_done=_after(ctx, then), said=facts)


def _after(ctx, then):
    def done(ok):
        ctx.after_change()
        if ok and then is not None:
            then()
    return done


# ------------------------------------------------------------------ remove
def remove_several(ctx, parent, actions, several, protected=(), then=None, still=None):
    """Remove the ones ticked in Programs (several: as in install()) now, with what only they needed, after one window
    that says all that goes. protected: the names of the ticked ones that stay because you protected them. still: as in
    install()."""
    if _wait(ctx, parent):
        return
    if len(several) == 1 and several[0]["kind"] == "package":  # as from its card
        from .removedlg import RemoveDialog
        d = several[0]
        dlg = RemoveDialog(ctx, dict(name=d["name"], kind="package", installed=None), None, d["name"], parent,
                           title=full_name(d["title"], d["name"]), now=True)
        dlg.exec()
        dlg.deleteLater()
        return
    turn = _turn(ctx)
    names, here = [a.target for a in actions if a.kind == "remove"], parent.isVisible()

    def known(goes, err):
        if getattr(ctx, "install_turn", None) is not turn:
            return
        _looked(ctx)
        if not _for_now(parent, here, still) or _wait(ctx, parent):
            return
        q = _queue(ctx, actions)
        p = plan.remove_several_plan(several, q.steps(), None if err else goes, protected)
        dlg = plan.PlanDialog(parent, p)
        key = dlg.exec()
        dlg.deleteLater()
        if key == "yes":
            remove(ctx, parent, actions, plan.names_of(several), p["expected"], then, p["steps"], several=True)
    if not names:  # only Flatpak apps: zypper has nothing to say
        known(None, None)
        return
    _looking(ctx, parent)
    run_async(cleandeps.goes_with, names, dict(ctx.settings), on_done=known)


def remove(ctx, parent, actions, title, expected, then=None, said=None, several=False):
    """Remove a program now. expected: the names its window said would go (the program, and what only it needed);
    said: the steps that window said (pages/removedlg.py), for the window that asks again. several: title is the names
    of more than one."""
    if _wait(ctx, parent):
        return
    q = _queue(ctx, actions)
    sims = q.simulation_steps()
    if not sims:  # only Flatpak apps
        ctx.apply_only(actions, _("Removing {name}").format(name=title), on_done=_after(ctx, then))
        return

    def ran(_ok):
        res = _simulated(ctx, parent, sims)
        if res is None:
            return
        if res["problems"]:
            _problem(ctx, actions, title)
            return
        gone = [x["name"] for x in res.get("groups", {}).get("to-remove", [])]
        others = sorted(set(gone) - set(expected))
        kept = protect.protected_rpms(ctx.settings, gone) if gone else []
        if others or kept:
            facts = from_simulation(res)
            dlg = plan.PlanDialog(parent, plan.remove_plan(title, q.steps(), facts, others, kept, said, several))
            key = dlg.exec()
            dlg.deleteLater()
            if key != "yes":
                return
        ctx.apply_only(actions, _("Removing {name}").format(name=title), on_done=_after(ctx, then),
                       said=from_simulation(res))
    ctx.run(sims, _("Simulation of the removal of {name}").format(name=title), on_done=ran)


def uninstall_flatpak(ctx, parent, app, title, installation, delete_data, then=None):
    """Uninstall a Flatpak app now (with its data in your home folder, when you say so), after asking."""
    if _wait(ctx, parent):
        return
    acts = [Action("flatpak-uninstall", app, installation=installation, delete_data=bool(delete_data))]
    q = _queue(ctx, acts)
    dlg = plan.PlanDialog(parent, plan.uninstall_plan(title, q.steps(), bool(delete_data)))
    key = dlg.exec()
    dlg.deleteLater()
    if key == "yes":
        ctx.apply_only(acts, _("Removing {name}").format(name=title), on_done=_after(ctx, then))


def others_words(others, title):
    """The sentence of the red box: what else would go, and why."""
    n = len(others)
    shown = ", ".join(others[:12]) + (" …" if n > 12 else "")
    return ngettext("{names} needs something that goes with {name}, so zypper would take it away too. If you use it, "
                    "do not go on.",
                    "{names} need something that goes with {name}, so zypper would take them away too. If you use any "
                    "of them, do not go on.", n).format(names=shown, name=title)
