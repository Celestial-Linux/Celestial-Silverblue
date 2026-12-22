# Repackages Anthropic's official .deb. Adapted from
# https://github.com/amazingakai/copr (MIT, see LICENSE in this directory).
#
# The license of Claude Desktop is not on Fedora's allowed list, so COPR cannot
# host this package. install_claude_desktop.sh builds it with the image and
# defines deb_version from the URL in source.txt.
%{!?deb_version: %{error:deb_version is not defined}}

# The payload is prebuilt: keep the binaries as Anthropic ships them.
%global debug_package %{nil}
%global __strip /bin/true
%global _build_id_links none

# Libraries bundled with Electron, private to the application.
%global __requires_exclude ^(libffmpeg|libvk_swiftshader|libvulkan)\\.so.*$
%global __provides_exclude_from ^/usr/lib/claude-desktop/.*$

Name:           claude-desktop
Version:        %{deb_version}
Release:        1%{?dist}
Summary:        Desktop application for Claude
License:        LicenseRef-Proprietary
URL:            https://claude.ai
Source0:        claude-desktop_%{version}_amd64.deb
Source1:        com.anthropic.Claude.metainfo.xml
Source2:        patch-titlebar.py

ExclusiveArch:  x86_64

BuildRequires:  binutils
BuildRequires:  python3
BuildRequires:  tar
BuildRequires:  xz

Requires:       libsecret
Requires:       xdg-utils

%description
Claude Desktop is Anthropic's desktop application for Claude, with a Code tab
for agentic development and support for Model Context Protocol (MCP) servers.

%prep
%setup -q -c -T
ar x %{SOURCE0}
tar -xf data.tar.*
python3 %{SOURCE2} usr/lib/claude-desktop/resources/app.asar

%install
mkdir -p %{buildroot}/usr/lib %{buildroot}%{_bindir} %{buildroot}%{_datadir}
cp -a usr/lib/claude-desktop %{buildroot}/usr/lib/
ln -s ../lib/claude-desktop/claude-desktop %{buildroot}%{_bindir}/claude-desktop
cp -a usr/share/applications usr/share/icons %{buildroot}%{_datadir}/
install -Dm644 %{SOURCE1} %{buildroot}%{_metainfodir}/com.anthropic.Claude.metainfo.xml

%files
%license usr/share/doc/claude-desktop/copyright
/usr/lib/claude-desktop/
# Chromium's sandbox helper must be setuid root when unprivileged user
# namespaces are not available.
%attr(4755,root,root) /usr/lib/claude-desktop/chrome-sandbox
%{_bindir}/claude-desktop
%{_datadir}/applications/com.anthropic.Claude.desktop
%{_metainfodir}/com.anthropic.Claude.metainfo.xml
%{_datadir}/icons/hicolor/*/apps/claude-desktop.png
