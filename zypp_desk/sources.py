# SPDX-License-Identifier: GPL-3.0-or-later
"""Where a program can come from, and what each place means for an openSUSE computer: what is good and what is
not about installing it from there, and which place is the safest. The internet search (pages/findrepo.py) shows
this side by side when the same program is in several places.

A place is a key of PLACES. ORDER lists them from the safest for openSUSE Tumbleweed to the least safe: the official
package first, then what cannot touch the system (a verified Flatpak app), then repositories that are built for
Tumbleweed or signed by the authors, and last what is made for another distribution or whose origin nobody checked.
No Qt here: only words and the order.
"""

from . import distro
from .i18n import _

# how safe a place is for this computer: only "good" and "fine" places are ever recommended
GOOD, FINE, CAREFUL, RISKY, NO = "good", "fine", "careful", "risky", "no"

ORDER = ("official", "flathub_verified", "team", "vendor_repo", "flathub_unverified", "vendor_flatpak", "vendor_rpm",
         "personal", "vendor_rhel", "copr_tumbleweed", "copr", "vendor_by_name", "vendor_unchecked")

# the place → (level, family): one card per family, the best place of the family
_LEVEL_FAMILY = {
    "official": (GOOD, "official"),
    "flathub_verified": (GOOD, "flathub"),
    "team": (FINE, "team"),
    "vendor_repo": (FINE, "vendor"),
    "flathub_unverified": (FINE, "flathub"),
    "vendor_flatpak": (FINE, "vendor"),
    "vendor_rpm": (FINE, "vendor"),
    "personal": (CAREFUL, "personal"),
    "vendor_rhel": (CAREFUL, "vendor"),
    "copr_tumbleweed": (CAREFUL, "copr"),
    "copr": (RISKY, "copr"),
    "vendor_by_name": (RISKY, "vendor"),
    "vendor_unchecked": (NO, "vendor"),
}


def level(place):
    return _LEVEL_FAMILY[place][0]


def family(place):
    return _LEVEL_FAMILY[place][1]


def rank(place):
    return ORDER.index(place)


def recommendable(place):
    return level(place) in (GOOD, FINE)


def family_title(fam):
    """The name of a kind of place, as the card says it."""
    return {"official": _("openSUSE, official package"),
            "team": _("Build Service, a team's project"),
            "personal": _("Build Service, one person's project"),
            "flathub": _("Flathub"),
            "vendor": _("The authors' web site"),
            "copr": _("Fedora COPR")}[fam]


def pros_cons(place, signed=None):
    """([what is good], [what is not]) about installing from this place: short lines, the most important first.
    signed: for an RPM file of the authors, whether it is signed (None: not known)."""
    t = {
        "official": (
            [_("Built and tested by openSUSE together with the rest of the system."),
             _("It updates with your usual updates; nothing is added.")],
            [_("A new version can take a few days to arrive after the authors release it.")]),
        "flathub_verified": (
            [_("Published by the program's own developers (verified on Flathub)."),
             _("It runs apart from the system: it cannot break openSUSE packages or an update."),
             _("Easy to remove completely, with its data.")],
            [_("The first install also downloads shared parts (runtimes), often a few hundred MB."),
             _("It reaches your files and devices only through the permissions it asks for: plugins or some "
               "parts of the desktop may not work the same.")]),
        "flathub_unverified": (
            [_("It runs apart from the system: it cannot break openSUSE packages or an update."),
             _("Flathub reviews the apps it publishes.")],
            [_("Packaged by someone else, not by the program's developers."),
             _("The first install also downloads shared parts (runtimes), often a few hundred MB.")]),
        "team": (
            [_("Built for Tumbleweed by an openSUSE team, often where the official package is prepared."),
             _("It updates with your usual updates.")],
            [_("It adds a repository: its newer libraries can replace openSUSE's and cause conflicts in an "
               "update.")]),
        "personal": (
            [_("Built for Tumbleweed, and sometimes the newest version there is.")],
            [_("One person keeps it, and nobody else reviews it."),
             _("It can stop being updated at any time."),
             _("It adds a repository: its libraries can replace openSUSE's.")]),
        "vendor_repo": (
            [_("Straight from the authors, as soon as they release it."),
             _("Signed with the authors' key; it updates with your usual updates.")],
            [_("openSUSE does not review it."),
             _("It adds the repository of another company or project.")]),
        "vendor_rhel": (
            [_("Straight from the authors, signed with their key.")],
            [_("Made for Fedora or Red Hat: library names can differ in openSUSE, so it can fail to install."),
             _("It adds the repository of another company or project.")]),
        "vendor_rpm": (
            [_("Straight from the authors."),
             _("“Programs from the web” can follow it and tell you when there is a new version.")],
            [_("No repository: it only updates through Zypp Desk."),
             _("Often not signed, so rpm cannot confirm who made it.")]),
        "vendor_flatpak": (
            [_("Straight from the authors' own server."),
             _("It runs apart from the system.")],
            [_("Not reviewed by Flathub; it adds the authors' remote to your user installation.")]),
        "vendor_by_name": (
            [_("Maybe the authors' own site.")],
            [_("Found only by its name: nobody checked that the site belongs to the authors.")]),
        "vendor_unchecked": (
            [],
            [_("Its packages could not be checked: Zypp Desk does not add it.")]),
        "copr_tumbleweed": (
            [_("Built for Tumbleweed too, so the dependencies fit.")],
            [_("Made by one person or team on Fedora's build service; nobody at openSUSE reviews it.")]),
        "copr": (
            [_("Sometimes the only package there is.")],
            [_("Built for Fedora, not for openSUSE: it can fail to install or break other programs."),
             _("Made by one person or team; nobody at openSUSE reviews it.")]),
    }
    pros, cons = (list(x) for x in t[place])
    if place == "vendor_rpm" and signed is not None:
        cons = [c for c in cons if c != _("Often not signed, so rpm cannot confirm who made it.")]
        if signed:
            pros.append(_("Signed by its makers."))
        else:
            cons.append(_("Not signed, so rpm cannot confirm who made it."))
    return [distro.here(x) for x in pros], cons


def upstream(version):
    """The authors' version of an edition: 2025.10.0 of 1:2025.10.0-2.16."""
    v = (version or "").split(":", 1)[-1]
    return v.partition("-")[0]
