import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest


HERE = Path(__file__).parent
LIB = 'usr/local/lib/honey-game'
UNITS = 'etc/systemd/system'
FILES = {
    'usr/local/bin/honey-game': ('honey-game', 0o755),
    f'{LIB}/server.py': ('server.py', 0o600),
    f'{LIB}/game.py': ('game.py', 0o600),
    f'{LIB}/mosaic.py': ('mosaic.py', 0o600),
    f'{LIB}/relay.py': ('relay.py', 0o600),
    f'{LIB}/report.py': ('report.py', 0o700),
    f'{UNITS}/honey-game.service': ('honey-game.service', 0o644),
    f'{UNITS}/honey-game-relay.service': ('honey-game-relay.service', 0o644),
    f'{UNITS}/honey-game-relay.path': ('honey-game-relay.path', 0o644),
    'etc/motd.d/70-honey-game': ('motd', 0o644),
}


def snapshot(root):
    """Everything below root, without following links."""
    found = {}
    for parent, dirs, files in os.walk(root):
        for path in (Path(parent, name) for name in dirs + files):
            info = path.lstat()
            if path.is_symlink():
                content = os.readlink(path)
            else:
                content = path.read_bytes() if path.is_file() else None
            found[path.relative_to(root).as_posix()] = (stat.S_IMODE(info.st_mode), content)
    return found


def files(root):
    return {path for path, (_, content) in snapshot(root).items() if content is not None}


class InstallTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = Path(temporary.name)
        # The spaces prove the quoting.
        self.root = self.tmp / 'the root'
        self.checkout = self.tmp / 'the checkout'
        self.checkout.mkdir()
        for name in ['install.sh', *(source for source, _ in FILES.values())]:
            shutil.copy(HERE / name, self.checkout)

    def run_script(self, action, **env):
        return subprocess.run(['sh', self.checkout / 'install.sh', action], text=True,
                              env={**os.environ, 'DESTDIR': str(self.root), **env},
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def succeed(self, action):
        result = self.run_script(action)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stderr

    def refuse(self, action, path):
        before = snapshot(self.root)
        result = self.run_script(action)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(self.root / path), result.stderr)
        self.assertEqual(snapshot(self.root), before)
        return result.stderr

    def change_source(self, name):
        with open(self.checkout / name, 'a') as source:
            source.write('# another version\n')

    def drop_from_layout(self, path):
        script = self.checkout / 'install.sh'
        lines = script.read_text().splitlines(keepends=True)
        kept = [line for line in lines if not line.endswith(f' {path}\n')]
        self.assertEqual(len(kept), len(lines) - 1)
        script.write_text(''.join(kept))

    def assert_installed(self):
        self.assertEqual(files(self.root), {*FILES, f'{LIB}/manifest'})
        manifest = []
        for path, (source, mode) in FILES.items():
            content = (self.checkout / source).read_bytes()
            self.assertEqual(snapshot(self.root)[path], (mode, content), path)
            manifest.append(f'{hashlib.sha256(content).hexdigest()}  {path}')
        installed = snapshot(self.root)
        self.assertEqual(installed[LIB], (0o700, None))
        mode, content = installed[f'{LIB}/manifest']
        self.assertEqual(mode, 0o600)
        self.assertCountEqual(content.decode().splitlines(), manifest)

    def test_fresh_install(self):
        self.succeed('install')
        self.assert_installed()

    def test_reinstall_changes_nothing(self):
        def stamps():
            return {path: ((self.root / path).stat().st_ino, (self.root / path).stat().st_mtime_ns)
                    for path in files(self.root)}
        self.succeed('install')
        before = stamps()
        self.succeed('install')
        self.assertEqual(stamps(), before)
        self.assert_installed()

    def test_upgrade_replaces_our_files_and_restores_missing_ones(self):
        self.succeed('install')
        self.change_source('server.py')
        self.change_source('honey-game')
        (self.root / LIB / 'game.py').unlink()
        self.succeed('install')
        self.assert_installed()

    def test_install_refuses_an_edited_file(self):
        self.succeed('install')
        self.change_source('server.py')
        with open(self.root / 'etc/motd.d/70-honey-game', 'a') as motd:
            motd.write('my own line\n')
        message = self.refuse('install', 'etc/motd.d/70-honey-game')
        self.assertIn('changed after installation', message)
        self.assertIn('before manifests', message)
        self.assertIn('remove it first', message)

    def test_install_refuses_whatever_is_in_the_way(self):
        target = self.tmp / 'target'
        shutil.copy(HERE / 'motd', target)
        obstacles = {
            'unknown file': lambda path: path.write_text('not ours'),
            'symlink': lambda path: path.symlink_to(target),
            'dangling symlink': lambda path: path.symlink_to(self.tmp / 'nowhere'),
            'directory': lambda path: path.mkdir(),
        }
        path = self.root / 'etc/motd.d/70-honey-game'
        for name, create in obstacles.items():
            with self.subTest(name):
                path.parent.mkdir(parents=True)
                create(path)
                self.refuse('install', 'etc/motd.d/70-honey-game')
                shutil.rmtree(self.root)
        self.assertEqual(target.read_bytes(), (HERE / 'motd').read_bytes())

    def test_symlinked_library_directory_is_refused(self):
        self.succeed('install')
        elsewhere = self.tmp / 'elsewhere'
        (self.root / LIB).rename(elsewhere)
        (self.root / LIB).symlink_to(elsewhere)
        before = snapshot(elsewhere)
        for action in ('install', 'uninstall'):
            with self.subTest(action):
                self.refuse(action, LIB)
                self.assertEqual(snapshot(elsewhere), before)

    def test_upgrade_removes_files_the_new_version_dropped(self):
        self.succeed('install')
        self.drop_from_layout(f'{LIB}/relay.py')
        self.succeed('install')
        self.assertEqual(files(self.root), {*FILES, f'{LIB}/manifest'} - {f'{LIB}/relay.py'})
        self.assertNotIn('relay.py', (self.root / LIB / 'manifest').read_text())

    def test_upgrade_keeps_dropped_files_that_were_edited(self):
        self.succeed('install')
        self.drop_from_layout(f'{LIB}/relay.py')
        edited = self.root / LIB / 'relay.py'
        edited.write_text('my own version')
        self.assertIn(str(edited), self.succeed('install'))
        self.assertEqual(edited.read_text(), 'my own version')
        self.assertIn(str(self.root / LIB), self.succeed('uninstall'))
        self.assertEqual(files(self.root), {f'{LIB}/relay.py'})

    def test_uninstall_from_another_version(self):
        self.succeed('install')
        config = self.root / 'etc/honey-game/relay.json'
        config.parent.mkdir()
        config.write_text('{}')
        (self.root / LIB / 'mosaic.py').unlink()
        self.change_source('server.py')
        self.drop_from_layout('etc/motd.d/70-honey-game')
        (self.checkout / 'game.py').unlink()
        self.succeed('uninstall')
        self.assertEqual(files(self.root), {'etc/honey-game/relay.json'})
        self.assertFalse((self.root / LIB).exists())

    def test_uninstall_refuses_changed_or_replaced_files(self):
        self.succeed('install')
        path = self.root / LIB / 'report.py'
        original = path.read_bytes()
        path.write_text('my own version')
        self.refuse('uninstall', f'{LIB}/report.py')
        path.unlink()
        (self.tmp / 'report.py').write_bytes(original)
        path.symlink_to(self.tmp / 'report.py')
        self.refuse('uninstall', f'{LIB}/report.py')

    def test_uninstall_without_a_manifest_removes_nothing(self):
        self.succeed('install')
        (self.root / LIB / 'manifest').unlink()
        self.assertIn('nothing was removed', self.refuse('uninstall', f'{LIB}/manifest'))

    def interrupt(self):
        """Stop halfway through writing game.py, leaving a partial file."""
        stub = self.tmp / 'bin' / 'install'
        stub.parent.mkdir(exist_ok=True)
        stub.write_text('#!/bin/sh\n'
                        'for last; do :; done\n'
                        'case "$*" in *"/game.py "*) echo partial > "$last"; exit 1 ;; esac\n'
                        f'exec {shutil.which("install")} "$@"\n')
        stub.chmod(0o755)
        result = self.run_script('install', PATH=f'{stub.parent}{os.pathsep}{os.environ["PATH"]}')
        self.assertNotEqual(result.returncode, 0)

    def test_interrupted_install_is_repaired_by_running_it_again(self):
        self.interrupt()
        self.assertNotIn(f'{LIB}/game.py', files(self.root))
        self.succeed('install')
        self.assert_installed()

    def test_interrupted_upgrade_is_repaired_even_by_a_third_version(self):
        self.succeed('install')
        self.change_source('server.py')
        self.change_source('game.py')
        self.interrupt()
        self.change_source('server.py')
        self.succeed('install')
        self.assert_installed()

    def test_interrupted_upgrade_can_be_uninstalled(self):
        self.succeed('install')
        self.change_source('server.py')
        self.change_source('game.py')
        self.interrupt()
        self.succeed('uninstall')
        self.assertEqual(files(self.root), set())
        self.assertFalse((self.root / LIB).exists())

    def test_manifest_paths_outside_the_layout_are_rejected(self):
        self.succeed('install')
        victims = [self.tmp / 'victim', self.root / 'etc/victim']
        for victim in victims:
            victim.write_text('precious')
        checksum = hashlib.sha256(b'precious').hexdigest()
        manifest = self.root / LIB / 'manifest'
        original = manifest.read_text()
        for path in ('../victim', f'{LIB}/../../../../../victim', str(victims[0]), 'etc/victim',
                     'etc/motd.d/../victim'):
            manifest.write_text(f'{original}{checksum}  {path}\n')
            for action in ('install', 'uninstall'):
                with self.subTest(path=path, action=action):
                    self.refuse(action, f'{LIB}/manifest')
        for victim in victims:
            self.assertEqual(victim.read_text(), 'precious')


if __name__ == '__main__':
    unittest.main()
