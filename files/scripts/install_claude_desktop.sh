#!/usr/bin/env bash
# Build an RPM from the official Claude Desktop .deb pinned in
# claude-desktop/source.txt and install it.
set -oue pipefail

package="$(dirname "$(realpath "$0")")/claude-desktop"
workdir="$(mktemp -d)"
trap 'rm -rf "$workdir"' EXIT

read -r sha url < <(grep -v '^#' "$package/source.txt")
deb="$workdir/$(basename "$url")"
curl -fsSL --retry 3 -o "$deb" "$url"
echo "$sha  $deb" | sha256sum --check --strict -
cp "$package"/{com.anthropic.Claude.metainfo.xml,patch-titlebar.py} "$workdir/"

version="$(basename "$url")"
version="${version#claude-desktop_}"
version="${version%_amd64.deb}"

# rpm-build is only needed here. Undoing its transaction, unlike dnf remove,
# cannot take packages of the base image with it.
undo=false
if ! rpm -q rpm-build >/dev/null; then
    dnf install -y --setopt=install_weak_deps=False rpm-build
    undo=true
fi
# The RPM is discarded after installing it, so spend no time compressing it.
rpmbuild -bb \
    --define "_binary_payload w1.zstdio" \
    --define "_topdir $workdir/rpmbuild" \
    --define "_sourcedir $workdir" \
    --define "_rpmdir $workdir/rpms" \
    --define "deb_version $version" \
    "$package/claude-desktop.spec"
if "$undo"; then
    dnf history undo -y last
fi

dnf install -y "$workdir"/rpms/x86_64/claude-desktop-*.rpm
