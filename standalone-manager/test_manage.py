#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import manage


def create_package(root, tag):
    (root / 'contents/ui/shaderwallpaper').mkdir(parents=True)
    (root / 'metadata.json').write_text(json.dumps({'KPlugin': {'Id': manage.PLUGIN}}))
    (root / 'contents/ui/main.qml').write_text('qml-' + tag)
    (root / 'contents/ui/shaderwallpaper/qmldir').write_text('module')
    (root / 'contents/ui/shaderwallpaper/libshaderwallpaperplugin.so').write_text('mock-binary-' + tag)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.data = self.base / 'data'
        self.root = self.data / 'plasma/wallpapers'
        self.root.mkdir(parents=True)
        self.dest = self.root / manage.PLUGIN
        self.src = self.base / 'bundle'
        create_package(self.src, 'one')
        self.ldd = patch.object(manage.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'all good'))
        self.ldd.start()
        self.addCleanup(self.ldd.stop)
        self.addCleanup(self.tmp.cleanup)

    def manager(self):
        m = manage.Manager(self.data)
        self.addCleanup(m.close)
        return m

    def test_install_update_remove_restores_original(self):
        create_package(self.dest, 'original')
        (self.dest / 'custom.frag').write_text('custom shader')
        old = manage.fingerprint(self.dest)
        m = self.manager()
        m.install(self.src)
        self.assertNotEqual(manage.fingerprint(self.dest), old)
        self.assertEqual(manage.fingerprint(m.backup), old)
        newer = self.base / 'newer'
        create_package(newer, 'two')
        m.install(newer)
        self.assertEqual(manage.fingerprint(self.dest), manage.fingerprint(newer))
        self.assertEqual(manage.fingerprint(m.backup), old)
        m.uninstall()
        self.assertEqual(manage.fingerprint(self.dest), old)
        self.assertEqual((self.dest / 'custom.frag').read_text(), 'custom shader')
        self.assertFalse(m.home.exists())

    def test_concurrent_manager_refused_until_parent_lock_released(self):
        first = self.manager()
        with self.assertRaises(BlockingIOError):
            manage.Manager(self.data)
        env = {**os.environ, 'XDG_DATA_HOME': str(self.data)}
        competing = subprocess.Popen([os.sys.executable, str(Path(manage.__file__)), 'uninstall'],
                                     env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        _, error = competing.communicate(timeout=5)
        self.assertNotEqual(competing.returncode, 0)
        self.assertIn('Shader Wallpaper manager:', error)
        first.close()
        second = self.manager()
        self.assertEqual(second.uninstall(), 'Nothing is installed by this manager.')
        self.assertFalse(second.home.exists())

    def test_uninstall_preserves_unknown_manager_files(self):
        m = self.manager()
        m.install(self.src)
        unknown = m.home / 'unknown'
        unknown.write_text('do not delete')
        result = m.uninstall()
        self.assertIn('Manager files remain', result)
        self.assertEqual(unknown.read_text(), 'do not delete')

    def test_no_original_and_modified_package_preserved(self):
        m = self.manager()
        m.install(self.src)
        (self.dest / 'user-created').write_text('keep')
        with self.assertRaises(manage.ManagerError):
            m.uninstall()
        self.assertEqual((self.dest / 'user-created').read_text(), 'keep')

    def test_symlink_refused(self):
        external = self.base / 'external'
        create_package(external, 'external')
        self.dest.symlink_to(external)
        with self.assertRaises(manage.ManagerError):
            self.manager()
        self.assertTrue((external / 'contents/ui/main.qml').is_file())

    def test_source_may_have_foreign_ownership_but_installed_tree_may_not(self):
        # Simulate the UID reported by a SquashFS AppImage mount. A source
        # tree is read-only input; managed trees must remain user-owned.
        with patch.object(manage.os, 'getuid', return_value=os.getuid() + 1):
            with self.assertRaises(manage.ManagerError):
                manage.fingerprint(self.src)
            self.assertTrue(manage.fingerprint(self.src, require_owner=False))
            self.assertTrue(manage.valid_package(self.src))

    def test_incompatible_engine_never_replaces_original(self):
        create_package(self.dest, 'original')
        before = manage.fingerprint(self.dest)
        with patch.object(manage.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, 'undefined symbol: foo')):
            with self.assertRaises(manage.ManagerError):
                self.manager().install(self.src)
        self.assertEqual(manage.fingerprint(self.dest), before)

    def test_interrupted_install_restores_original(self):
        create_package(self.dest, 'original')
        old = manage.fingerprint(self.dest)
        m = self.manager()
        original_replace = os.replace
        def interrupted(src, dst):
            if Path(src) == m.stage and Path(dst) == self.dest:
                raise OSError('simulated interruption')
            return original_replace(src, dst)
        with patch.object(manage.os, 'replace', side_effect=interrupted):
            with self.assertRaises(OSError):
                m.install(self.src)
        m.recover()
        self.assertEqual(manage.fingerprint(self.dest), old)
        self.assertIsNone(m.state)

    def test_interrupted_uninstall_finishes_restore(self):
        create_package(self.dest, 'original')
        old = manage.fingerprint(self.dest)
        m = self.manager()
        m.install(self.src)
        original_replace = os.replace
        def interrupted(src, dst):
            if Path(src) == m.backup and Path(dst) == self.dest:
                raise OSError('simulated interruption')
            return original_replace(src, dst)
        with patch.object(manage.os, 'replace', side_effect=interrupted):
            with self.assertRaises(OSError):
                m.uninstall()
        m.recover()
        self.assertEqual(manage.fingerprint(self.dest), old)
        self.assertIsNone(m.state)

    def test_interrupted_update_rolls_back(self):
        m = self.manager()
        m.install(self.src)
        old = manage.fingerprint(self.dest)
        newer = self.base / 'newer'
        create_package(newer, 'two')
        original_replace = os.replace
        def interrupted(src, dst):
            if Path(src) == m.stage and Path(dst) == self.dest:
                raise OSError('simulated interruption')
            return original_replace(src, dst)
        with patch.object(manage.os, 'replace', side_effect=interrupted):
            with self.assertRaises(OSError):
                m.install(newer)
        m.recover()
        self.assertEqual(manage.fingerprint(self.dest), old)
        self.assertEqual(m.state['phase'], 'active')

    def test_interrupted_copy_is_quarantined_and_retry_works(self):
        create_package(self.dest, 'original')
        original = manage.fingerprint(self.dest)
        m = self.manager()
        def interrupted_copy(source, stage, **kwargs):
            stage.mkdir()
            (stage / 'partial-or-unknown').write_text('preserve this')
            raise OSError('simulated interruption while copying')
        with patch.object(manage.shutil, 'copytree', side_effect=interrupted_copy):
            with self.assertRaises(OSError):
                m.install(self.src)
        self.assertEqual(m.state['phase'], 'copying')
        m.recover()
        self.assertEqual(manage.fingerprint(self.dest), original)
        quarantines = list(m.home.glob('quarantine-*'))
        self.assertEqual(len(quarantines), 1)
        self.assertEqual((quarantines[0] / 'partial-or-unknown').read_text(), 'preserve this')
        m.install(self.src)
        m.uninstall()
        self.assertEqual(manage.fingerprint(self.dest), original)
        self.assertTrue(quarantines[0].exists())

    def test_interrupted_stage_removal_restores_active_update_journal(self):
        m = self.manager()
        m.install(self.src)
        old = m.state.copy()
        m.save({**old, 'phase': 'updating', 'new_hash': 'future'})
        m.recover()
        self.assertEqual(m.state, old)

    def test_interrupted_update_copy_restores_prior_active_state(self):
        m = self.manager()
        m.install(self.src)
        old = m.state.copy()
        newer = self.base / 'newer'
        create_package(newer, 'two')
        def interrupted_copy(source, stage, **kwargs):
            stage.mkdir()
            (stage / 'unfinished').write_text('preserve')
            raise OSError('interrupted')
        with patch.object(manage.shutil, 'copytree', side_effect=interrupted_copy):
            with self.assertRaises(OSError):
                m.install(newer)
        m.recover()
        self.assertEqual(m.state, old)
        self.assertEqual(manage.fingerprint(self.dest), old['installed_hash'])
        self.assertEqual(len(list(m.home.glob('quarantine-*/unfinished'))), 1)

    def test_cli_defaults_to_install(self):
        env = {**os.environ, 'XDG_DATA_HOME': str(self.data)}
        with patch.object(manage.sys, 'argv', ['manage.py', '--package', str(self.src)]), \
             patch.dict(os.environ, env, clear=True):
            manage.main()
        self.assertEqual(manage.fingerprint(self.dest), manage.fingerprint(self.src))

    def test_cli_uninstall_is_explicit_and_restores_original(self):
        create_package(self.dest, 'original')
        original = manage.fingerprint(self.dest)
        env = {**os.environ, 'XDG_DATA_HOME': str(self.data)}
        with patch.dict(os.environ, env, clear=True):
            with patch.object(manage.sys, 'argv', ['manage.py', '--package', str(self.src)]):
                manage.main()
            with patch.object(manage.sys, 'argv', ['manage.py', 'uninstall']):
                manage.main()
        self.assertEqual(manage.fingerprint(self.dest), original)
        self.assertFalse((self.root / manage.OWNED).exists())

class Launcher(unittest.TestCase):
    def test_apprun_defaults_to_install_and_forwards_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bindir = root / 'usr/bin'
            bindir.mkdir(parents=True)
            output = root / 'args'
            runtime = bindir / 'python3'
            runtime.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$TEST_ARGS"\n')
            runtime.chmod(0o755)
            launcher = root / 'AppRun'
            launcher.write_bytes((Path(__file__).resolve().parent.parent / 'packaging/appimage/AppRun').read_bytes())
            launcher.chmod(0o755)
            env = {**os.environ, 'TEST_ARGS': str(output)}
            for args, expected in (([], 'install'), (['uninstall'], 'uninstall')):
                subprocess.run([str(launcher), *args], env=env, check=True)
                actual = output.read_text().splitlines()
                self.assertEqual(actual[1], expected)
                self.assertEqual(actual[2], '--package')
                self.assertEqual(actual[3], str(root / 'usr/share/shader-wallpaper/package'))

if __name__ == '__main__':
    unittest.main()
