# Zypp Desk

**Every zypper feature, in a window.** Zypp Desk is a graphical front end for
[zypper](https://github.com/openSUSE/zypper), the package manager of openSUSE, for people who
want the full power of zypper without giving up a desktop application: search, install and
remove packages, upgrade the distribution, manage repositories, locks, languages, history and
maintenance — and always see the exact zypper command and its real output.

> **Status: 2.4.** The administrator password is asked once, and the window is marked in red while
> root mode is open. One window says what will happen before it happens (the steps, and how many packages
> are added, updated and removed), for updating, installing, removing and simulating. With little room on the
> disk, the update is done in 2, 3 or 4 parts. Programs shows everything a repository has, also a disabled
> one. A window without a sidebar:
> the places are at the top, one search finds programs, packages and tasks, and the changes you want to
> do together wait in a bar at the bottom. Looking
> after another computer at home over SSH, screenshots and ratings of programs, installing a
> program from openSUSE or Flathub, what a new Tumbleweed brings and its new bugs, Leap and
> Slowroll, drivers and what the hardware does not need, a health check, moving to another
> computer, AppImages, searching, package details, the prepared changes with simulation and
> solutions to dependency problems (grouped by cause when there are many), questions in plain
> words with the exact commands underneath, routines (written or built step by step), big upgrades
> that ask whether it is worth waiting, upgrades in the parts you choose (also when the disk is
> nearly full), your applications by origin, discovering programs by theme, Flatpak apps, firmware
> updates, download servers tested before each download, programs downloaded from the web, bridge
> packages for RPMs made for Fedora, repositories with a health check and priorities (and the ones
> Fedora packages leave where zypper does not look), signing keys, `zypp.conf`, a tray icon that
> tells you about updates, searching the openSUSE Build Service, Fedora COPR, Flathub and the
> programs' own web sites, locks, services, languages, the history with snapper snapshots and
> maintenance work, and warnings are explained.

![What do you want to do?](docs/screenshots/home.png)

| One search for programs, tasks and packages | Programs, with the changes prepared in the bar at the bottom |
| --- | --- |
| ![Search](docs/screenshots/search.png) | ![Programs](docs/screenshots/programs.png) |

| Updates: one button updates what is ticked, the other simulates it | What will happen, in steps and figures, before anything does |
| --- | --- |
| ![Updates](docs/screenshots/updates.png) | ![What an update will do](docs/screenshots/ask.png) |

| Discover programs by theme, with ratings and where to install them from | Look after another computer at home |
| --- | --- |
| ![Discover by theme](docs/screenshots/discover.png) | ![Look after another computer](docs/screenshots/remote.png) |

The administrator password is asked once, and the window has a red frame while root mode is open:

![Root mode, and the choices in Settings](docs/screenshots/admin.png)

## Install

Zypp Desk is built on the openSUSE Build Service for Tumbleweed:

```bash
sudo zypper addrepo --refresh https://download.opensuse.org/repositories/home:/jordirelats/openSUSE_Factory/home:jordirelats.repo
sudo zypper install zypp-desk
```

When zypper asks whether to trust the repository's signing key, compare its fingerprint with
`0FF9 D4D2 6264 C149 3957 0657 FD53 6322 2423 2811`.

The package starts a small tray icon at login for every user, which tells you when there are
updates. Each user can turn it off in Settings → Notifications; for the whole computer, add
`Hidden=true` to `/etc/xdg/autostart/io.github.jordirelats.ZyppDesk.tray.desktop` (a
configuration file: the change survives upgrades). If you had turned the icon off in an earlier
version, it stays off. After an upgrade the icon restarts itself with the new version.

The window has a **Help** section (F1) in English, Catalan, Spanish, German and French.

## Ideas behind it

- **Everything at the top, the changes at the bottom.** The places are in one row at the top of
  the window: “What do you want to do?”, Programs, Updates, Sources, Computer and History
  (Alt+0 to Alt+5), with ⚙ Settings and ? Help beside them. “What do you want to do?” is also the
  search (Ctrl+K): it finds programs, packages and tasks such as “clean” or “add a repository”.
- **Nothing is hidden.** Every change shows the exact `zypper` command it will run, and a
  terminal panel shows zypper's own output as it happens, coloured like Konsole, with repeated
  lines folded and a filter for warnings and errors.
- **Prepared changes.** The buttons that install, remove, lock or add something only prepare the
  change: it waits in a green bar at the bottom of the window, always in sight, where it can be
  taken out, simulated (`--dry-run`) and done when you press “Do it now…”. The administrator
  password is asked once, at the first change, and the window is marked in red until you close it
  or close root mode (or choose in Settings to be asked each time). “Stop now” stops it, and
  “Undo…” prepares the opposite.
- **Routines.** Write your update routine the way you type it, for example
  `zypper -v ref ; zypper -v dup -d -l && zypper -v dup ; flatpak update -y`, and run it with one
  click, step by step.
- **Your applications, wherever they come from.** One list of the programs you have, from the
  repositories, from Flatpak, from files downloaded from the web, AppImages and the web apps of
  Chromium-based browsers, with what can be updated; protect an app so that it is never removed by
  mistake; and the openSUSE and Flathub catalogues to discover programs by theme.
- **What each repository has.** “By repository” in Programs lists all the packages of one repository, also
  of one that is disabled, without enabling it or asking for a password.
- **Screenshots and ratings.** The card of a program shows its screenshots (from the AppStream
  catalogues: the program's own site, or Flathub) and its rating and reviews from ODRS, the service
  Discover and GNOME Software use. Settings can turn it off.
- **Flatpak too.** Installed apps, search, updates and remotes, prepared like the rest. A program
  that is both in openSUSE and on Flathub shows once, and you choose where it comes from.
- **What a new Tumbleweed brings.** Before you update: the packages that change, the most important
  first, and the bugs reported since it came out.
- **Leap and Slowroll.** Leap is updated with patches and `zypper update`, never `dup`, and the move
  to a newer Leap is offered when it comes out.
- **Programs from the web.** Follow programs you install from RPM files: from GitHub releases (also
  one program of a project that publishes several, by the beginning of its tags), a
  fixed download address or a download page (a .zip with the RPM inside works too). Zypp Desk
  finds new versions, downloads them over https only, checks the SHA-256 when it is published,
  the package name and the signature, and prepares them.
- **Repositories that work.** Enabled ones first, a check that tells which ones no longer answer,
  a list or a cards view, the Flatpak remotes next to them, and a search in the openSUSE Build
  Service, Fedora COPR and Flathub for what your repositories do not have — with a plain word on
  how far each source can be trusted, and a card beside the list with what each result is. It
  also reads the program's own web site for the repository its authors publish (Kopia, Brave,
  Visual Studio Code…), checks that its packages are signed with the site's key, and prepares the
  key, the repository and the package after one question.
- **Where you look for it.** In Plasma, System Settings › System › Software and updates opens it.
- **Another computer at home.** The top of the window says which computer it looks after.
  Over SSH, with your key, it can open the other computer's own Zypp Desk here (with `waypipe`), or
  work on it from this window: the lists and the prepared changes are then the other computer's.
  It finds the computers of the home network, checks the connection and the other computer's key,
  and can put your key there. From afar, Zypp Desk itself asks for the other computer's root password.
- **Told when there is something new.** Without Discover nobody tells you about updates: a tray
  icon counts them (repositories, Flatpak, the web, firmware) and a notification says so once a
  day. A system timer can refresh the repositories as root every six hours (turn it on in Settings ›
  Notifications), and “Look for new updates” in the tray does it at once, without a password; neither
  ever installs anything.
- **Undo, with snapper.** The history shows the snapshots before and after each change, compares
  their files and undoes a change; take a snapshot by hand, and choose how many are kept.
- **Questions in plain words.** Every question that changes the system says what will be done,
  what it means for you and, underneath, the exact commands. Enter never starts a change.
- **Problems in plain words.** When a simulation finds a dependency problem, zypper's solutions
  are explained and you choose one; it is prepared and everything is simulated again. Many
  problems are first grouped by cause (a repository not yet rebuilt for the new Tumbleweed,
  packages that no longer exist, locks).
- **Big upgrades and a full disk.** A big upgrade asks whether it is worth waiting, and can only
  download it or remind you tomorrow. The window of the whole update says how much room it takes and
  how much there is, and there you choose: all at once, or in 2, 3 or 4 parts (with little room,
  parts are already chosen). Each part is a normal zypper transaction, downloaded completely before
  it is installed.
- **RPMs made for Fedora.** When a Fedora RPM asks for things by their Fedora names and openSUSE
  has them under other names, Zypp Desk shows the list and can write a small, empty bridge
  package; repositories that Fedora packages leave in `/etc/yum.repos.d` can be added to zypper.
- **Keys and settings.** Which signing key signs which repository and which of your packages,
  delete the ones nobody uses, import new ones after checking the fingerprint; and the settings
  of `zypp.conf`, written to a drop-in file of its own.
- **Drivers, and what your hardware does not need.** Each device with the driver it uses; the
  proprietary driver when it works better (NVIDIA, some Broadcom Wi-Fi cards), with what happens with
  Secure Boot; missing firmware; and the firmware, microcode and drivers for hardware the computer
  does not have, which can go (kernel-firmware-all alone brings firmware for every possible device).
- **A health check.** Computer says what is worth a look: apps no longer maintained, packages
  from another vendor, weak repositories, expired keys, packages no repository has, apps installed
  twice, and what takes most room.
- **Moving to another computer.** One file with your repositories and their keys, your programs and
  your settings; opened on the new computer, everything is prepared for you to review.
- **What no package put there.** Programs installed with their own `.sh` installer, and commands copied
  by hand to `/usr/local/bin`, `~/bin` or `~/.local/bin`, with the libraries they load: where they came
  from, how much they take and what goes with them.
- **Every zypper command.** Languages, locks, and an Expert section with every zypper command, on a form
  or typed as in a terminal.
- **Warnings explained.** After every run, each message is shown with how serious it is, what it
  means in plain words and what to do.
- **Native.** Qt 6 through PySide6, so it follows the Plasma theme (Breeze) and the system icons.

## How it gets root

The window runs as your user. Commands that change the system go through `pkexec` and a small
helper, [`helper/zypp-desk-helper`](helper/zypp-desk-helper). It runs `zypper` with a fixed list
of subcommands and refuses options that point zypper at another root, configuration or cache
directory. Besides zypper it only does a few fixed things: snapper's list, status, undo and
rollback; importing a signing key (after checking its fingerprint again, from a clean copy) and
removing one; writing `/etc/zypp/zypp.conf.d/50-zypp-desk.conf`; and switching the
`/etc/zypp-desk/download-ahead` flag, and turning the refresh timer on or off. There are four
polkit actions. pkexec picks one by the program and its first argument
(`org.freedesktop.policykit.exec.argv1`):

| Action | Command | Password |
| --- | --- | --- |
| `io.github.jordirelats.ZyppDesk.run` | `zypp-desk-helper run …` | remembered a few minutes for the user at the computer (`auth_admin_keep`); every time from afar or from an inactive session. Only the usual changes: for each zypper subcommand a strict list of options, and package names that zypper cannot read as a file or an address |
| `io.github.jordirelats.ZyppDesk.trust` | `zypp-desk-helper trust …` | every time: everything else, such as importing a signing key, adding a repository or a service, installing an RPM file, lowering signature checks, moving Leap to a newer release, undoing a snapshot, or a command written by hand in Expert |
| `io.github.jordirelats.ZyppDesk.session` | `zypp-desk-helper session …` | once, and never remembered for another one: the helper stays open and takes the commands of the window one by one, each with the same checks as `run` or `trust`. It closes with the window, with the red band's button or, if you choose so, after 15 minutes without changes |
| `io.github.jordirelats.ZyppDesk.check` | `zypp-desk-check-now` | none for the user at the computer, nobody else: it only starts `zypp-desk-check.service`, which refreshes the lists (at most once every ten minutes) |

zypper never reads a file where you can still change it: the window names each file a step uses
(an `.rpm`, a `.repo` file) with the SHA-256 it checked, and the helper copies it into a folder
of root's (`/var/cache/zypp-desk`), checks the copy and gives zypper the copy. The exception is a
repository in a folder of yours (a "local folder"): zypper reads its packages there, as it does with
`sudo zypper`, and only their signature protects them.

Root mode (one password, and then a session of the helper) is the default. The window is still
yours, not root's: only the helper is, and it takes its commands from an unnamed socket that no
other program can open (it refuses a pipe). While it is open there is a red band and a red frame
round the window, every question says that the password will not be asked, and each command is
written in the journal. Settings › Administrator password goes back to a password each time.

Without a session, root changes made one after the other go to the helper together, with one password, when one of
them would ask every time (or on another computer, where every call asks): adding a signing key, a
repository and a package asks once.

From another computer nobody else can ask for the password: a window shown on another computer
registers polkit's own text agent (`pkttyagent --process`) for itself only and asks in a window of
its own, and a window that works on another computer answers `pkexec`'s question on that computer's
terminal.

## Requirements

- openSUSE (Tumbleweed is the main target) with `zypper`
- Python 3.11 or newer, `python3-pyside6` (on Tumbleweed: `python313-pyside6`), `python3-rpm`
- polkit with `pkexec`, and a polkit agent (Plasma and GNOME have one)
- `gettext-tools` to build the translations
- Optional: `flatpak`, `fwupd`, `snapper`, `squashfs` (to read the name and icon inside an AppImage)
  and `python3-solv` (a faster health check)
- For another computer: `openssh-clients`, and `waypipe` on both computers to open the other one's
  window

## Running from the source tree

```bash
./install.sh      # installs the helper, the polkit actions and the refresh timer (asks for the root password once)
./zypp-desk
```

Run `./install.sh` again after each update of the source folder (`git pull`): the window comes from
the folder, but the root helper and the timer are copies, and a newer window needs the helper of
its own version.

`./uninstall.sh` removes what `install.sh` installed, and says what stays (your settings, the
`zypp.conf` settings you chose). Do not mix a source install with the `zypp-desk` package:
`install.sh` stops when the package is installed, so run `./uninstall.sh` before installing it.

To open `.rpm` files with Zypp Desk when you double-click them, use the button in Settings
(nothing changes your defaults by itself).

## Building the RPM

```bash
tools/build-rpm.sh   # builds from the committed tree into build/rpmbuild/RPMS/noarch/
```

The spec file is `packaging/zypp-desk.spec`.

## Reporting a problem

In Zypp Desk: Credits › **Report a problem…**, or the link in the red notice when something fails. It writes the report
for you (the versions, the last command and the last lines of the terminal, with your name, your folders and your
computer's name covered), shows it, and opens GitHub or your mail program with it. Zypp Desk sends nothing by itself. Or
write it yourself in the [list of problems](https://github.com/jordirelats/zypp-desk/issues), or to appsdejordi@gmail.com
if you have no account there.

## Translations

Source strings are in English. Translations live in `po/`: Catalan, Spanish, German and
French are complete, and so is the Help (`zypp_desk/help/`). To add a language, see
[TRANSLATING.md](TRANSLATING.md).

## License

Zypp Desk is free software: you can redistribute it and/or modify it under the terms of the
GNU General Public License as published by the Free Software Foundation, either version 3 of
the License, or (at your option) any later version. See [LICENSE](LICENSE).

Copyright © 2026 The Zypp Desk authors.

"openSUSE" and "zypper" are names of the openSUSE project. Zypp Desk is an independent project
and is not affiliated with or endorsed by openSUSE or SUSE.
