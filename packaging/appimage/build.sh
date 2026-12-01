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
pkg="$tmp/package"
# Include tracked package files only; untracked imports and prior build output
# must not leak into a distributable artifact.
git -C "$root" ls-files -z -- package | tar -C "$root" --null -T - -cf - | tar -C "$tmp" -xf -
cmake -S "$root" -B "$tmp/build" -DCMAKE_BUILD_TYPE=Release -DCMAKE_SKIP_RPATH=TRUE -DSHADERWALLPAPER_PACKAGE_DIR="$pkg"
cmake --build "$tmp/build" --parallel "${JOBS:-2}"
module="$pkg/contents/ui/shaderwallpaper/libshaderwallpaperplugin.so"
[ -f "$module" ] || { echo 'Built QML module is missing.' >&2; exit 1; }
appdir="$tmp/ShaderWallpaper.AppDir"
mkdir -p "$appdir/usr/share/shader-wallpaper"
python_bin="$(command -v python3)"
python_version="$(python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
python_stdlib="$(python3 -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"
python_platlibdir="$(python3 -c 'import sys; print(sys.platlibdir)')"
python_libdir="$(python3 -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
python_soname="$(python3 -c 'import sysconfig; print(sysconfig.get_config_var("INSTSONAME"))')"
mkdir -p "$appdir/usr/bin" "$appdir/usr/lib" "$appdir/usr/$python_platlibdir"
cp -L "$python_bin" "$appdir/usr/bin/python3"
cp -L "$python_libdir/$python_soname" "$appdir/usr/lib/$python_soname"
tar -C "$(dirname "$python_stdlib")" --exclude="python$python_version/site-packages" --exclude="python$python_version/__pycache__" -cf - "python$python_version" | tar -C "$appdir/usr/$python_platlibdir" -xf -
cp -a "$pkg" "$appdir/usr/share/shader-wallpaper/package"
cp -a "$root/standalone-manager" "$appdir/usr/share/shader-wallpaper/manager"
cp "$root/packaging/appimage/AppRun" "$appdir/AppRun"
chmod +x "$appdir/AppRun"
cp "$root/packaging/appimage/shader-wallpaper-installer.desktop" "$appdir/"
cp "$root/packaging/appimage/shader-wallpaper-installer.png" "$appdir/"
version="$(sed -n 's/.*"Version"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$pkg/metadata.json" | head -n1)"
[ -n "$version" ] || { echo 'Package version is missing.' >&2; exit 1; }
ARCH="${ARCH:-$(uname -m)}" "$tool" "$appdir" "$out/shader-wallpaper-$version-$(uname -m).AppImage"
