# SPDX-License-Identifier: GPL-3.0-or-later
"""What went less than well in a change that zypper did all the same: the repositories that did not answer while it ran,
and the scripts of packages that failed, from its own words.

What zypper does without one of them: 'refresh' ends with exit code 4 and the rest are refreshed; 'install', 'update' and
'patch' go on with the others and end with 106; 'dup' refuses to run (4), because without one of its repositories an update
of the whole system could take away what comes from it. zypper names each one in a line of its own ("Skipping repository
'X' because of the above error."), in the language it runs in. No Qt."""
import re
import time

from .i18n import _

EXIT_WITHOUT_SOME = 106  # it did its work without a repository that did not answer
EXIT_SCRIPT_FAILED = 107  # everything is installed, but the script of a package failed
_CODES = (4, EXIT_WITHOUT_SOME)
_SKIPPING = "Skipping repository '%s' because of the above error."
_NOT_REFRESHED = "Some of the repositories have not been refreshed because of an error."
_REFUSES = ("Due to the treatment of orphaned packages dist-upgrade depends on a proper repository setup more than any other "
            "command. It must not continue if enabled repositories fail to refresh. This may severely damage the system. "
            "If a failing repository is actually not needed, it must be disabled.")
# what zypper and libzypp write when they refuse the signing key of a repository (with -n they never ask: they reject)
_KEY_REFUSED = ("New repository or package signing key received:", "Signature verification failed",
                "Signature verification failed for file '%1%' from repository '%2%'.",
                "File '%1%' is signed with an unknown key '%2%'.",
                "File '%1%' from repository '%3%' is signed with an unknown key '%2%'.",
                "Signatures public key is not available")
_key = {}  # the repositories whose key was refused the last time zypper said why it skipped them: name -> the
# fingerprint of the key zypper showed before it refused it ("" when it showed none)
_key_at = {}  # name -> when zypper refused it (a Unix time)
_key_words = {}
_FINGERPRINT = re.compile(r"\b(?:[0-9a-f]{4} ?){10}(?![0-9a-f])")
_NO_HOST = re.compile(r"could not resolve host(?:name)?:?\s*'?([\w-]+(?:\.[\w-]+)+)", re.I)
_SCRIPT = re.compile(r"%(?:pre|post|preun|postun|pretrans|posttrans|preuntrans|postuntrans|trigger\w*|filetrigger\w*|"
                     r"transfiletrigger\w*)\(([^()\s]+)\)")
_rx = {}


def _line_rx(lang):
    if lang not in _rx:
        from .pages.workstrip import _zypper_catalog
        words = {_SKIPPING, _zypper_catalog(lang).gettext(_SKIPPING)}
        _rx[lang] = re.compile("|".join(r"^(?:.*?: )?" + r"['\"“”«»„]?(.+?)['\"“”«»„]?".join(
            re.escape(re.sub(r"['\"“”«»„]$|^['\"“”«»„]", "", x)) for x in w.split("%s")) + r"\s*$"
            for w in words if w.count("%s") == 1), re.M)
    return _rx[lang]


def _refusal_words(lang):
    """The words of _KEY_REFUSED in English and in the language zypper runs in: of each sentence, its longest piece
    between the names it carries."""
    if lang not in _key_words:
        from .pages.workstrip import _zypper_catalog
        said = set()
        for w in _KEY_REFUSED:
            for cat in (None, _zypper_catalog(lang), _zypper_catalog(lang, "zypp")):
                piece = max(re.split(r"%\d%|%s", cat.gettext(w) if cat else w), key=len).strip(" '\"“”«».:")
                if len(piece) >= 12:
                    said.add(piece.lower())
        _key_words[lang] = tuple(said)
    return _key_words[lang]


def in_text(text, lang=None):
    """The names of the repositories that did not answer, as zypper writes them. It also keeps which of them zypper
    skipped because it does not trust their signing key (key_refused()): what it wrote before naming each one."""
    from .i18n import user_lang
    from .pages.workstrip import ANSI_RE
    lang = lang if lang is not None else user_lang()
    text = ANSI_RE.sub("", text or "")
    found, at = [], 0
    for m in _line_rx(lang).finditer(text):
        name = next(g for g in m.groups() if g).strip()
        found.append(name)
        before, at = text[at:m.start()].lower(), m.end()
        if any(w in before for w in _refusal_words(lang)):
            shown = _FINGERPRINT.findall(before)
            _key[name] = shown[-1].replace(" ", "").upper() if shown else ""
            _key_at[name] = time.time()
        elif before.strip():  # (a line alone says nothing about why)
            forget_key(name)
    return list(dict.fromkeys(found))


def key_refused(names):
    """The ones among these that zypper skipped because of their signing key: a new one, a changed one, or one this
    computer no longer has. It is not a matter of the connection."""
    return [n for n in names if n and n in _key]


def refused_fingerprint(name):
    """The fingerprint of the key zypper showed for this repository before it refused it (40 digits), or ""."""
    return _key.get(name, "")


def refused_at(name):
    """When zypper refused the key of this repository (a Unix time), or 0."""
    return _key_at.get(name, 0)


def forget_key(name):
    """Its key is no longer refused (it was imported, or zypper refreshed the repository since)."""
    _key.pop(name, None)
    _key_at.pop(name, None)


def says_the_same(line, names, lang=None):
    """This line of zypper is only about them ("Repository 'X' is invalid.", "Some of the repositories have not been
    refreshed…")."""
    from .i18n import user_lang
    from .pages.workstrip import _zypper_catalog
    cat = _zypper_catalog(lang if lang is not None else user_lang())
    return any(n in line for n in names) or any(
        w in line for m in (_NOT_REFRESHED, "Could not refresh the repositories because of errors.") for w in (m, cat.gettext(m)))


def in_steps(steps):
    """The same, of these steps that have run: only the ones whose exit code says so are read. "": one that zypper has not
    named."""
    out = []
    for st in steps:
        if getattr(st, "program", "") == "zypper" and getattr(st, "code", None) in _CODES:
            out += in_text(getattr(st, "output", ""), getattr(st, "lang", None)) or (
                [""] if st.code == EXIT_WITHOUT_SOME else [])
    return list(dict.fromkeys(out))


def offline(text):
    """No Internet connection: not even the address of one of openSUSE's servers, or of two different ones, could be
    looked up (curl says it, always in English)."""
    hosts = {h.lower().rstrip(".") for h in _NO_HOST.findall(text or "")}
    return len(hosts) > 1 or any(h.endswith("opensuse.org") for h in hosts)


def offline_in(steps):
    return any(offline(getattr(st, "output", "")) for st in steps
               if getattr(st, "program", "") == "zypper" and getattr(st, "code", None) not in (0, None))


def dup_refused(text, lang=None):
    """zypper said that an update of the whole system must not go on while a repository does not answer."""
    from .i18n import user_lang
    from .pages.workstrip import _zypper_catalog
    said = " ".join((text or "").split())
    return any(" ".join(w.split())[:60] in said for w in
               (_REFUSES, _zypper_catalog(lang if lang is not None else user_lang()).gettext(_REFUSES)))


def refused(st):
    """The repositories because of which this dup did not run at all, or []."""
    from .runner import zypper_subcommand
    if getattr(st, "program", "") != "zypper" or getattr(st, "code", None) != 4 \
            or zypper_subcommand(st.args) not in ("dup", "dist-upgrade"):
        return []
    return in_steps([st])


def without_xml(messages):
    """(the names, the messages that are not about them) of a simulation: [(kind, text)] of its <message>s."""
    names = list(dict.fromkeys(n for _kind, t in messages for n in in_text(t, "C")))
    if not names:
        return [], messages
    first = tuple(f"Repository '{n}' is invalid." for n in names)
    return names, [(k, t) for k, t in messages if not t.startswith((*first, _NOT_REFRESHED)) and not in_text(t, "C")]


# ------------------------------------------------------------------ in words
def names_text(names):
    from .pages.operations import names_text as join
    return join([n for n in names if n])


def _split(names):
    """(the ones whose key zypper refused, the others)."""
    key = key_refused(names)
    return key, [n for n in names if n not in key]


def not_trusted(names):
    return _("zypper does not trust the signing key of {names}.").format(names=names_text(names))


def no_answer(names):
    key, rest = _split(names)
    if key:
        return not_trusted(key) + (" " + no_answer(rest) if rest else "")
    if not any(names):
        return _("A repository did not answer.")
    return _("{names} did not answer.").format(names=names_text(names))


def went_on(names):
    """It was done without them: for the end of a change."""
    key, rest = _split(names)
    if key:
        return _("zypper does not trust the signing key of {names}: nothing new comes from there until you import "
                 "its key.").format(names=names_text(key)) + (" " + went_on(rest) if rest else "")
    if not any(names):
        return _("A repository did not answer: what is new there will come with another update.")
    return _("{names} did not answer: what is new there will come with another update.").format(names=names_text(names))


def left_out(names):
    """A simulation without them."""
    key, rest = _split(names)
    if key and not rest:
        return (_("zypper does not trust the signing key of {names}: this is what can be done without it.")
                if len(names) == 1 else
                _("zypper does not trust the signing key of {names}: this is what can be done without them.")).format(
                    names=names_text(names))
    return (_("{names} did not answer: this is what can be done without it.") if len(names) == 1 else
            _("{names} did not answer: this is what can be done without them.")).format(names=names_text(names))


def waits(names, no_internet=False):
    """Nothing was done: an update of the whole system needs all of them."""
    if no_internet:
        return no_connection() + " " + _("Nothing has been installed.")
    key, rest = _split(names)
    if key:
        text = _("zypper does not trust the signing key of {names}: the key has changed, or this computer does not "
                 "have it. An update of the whole computer needs every repository, so nothing has been "
                 "installed.").format(names=names_text(key)) + " " + key_todo()
        return text + (" " + no_answer(rest) + " " + todo() if rest else "")
    return _("{names} did not answer. An update of the whole computer needs every repository, so nothing has been "
             "installed.").format(names=names_text(names)) + " " + todo()


def key_todo():
    """What to do about a repository whose key zypper refuses: trying again later does not help."""
    return _("It is not the connection. In Sources, “Look at the key…” shows the key with its fingerprint: compare it "
             "with the one on the repository's own web site and import it. Until then, if it is not one of "
             "openSUSE's, you can disable the repository in Sources.")


def no_connection():
    return _("There seems to be no Internet connection: check the Wi-Fi or the cable, and try again.")


def todo():
    return _("Check the Internet connection and try again later. If it is always the same repository and it is not one "
             "of openSUSE's, you can disable it in Sources.")


def scripts_in(steps):
    """The packages whose install script failed (exit code 107: everything is installed), from rpm's own lines
    ("%post(kate-2-1.x86_64) scriptlet failed": the first word is the same in every language)."""
    out = []
    for st in steps:
        if getattr(st, "program", "") == "zypper" and getattr(st, "code", None) == EXIT_SCRIPT_FAILED:
            out += [m.rsplit("-", 2)[0] for m in _SCRIPT.findall(getattr(st, "output", "") or "")] or [""]
    return list(dict.fromkeys(out))


def scripts_text(names):
    names = [n for n in names if n]
    return (_("Everything is installed, but the script that sets up {names} afterwards reported an error.").format(
        names=names_text(names)) if names else
        _("Everything is installed, but the script that sets up a package afterwards reported an error.")) + " " + \
        _("If the program does not work well, reinstall that package.")
