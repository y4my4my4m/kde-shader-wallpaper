#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Install a bundled Plasma wallpaper package with a recoverable original.

No Plasma configuration or separate shader data directory is modified.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import secrets
import stat
import subprocess
import sys
import tempfile

PLUGIN = 'online.knowmad.shaderwallpaper'
OWNED = '.shader-wallpaper-appimage-manager'

class ManagerError(Exception):
    pass


def check_path(path):
    """Refuse symlink traversal, including dangling components."""
    path = Path(os.path.abspath(path))
    for p in reversed((path, *path.parents)):
        if p.is_symlink():
            raise ManagerError(f'Symlink is not supported: {p}')
    return path


def fingerprint(path, require_owner=True):
    """Hash a tree; reject links/devices, and foreign-owned mutable trees."""
    root = check_path(path)
    digest = hashlib.sha256()
    uid = os.getuid()
    if not root.is_dir():
        raise ManagerError(f'Expected directory: {root}')
    for parent, dirs, files in os.walk(root, followlinks=False):
        dirs.sort()
        for name in sorted(dirs + files):
            p = Path(parent) / name
            st = p.lstat()
            if (require_owner and st.st_uid != uid) or not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                raise ManagerError(f'Unsafe ownership or file type: {p}')
            rel = p.relative_to(root).as_posix().encode()
            digest.update(len(rel).to_bytes(8, 'big') + rel)
            digest.update(stat.S_IMODE(st.st_mode).to_bytes(4, 'big'))
            digest.update(b'd' if stat.S_ISDIR(st.st_mode) else b'f')
            if stat.S_ISREG(st.st_mode):
                digest.update(st.st_size.to_bytes(8, 'big'))
                with p.open('rb') as f:
                    for block in iter(lambda: f.read(1024 * 1024), b''):
                        digest.update(block)
    st = root.stat()
    if require_owner and st.st_uid != uid:
        raise ManagerError(f'Directory not owned by current user: {root}')
    return digest.hexdigest()


def valid_package(path):
    # AppImage SquashFS entries can be owned by root even when mounted by the
    # current user. Only our copied, mutable destination must be user-owned.
    h = fingerprint(path, require_owner=False)
    try:
        metadata = json.loads((path / 'metadata.json').read_text())
        if metadata['KPlugin']['Id'] != PLUGIN:
            raise ValueError('unexpected plugin ID')
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise ManagerError(f'Invalid wallpaper package: {exc}') from exc
    for rel in ('contents/ui/main.qml', 'contents/ui/shaderwallpaper/qmldir',
                'contents/ui/shaderwallpaper/libshaderwallpaperplugin.so'):
        if not (path / rel).is_file():
            raise ManagerError(f'Bundled engine file missing: {rel}')
    # Plasma loads the engine into its own process. Check against host libraries,
    # never against a potentially incompatible AppImage LD_LIBRARY_PATH.
    env = os.environ.copy()
    env.pop('LD_LIBRARY_PATH', None)
    env.pop('LD_PRELOAD', None)
    module = path / 'contents/ui/shaderwallpaper/libshaderwallpaperplugin.so'
    result = subprocess.run(['ldd', '-r', str(module)], env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.returncode or 'not found' in result.stdout or 'undefined symbol' in result.stdout:
        raise ManagerError(f'Engine is incompatible with host libraries:\n{result.stdout.strip()}')
    return h


class Manager:
    def __init__(self, data_home):
        self.data = check_path(data_home)
        if not self.data.is_absolute():
            raise ManagerError('XDG_DATA_HOME must be absolute')
        self.root = check_path(self.data / 'plasma/wallpapers')
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.stat().st_uid != os.getuid():
            raise ManagerError(f'Wallpaper directory is not owned by current user: {self.root}')
        # Lock the stable parent directory, not an inode that uninstall removes.
        # This prevents a second manager from acquiring a new, unrelated lock
        # while the first still holds the previous one.
        self.lock_fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.home = check_path(self.root / OWNED)
            self.home.mkdir(mode=0o700, exist_ok=True)
            st = self.home.stat()
            if st.st_uid != os.getuid() or st.st_mode & 0o077:
                raise ManagerError(f'Manager directory must be private and user-owned: {self.home}')
            self.dest = self.root / PLUGIN
            self.backup = self.home / 'original'
            self.stage = self.home / 'stage'
            self.previous = self.home / 'previous'
            self.statefile = self.home / 'state.json'
            for p in (self.dest, self.backup, self.stage, self.previous, self.statefile):
                check_path(p)
            self.state = json.loads(self.statefile.read_text()) if self.statefile.exists() else None
            self.recover()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def save(self, value):
        fd, name = tempfile.mkstemp(prefix='.state-', dir=self.home)
        try:
            with os.fdopen(fd, 'w') as f:
                json.dump(value, f, sort_keys=True)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.statefile)
            self.state = value
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def digest_if(self, path):
        return fingerprint(path) if path.exists() else None

    def remove_tree(self, path, expected):
        if path.exists():
            if fingerprint(path) != expected:
                raise ManagerError(f'Contents changed unexpectedly; refusing removal: {path}')
            shutil.rmtree(path)

    def quarantine(self, path):
        # A partially copied/deleted tree can contain unknown user files.
        # Preserve it intact rather than guessing which entries are safe to
        # delete. It remains under the private manager directory for review.
        if path.exists():
            target = self.home / ('quarantine-' + secrets.token_hex(12))
            if target.exists() or target.is_symlink():
                raise ManagerError(f'Quarantine path already exists: {target}')
            os.replace(path, target)
            print(f'Preserved interrupted files at {target}', file=sys.stderr)

    def recover(self):
        s = self.state
        if not s:
            if any(p.exists() for p in (self.backup, self.stage, self.previous)):
                raise ManagerError(f'Unrecognised manager files in {self.home}; preserve and inspect them')
            return
        phase = s.get('phase')
        if phase == 'active':
            return
        if phase == 'copying':
            self.quarantine(self.stage)
            previous_state = s['previous_state']
            if previous_state is None:
                self.statefile.unlink()
                self.state = None
            else:
                self.save(previous_state)
            return
        if phase == 'installing':
            dest, backup, stage = map(self.digest_if, (self.dest, self.backup, self.stage))
            old, new = s['original_hash'], s['installed_hash']
            if dest == new and stage is None and backup == old:
                self.save({**s, 'phase': 'active'})
                return
            if backup == old and old is not None and dest is None:
                os.replace(self.backup, self.dest)
                dest, backup = old, None
            if dest == old and backup is None and stage == new:
                self.remove_tree(self.stage, new)
                self.statefile.unlink()
                self.state = None
                return
            if dest == old and backup is None and stage is None:
                self.statefile.unlink()
                self.state = None
                return
            if dest == old and backup is None and stage is not None and stage != new:
                self.quarantine(self.stage)
                self.statefile.unlink()
                self.state = None
                return
        elif phase == 'updating':
            if self.digest_if(self.backup) != s['original_hash']:
                raise ManagerError('Original backup changed during update; refusing recovery')
            dest, previous, stage = map(self.digest_if, (self.dest, self.previous, self.stage))
            old, new = s['installed_hash'], s['new_hash']
            if dest == new and previous == old and stage is None:
                self.remove_tree(self.previous, old)
                self.save({'phase': 'active', 'original_hash': s['original_hash'], 'installed_hash': new})
                return
            if dest == new and previous is None and stage is None:
                self.save({'phase': 'active', 'original_hash': s['original_hash'], 'installed_hash': new})
                return
            if dest == new and previous is not None and previous != old and stage is None:
                self.quarantine(self.previous)
                self.save({'phase': 'active', 'original_hash': s['original_hash'], 'installed_hash': new})
                return
            if dest is None and previous == old:
                os.replace(self.previous, self.dest)
                dest, previous = old, None
            if dest == old and previous is None and stage == new:
                self.remove_tree(self.stage, new)
                self.save({'phase': 'active', 'original_hash': s['original_hash'], 'installed_hash': old})
                return
            if dest == old and previous is None and stage is None:
                self.save({'phase': 'active', 'original_hash': s['original_hash'], 'installed_hash': old})
                return
            if dest == old and previous is None and stage is not None and stage != new:
                self.quarantine(self.stage)
                self.save({'phase': 'active', 'original_hash': s['original_hash'], 'installed_hash': old})
                return
        elif phase == 'removing':
            dest, previous, backup = map(self.digest_if, (self.dest, self.previous, self.backup))
            old, original = s['installed_hash'], s['original_hash']
            if dest == old and previous is None and backup == original:
                os.replace(self.dest, self.previous)
                dest, previous = None, old
            if dest is None and previous == old and backup == original:
                if original is not None:
                    os.replace(self.backup, self.dest)
                dest, backup = original, None
            if dest == original and previous == old and backup is None:
                self.remove_tree(self.previous, old)
                self.statefile.unlink()
                self.state = None
                return
            if dest == original and previous is None and backup is None:
                self.statefile.unlink()
                self.state = None
                return
            if dest == original and previous is not None and previous != old and backup is None:
                self.quarantine(self.previous)
                self.statefile.unlink()
                self.state = None
                return
        raise ManagerError(f'Interrupted operation has unexpected contents; preserve and inspect {self.home}')

    def install(self, source):
        source = check_path(source)
        new = valid_package(source)
        s = self.state
        if s:
            if s.get('phase') != 'active' or self.digest_if(self.dest) != s['installed_hash']:
                raise ManagerError('Installed package changed; refusing to overwrite it')
            if self.digest_if(self.backup) != s['original_hash']:
                raise ManagerError('Original backup changed; refusing to proceed')
            if new == s['installed_hash']:
                return 'Already installed.'
        elif self.previous.exists() or self.stage.exists() or self.backup.exists():
            raise ManagerError('Unexpected manager files; refusing to overwrite them')
        original = self.digest_if(self.dest) if not s else s['original_hash']
        # Record the operation before copytree creates any partial stage.
        self.save({'phase': 'copying', 'previous_state': s})
        shutil.copytree(source, self.stage, symlinks=True)
        if fingerprint(self.stage) != new:
            raise ManagerError('Package changed while copying; stage preserved for inspection')
        if s:
            self.save({**s, 'phase': 'updating', 'new_hash': new})
            os.replace(self.dest, self.previous)
            os.replace(self.stage, self.dest)
            self.recover()
        else:
            self.save({'phase': 'installing', 'original_hash': original, 'installed_hash': new})
            if original is not None:
                os.replace(self.dest, self.backup)
            os.replace(self.stage, self.dest)
            self.recover()
        return 'Installed. Restart Plasma or log out and back in to load the engine.'

    def uninstall(self):
        s = self.state
        if not s:
            return 'Nothing is installed by this manager.' + self.cleanup()
        if self.digest_if(self.dest) != s['installed_hash']:
            raise ManagerError('Installed package changed; refusing to remove it')
        if self.digest_if(self.backup) != s['original_hash']:
            raise ManagerError('Original backup changed; refusing to restore it')
        self.save({**s, 'phase': 'removing'})
        self.recover()
        return ('Removed the managed package and restored the original if present. '
                'Restart Plasma or log out and back in.' + self.cleanup())

    def cleanup(self):
        # rmdir never removes unknown files. This runs while the parent lock is
        # still held; another manager cannot create files under this directory.
        try:
            self.home.rmdir()
            return ''
        except OSError:
            return f' Manager files remain at {self.home}; inspect before removing them.'


def show_message(kind, message):
    if shutil.which('zenity'):
        subprocess.run(['zenity', '--' + kind, '--title=Shader Wallpaper', '--text=' + message], check=False)
    elif shutil.which('kdialog'):
        option = '--error' if kind == 'error' else '--msgbox'
        subprocess.run(['kdialog', '--title', 'Shader Wallpaper', option, message], check=False)
    elif shutil.which('notify-send'):
        subprocess.run(['notify-send', 'Shader Wallpaper', message], check=False)


def choose_action():
    if shutil.which('zenity'):
        cmd = ['zenity', '--list', '--title=Shader Wallpaper', '--text=Choose an action',
               '--column=Action', 'Install or update', 'Uninstall and restore original']
    elif shutil.which('kdialog'):
        cmd = ['kdialog', '--title', 'Shader Wallpaper', '--menu', 'Choose an action',
               'Install or update', 'Install or update',
               'Uninstall and restore original', 'Uninstall and restore original']
    else:
        raise ManagerError('Install Zenity or KDialog for the GUI; use install or uninstall in a terminal')
    choice = subprocess.run(cmd, text=True, stdout=subprocess.PIPE)
    if choice.returncode:
        return None
    action = {'Install or update': 'install', 'Uninstall and restore original': 'uninstall'}.get(choice.stdout.strip())
    if action is None:
        raise ManagerError('Unrecognised action')
    return action


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', nargs='?', choices=('install', 'uninstall'))
    parser.add_argument('--gui', action='store_true', help='choose an action in a Zenity or KDialog dialog')
    parser.add_argument('--package', type=Path, help='bundled precompiled wallpaper package (required for install)')
    args = parser.parse_args()
    action = args.action
    if args.gui:
        if action:
            parser.error('do not combine --gui with an action')
        action = choose_action()
        if action is None:
            return
    if action is None:
        parser.error('choose install, uninstall or --gui')
    if action == 'install' and args.package is None:
        parser.error('--package is required for install')
    xdg = os.environ.get('XDG_DATA_HOME') or str(Path.home() / '.local/share')
    if not os.path.isabs(xdg):
        raise ManagerError('XDG_DATA_HOME must be absolute')
    manager = Manager(Path(xdg))
    try:
        result = manager.install(args.package) if action == 'install' else manager.uninstall()
    finally:
        manager.close()
    print(result)
    if args.gui:
        show_message('info', result)

if __name__ == '__main__':
    try:
        main()
    except (ManagerError, OSError, ValueError, json.JSONDecodeError) as exc:
        print(f'Shader Wallpaper manager: {exc}', file=sys.stderr)
        if '--gui' in sys.argv:
            show_message('error', str(exc))
        sys.exit(1)
