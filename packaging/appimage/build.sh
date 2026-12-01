#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
out="${1:-$root/build/dist}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
tool="${APPIMAGETOOL:-appimagetool}"
command -v "$tool" >/dev/null || { echo "appimagetool not found: set APPIMAGETOOL to its path" >&2; exit 1; }
tmp="$(mktemp -d "${TMPDIR:-/tmp}/shader-wallpaper-appdir.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
"$root/scripts/package-kde-store.sh" --output "$tmp/archive"
archives=("$tmp"/archive/shader-wallpaper-*.tar.gz)
[ "${#archives[@]}" -eq 1 ] && [ -f "${archives[0]}" ] || { echo 'Expected one package archive.' >&2; exit 1; }
appdir="$tmp/ShaderWallpaper.AppDir"
mkdir -p "$appdir"
cp "$root/packaging/appimage/AppRun" "$appdir/AppRun"
chmod +x "$appdir/AppRun"
cp "$root/packaging/appimage/shader-wallpaper-installer.desktop" "$appdir/"
cp "$root/packaging/appimage/shader-wallpaper-installer.svg" "$appdir/"
cp "$root/packaging/appimage/shader-wallpaper-installer.png" "$appdir/"
cp "${archives[0]}" "$appdir/shader-wallpaper.tar.gz"
version="$(basename "${archives[0]}" .tar.gz)"
ARCH="${ARCH:-$(uname -m)}" "$tool" "$appdir" "$out/${version}-installer-$(uname -m).AppImage"
