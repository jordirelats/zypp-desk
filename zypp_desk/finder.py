# SPDX-License-Identifier: GPL-3.0-or-later
"""What the search of “What do you want to do?” finds besides the packages: the tasks of Zypp Desk, the options of
Settings and the programs of the catalogues. pages/findpanel.py shows them.

A task is something you may want to do (“Clean the package cache”, “Add a repository…”): its words, its icon, the
page it belongs to, what it does, its command, whether it can be undone, and how it is done. A task never does the
work itself: it calls what the page of that work already does (its questions, its checks), so that a task and its
page always do the same thing.

The search compares what you type, without accents or capitals, with the start of the words of each title and of
its search words, in the language of the window and in English: the tables are read twice, once with the
translations and once with the English text (_task_table(_, pgettext) is called with both), so that “clean” also
finds “Neteja la memòria cau de paquets”. When that finds nothing, words with the same beginning count too (alike():
“editing” and “edits”), and then the programs that have only some of the words, the most similar first
(close_programs()). No dictionary: it has to work in every language.

A program is found by its name, by what it is for (the search words and the categories its catalogue or its menu entry
give, in the language of the window and as written: “office”, “web browser”) and by its summary; the words typed may
be written together or apart (“libre office”). The programs you have go first, and a program from another place that
is the same as one you have says so (twin_text()).

Nothing here runs zypper: the programs come from the AppStream catalogues the window already reads (apps.catalogue,
read once, in a thread), and what is installed from the list of packages the window keeps (MainWindow._pkgs)."""

import difflib
import math
import re
import time
import unicodedata

from . import adminsession, host
from .i18n import _
from .i18n import _ as _tr  # (the tables are read with it: a test can give them another language)
from .i18n import ngettext
from .i18n import pgettext as _ptr

MIN_LETTERS = 2  # shorter than this, a word finds too much to be of use
MAX_TASKS = 6
MAX_OPTIONS = 3
MAX_PROGRAMS = 5
SAME_START = 4  # letters two words must share at the beginning to be taken for forms of the same one
FIGURES_TTL = 60  # seconds a figure of a task card (the size of the cache…) is shown again without looking
SHORT_LETTERS, SHORT_ALIKE = 6, 0.8  # a word typed this short only looks like one that is almost the same
INSIDE_LETTERS = 5  # a word this long also finds the names that have it inside ("office": LibreOffice)
THEME_LETTERS = 4  # a word this long finds the start of a word that says what a program is for; shorter, the whole word
MAX_THEME_FIRST = 2  # programs you have found only by what they are for, before the names that have the words


# ------------------------------------------------------------------ words
def fold(text):
    """'Neteja la memòria cau' → 'neteja la memoria cau': lower case, without accents; every other sign is a space."""
    text = unicodedata.normalize("NFKD", str(text or "")).casefold()
    text = text.replace("l·l", "ll")  # Catalan: "instal·lar" is one word
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^\w]+", " ", text).strip()


def words_of(*texts):
    out = []
    for t in texts:
        out += fold(t).split()
    return out


def match_score(query_words, title_words, other_words):
    """How well the words typed find a title: 0 when one of them starts no word; more when they start words of the
    title (rather than search words), and more again when the title starts with the first of them."""
    if not query_words:
        return 0
    score = 0
    for q in query_words:
        if any(w.startswith(q) for w in title_words):
            score += 3
        elif any(w.startswith(q) for w in other_words):
            score += 1
        else:
            return 0
    if title_words and title_words[0].startswith(query_words[0]):
        score += 2
    return score


def alike(typed, word):
    """How much a word looks like the one typed, from 0 to 1: 1 when it starts with it; less when both begin the same
    way (another form of the word, or a letter out of place near its end); 0 when they do not."""
    if word.startswith(typed):
        return 1.0
    if typed[:SAME_START] != word[:SAME_START] or min(len(typed), len(word)) < SAME_START:
        return 0
    same = next((i for i, (a, b) in enumerate(zip(typed, word)) if a != b), min(len(typed), len(word)))
    if same < 0.6 * len(typed):
        return 0
    ratio = difflib.SequenceMatcher(None, typed, word).ratio()
    # a short word that only shares its start with another one is another word ("correu" is not "correcta")
    return ratio if ratio >= (SHORT_ALIKE if len(typed) <= SHORT_LETTERS else 0) else 0


def alike_score(query_words, title_words, other_words):
    """match_score() for words that only look like them (alike()). The small words people write around the others (“a”,
    “the”) do not count when nothing has them."""
    small = set(words_of(FIRST_WORDS, _first_words()))
    score = 0
    for q in query_words:
        title = max((alike(q, w) for w in title_words), default=0)
        other = max((alike(q, w) for w in other_words), default=0)
        if not (title or other):
            if len(q) < 3 or len(q) == 3 and q in small:
                continue
            return 0
        score += max(3 * title, other)
    return score


# ------------------------------------------------------------------ the tasks
class Task:
    """One thing to do. Texts are already translated. The callables take (ctx, parent):
    now      does it now: after the page's own question when it changes the computer (green when `green`)
    prepare  prepares it (the bar at the bottom), after the page's own question when there is one
    open     the page it belongs to (its key), for “Open {page}”
    opens    `now` only opens something (a page, a list, a window): nothing runs and nothing changes
    note     what its button “Do it now” does first (a question, a simulation, nothing): the card says it
    Enter and a double click never run anything and never change anything (default())."""

    def __init__(self, tid, **kw):
        self.id = tid
        self.icon = kw.get("icon", "system-run")
        self.page = kw.get("page")  # the page it belongs to: its place says where it is
        self.title = kw.get("title", "")
        self.summary = kw.get("summary", "")
        self.what = kw.get("what", "")
        self.command = kw.get("command", "")
        self.undo = kw.get("undo", "")
        self.title_words = kw.get("title_words", [])
        self.words = kw.get("words_list", [])
        self.now = kw.get("now")
        self.now_label = kw.get("now_label") or _("Do it now…")
        self.green = kw.get("green", False)
        self.opens = kw.get("opens", False)
        self.note = kw.get("note", "")
        self.card = kw.get("card", "")  # the card of Settings it is on (“Where”), when it is there
        self.prepare = kw.get("prepare")
        self.prepare_label = kw.get("prepare_label") or _("Prepare it")
        self.open = kw.get("open")
        self.prefer_open = kw.get("prefer_open", False)  # a page first: Enter opens it
        self.figures = kw.get("figures")  # () → [(big, small)…], in a thread
        self.sub = kw.get("sub")  # (ctx) → a short line of numbers, or ""
        self.buttons = kw.get("buttons")  # [(label, icon, fn(ctx, parent), tip)] instead of now/prepare
        self.program = kw.get("program")  # the program the task is about (TASKS WITH …)
        self.order = kw.get("order", 0)

    def default(self):
        """What Enter and a double click on its row do: 'open' (its page), 'now' when `now` only opens something,
        'prepare' (the bar at the bottom, after the page's question when it has one) or 'card': a task that does
        something now (runs a command, downloads, changes the computer) is only done by its button on the card, and
        Enter or a double click only take the keyboard to that button."""
        if self.prefer_open and self.open:
            return "open"
        if self.now:
            return "now" if self.opens else "card"
        if self.prepare:
            return "prepare"
        if self.buttons:
            return "card"
        if self.open:
            return "open"
        return None


def _task_table(_, pgettext):
    """The tasks' texts: called with the translations and with English (str), see the module's docstring. The search
    words are not shown: translators add the words people would type in their language."""
    return {
        "update_all": dict(
            icon="system-software-update", page="updates",
            title=_("Update everything…"),
            summary=_("The whole computer, and at the end it leaves it clean"),
            words=pgettext("search words", "update upgrade everything all routine dup system new versions"),
            what=_("Brings the whole computer up to date: every package, the Flatpak apps, the firmware and the "
                   "programs from the web; at the end, it removes what nothing needs any more. A window says first "
                   "what will happen, and asks."),
            undo=_("Mostly: History keeps what it changed, with “Undo…”. A version no repository has any more "
                   "cannot come back.")),
        "update_sim": dict(
            icon="media-playback-start", page="updates",
            title=_("Simulate the update…"),
            summary=_("What updating everything would do, without doing it"),
            words=pgettext("search words", "simulate simulation try test dry run update upgrade what would happen"),
            what=_("zypper works out exactly what updating everything would do (with the administrator password), and a "
                   "window shows it. Nothing changes."),
            undo=_("Nothing to undo: nothing changes.")),
        "update_parts": dict(
            icon="system-software-update", page="updates",
            title=_("Update in parts…"),
            summary=_("The same update in 2, 3 or 4 parts, for a disk that is nearly full"),
            words=pgettext("search words", "update upgrade parts pieces small disk space full"),
            what=_("The window of “Update everything…”, with “In 2 parts” chosen: each part is downloaded, installed and "
                   "cleaned up before the next one, so the disk does not fill up."),
            undo=_("Mostly: History keeps what it changed, with “Undo…”. A version no repository has any more "
                   "cannot come back.")),
        "refresh": dict(
            icon="view-refresh", page="updates",
            title=_("Look for new updates"),
            summary=_("Refresh the repositories and see what is new"),
            words=pgettext("search words", "refresh repositories lists metadata look check updates new download"),
            what=_("Refreshes the lists of every repository, then looks for what is new, also in Flatpak, the programs "
                   "from the web and the firmware. Nothing is installed."),
            undo=_("Nothing to undo: nothing is installed.")),
        "clean": dict(
            icon="edit-clear-all", page="maintenance",
            title=_("Clean the package cache"),
            summary=_("The packages zypper downloaded and installed already"),
            words=pgettext("search words", "clean empty cache free space room disk tidy delete downloaded"),
            what=_("Deletes from /var/cache/zypp the packages already installed and the copies of the repositories' "
                   "lists. Your programs do not change."),
            undo=_("No need: what is needed again is downloaded again.")),
        "purge": dict(
            icon="preferences-system-linux|computer", page="maintenance",
            title=_("Remove old kernels"),
            summary=_("Keeps the one you use and the ones zypp.conf says"),
            words=pgettext("search words", "old kernels linux clean remove boot space free tidy"),
            what=_("Keeps the kernels set in zypp.conf (multiversion.kernels; on Tumbleweed /usr/etc/zypp/zypp.conf "
                   "and /etc/zypp/zypp.conf.d) and removes the rest."),
            undo=_("Only by installing that version again, if a repository still has it.")),
        "space": dict(
            icon="drive-harddisk", page="computer",
            title=_("Free up space on the disk"),
            summary=_("What takes room on the system disk"),
            words=pgettext("search words", "free up make space room disk full clean empty delete big size occupied"),
            what=_("Computer says how full the disk is, and “See what takes room…” says what can go."),
            undo=_("Nothing changes.")),
        "unneeded": dict(
            icon="edit-clear", page="packages",
            title=_("Remove what is no longer needed"),
            summary=_("Packages that came in as a dependency and that nothing needs"),
            words=pgettext("search words", "unneeded clean remove tidy no longer needed dependencies leftovers"),
            what=_("Shows the packages zypper says nothing needs any more: you choose which go, and their removal is "
                   "prepared."),
            undo=_("Yes: History keeps what it changed, with “Undo…”.")),
        "orphans": dict(
            icon="package-x-generic", page="packages",
            title=_("Packages that no repository has"),
            summary=_("Installed, but in none of your repositories (orphaned)"),
            words=pgettext("search words", "orphaned orphans packages no repository leftover clean old"),
            what=_("Shows the installed packages that no repository has any more. They are never updated."),
            undo=_("Nothing changes.")),
        "flatpak_unused": dict(
            icon="flatpak-discover|application-vnd.flatpak.ref", page="flatpak",
            title=_("Remove the Flatpak runtimes no app uses"),
            summary=_("Runtimes and extensions left behind by apps you removed"),
            words=pgettext("search words", "flatpak runtimes unused clean remove space free tidy"),
            what=_("Uninstalls the runtimes and extensions that no Flatpak app uses any more, of the system and of "
                   "your user. Your apps stay."),
            undo=_("No need: an app that needs one again brings it back.")),
        "web_tidy": dict(
            icon="edit-clear-history", page="websources",
            title=_("Tidy up old versions of the programs from the web"),
            summary=_("Old files of the programs you follow on the web"),
            words=pgettext("search words", "tidy clean old versions web downloads files trash"),
            what=_("Looks in the folder of the programs from the web for old versions, and lets you choose which "
                   "files go to the trash."),
            undo=_("Yes: the files go to the trash.")),
        "keys_unused": dict(
            icon="security-low|dialog-warning", page="keys",
            title=_("Delete the keys no source uses"),
            summary=_("Signing keys no repository uses and that signed none of your packages"),
            words=pgettext("search words", "keys signing gpg unused delete clean old trust"),
            what=_("Stops trusting the signing keys that no repository uses and that signed none of your packages. "
                   "It asks first, then prepares their deletion."),
            undo=_("Yes: a key can be imported again from its source.")),
        "verify": dict(
            icon="tools", page="maintenance",
            title=_("Check dependencies"),
            summary=_("Fix installed packages whose dependencies are broken"),
            words=pgettext("search words", "check verify dependencies broken fix repair"),
            what=_("Looks for installed packages whose dependencies are broken and proposes how to fix them."),
            undo=_("Yes: History keeps what it changed, with “Undo…”.")),
        "inr": dict(
            icon="tools", page="maintenance",
            title=_("Install new recommended packages"),
            summary=_("What your programs recommend and is missing"),
            words=pgettext("search words", "recommended recommends install new missing plugins translations codecs"),
            what=_("Installs every package your programs recommend that is not installed: new ones, and also ones "
                   "you removed. It may add many packages."),
            undo=_("Yes: History keeps what it changed, with “Undo…”.")),
        "cleanlocks": dict(
            icon="object-locked", page="maintenance",
            title=_("Clean useless locks"),
            summary=_("Locks that no longer match any package"),
            words=pgettext("search words", "locks clean useless old tidy"),
            what=_("Removes locks that no longer match any package."),
            undo=_("No need: they matched no package.")),
        "ps": dict(
            icon="system-reboot|view-refresh", page="maintenance",
            title=_("Programs using deleted files"),
            summary=_("Which programs to restart after an update"),
            words=pgettext("search words", "restart programs deleted files libraries running after update"),
            what=_("Programs that still use libraries replaced by an update and should be restarted."),
            undo=_("Nothing changes.")),
        "reboot": dict(
            icon="system-reboot", page="maintenance",
            title=_("Is a restart needed?"),
            summary=_("zypper says whether an update needs a restart"),
            words=pgettext("search words", "restart reboot needed kernel"),
            what=_("Asks zypper whether an update requires restarting the computer."),
            undo=_("Nothing changes.")),
        "licenses": dict(
            icon="text-x-generic", page="maintenance",
            title=_("Licenses report"),
            summary=_("The licenses of the installed packages"),
            words=pgettext("search words", "licenses license report legal"),
            what=_("Lists the licenses of the installed packages."),
            undo=_("Nothing changes.")),
        "health": dict(
            icon="tools", page="maintenance",
            title=_("Check the computer"),
            summary=_("What is worth a look, from the most to the least important"),
            words=pgettext("search words", "check health computer problems review maintenance look"),
            what=_("Zypp Desk looks at the software of this computer and tells you what is worth a look, from the "
                   "most to the least important."),
            undo=_("Nothing changes.")),
        "add_repo": dict(
            icon="list-add", page="repos",
            title=_("Add a repository…"),
            summary=_("From an address, the openSUSE Build Service or a .repo file"),
            words=pgettext("search words", "add repository repo source new obs packman address url"),
            what=_("Opens Sources › Repositories and its “Add a repository…”. The repository is prepared, with its "
                   "key: nothing changes until you confirm it."),
            undo=_("Yes: remove the repository in Sources.")),
        "import_key": dict(
            icon="document-import|list-add", page="keys",
            title=_("Import a key…"),
            summary=_("Trust the signing key of a repository or a program"),
            words=pgettext("search words", "import key gpg signing trust fingerprint add"),
            what=_("Reads a key from a file, an address or its fingerprint, shows whose it is, and prepares its "
                   "import."),
            undo=_("Yes: delete the key in Sources › Signing keys.")),
        "remove": dict(
            icon="edit-delete", page="programs",
            title=_("Remove a program"),
            summary=_("Choose it in Programs"),
            words=pgettext("search words", "remove uninstall delete take out get rid programs app"),
            what=_("Programs shows what this computer has: choose the program, and its “Remove…” says first what goes "
                   "with it."),
            undo=_("Yes: History keeps what it changed, with “Undo…”.")),
        "undo": dict(
            icon="edit-undo", page="history",
            title=_("Undo a change"),
            summary=_("Choose it in History"),
            words=pgettext("search words", "undo change history revert go back previous rollback restore snapshots"),
            what=_("History keeps every change, with its date and what it did. The ones that can be undone have "
                   "“Undo…”."),
            undo=_("Nothing changes.")),
        "undo_last": dict(
            icon="edit-undo", page="history",
            title=_("Undo the last change…"),
            summary="",
            words=pgettext("search words", "undo last change revert back rollback restore"),
            what=_("Puts back the packages this change removed or updated (when a repository still has them) and "
                   "removes the packages it installed, after a question, through the prepared changes and their "
                   "simulation. "
                   "Repositories, keys, locks and Flatpak apps are not undone."),
            undo=_("The undoing is prepared: nothing changes until you confirm it.")),
        "routine": dict(
            icon="document-edit", page="settings",
            title=_("Edit the routine…"),
            summary=_("The steps of “Update everything”"),
            words=pgettext("search words", "routine edit steps update everything dup settings"),
            what=_("The commands “Update everything” runs, one per step, and what it does at the end."),
            undo=_("Yes: edit it again, or choose one of the proposed routines.")),
        "export": dict(
            icon="document-export", page="settings",
            title=_("Save this computer's software…"),
            summary=_("For another computer: a .zdesk file"),
            words=pgettext("search words", "save export move migrate new computer zdesk backup list software"),
            what=_("Saves in a file the repositories, programs and settings of this computer, to open it with Zypp "
                   "Desk on another computer. The file has no passwords or documents."),
            undo=_("Nothing changes on this computer.")),
        "import": dict(
            icon="document-import", page="settings",
            title=_("Open another computer's file…"),
            summary=_("A .zdesk file saved on another computer"),
            words=pgettext("search words", "open import move migrate zdesk file another computer restore"),
            what=_("Shows what the file has. The changes to the system you choose are prepared; the routine, the "
                   "protected apps and the programs from the web change as soon as you answer."),
            undo=_("The prepared changes can be taken out before you confirm them.")),
        "remote": dict(
            icon="computer-laptop|network-workgroup", page="settings",
            title=_("Look after another computer"),
            summary=_("Another computer of your home, over SSH"),
            words=pgettext("search words", "another computer remote ssh home network laptop look after"),
            what=_("Choose another computer of your home and the way: its own window shown here, or this window "
                   "over SSH. The connection is tested first."),
            undo=_("Nothing changes until you connect.")),
        "locales": dict(
            icon="preferences-desktop-locale", page="locales",
            title=_("Languages"),
            summary=_("The languages zypper installs the translations of"),
            words=pgettext("search words", "language languages translations locale add"),
            undo=_("Yes: a language can be taken out again.")),
        "own_language": dict(
            icon="preferences-desktop-locale", page="settings",
            title=_("Language of Zypp Desk"),
            summary=_("When it is not the one of the computer"),
            words=pgettext("search words", "language of the window change english german french spanish catalan"),
            what=_("The language of Zypp Desk, of what zypper says in its terminal and of the help."),
            undo=_("Yes: choose another one, or the computer's.")),
        "locks": dict(
            icon="object-locked", page="locks",
            title=_("Locks"),
            summary=_("Packages zypper leaves as they are"),
            words=pgettext("search words", "locks lock keep hold freeze version pin"),
            undo=_("Yes: unlock it in Computer › Locks.")),
        "drivers": dict(
            icon="cpu|computer", page="drivers",
            title=_("Drivers"),
            summary=_("Drivers and firmware of the devices of this computer"),
            words=pgettext("search words", "drivers nvidia graphics wifi broadcom firmware hardware devices"),
            undo=""),
        "flatpak": dict(
            icon="flatpak-discover|application-vnd.flatpak.ref", page="flatpak",
            title=_("Flatpak"),
            summary=_("Flatpak apps, their remotes and their permissions"),
            words=pgettext("search words", "flatpak flathub remotes runtimes apps permissions"),
            undo=""),
        "websources": dict(
            icon="internet-web-browser", page="websources",
            title=_("Programs from the web"),
            summary=_("Programs you downloaded from their authors' sites"),
            words=pgettext("search words", "web downloads github programs follow rpm sites"),
            undo=""),
        "scripts": dict(
            icon="run-build|system-run", page="scripts",
            title=_("Own installers"),
            summary=_("Programs with an installer of their own"),
            words=pgettext("search words", "installer script own uninstall"),
            undo=""),
        "services": dict(
            icon="repository|folder-download", page="services",
            title=_("Services"),
            summary=_("Services that keep a list of repositories"),
            words=pgettext("search words", "services repository index"),
            undo=""),
        "expert": dict(
            icon="utilities-terminal", page="expert",
            title=_("Expert"),
            summary=_("Every zypper command, with its options"),
            words=pgettext("search words", "expert zypper commands advanced terminal options"),
            undo=""),
        "help": dict(
            icon="help-contents", page="help",
            title=_("Help"),
            summary=_("How Zypp Desk works (F1)"),
            words=pgettext("search words", "help manual guide documentation"),
            undo=""),
        "report": dict(
            icon="tools-report-bug", page="about",
            title=_("Report a problem…"),
            summary=_("Tell the authors of Zypp Desk that something does not work"),
            words=pgettext("search words", "report problem bug error fails contact authors"),
            what=_("Opens a window with the report already started. Nothing is sent."),
            undo=_("Nothing changes.")),
    }


def _program_table(_, pgettext, name):
    """The tasks about a program found (TASKS WITH …), with its name."""
    return {
        "p_install": dict(
            icon="list-add", title=_("Install {name}").format(name=name),
            summary=_("it says first what it needs, and asks"),
            words=pgettext("search words", "install add get"),
            undo=_("Yes: remove it again.")),
        "p_remove": dict(
            icon="edit-delete", title=_("Remove {name}…").format(name=name),
            summary=_("and what only it needed"),
            words=pgettext("search words", "remove uninstall delete"),
            what=_("Asks whether what only {name} needed goes too, then removes it.").format(name=name),
            undo=_("Yes: install it again (a repository has it), or History › “Undo…”.")),
        "p_uninstall": dict(
            icon="edit-delete", title=_("Uninstall {name}").format(name=name),
            summary=_("the Flatpak app; its data stays"),
            words=pgettext("search words", "remove uninstall delete"),
            undo=_("Yes: install it again from its remote.")),
        "p_lock": dict(
            icon="object-locked", title=_("Lock {name}").format(name=name),
            summary=_("so that it is neither updated nor removed"),
            words=pgettext("search words", "lock keep hold freeze"),
            what=_("Prepares a lock on {name}: zypper will then leave it as it is (no install, update or "
                   "removal).").format(name=name),
            undo=_("Yes: unlock it in Computer › Locks.")),
        "p_unlock": dict(
            icon="object-unlocked", title=_("Unlock {name}").format(name=name),
            summary=_("zypper may install, update or remove it again"),
            words=pgettext("search words", "unlock lock free"),
            what=_("Prepares the unlocking of {name}: zypper may then install, update or remove it again.").format(
                name=name),
            undo=_("Yes: lock it again.")),
        "p_download": dict(
            icon="download", title=_("Download the package of {name}").format(name=name),
            summary=_("the .rpm or its source, without installing it"),
            words=pgettext("search words", "download rpm source save file"),
            what=_("Downloads {name} or its source to a folder you choose, without installing anything and without "
                   "a password (zypper download, as you).").format(name=name),
            undo=_("Nothing to undo: nothing is installed.")),
        "p_compare": dict(
            icon="internet-services|internet-web-browser", title=_("Compare where {name} is").format(name=name),
            summary=_("openSUSE, Flathub, the Build Service, COPR, its authors: what each one is good for"),
            words=pgettext("search words", "compare where sources online flathub obs copr other"),
            what=_("Looks for {name} in the openSUSE Build Service, Fedora COPR, Flathub and its authors' web site, "
                   "and says what is good and bad about each place. Only the name is sent.").format(name=name),
            undo=_("Nothing changes.")),
    }


def _option_table(_, pgettext):
    """The options of Settings the search finds: setting key → its words, and where its switch is on the Settings
    page (card and switch: the search's switch moves that one, so that Settings' own code does the rest). The
    titles are the ones Settings shows; invert: the switch is on when the setting is off."""
    return {
        "clean_unneeded": dict(
            icon="edit-clear-all", default=True, card="routine_card", switch="sw_clean",
            title=_("At the end of the routine, remove what is no longer needed"),
            words=pgettext("search words", "clean unneeded remove end update routine tidy automatic")),
        "after_routine_check_restart": dict(
            icon="system-reboot", default=True, card="routine_card", switch="sw_restart",
            title=_("At the end of the routine, say what must be restarted"),
            words=pgettext("search words", "restart programs routine after check")),
        "apply_no_recommends": dict(
            icon="package-x-generic", default=False, invert=True, card="install", switch="sw_rec",
            title=_("Install recommended packages too"),
            words=pgettext("search words", "recommended recommends install without plugins codecs translations")),
        "apply_accept_licenses": dict(
            icon="text-x-generic", default=False, card="install", switch="sw_lic",
            title=_("Accept licenses without asking"),
            words=pgettext("search words", "licenses license accept agree")),
        "test_mirrors": dict(
            icon="network-server|folder-download", default=True, card="downloads", switch="switch",
            title=_("Test the servers before downloading"),
            words=pgettext("search words", "servers mirrors test slow download speed")),
        "show_terminal": dict(
            icon="utilities-terminal", default=True, card="terminal_card", switch="sw_show",
            title=_("Show what zypper says"),
            words=pgettext("search words", "terminal show output console zypper")),
        "fold_repeated_lines": dict(
            icon="utilities-terminal", default=True, card="terminal_card", switch="sw_fold",
            title=_("Fold a line repeated many times in a row into one"),
            words=pgettext("search words", "terminal fold repeated lines output")),
        "notify_enabled": dict(
            icon="preferences-desktop-notification", default=True, card="notify_card", switch="sw_notify",
            title=_("Tell me when there are updates"),
            words=pgettext("search words", "notify notifications tray icon updates tell")),
        "finished_notice": dict(
            icon="preferences-desktop-notification", default=True, card="notify_card", switch="sw_finished",
            title=_("Show a big notice when an installation or an update ends"),
            words=pgettext("search words", "notice notification finished done end job window")),
        "notify_firmware": dict(
            icon="preferences-desktop-notification", default=True, card="notify_card", switch="sw_fw",
            title=_("Tell me about firmware too"),
            words=pgettext("search words", "firmware notify tray tell updates")),
        "app_media": dict(
            icon="image-x-generic", default=True, card="install", switch="sw_media",
            title=_("Show the screenshots and the ratings of the programs"),
            words=pgettext("search words", "screenshots ratings reviews pictures stars")),
    }


def _english(table, *args):
    return table(lambda s: s, lambda _c, s: s, *args)


def _with_words(texts, english):
    """The texts, with title_words (the title, in both languages) and words_list (the rest) for match_score."""
    return dict(texts, title_words=words_of(texts.get("title", ""), english.get("title", "")),
                words_list=words_of(texts.get("words", ""), english.get("words", ""), texts.get("summary", ""),
                                    english.get("summary", "")))


_cache = {}


def _tables(which, *args):
    """{id: texts with their words} of a table, in the language of the window and in English; the general ones are
    made once, the ones of a program (args: its name) each time."""
    fn = {"tasks": _task_table, "options": _option_table, "program": _program_table}[which]
    if not args and which in _cache:
        return _cache[which]
    tr, en = fn(_tr, _ptr, *args), _english(fn, *args)
    out = {k: _with_words(tr[k], en[k]) for k in tr}
    if not args:
        _cache[which] = out
    return out


# ------------------------------------------------------------------ what each task does (the pages' own code)
def _page(ctx, key):
    return getattr(ctx, "pages", {}).get(key)


def _maintenance(key, args):
    def run(ctx, _parent):
        page = _page(ctx, "maintenance")
        title = _tables("tasks").get(key, {}).get("title", "")
        page._run(key, list(args), title)
    return run


def _prepare_maintenance(key):
    """Prepares a maintenance task (txqueue.MAINTENANCE_ARGS): it runs with the other prepared changes."""
    def prepare(ctx, _parent):
        from .txqueue import Action
        ctx.queue.add(Action("maintenance", key))
    return prepare


def _go_then(key, method=None, *a, **k):
    """Open a page, then call one of its functions (when it has it)."""
    def run(ctx, _parent):
        ctx.go(key)
        page = _page(ctx, key)
        fn = getattr(page, method, None) if method else None
        if callable(fn):
            fn(*a, **k)
    return run


def _update_everything(ctx, _parent):
    """The same as Updates' green button with everything ticked: the window that says what will happen, and asks."""
    ctx.go("updates")
    page = _page(ctx, "updates")
    run = getattr(page, "update_everything", None) or getattr(page, "run_routine", None)
    if run is not None:
        run()


def _own_language(ctx, _parent):
    from PySide6.QtCore import QTimer
    page = _page(ctx, "settings")
    ctx.go("settings")
    QTimer.singleShot(0, lambda: page.show_card(page.language))


def _edit_routine(ctx, parent):
    """Settings › The routine, where the routine is changed (Updates' own way when Settings has no such card)."""
    page = _page(ctx, "settings")
    if page is not None and getattr(page, "routine_card", None) is not None and callable(getattr(page, "show_card",
                                                                                                 None)):
        from PySide6.QtCore import QTimer
        ctx.go("settings")
        QTimer.singleShot(0, lambda: page.show_card(page.routine_card))  # once the page is shown and laid out
        return
    _go_then("updates", "edit_routine")(ctx, parent)


def _packages_list(special):
    def run(ctx, _parent):
        ctx.show_list(special)
    return run


def _flatpak_unused(ctx, _parent):
    page = _page(ctx, "flatpak")
    page.remove_unused()


def _web_tidy(ctx, _parent):
    _page(ctx, "websources").tidy()


def _keys_unused(ctx, _parent):
    """The question of Signing keys when its list is read; else the page, which reads it."""
    page = _page(ctx, "keys")
    if page is not None and getattr(page, "keys", None) and page.unused():
        page.delete_unused()
        return
    ctx.go("keys")


def _import_key(ctx, _parent):
    _page(ctx, "keys").import_key()


def _export(ctx, parent):
    from .pages.migrate import open_export
    open_export(ctx, parent)


def _import(ctx, parent):
    from .pages.migrate import open_import
    open_import(ctx, parent)


def _remote(ctx, _parent):
    from .pages.remote import ConnectDialog
    ConnectDialog.open(ctx)


_last_op = [0.0, None]
LAST_OP_TTL = 20  # seconds: the files of the changes are read again at most this often


def last_operation():
    """The last change Zypp Desk made that is not undone yet, or None. It reads the files of the changes (kept for a
    moment: the search asks while you type)."""
    if time.monotonic() - _last_op[0] < LAST_OP_TTL:
        return _last_op[1]
    from . import operations
    try:
        op = next((o for o in operations.load_all()[:20] if not o.get("undone_by")), None)
    except Exception:  # an unreadable folder: no task
        op = None
    _last_op[:] = [time.monotonic(), op]
    return op


def _undo_last(ctx, parent):
    op = last_operation()
    if op is not None:
        from .pages.operations import undo
        undo(ctx, op, parent, busy=getattr(parent, "busy_button", None))  # (the card's button that asked)


# what each task does; "avail": when it is there at all (another computer, Flatpak missing…). "opens": its `now`
# only opens a page, a list or a window, and Enter may do it; every other `now` is only done by its button on the card.
# "note": what that button does first, as the card says it (the green ones without a note: “It asks first”)
ACTIONS = {
    "update_all": dict(now=_update_everything, now_label=lambda: _("Update everything…"), green=True, opens=True,
                       command=lambda ctx: _routine_text(ctx)),
    "update_sim": dict(now=_go_then("updates", "simulate_everything"), now_label=lambda: _("Simulate the update…"),
                       command=lambda ctx: _routine_text(ctx),
                       note=lambda: _("Nothing changes.") if adminsession.is_open() else
                       _("It asks for your password, and nothing changes.") if adminsession.own_password() else
                       _("It asks for the administrator password, and nothing changes.")),
    "update_parts": dict(now=_go_then("updates", "update_in_parts"), now_label=lambda: _("Update in parts…"),
                         green=True, opens=True, command=lambda ctx: _routine_text(ctx)),
    "refresh": dict(now=_go_then("updates", "look_for_new"), now_label=lambda: _("Look for new updates"),
                    command="zypper -n -v refresh",
                    note=lambda: _("It starts at once, without a question. Nothing is installed.")),
    "clean": dict(now=_maintenance("clean", ["clean", "--all"]), prepare=_prepare_maintenance("clean"), green=True,
                  command="zypper clean --all"),
    "purge": dict(now=_maintenance("purge", ["-n", "purge-kernels"]), green=True, command="zypper purge-kernels"),
    "unneeded": dict(now=_packages_list("unneeded"), now_label=lambda: _("Show them"), opens=True,
                     command="zypper packages --unneeded"),
    "orphans": dict(now=_packages_list("orphaned"), now_label=lambda: _("Show them"), opens=True,
                    command="zypper packages --orphaned"),
    "flatpak_unused": dict(now=_flatpak_unused, green=True, command="flatpak uninstall --unused",
                           avail=lambda ctx: _flatpak_here()),
    "web_tidy": dict(now=_web_tidy, now_label=lambda: _("Tidy up old versions…"), opens=True,
                     avail=lambda ctx: not host.is_remote()),
    "keys_unused": dict(prepare=_keys_unused, open="keys", command="rpmkeys --delete"),
    "verify": dict(now=_maintenance("verify", ["-n", "verify"]), green=True, command="zypper verify",
                   note=lambda: _("It simulates first, then asks: nothing changes until you answer.")),
    "inr": dict(now=_maintenance("inr", ["-n", "install-new-recommends"]), green=True,
                command="zypper install-new-recommends",
                note=lambda: _("It simulates first, then asks: nothing changes until you answer.")),
    "cleanlocks": dict(now=_maintenance("cleanlocks", ["cleanlocks"]), prepare=_prepare_maintenance("cleanlocks"),
                       green=True, command="zypper cleanlocks"),
    "ps": dict(now=_maintenance("ps", ["ps", "-s"]), now_label=lambda: _("Find the programs to restart"),
               command="zypper ps -s", note=lambda: _("It starts at once and only reads: nothing changes.")),
    "reboot": dict(now=_maintenance("reboot", ["needs-rebooting"]),
                   now_label=lambda: _("Ask if a restart is needed"), command="zypper needs-rebooting",
                   note=lambda: _("It starts at once and only reads: nothing changes.")),
    "licenses": dict(now=_maintenance("licenses", ["licenses"]), now_label=lambda: _("List the licenses"),
                     command="zypper licenses", note=lambda: _("It starts at once and only reads: nothing changes.")),
    "health": dict(open="maintenance"),
    "space": dict(open="computer"),
    "remove": dict(open="programs"),
    "undo": dict(open="history"),
    "add_repo": dict(prepare=_go_then("repos", "add_repo"), prepare_label=lambda: _("Add a repository…"),
                     open="repos", command="zypper addrepo"),
    "import_key": dict(prepare=_import_key, prepare_label=lambda: _("Import a key…"), open="keys",
                       command="rpmkeys --import"),
    "undo_last": dict(prepare=_undo_last, prepare_label=lambda: _("Undo the last change…"),
                      avail=lambda ctx: last_operation() is not None),
    "routine": dict(now=_edit_routine, now_label=lambda: _("Edit the routine…"), opens=True, card="routine_card",
                    command=lambda ctx: _routine_text(ctx)),
    "export": dict(now=_export, now_label=lambda: _("Save this computer's software…"), opens=True),
    "import": dict(prepare=_import, prepare_label=lambda: _("Open another computer's file…")),
    "remote": dict(now=_remote, now_label=lambda: _("Look after another computer…"), opens=True,
                   avail=lambda ctx: not host.is_remote()),
    "locales": dict(open="locales"),
    "own_language": dict(now=_own_language, now_label=lambda: _("Choose the language…"), opens=True, card="language"),
    "locks": dict(open="locks", prefer_open=True, prepare=_go_then("locks", "add"),
                  prepare_label=lambda: _("Lock a package…")),
    "drivers": dict(open="drivers"),
    "flatpak": dict(open="flatpak", avail=lambda ctx: _flatpak_here()),
    "websources": dict(open="websources"),
    "scripts": dict(open="scripts"),
    "services": dict(open="services"),
    "expert": dict(open="expert"),
    "help": dict(open="help"),
    "report": dict(now=lambda ctx, _parent: ctx.report_problem(), now_label=lambda: _("Report a problem…"), opens=True),
}

_flatpak_known = {}


def _flatpak_here():
    """Whether the computer the window looks after has flatpak (asked once per computer)."""
    t = host.target()
    where = t["dest"] if t else ""
    if where not in _flatpak_known:
        from . import flatpak
        try:
            _flatpak_known[where] = flatpak.available()
        except OSError:
            _flatpak_known[where] = False
    return _flatpak_known[where]


def _routine_text(ctx):
    from . import routine
    from .settings import routine_here
    settings = getattr(ctx, "settings", {}) or {}
    return str(routine.effective(routine_here(settings)) or "")


def _available(ctx, tid, act):
    pages = getattr(ctx, "pages", {})
    unavailable = getattr(ctx, "unavailable", ()) or ()
    need = [act.get("open")] if act.get("open") else []
    page = (_tables("tasks").get(tid) or {}).get("page")
    if page:
        need.append(page)
    if any(p not in pages or p in unavailable for p in need if p not in ("settings", "history")):
        return False
    avail = act.get("avail")
    return avail(ctx) if avail else True


def make_task(ctx, tid):
    texts = _tables("tasks")[tid]
    act = dict(ACTIONS.get(tid, {}))
    for k in ("now_label", "prepare_label", "note"):
        if callable(act.get(k)):
            act[k] = act[k]()
    if callable(act.get("command")):
        act["command"] = act["command"](ctx)
    return Task(tid, **{**texts, **act})


def _symptom_table(pgettext):
    """What people write when something goes wrong, and the tasks that can help, the most likely first. Each symptom: the
    ways to say it, separated by “|”; the words of one way must all be typed, in any order. Translators: write the
    ways people would say it in your language, as many as you like."""
    return (
        (pgettext("symptoms", "no sound|no audio|sound not|audio not|cannot hear|microphone not|no microphone"),
         ("drivers", "undo_last", "reboot")),
        (pgettext("symptoms", "no wifi|no internet|no network|wifi not|internet not|network not|no bluetooth|"
                              "bluetooth not|cannot connect"), ("drivers", "undo_last", "reboot")),
        (pgettext("symptoms", "black screen|screen flickers|screen not|graphics not|no graphics"),
         ("drivers", "undo_last", "reboot")),
        (pgettext("symptoms", "disk full|no space|no room|out of space|not enough space"),
         ("clean", "space", "unneeded", "purge", "flatpak_unused", "update_parts")),
        (pgettext("symptoms", "cannot update|update fails|update failed|update error|update not|dependency problem"),
         ("update_sim", "verify", "report")),
        (pgettext("symptoms", "program disappeared|program missing|program gone|lost program|removed by mistake"),
         ("undo_last", "undo")),
        (pgettext("symptoms", "computer slow|very slow|goes slow|runs slow"), ("health", "reboot", "space")),
        # the last one: the most general words
        (pgettext("symptoms", "broken|broke|crash|crashes|not work|not working|stopped working|does not start|not start|"
                              "not open|something wrong|goes wrong|since the update|after the update|worked before"),
         ("undo_last", "verify", "reboot", "undo", "report")),
    )


_symptoms = []


def symptoms():
    """[([[words of a way to say it]…], task IDs)], in the language of the window and in English."""
    if not _symptoms:
        for mine, english in zip(_symptom_table(_ptr), _symptom_table(lambda _c, s: s)):
            ways = [words_of(w) for w in "|".join((mine[0], english[0])).split("|")]
            _symptoms.append(([w for w in ways if w], mine[1]))
    return _symptoms


def _says(typed, way):
    """Whether the words typed say it: each word of it is there, as it is or longer when it is not a small one."""
    return all(any(t == w or len(w) > 3 and t.startswith(w) for t in typed) for w in way)


def find_symptom(ctx, text):
    """The tasks for what goes wrong, when the words typed say so (“I have no sound”); else []."""
    q = words_of(text)
    for ways, tids in symptoms():
        if any(_says(q, way) for way in ways):
            return [make_task(ctx, t) for t in tids if _available(ctx, t, ACTIONS.get(t, {}))]
    return []


def find_tasks(ctx, text, limit=MAX_TASKS):
    """The tasks the words typed find, the best first; when none has them as they are written, the ones that have other
    forms of them (alike_score()). When the words say that something goes wrong, what can help goes first."""
    q = words_of(text)
    if not q or len("".join(q)) < MIN_LETTERS:
        return []
    help_ = find_symptom(ctx, text)
    if help_:
        return help_[:limit]
    for how in (match_score, alike_score):
        found = []
        for i, (tid, texts) in enumerate(_tables("tasks").items()):
            score = how(q, texts["title_words"], texts["words_list"])
            if score and _available(ctx, tid, ACTIONS.get(tid, {})):
                found.append((-score, i, tid))
        if found:
            break
    found.sort()
    return [make_task(ctx, tid) for _s, _i, tid in found[:limit]]


# what people write before the name of a program: every form of these words, in each language
FIRST_WORDS = "install get add put remove uninstall delete update upgrade open find search look for the a program app"


def _first_words():
    """FIRST_WORDS in the language of the window."""
    pgettext = _ptr  # (the name the translations are collected by)
    return pgettext("search words", "install get add put remove uninstall delete update "
                    "upgrade open find search look for the a program app")


def meant(ctx, text):
    """What to look for: "install vlc" and "remove the program kate" are about vlc and kate, unless the words find
    something as they are ("update manager", "remove old kernels")."""
    text = text.strip()
    parts = text.split()
    first = set(words_of(FIRST_WORDS, _first_words()))
    while len(parts) > 1 and all(x in first for x in words_of(parts[0])):
        parts.pop(0)
    rest = " ".join(parts)
    return text if rest == text or find_tasks(ctx, text, 1) or find_programs(ctx, text, limit=1) else rest


# ------------------------------------------------------------------ the tasks with a program
def program_tasks(ctx, prog, locked=(), queue_state=None):
    """What can be done with a program found (a row of find_programs): install or remove it, lock it, download its
    package, compare where it is. queue_state: what is prepared for it ('install', 'remove', None)."""
    name = prog["name"]
    pkg = prog["package"]
    table = _tables("program", name)
    out = []

    def task(tid, **act):
        texts = table[tid]
        return Task(tid, program=prog, **{**texts, **act})

    if prog["kind"] == "rpm":
        if prog.get("installed"):
            out.append(task("p_remove", now=lambda c, p, d=prog: remove_program(c, p, d), opens=True,
                            now_label=_("Remove {name}…").format(name=name),
                            command=f"zypper remove --clean-deps {pkg}"))
        elif queue_state != "install":
            out.append(task("p_install", now=lambda c, p: install_program(c, p, [_action("install", pkg, package=pkg)],
                                                                          prog), opens=True, green=True,
                            now_label=_("Install {name}…").format(name=name),
                            what=_("Installs {name} (package {package}) from your repositories. A window says first "
                                   "what it needs, and asks.").format(name=name, package=pkg),
                            command=f"zypper install {pkg}"))
        if pkg in locked:
            out.append(task("p_unlock", prepare=lambda c, p: c.queue.add(_action("unlock", pkg)),
                            prepare_label=_("Unlock {name}").format(name=name), command=f"zypper removelock {pkg}"))
        else:
            out.append(task("p_lock", prepare=lambda c, p: c.queue.add(_action("lock", pkg)),
                            prepare_label=_("Lock {name}").format(name=name), command=f"zypper addlock {pkg}"))
        if not host.is_remote():
            out.append(task("p_download", command=f"zypper download {pkg}", buttons=[
                (_("The package (.rpm)…"), "download", "rpm"),
                (_("The source (.src.rpm)…"), "text-x-script|text-x-source", "source")]))
    else:
        inst = prog.get("installation") or "system"
        if prog.get("installed"):
            out.append(task("p_uninstall", now=lambda c, p: uninstall_program(c, p, prog, inst), opens=True,
                now_label=_("Uninstall {name}…").format(name=name),
                what=_("Uninstalls the Flatpak app {name}, after asking. Its data in your home folder stays.").format(
                    name=name),
                command=f"flatpak uninstall --{inst} {pkg}"))
        elif queue_state != "flatpak-install":
            from .apps import install_where
            where = install_where(prog.get("entry") or {})  # (its remote may be only the user's)
            out.append(task("p_install", now=lambda c, p: install_program(c, p, [_action(
                "flatpak-install", pkg, remote=prog.get("remote") or "flathub", installation=where,
                name=name)], prog), opens=True, green=True,
                now_label=_("Install {name}…").format(name=name),
                what=_("Installs the Flatpak app {name} from {remote}, after asking.").format(
                    name=name, remote=prog.get("origin_name") or prog.get("remote") or "Flathub"),
                command=f"flatpak install --{where} {prog.get('remote') or 'flathub'} {pkg}"))
    out.append(task("p_compare", now=lambda c, p, t=pkg: compare(c, p, t), opens=True,
                    now_label=_("Compare where {name} is").format(name=name)))
    return out


def _action(kind, target, **opts):
    from .txqueue import Action
    return Action(kind, target, **opts)


def install_program(ctx, parent, actions, prog):
    """“Install X…”: the window that says what it needs, and on yes it installs it (pages/donow.py)."""
    from .pages import donow
    donow.install(ctx, parent, actions, donow.full_name(prog["name"], prog["package"]), prog.get("origin_name") or "",
                  app=True)


def uninstall_program(ctx, parent, prog, installation):
    """“Uninstall X…” of a Flatpak app: after asking; its data stays."""
    from .pages import donow
    donow.uninstall_flatpak(ctx, parent, prog["package"], donow.full_name(prog["name"], prog["package"]), installation,
                            False)


def remove_program(ctx, parent, prog):
    """“Remove X…”: the question of Programs (and what only it needed: --clean-deps), then it is removed."""
    from PySide6.QtGui import QIcon
    from .pages.donow import full_name
    from .pages.removedlg import RemoveDialog
    d = prog.get("pkg") or package_dict(prog)
    qicon = prog.get("qicon") if isinstance(prog.get("qicon"), QIcon) else QIcon.fromTheme("package-x-generic")
    dlg = RemoveDialog(ctx, d, qicon, d["name"], parent, title=full_name(prog.get("name") or d["name"], d["name"]),
                       now=True)
    dlg.exec()
    dlg.deleteLater()


def compare(ctx, parent, term):
    """The Compare tab of “Search online…”: every place that has it, the safest first."""
    from .pages.findrepo import FindRepoDialog
    FindRepoDialog(ctx, term=term, parent=parent).exec()  # (it deletes itself when it closes)


def package_dict(prog):
    """A program of the catalogue as backend.search gives a package (for the card and the questions)."""
    inst = prog.get("installed")
    return dict(name=prog["package"], kind="package", summary=prog.get("summary") or "", versions=[],
                installed=(dict(edition=inst, arch="", repo="", status="installed") if inst else None),
                best=None, updatable=False)


# ------------------------------------------------------------------ the options
class Option:
    """An option of Settings, with its switch. on: what the switch shows (for an inverted one, the setting is
    off)."""

    def __init__(self, key, **kw):
        self.key = key
        self.icon = kw.get("icon", "configure")
        self.default = kw.get("default", True)
        self.invert = kw.get("invert", False)
        self.card = kw.get("card", "")
        self.switch = kw.get("switch", "")
        self.title = kw.get("title", "")
        self.title_words = kw.get("title_words", [])
        self.words = kw.get("words_list", [])

    def value(self, settings):
        v = bool((settings or {}).get(self.key, self.default))
        return not v if self.invert else v


def option_switch(ctx, opt):
    """The switch of Settings for this option, when the Settings page has it."""
    card = getattr(_page(ctx, "settings"), opt.card, None)
    return getattr(card, opt.switch, None) if card is not None else None


def option_where(ctx, opt):
    """“Settings › The terminal”: the page and the card that have the option."""
    return card_where(ctx, opt.card)


def card_where(ctx, card_key):
    """“Settings › The routine”: Settings and the card `card_key` of its page."""
    page = _page(ctx, "settings")
    name = getattr(page, "title", "") or _("Settings")
    card = getattr(page, card_key, None)
    title = ""
    if card is not None:  # the name of its pill in the header of Settings, else its title
        title = next((t for c, t in getattr(page, "places", []) if c is card), "") or getattr(card, "title_text", "")
    return f"{name} › {title}" if title else name


def option_tip(ctx, opt):
    """What the option does: the explanation of its switch in Settings."""
    sw = option_switch(ctx, opt)
    return sw.toolTip() if sw is not None else ""


def set_option(ctx, key, on):
    """Turn an option on or off: with its switch of Settings, so that Settings' own code saves it and does what it
    changes at once (the terminal, the band of Updates, the other places of the recommended packages…). Without the
    Settings page (another window, a test), the setting itself."""
    opt = next((o for o in _options() if o.key == key), None)
    if opt is None:
        return
    on = bool(on)
    sw = option_switch(ctx, opt)
    if sw is not None and hasattr(sw, "setChecked"):
        if bool(sw.isChecked()) != on:
            sw.setChecked(on)
        return
    settings = getattr(ctx, "settings", None)
    if settings is None:
        return
    settings[key] = (not on) if opt.invert else on
    try:
        settings.save()
    except (OSError, AttributeError):
        pass


def _options():
    return [Option(k, **t) for k, t in _tables("options").items()]


def find_options(ctx, text, limit=MAX_OPTIONS):
    """The options the words typed find. When the Settings page leaves an option out (another computer has no tray
    icon here…), so does the search."""
    q = words_of(text)
    if not q or len("".join(q)) < MIN_LETTERS:
        return []
    has_settings = _page(ctx, "settings") is not None
    for how in (match_score, alike_score):
        found = []
        for i, opt in enumerate(_options()):
            score = how(q, opt.title_words, opt.words)
            if not score:
                continue
            if has_settings and option_switch(ctx, opt) is None:
                continue
            found.append((-score, i, opt))
        if found:
            break
    found.sort(key=lambda x: x[:2])
    return [opt for _s, _i, opt in found[:limit]]


# ------------------------------------------------------------------ the programs of the catalogues
_catalogue = {"where": None, "list": None, "loading": False, "waiters": [], "index": None, "words": None}


def _where():
    t = host.target()
    return t["dest"] if t else ""


def catalogue_now(ctx):
    """The catalogue when it is read already (Applications' own, or the one read here), else None."""
    page = _page(ctx, "apps")
    cat = getattr(page, "catalogue", None)
    if cat:
        if _catalogue["list"] is not None and not _catalogue["loading"]:
            _catalogue.update(list=None, where=None)  # one copy in memory: Applications' own
        return cat
    if _catalogue["list"] is not None and _catalogue["where"] == _where():
        return _catalogue["list"]
    return None


def load_catalogue(ctx, on_done):
    """on_done(list) once the catalogue is read: at once when it is (Applications read it, or the search did),
    else after reading it once, in a thread (a few seconds). Never twice at once."""
    cat = catalogue_now(ctx)
    if cat is not None:
        on_done(cat)
        return
    _catalogue["waiters"].append(on_done)
    if _catalogue["loading"]:
        return
    _catalogue["loading"] = True
    where = _where()
    from . import apps
    from .tasks import run_async

    def done(res, err):
        _catalogue.update(loading=False, where=where, list=list(res or []) if not err else [], index=None, words=None)
        waiters, _catalogue["waiters"] = _catalogue["waiters"], []
        for fn in waiters:
            fn(_catalogue["list"])
    run_async(apps.catalogue, on_done=done)


_theme_cache = {}


def _category_words(token):
    """The words of a category: as the window names it (“Web browsers”) and as freedesktop writes it (WebBrowser: web
    browser). Categories that are not a theme (the toolkit, X-…) have none."""
    hit = _theme_cache.get(token)
    if hit is None:
        from . import apps
        hit = []
        if token not in apps.NOT_THEMES and not token.startswith("X-"):
            try:
                from .pages.apps import CATEGORIES, SUBCATEGORIES
                label = (CATEGORIES.get(token) or ("",))[0] or SUBCATEGORIES.get(token) or ""
            except Exception:  # noqa: BLE001 (no window: the name as written still counts)
                label = ""
            hit = words_of(label, re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", token))
        _theme_cache[token] = hit
    return hit


def entry_words(e):
    """The words of a program, made once and kept with it: (title words, summary words, folded name, folded package
    or last part of the app ID, the words that say what it is for, the name written together)."""
    hit = e.get("_words")
    if hit is None:
        name = e.get("name") or e.get("package") or ""
        pkg = e.get("package") or ""
        tail = pkg.rsplit(".", 1)[-1] if e.get("kind") == "flatpak" else pkg
        theme = words_of(*(e.get("keywords") or ()))
        for c in e.get("categories") or ():
            theme += _category_words(c)
        fname = fold(name)
        hit = e["_words"] = (words_of(name, tail), words_of(e.get("summary") or ""), fname, fold(tail),
                             list(dict.fromkeys(theme)), fname.replace(" ", ""))
    return hit


def _index(cat):
    """The words of every program, made once per catalogue: (entry, title words, summary words, folded name, folded
    package, theme words, name written together)."""
    idx = _catalogue.get("index")
    if idx is not None and idx[0] is cat:
        return idx[1]
    rows = []
    for a in cat:
        for e in [a] + list(a.get("alts") or ()):
            rows.append((e, *entry_words(e)))
    _catalogue["index"] = (cat, rows)
    return rows


def _theme_has(q, theme_w):
    """A word typed says what the program is for: a whole theme word, or the start of one not much longer (“navegador”
    finds “navegadors”; “spot” does not find “spotlight”)."""
    return any(w == q or len(q) >= THEME_LETTERS and w.startswith(q) and 2 * len(q) >= len(w) for w in theme_w)


def how_found(q, title_w, other_w, fname, ftail, theme_w, fjoin):
    """How the words typed find a program: (class, score), or None. Class 0: its name has them (at the start of its
    words; also written together or apart: “libre office”); 1: a word is inside its name (“office”: LibreOffice);
    2: a word says what it is for (theme words); 3: a word is only in its summary."""
    score = match_score(q, title_w, [])
    if score:
        return 0, score
    joined = "".join(q)
    if len(joined) >= INSIDE_LETTERS and (fjoin.startswith(joined) or len(q) > 1 and (
            ftail.replace(" ", "").startswith(joined) or any(w.startswith(joined) for w in title_w))):
        return 0, 3
    if len(q) == 1 and len(q[0]) < 3:
        return None  # two letters outside the names find half the catalogue
    worst = 0
    for w in q:
        if any(t.startswith(w) for t in title_w):
            continue
        if len(w) >= INSIDE_LETTERS and any(w in t for t in title_w):
            worst = max(worst, 1)
        elif _theme_has(w, theme_w):
            worst = max(worst, 2)
        elif any(t.startswith(w) for t in other_w):
            worst = 3
        else:
            return None
    return worst, 1


def _tier(cls, installed):
    """Where a program found goes: what you have first (found by its name, then by what it is for), then the names,
    then what the others are for, and a summary only after all of them."""
    if cls == 3:
        return 5
    if installed:
        return 0 if cls < 2 else 1
    return 2 + max(cls, 0)


# ------------------------------------------------------------------ what you have, and the same program elsewhere
def installed_apps(ctx):
    """The programs you have as Programs read them (apps.installed()), or [] while it has not."""
    have = getattr(_page(ctx, "programs"), "installed", None)
    return have if isinstance(have, list) else []


def badge(ctx, a):
    """Where a program you have comes from: (the words of its pill in Programs, its colour or None)."""
    try:
        text, color = _page(ctx, "apps").origin_badge(a)[:2]
        if isinstance(text, str) and text:
            return text, color
    except Exception:  # noqa: BLE001 (no Applications page: its repository or remote, as it is called)
        pass
    name = a.get("origin_name") or ""
    return (name.capitalize() if name == "flathub" else name), None


def _place(ctx, a):
    return badge(ctx, a)[0]


_mine_cache = {}


def _mine(ctx, cat, rpms, fps):
    """What you have, to tell a program from another place that is the same: dict(names: folded name → program,
    progs: (kind, package) → program, pairs: (kind, package) → the entries of the catalogue with the same AppStream
    id, extra: the programs you have that no catalogue has, as entries). A program: dict(kind, package, name, place,
    entry)."""
    have = installed_apps(ctx)
    key = (id(cat), id(have), len(have), id(rpms), len(rpms or ()), tuple(sorted((fps or {}).items())))
    if _mine_cache.get("key") == key:
        return _mine_cache["mine"]
    names, progs, pairs, extra = {}, {}, {}, []
    in_cat = set()
    for a in cat or ():
        group = [a] + list(a.get("alts") or ())
        for e in group:
            in_cat.add((e.get("kind"), e.get("package")))
            if len(group) > 1:
                pairs[e.get("kind"), e.get("package")] = group
    for a in have:
        if a.get("kind") not in ("rpm", "flatpak"):
            continue
        k = (a["kind"], a["package"])
        mine = dict(kind=a["kind"], package=a["package"], name=a.get("name") or a["package"], place=_place(ctx, a),
                    entry=a)
        progs.setdefault(k, mine)
        names.setdefault(fold(mine["name"]), mine)
        if k not in in_cat:
            extra.append(a)
    for a in cat or ():
        for e in [a] + list(a.get("alts") or ()):
            k = (e.get("kind"), e.get("package"))
            there = (rpms or {}).get(k[1]) if k[0] == "rpm" else (fps or {}).get(k[1])
            if there and k not in progs:
                progs[k] = dict(kind=k[0], package=k[1], name=e.get("name") or k[1],
                                place=e.get("origin_name") or "", entry=e)
            if k in progs:
                names.setdefault(fold(e.get("name") or ""), progs[k])
    mine = dict(names=names, progs=progs, pairs=pairs, extra=extra, rpms={n.lower(): n for n in rpms or ()})
    _mine_cache.update(key=key, mine=mine)
    return mine


def twin_of(mine, e):
    """The program you have that is the same as this one, which comes from another place: the same AppStream id, the
    same name, or a package called like the last part of the Flatpak app's ID (or like a part in the middle, when that
    package has an entry in the menu). None when you do not have it, or when this one is the one you have."""
    k = (e.get("kind"), e.get("package"))
    if k in mine["progs"]:
        return None
    for other in mine["pairs"].get(k, ()):
        t = mine["progs"].get((other.get("kind"), other.get("package")))
        if t:
            return t
    t = mine["names"].get(fold(e.get("name") or ""))
    if t and (t["kind"], t["package"]) != k:
        return t
    if k[0] == "flatpak":
        parts = (k[1] or "").lower().split(".")
        pkg = mine["rpms"].get(parts[-1])
        if pkg:
            return mine["progs"].get(("rpm", pkg)) or dict(kind="rpm", package=pkg, name=pkg, place="", entry=None)
        for part in parts[1:-1]:  # com.example.desktop: the package "example", when it is a program of the menu
            t = mine["progs"].get(("rpm", mine["rpms"].get(part)))
            if t and "origin" in (t["entry"] or ()):
                return t
    return None


def twin_text(twin):
    """“You already have X (where from)”: the line of a program that is the same as one you have."""
    if twin.get("place"):
        return _("You already have {name} ({place})").format(name=twin["name"], place=twin["place"])
    return _("You already have {name}").format(name=twin["name"])


def have_already(ctx, kind, package, name=""):
    """The program you already have that is the same as this one from another place (twin_of()), or None: for the
    question that installs it. It looks at what the window has read already; it runs nothing."""
    home = _page(ctx, "home")
    fps = {}
    for r in getattr(home, "_fp_apps", None) or ():
        if isinstance(r, dict) and r.get("application"):
            fps.setdefault(r["application"], r.get("installation") or "system")
    for a in installed_apps(ctx):
        if a.get("kind") == "flatpak":
            fps.setdefault(a["package"], a.get("installation") or "system")
    cat = catalogue_now(ctx) or getattr(_page(ctx, "programs"), "catalogue_raw", None)
    cat = cat if isinstance(cat, list) else []
    entry = next((e for a in cat for e in [a] + list(a.get("alts") or ())
                  if e.get("kind") == kind and e.get("package") == package), None)
    return twin_of(_mine(ctx, cat, installed_rpms(ctx), fps), entry or dict(kind=kind, package=package, name=name))


def _have_first(found, mine, rpms, fps):
    """A program you have goes before the same program from another place, also when the words did not find it."""
    out, at = [], set()
    for p in found:
        t = p.get("twin")
        k = (t["kind"], t["package"]) if t else None
        if k and k not in at and t.get("entry") is not None:
            at.add(k)
            out.append(next((x for x in found if (x["kind"], x["package"]) == k), None) or
                       _found(t["entry"], rpms, fps))
        k = (p["kind"], p["package"])
        if k not in at:
            at.add(k)
            out.append(p)
    return out


def find_programs(ctx, text, installed_rpms=None, installed_flatpaks=None, limit=MAX_PROGRAMS):
    """The programs the words typed find, the best first: rows of dict(kind 'rpm'|'flatpak', name, package, summary,
    icon, remote, origin_name, installed (the edition, or the installation of a Flatpak app, or ''), entry, and twin
    when it is the same program as one you have, from another place: twin_of()). The programs of the catalogue and
    the ones you have that no catalogue has. The exact name first, then what you have, then the package called so and
    the names that have the words, then the programs that are for it (how_found()); a summary that has the words only
    after all of them."""
    cat = catalogue_now(ctx)
    q = words_of(text)
    if not cat or not q or len("".join(q)) < MIN_LETTERS:
        return []
    whole = fold(text)
    mine = _mine(ctx, cat, installed_rpms, installed_flatpaks)
    rows = _index(cat) + [(e, *entry_words(e)) for e in mine["extra"]]
    # a program you have is also found by the words of its entry in the menu
    menu = {k: entry_words(t["entry"]) for k, t in mine["progs"].items() if "origin" in (t["entry"] or ())}
    found = []
    for i, (e, title_w, other_w, fname, ftail, theme_w, fjoin) in enumerate(rows):
        how = how_found(q, title_w, other_w, fname, ftail, theme_w, fjoin)
        own = menu.get((e.get("kind"), e.get("package"))) if menu else None
        if own is not None and e.get("_words") is not own:
            how = min((h for h in (how, how_found(q, *own)) if h), default=None)
        if how is None:
            continue
        cls, score = how
        if whole == ftail:  # called exactly so: before the other names, never before what you have
            cls = -1
        p = _found(e, installed_rpms, installed_flatpaks)
        if not p["installed"]:
            twin = twin_of(mine, e)
            if twin:
                p["twin"] = twin
        found.append(((whole != fname, _tier(cls, bool(p["installed"])), cls, -score, p["kind"] != "rpm", fname, i), p))
    found.sort(key=lambda x: x[0])
    # only a few of the ones found by what they are for go before the names that have the words
    first = [x for x in found if not x[0][0] or x[0][1] == 0]
    theme = [x for x in found if x[0][0] and x[0][1] == 1]
    rest = [x for x in found if x[0][0] and x[0][1] > 1]
    names = [x for x in rest if x[0][1] in (2, 3)]
    if names and len(theme) > MAX_THEME_FIRST:
        rest = names + theme[MAX_THEME_FIRST:] + [x for x in rest if x[0][1] > 3]
        theme = theme[:MAX_THEME_FIRST]
    found = [p for _k, p in (first + theme + rest)[:8 * limit]]
    return _first_ones(_have_first(found, mine, installed_rpms, installed_flatpaks), limit)


def _found(e, installed_rpms, installed_flatpaks):
    """A program of the catalogue as find_programs() gives it."""
    kind = e.get("kind")
    pkg = e.get("package") or ""
    inst = (installed_rpms or {}).get(pkg, "") if kind == "rpm" else (installed_flatpaks or {}).get(pkg, "")
    mine = "origin" in e  # one you have, as apps.installed() gives it
    if mine and not inst:
        inst = e.get("installation") or e.get("version") or "installed"
    return dict(kind=kind, name=e.get("name") or pkg, package=pkg, summary=e.get("summary") or "",
                icon=e.get("icon") or "", remote=e.get("remote") or (mine and kind == "flatpak" and
                                                                      e.get("origin_name")) or "",
                origin_name=e.get("origin_name") or "", installed=inst,
                installation=inst if kind == "flatpak" else "", entry=e)


def _first_ones(found, limit):
    """The first `limit` programs found, each one once."""
    out, seen = [], set()
    for p in found:
        key = (p["kind"], p["package"])
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
        if len(out) >= limit:
            break
    # a program in both places: the Flatpak one says so ("VLC (Flatpak)")
    names = {fold(p["name"]) for p in out if p["kind"] == "rpm"}
    for p in out:
        if p["kind"] == "flatpak" and fold(p["name"]) in names:
            p["shown_name"] = _("{name} (Flatpak)").format(name=p["name"])
    return out


def _by_word(cat):
    """{word: {row of _index: whether its name has it}}, made once per catalogue, the first time it is needed."""
    hit = _catalogue.get("words")
    if hit is not None and hit[0] is cat:
        return hit[1]
    words = {}
    for i, (_e, title_w, other_w, _name, _tail, theme_w, _join) in enumerate(_index(cat)):
        for w in other_w + theme_w:
            words.setdefault(w, {}).setdefault(i, False)
        for w in title_w:
            words.setdefault(w, {})[i] = True
    _catalogue["words"] = (cat, words)
    return words


def close_programs(ctx, text, installed_rpms=None, installed_flatpaks=None, limit=MAX_PROGRAMS, cat=None):
    """The programs that have some of the words typed, or words that look like them, for when nothing has them all: rows
    like the ones of find_programs(). The ones that have more of the words first; then a name counts more than a summary,
    and a rare word more than one that half the catalogue has."""
    cat = cat or catalogue_now(ctx)
    q = [w for w in dict.fromkeys(words_of(text)) if len(w) >= 3]
    if not cat or not q:
        return []
    rows, words = _index(cat), _by_word(cat)
    score, hits = {}, {}
    for typed in q:
        if len(typed) >= SAME_START:
            like = {w: much for w in words for much in [alike(typed, w)] if much}
        else:  # a short word, whole
            like = {typed: 1.0} if typed in words else {}
        if not like and len(typed) >= SAME_START:  # a letter out of place at the beginning
            near = [w for w in words if abs(len(w) - len(typed)) <= 1 and w[0] == typed[0]]
            like = {w: 0.7 for w in difflib.get_close_matches(typed, near, 5, 0.75)}
        best = {}
        for w, much in like.items():
            for i, in_name in words[w].items():
                best[i] = max(best.get(i, 0), much * (1.5 if in_name else 1))
        if not best or len(typed) < SAME_START and len(best) > len(rows) / 50:
            continue  # nothing, or a small word that says nothing ("the")
        rare = math.log(1 + len(rows) / len(best))
        for i, much in best.items():
            score[i] = score.get(i, 0) + much * rare
            hits[i] = hits.get(i, 0) + 1
    order = sorted(score, key=lambda i: (-hits[i], -round(score[i], 3), rows[i][3], i))
    return _first_ones([_found(rows[i][0], installed_rpms, installed_flatpaks) for i in order[:4 * limit]], limit)


def installed_rpms(ctx):
    """{name: edition} of the installed packages, from the list the window keeps (no rpm call); {} when not read."""
    snap = getattr(ctx, "_pkgs", None) or {}
    out = {}
    for v in snap.values():
        try:
            name, evr = v[0], v[1]
        except (IndexError, TypeError):
            continue
        out[name] = evr.split(":", 1)[1] if evr.startswith("0:") else evr
    return out


# ------------------------------------------------------------------ figures of the task cards (in a thread)
_figures = {}


def figures(tid):
    """[(big, small)…] for the card of a task, cheap to work out (a folder's size, rpm's list of kernels); kept for
    a minute. Call it in a thread."""
    hit = _figures.get(tid)
    if hit and time.monotonic() - hit[0] < FIGURES_TTL:
        return hit[1]
    from .pages.system import kernel_plan, nice_bytes, zypp_cache_sizes
    out = []
    if tid == "clean":
        sizes = zypp_cache_sizes()
        # (not the copies of the repositories' lists: they go too, and are downloaded again at once)
        out.append((nice_bytes(sizes["packages"]), _("are freed")))
        if not host.is_remote():
            import shutil
            try:
                out.append((nice_bytes(shutil.disk_usage("/").free), _("free now on the system disk")))
            except OSError:
                pass
    elif tid == "purge":
        plan = kernel_plan()
        if plan:
            n = len(plan["installed"])
            out.append((str(n), ngettext("kernel installed", "kernels installed", n)))
            if plan["remove"] is not None:
                m = len(plan["remove"])
                out.append((str(m), ngettext("can go", "can go", m)))
                if m:
                    out.append((nice_bytes(plan["size"]), _("are freed")))
    _figures[tid] = (time.monotonic(), out)
    return out


def figures_known(tid):
    hit = _figures.get(tid)
    return hit[1] if hit and time.monotonic() - hit[0] < FIGURES_TTL else None
