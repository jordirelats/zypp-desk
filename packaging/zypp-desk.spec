#
# spec file for package zypp-desk
#
# SPDX-License-Identifier: GPL-3.0-or-later
#

%define app_id io.github.jordirelats.ZyppDesk
# /usr/libexec/zypp-desk on Tumbleweed, Slowroll and Leap 16, where runner.HELPER_PATHS looks first
%define helperdir %{_libexecdir}/%{name}
Name:           zypp-desk
Version:        2.5.7
Release:        0
Summary:        Every zypper feature in a window
License:        GPL-3.0-or-later
URL:            https://github.com/jordirelats/zypp-desk
# git archive of the released commit, tagged v%%{version} on GitHub (tools/build-rpm.sh makes it locally; on OBS the
# obs_scm service makes it from the same commit)
Source0:        %{name}-%{version}.tar.gz
BuildRequires:  AppStream
BuildRequires:  desktop-file-utils
BuildRequires:  gettext-tools
BuildRequires:  hicolor-icon-theme
BuildRequires:  pkgconfig
BuildRequires:  python3 >= 3.11
BuildRequires:  pkgconfig(systemd)
Requires:       gpg2
Requires:       pkexec
Requires:       polkit
Requires:       python3 >= 3.11
Requires:       python3-pyside6
Requires:       python3-rpm
Requires:       util-linux
Requires:       zypper
Recommends:     flatpak
Recommends:     fwupd
Recommends:     kf6-breeze-icons
# fills /var/cache/swcatalog: the openSUSE catalogue of "Discover by theme" and the icons of the programs of the
# repositories (without Discover or PackageKit, nothing else may bring it)
Recommends:     libzypp-plugin-appdata
# another computer at home (pages/remote.py): ssh for both ways; waypipe on both computers to open the other one's
# window; util-linux's setsid for the window's own polkit agent (pkttyagent, in polkit) when it is shown from afar;
# an askpass for copying your key there
Recommends:     openssh-clients
# the health check reads zypper's package index directly (else one slower zypper search)
Recommends:     python3-solv
# reads the name, version and icon inside an AppImage without running it (-cat, -max-depth)
Recommends:     squashfs >= 4.6
Recommends:     xdg-utils
Suggests:       ksshaskpass6
Suggests:       snapper
Suggests:       waypipe
BuildArch:      noarch
%{?systemd_ordering}

%description
Zypp Desk is a graphical front end for zypper, the package manager of
openSUSE, that keeps the whole power of zypper: search with every option,
install and remove packages, upgrade the distribution, manage repositories,
locks, languages, Flatpak apps, history and maintenance.

Every change goes to a queue that shows the exact zypper command, can be
simulated with --dry-run and is applied at once. A terminal panel shows
zypper's own output while it works. Update routines are written the way
they are typed in a terminal, or built step by step, and run step by step.
Programs installed from files downloaded from the web can be followed for
new versions. A tray icon tells about updates, firmware included (fwupd),
and a system timer, off until it is switched on, can refresh the
repositories; it never installs anything.
The history shows the snapper snapshots of each change and can undo it.

%prep
%autosetup -p1

%build
for po in po/*.po; do
  lang=$(basename "$po" .po)
  mkdir -p "locale/$lang/LC_MESSAGES"
  msgfmt --check -o "locale/$lang/LC_MESSAGES/%{name}.mo" "$po"
done

%install
# the Python package, private to the application
install -d %{buildroot}%{_datadir}/%{name}
cp -a zypp_desk %{buildroot}%{_datadir}/%{name}/
find %{buildroot}%{_datadir}/%{name} -name '__pycache__' -prune -exec rm -rf {} +
# bytecode: the user cannot write it there, so without it every start compiles the modules again (about 0.5 s)
python3 -m compileall -q -j0 -d %{_datadir}/%{name} %{buildroot}%{_datadir}/%{name}

# launcher: the system Python, without the user's site-packages (a venv earlier in PATH must not win)
install -d %{buildroot}%{_bindir}
cat > %{buildroot}%{_bindir}/%{name} <<'EOF'
#!/bin/sh
PYTHONPATH=%{_datadir}/%{name}${PYTHONPATH:+:$PYTHONPATH} exec %{_bindir}/python3 -P -s -m zypp_desk "$@"
EOF
chmod 0755 %{buildroot}%{_bindir}/%{name}

# the root helper and its polkit actions: "zypp-desk-helper run" (the usual changes: the password remembered a
# few minutes, only at the computer), "zypp-desk-helper trust" (everything else: the password every time),
# "zypp-desk-helper session" (stays open for the window that started it: the password once, every time one opens) and
# "Look for new updates" (only starts zypp-desk-check.service: no password at the computer, nobody else); the
# helper copies the user's files into /var/cache/zypp-desk, which it makes (0700) when it needs it
install -D -m 0755 helper/%{name}-helper %{buildroot}%{helperdir}/%{name}-helper
install -D -m 0755 helper/%{name}-check-now %{buildroot}%{helperdir}/%{name}-check-now
install -d %{buildroot}%{_datadir}/polkit-1/actions
sed -e 's|@HELPER@|%{helperdir}/%{name}-helper|' \
    -e 's|@CHECK@|%{helperdir}/%{name}-check-now|' \
    data/%{app_id}.policy.in > %{buildroot}%{_datadir}/polkit-1/actions/%{app_id}.policy

# the system timer that refreshes the repositories as root (never installs anything); off until it is turned on
# in Zypp Desk (Settings › Notifications): the package does not turn services on by itself
install -D -m 0755 helper/%{name}-refresh %{buildroot}%{helperdir}/%{name}-refresh
# the minimum download speed of one download lives only while it runs: one left behind goes at the next start
install -D -m 0644 data/%{name}.tmpfiles %{buildroot}%{_tmpfilesdir}/%{name}.conf
install -d %{buildroot}%{_unitdir}
sed 's|@REFRESH@|%{helperdir}/%{name}-refresh|' data/%{name}-refresh.service \
  > %{buildroot}%{_unitdir}/%{name}-refresh.service
install -m 0644 data/%{name}-refresh.timer %{buildroot}%{_unitdir}/%{name}-refresh.timer
# "Look for new updates" in the tray: the same refresh at once, without downloading ahead (zypp-desk-check-now
# starts it; it never installs anything)
sed 's|@REFRESH@|%{helperdir}/%{name}-refresh|' data/%{name}-check.service \
  > %{buildroot}%{_unitdir}/%{name}-check.service
# the flag the helper writes to download updates ahead: owned (not installed) so that removing the package removes it
install -d %{buildroot}%{_sysconfdir}/%{name}
touch %{buildroot}%{_sysconfdir}/%{name}/download-ahead
# the repository of the programs from the web: a folder that only root writes (the helper's web-keep)
install -d -m 0755 %{buildroot}%{_localstatedir}/lib/%{name}/web-programs

# menu entry, icon and AppStream metadata
install -d %{buildroot}%{_datadir}/applications
sed 's|@EXEC@|%{name}|' data/%{app_id}.desktop.in > %{buildroot}%{_datadir}/applications/%{app_id}.desktop
# an entry of Plasma's System Settings (System › Software and updates) that opens the window; outside Plasma
# nothing reads this folder
install -d %{buildroot}%{_datadir}/plasma/systemsettings/externalmodules
sed 's|@EXEC@|%{name}|' data/%{app_id}.systemsettings.desktop.in \
  > %{buildroot}%{_datadir}/plasma/systemsettings/externalmodules/%{app_id}.desktop
# the tray icon that tells about updates starts at login for everyone (turned off per user in Settings, which
# writes a Hidden=true entry in ~/.config/autostart, the standard way to switch off a system autostart entry)
install -d %{buildroot}%{_sysconfdir}/xdg/autostart
sed 's|@EXEC@|%{name}|' data/%{app_id}.tray.desktop.in > %{buildroot}%{_sysconfdir}/xdg/autostart/%{app_id}.tray.desktop
install -D -m 0644 data/icons/%{app_id}.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/%{app_id}.svg
install -D -m 0644 data/%{app_id}.metainfo.xml %{buildroot}%{_datadir}/metainfo/%{app_id}.metainfo.xml
install -D -m 0644 data/%{app_id}.mime.xml %{buildroot}%{_datadir}/mime/packages/%{app_id}.xml

# translations
for mo in locale/*/LC_MESSAGES/%{name}.mo; do
  lang=$(echo "$mo" | cut -d/ -f2)
  install -D -m 0644 "$mo" %{buildroot}%{_datadir}/locale/$lang/LC_MESSAGES/%{name}.mo
done
%find_lang %{name}

%pre
%service_add_pre %{name}-refresh.service %{name}-refresh.timer %{name}-check.service

%post
%service_add_post %{name}-refresh.service %{name}-refresh.timer %{name}-check.service
%tmpfiles_create %{_tmpfilesdir}/%{name}.conf

%preun
%service_del_preun %{name}-refresh.service %{name}-refresh.timer %{name}-check.service

%postun
# no restart on upgrade: a restarted oneshot would run zypper while the upgrade still holds the zypp lock
%service_del_postun_without_restart %{name}-refresh.service %{name}-refresh.timer %{name}-check.service
# without Zypp Desk nobody keeps the folder of "Programs from the web" as what is installed, and 'zypper dup' would go back
# to its old files: that repository stays, disabled
if [ "$1" -eq 0 ]; then
  for f in %{_sysconfdir}/zypp/repos.d/*.repo; do
    if grep -q '^baseurl=dir:.*/zypp-desk/web-programs/*$' "$f" 2>/dev/null; then
      sed -i 's/^enabled=.*/enabled=0/' "$f" || :
    fi
  done
fi

%check
# a version forgotten in one place: the window would warn that the helper is from another version
grep -qx 'VERSION = "%{version}"' zypp_desk/__init__.py
grep -qx 'VERSION = "%{version}"' helper/%{name}-helper
grep -q '<release version="%{version}"' data/%{app_id}.metainfo.xml
# every translation of the help has the same topics as the English one
for f in zypp_desk/help/*.html; do
  test "$(grep -o 'topic: [a-z-]*' "$f")" = "$(grep -o 'topic: [a-z-]*' zypp_desk/help/en.html)"
done
desktop-file-validate %{buildroot}%{_datadir}/applications/%{app_id}.desktop
desktop-file-validate %{buildroot}%{_sysconfdir}/xdg/autostart/%{app_id}.tray.desktop
desktop-file-validate %{buildroot}%{_datadir}/plasma/systemsettings/externalmodules/%{app_id}.desktop
appstreamcli validate --no-net %{buildroot}%{_datadir}/metainfo/%{app_id}.metainfo.xml
python3 -m py_compile helper/%{name}-helper helper/%{name}-check-now $(find zypp_desk -name '*.py')
sh -n helper/%{name}-refresh
# the root helper's checks: the mode, what goes through run and trust, root's copies of files (no root needed)
python3 -I tests/test_helper.py
find . -name '__pycache__' -prune -exec rm -rf {} +

%files -f %{name}.lang
%license LICENSE
%doc README.md TRANSLATING.md
%{_bindir}/%{name}
%{_datadir}/%{name}
%dir %{helperdir}
%{helperdir}/%{name}-helper
%{helperdir}/%{name}-check-now
%{helperdir}/%{name}-refresh
%ghost %dir %attr(0700,root,root) %{_localstatedir}/cache/%{name}
%dir %attr(0755,root,root) %{_localstatedir}/lib/%{name}
%dir %attr(0755,root,root) %{_localstatedir}/lib/%{name}/web-programs
%{_unitdir}/%{name}-refresh.service
%{_unitdir}/%{name}-refresh.timer
%{_unitdir}/%{name}-check.service
%{_tmpfilesdir}/%{name}.conf
%dir %{_sysconfdir}/%{name}
%ghost %{_sysconfdir}/%{name}/download-ahead
# CacheDirectory= of the refresh and check services (systemd makes it; fwupdmgr may keep its downloads there)
%ghost %dir %attr(0755,root,root) %{_localstatedir}/cache/%{name}-refresh
%{_datadir}/polkit-1/actions/%{app_id}.policy
%{_datadir}/applications/%{app_id}.desktop
# the folders belong to Plasma, which is not required: owned here too, so they go with the package
%dir %{_datadir}/plasma
%dir %{_datadir}/plasma/systemsettings
%dir %{_datadir}/plasma/systemsettings/externalmodules
%{_datadir}/plasma/systemsettings/externalmodules/%{app_id}.desktop
%config(noreplace) %{_sysconfdir}/xdg/autostart/%{app_id}.tray.desktop
%{_datadir}/icons/hicolor/scalable/apps/%{app_id}.svg
%{_datadir}/metainfo/%{app_id}.metainfo.xml
%{_datadir}/mime/packages/%{app_id}.xml

%changelog
