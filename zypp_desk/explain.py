# SPDX-License-Identifier: GPL-3.0-or-later
"""Warnings explained for people who know nothing about zypper, with how serious they are.

Each rule matches a message in English, Catalan or Spanish (zypper writes in the user's language). A
line that looks like a warning or an error but matches no rule is still listed, as "unknown".
To add a rule: a regular expression, a severity, a title, what it means and what to do.
"""

import errno
import os
import re

from . import unanswered
from .i18n import _, ngettext

NONE, INFO, WARN, SERIOUS, UNKNOWN = "none", "info", "warn", "serious", "unknown"
SEVERITY_ORDER = [SERIOUS, WARN, UNKNOWN, INFO, NONE]


def severity_label(sev):
    return {
        NONE: _("No importance"),
        INFO: _("Just so you know"),
        WARN: _("Pay attention"),
        SERIOUS: _("Serious"),
        UNKNOWN: _("Unknown message"),
    }[sev]


def severity_color(sev):
    return {NONE: "#7f8c8d", INFO: "#1d99f3", WARN: "#f67400", SERIOUS: "#da4453", UNKNOWN: "#9b59b6"}[sev]


# A file that a mirror does not have (yet): libzypp's "File '…' not found on medium '…'" in English, Catalan,
# Spanish, German and French, and curl's 404.
_MISSING_RX = (r"(File '.+' not found on medium|El fitxer .+ no s'ha trobat al mitjà|No se encuentra el archivo .+ en el medio|Datei .+ auf Medium .+ nicht "
               r"gefunden|Fichier .+ introuvable sur le medium|HTTP response:?\s*404|returned error:?\s*404|"
               r"\b404 Not Found\b)")
_MISSING = re.compile(_MISSING_RX, re.I)
# the lines just before it that only say the same ("Problem retrieving the package file…", "Download (curl)
# error for '…':") are counted with it, not as "A repository did not answer"
_MISSING_LEAD = re.compile(r"(Problem retrieving the package file|Problema obtenint el fitxer de paquet|"
                           r"Problema al obtener el paquete|Download \(curl\) error for|Error de baixada \(curl\)|"
                           r"Error de descarga \(curl\)|\(curl\) Error de descarga)", re.I)


# curl's own words (never translated) when a server stays below zypp.conf's download.min_download_speed; then the
# timeouts that follow when no server of the list was faster (libzypp's words, in English, Catalan, Spanish, German,
# French)
_TOO_SLOW_RX = r"Operation too slow\. Less than \d+ bytes/sec"
_TOO_SLOW = re.compile(_TOO_SLOW_RX, re.I)
_TIMEOUT = re.compile(r"(Timeout exceeded when accessing|Timeout reached Curl error|S'ha acabat el temps d'espera|"
                      r"Se ha superado el tiempo de espera|Se alcanzó el tiempo de espera|"
                      r"Zeitüberschreitung beim Zugriff|Temps maximal dépassé)", re.I)


def _too_slow_title():
    return _("A server sent more slowly than the minimum speed")


def _silent_title():
    return _("A repository did not answer")


def _silent_explained(d, names, text):
    """The explanation of the repositories that did not answer: which ones, and what to do."""
    if unanswered.offline(text):
        d.update(title=_("There is no Internet connection"),
                 what=_("Not even the names of the servers could be looked up, so nothing could be asked or downloaded."),
                 todo=_("Check the Wi-Fi or the cable, and try again."))
        return
    if names:
        d["title"] = unanswered.no_answer(names).rstrip(".")
    if unanswered.dup_refused(text):
        d["what"] = _("The server of a repository did not respond. An update of the whole computer needs every repository, "
                      "so zypper has not done it.")


def _disk_full_rx():
    """No room left: the system's own words (in the language of the terminal), rpm's and zypper's."""
    return "(No space left on device|" + re.escape(os.strerror(errno.ENOSPC)) + \
        r"|needs \d+\S* (more space )?on the \S+ filesystem|running out of disk space|esgotant l'espai del disc)"


def _missing_title():
    return _("A file was not found on the server")


def _mirrors_settling():
    """(True, hours since the new Tumbleweed) when the mirrors may still be copying it; (False, None) otherwise or
    when it cannot be told. Reads a few small files in zypper's cache: cheap, never raises."""
    try:
        from . import repostate
        t = repostate.tumbleweed_published()
        h = repostate.hours_since(t)
        if h is not None and h < repostate.MIRROR_SETTLE_HOURS:
            return True, h
    except Exception:
        pass
    return False, None


def _names_tumbleweed(line):
    try:
        from . import repostate
        return repostate.names_tumbleweed(line)
    except Exception:
        return False


def _missing_settling(d, hours):
    """The explanation of a missing file when a new Tumbleweed came out a few hours ago."""
    if hours < 1:
        minutes = max(1, int(round(hours * 60)))
        ago = ngettext("{n} minute ago", "{n} minutes ago", minutes).format(n=minutes)
    else:
        n = int(hours)
        ago = ngettext("{n} hour ago", "{n} hours ago", n).format(n=n)
    d.update(title=_("The mirrors are still copying the new Tumbleweed"),
             what=_("A new Tumbleweed version came out {ago} and the mirrors (the servers that share it out) are "
                    "still copying it, so some files are not there yet.").format(ago=ago),
             todo=_("Try again in an hour."))


def _rules():
    return [
        (r"egrep: warning: egrep is obsolescent|fgrep: warning: fgrep is obsolescent", NONE,
         _("An install script uses an old command"),
         _("The small program that runs while a package installs uses 'egrep', an old name for a tool. "
           "It still works; the message only says that the name will disappear some day."),
         _("Nothing. It is the package maker's business.")),
        (r"rmdir: failed to remove .*(No such file|No existeix|no existeix|No existe|no existe)", NONE,
         _("An install script tried to delete a folder that was not there"),
         _("While updating, the package tried to tidy up a folder that did not exist. Nothing went wrong."),
         _("Nothing.")),
        (r"(Package header is not signed|capçalera del paquet no està signada|Cabecera del paquete sin firmar|"
         r"is not signed|no està signat|no está firmado)", WARN,
         _("The package is not signed"),
         _("A signature proves who made a package and that nobody changed it. This one has none, so the "
           "system cannot check where it comes from. If you downloaded it from the official web site and the "
           "checksum matched, it is usually fine."),
         _("Install only packages from places you trust.")),
        (r"(NOKEY|unknown key|clau desconeguda|clave desconocida|Signature verification failed|ha fallat la "
         r"verificació de la signatura|Error de verificación de (la )?firma|signatures? .*NOT OK|"
         r"SIGNATURES NO ÉS CORRECTE)", SERIOUS,
         _("A signature could not be verified"),
         _("The package or the repository is signed with a key your system does not trust, or the signature "
           "does not match. It can be a key that has not been imported yet, but it can also mean the file was "
           "changed."),
         _("Do not go on until you know why. Import the vendor's key only after checking its fingerprint on "
           "the official web site.")),
        (r"(key .* has expired|[Kk]ey .*expired|clau .*ha caducat|caducada|clave .*ha caducado)", SERIOUS,
         _("A signing key has expired"),
         _("The key that guarantees a repository is out of date, so nothing from that repository can be "
           "installed or updated until the key is renewed."),
         _("Usually the vendor publishes a renewed key: import it (Sources → ☰ → Import a signing key…).")),
        (r"(running programs which still use files|programes en execució que encara usen fitxers|"
         r"programas en ejecución que aún usan archivos)", INFO,
         _("Some open programs still use the old version"),
         _("Programs that were open during the update keep using the old files until they are closed. "
           "Nothing is broken."),
         _("Close and reopen them when it suits you. Restart the computer only if Zypp Desk says so.")),
        (r"(Cannot read input: bad stream or EOF|No es pot llegir l'entrada|No es posible leer la entrada|"
         r"Eingabe kann nicht gelesen werden|"
         r"Impossible de lire l'entrée)", WARN,
         _("zypper asked a question that nobody could answer"),
         _("zypper stopped to ask (for example “Continue?”), but it was not running in a terminal, so it could "
           "not read an answer and gave up. Nothing was changed by that command."),
         _("Run it again: Zypp Desk now adds -n so that zypper takes its default answers.")),
        (r"(about to do a distribution upgrade with all enabled repositories|"
         r"punt de fer una actualització de la distribució|a punto de realizar una actualización de distribución)", INFO,
         _("Reminder before a distribution upgrade"),
         _("zypper always says this before 'dup': it will use every enabled repository, so they should all be "
           "meant for your version of the system."),
         _("Nothing, if your repositories are the usual ones.")),
        (r"(excluded from file conflicts? check|excloure .* de la comprovació de conflictes|"
         r"excluir .* de la comprobación de conflictos)", INFO,
         _("Some packages were not checked for file conflicts"),
         _("In a simulation the packages are not downloaded, so zypper cannot look inside them. The real "
           "installation does check them."),
         _("Nothing.")),
        (r"(System management is locked|gestió del sistema està (blocada|bloquejada)|"
         r"gestión del sistema está bloqueada)", WARN,
         _("Another program is using the package manager"),
         _("Only one program at a time can use zypper. It may be Zypp Desk's own refresh in the background "
           "(its timer, when it is on, refreshes the repositories every six hours), or zypper in a terminal."),
         _("Wait a moment and try again. The line under the places, at the top, says which program is using it.")),
        (_disk_full_rx(), SERIOUS,
         _("The disk is full"),
         _("There was no room left to go on. What was already installed stays installed; the rest was not."),
         _("Make some room (the page Computer says what takes it) and do it again: it goes on with what is missing.")),
        (r"(Digest verification failed|Ha fallat la verificació del resum|ha fallado la verificación del resumen)", SERIOUS,
         _("A file arrived damaged"),
         _("What was downloaded is not what the repository says, so zypper did not use it. Usually the download was cut "
           "or a server had an old copy."),
         _("Refresh the repositories and try again. If it happens again with the same package, wait a day.")),
        (_TOO_SLOW_RX, WARN, _too_slow_title(),
         _("The download had a minimum speed: the one Zypp Desk sets after testing the servers, or one in zypp.conf "
           "(download.min_download_speed). A server that stays slower is left for the next one of the list; when "
           "every server is slower, the download stops and nothing is installed."),
         _("Nothing, if the download went on, or if Zypp Desk downloaded once more without a minimum. If it stopped "
           "with a minimum of your own in zypp.conf, your connection may be slower than it: lower it, or delete it, "
           "and try again.")),
        (_MISSING_RX, WARN, _missing_title(),
         _("The server of a repository (one of its mirrors) does not have a file that the repository's list on "
           "your computer names. Usually that mirror is still copying a new version, or your list is older than "
           "the server's."),
         _("Refresh the repositories and try again. If it keeps happening with the same repository, its address "
           "may have changed (Sources → the repository → ✎ Address…).")),
        (r"(Problem retrieving|Problema obtenint els fitxers|Download \(curl\) error|Error en baixar|could not be refreshed|"
         r"no s'ha pogut refrescar|No s'han pogut refrescar|Repository .* is invalid|Timeout exceeded|"
         r"Error al obtener los archivos|Error de descarga|No es posible actualizar (el|los) repositorio|"
         r"El repositorio .* no es válido|Se ha superado el tiempo de espera|"
         r"Could not resolve host)", WARN,
         _silent_title(),
         _("The server of a repository did not respond, or there is no Internet connection. zypper uses what "
           "it already knew about that repository."),
         unanswered.todo()),
        (r"(nothing provides|no hi ha res que proporcioni|nada proporciona|conflicts with (?!file)|"
         r"té conflicte amb (?!el fitxer)|"
         r"Problem: |Problema: )",
         SERIOUS,
         _("A dependency problem"),
         _("What you asked for needs something that is missing, or clashes with something you have. zypper "
           "stops so it does not break anything."),
         _("Do it again: a window opens with the solutions zypper offers, explained, and one of them is recommended. "
           "In an update, waiting a few days often solves it.")),
        (r"(scriptlet failed|%post.*failed|ha fallat un script|warning: %(post|pre|postun|preun))", WARN,
         _("A package's install script failed"),
         _("The package was installed, but the small program that sets it up afterwards reported an error. "
           "Sometimes it does not matter; sometimes something stays unconfigured."),
         _("If the program does not work well, reinstall that package.")),
        (r"(Reboot is suggested|reboot is required|Caldrà reiniciar|caldria reiniciar el sistema|reinici suggerit|"
         r"Es necesario reiniciar|(?<!No )[Ss]e han actualizado bibliotecas o servicios básicos|"
         r"needs to be rebooted|(?<!No )core libraries or services have been updated|"
         r"(?<!No )s'han actualitzat biblioteques o serveis de base)", WARN,
         _("Restart the computer"),
         _("An update changed something basic (for example the kernel or the system libraries) that only "
           "takes effect after a restart."),
         _("Restart when it suits you.")),
        (r"(Not running as root you are limited|Sense executar com a root|si no ho feu amb privilegis d'administrador|"
         r"si no se ejecuta como usuario root)", NONE,
         _("Checked without administrator rights"),
         _("This check ran as your user, so it could only look at your own programs."),
         _("Nothing.")),
        (r"(end-of-life|end of life|(?-i:\bEOL\b))", WARN,
         _("Something no longer gets updates"),
         _("A Flatpak runtime or app has reached its end of life: it will not get security fixes any more."),
         _("Update the app; if it keeps using it, look for a newer version or an alternative.")),
        (r"(File conflicts happen|conflictes entre fitxers .* (detectat|trobat)|conflicts with file|"
         r"té conflicte amb el fitxer|Detected \d+ file conflicts?|S'ha(n)? detectat \d+ conflictes? de fitxer|"
         r"tiene un conflicto con (el|un) archivo|Se ha(n)? detectado \d+ conflictos?)",
         SERIOUS,
         _("Two packages want the same file"),
         _("Two packages contain a file with the same name. Installing both could overwrite one with the "
           "other."),
         _("Usually one of them comes from an extra repository: choose one of the two.")),
    ]


_COMPILED = None


def severity_of_line(line):
    """The severity of a known message, or None (used to colour the terminal like the explanation)."""
    global _COMPILED
    if _COMPILED is None:
        _COMPILED = [(re.compile(rx, re.I), sev) for rx, sev, *_rest in _rules()]
    for rx, sev in _COMPILED:
        if rx.search(line):
            return sev
    return None


# A line counts as an unknown warning only when it looks like one ("warning: …", "Error: …",
# "… failed"), not when a package name contains the word (libgpg-error0, perl-Error).
_WARN_RE = re.compile(r"(^|\s)(warning|warnung|avís|aviso|attention|error|erreur|fehler|err|problem|problema)\s*[:!]"
                      r"|\bfailed\b|\bha fallat\b|\bha fallado\b", re.I)
_SKIP_RE = re.compile(r"^(\(\d+/\d+\)|Retrieving|Obtenint|Obteniendo|Recuperando|Precarregant|Precargando|"
                      r"Preloading|Installing|Instal·lant|Instalando|Removing|Eliminando|Buscando|Comprobando|Cargando|"
                      r"Suprimint|Comprovant|Checking|Loading|Carregant)")


def explain(text):
    """Group the messages of a run. Returns a list of dicts, most serious first."""
    rules = [(re.compile(rx, re.I), sev, title, what, todo) for rx, sev, title, what, todo in _rules()]
    found, unknown = {}, {}
    last = None
    lines = text.splitlines()
    missing_at = {i for i, line in enumerate(lines) if _MISSING.search(line)}
    too_slow = any(_TOO_SLOW.search(line) for line in lines)
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("⋯"):
            # the terminal folded repeated lines: "⋯ the same line 24 more times"
            m = re.search(r"(\d+)", s)
            if last is not None and m:
                last["count"] += int(m.group(1))
            continue
        last = None
        if not s or s.startswith(("#", "$")):
            continue
        if _MISSING_LEAD.search(s) and ({i + 1, i + 2} & missing_at):
            continue  # it only announces the missing file of the next lines
        if i in missing_at and i - 1 in missing_at:
            continue  # curl's "Error message: … returned error: 404" after "Error code: HTTP response: 404"
        # the timeouts after a server was too slow: the minimum speed again, not "a repository did not answer"
        slow_timeout = too_slow and bool(_TIMEOUT.search(s))
        for rx, sev, title, what, todo in rules:
            if (rx.pattern == _TOO_SLOW_RX) if slow_timeout else rx.search(s):
                d = found.setdefault(title, dict(severity=sev, title=title, what=what, todo=todo, count=0, example=s))
                d["count"] += 1
                last = d
                break
        else:
            if _WARN_RE.search(s) and not s.startswith("CommitResult") and not _SKIP_RE.match(s):
                d = unknown.setdefault(s[:160], dict(
                    severity=UNKNOWN, title=_("A message Zypp Desk does not know yet"),
                    what=_("zypper (or a package) wrote this and Zypp Desk has no explanation for it. It is "
                           "not necessarily bad: many messages are only informative."),
                    todo=_("If something does not work afterwards, search for the exact text on the Internet."),
                    count=0, example=s))
                d["count"] += 1
                last = d
    silent, names = found.get(_silent_title()), unanswered.in_text(text)
    if silent is None and names:  # a language whose words the rules do not have
        silent = found[_silent_title()] = next(dict(severity=sev, title=title, what=what, todo=todo, count=1, example="")
                                               for _rx, sev, title, what, todo in rules if title == _silent_title())
    if silent is not None:
        _silent_explained(silent, names, text)
        for k in [k for k, d in unknown.items() if unanswered.says_the_same(d["example"], names)]:
            del unknown[k]
    missing = found.get(_missing_title())
    # a missing file of Tumbleweed itself (its address is on the line, or on the one or two before it) a few
    # hours after a new version: the mirrors are still copying it. Only Tumbleweed's own address counts, not an
    # OBS project or VideoLAN built for Tumbleweed
    if missing is not None and any(_names_tumbleweed(lines[j]) for i in missing_at
                                   for j in range(max(0, i - 2), i + 1)):
        settling, hours = _mirrors_settling()
        if settling:
            _missing_settling(missing, hours)
    items = list(found.values()) + list(unknown.values())[:8]
    items.sort(key=lambda d: SEVERITY_ORDER.index(d["severity"]))
    return items
