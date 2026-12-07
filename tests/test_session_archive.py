import hashlib
import io
import shutil
import re
import stat
import shlex
import json
import random
import os
import contextlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader

SKILL = Path(__file__).resolve().parents[1] / 'skills/session-archive'
sys.path.insert(0, str(SKILL))
loader = SourceFileLoader('session_archive', str(SKILL / 'session-archive'))
spec = spec_from_loader(loader.name, loader)
archive = module_from_spec(spec)
loader.exec_module(archive)
ORIGINAL_GIT = archive.git
RESTORE_MODE, SAVE_MODE = archive.COPY_MODES['restore'], archive.COPY_MODES['save']
native = archive.native

UID = '11111111-2222-4333-8444-555555555555'
CHILD = '22222222-2222-4333-8444-555555555555'
OTHER = '77777777-2222-4333-8444-555555555555'
CHILD_WINDOW = '99999999-2222-4333-8444-555555555555'


class SessionArchiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.a = self.base / 'a'
        self.b = self.base / 'b'
        self.remote = self.base / 'remote.git'
        subprocess.run(['git', 'init', '--quiet', '--bare', self.remote], check=True)
        self.env = self.enter(patch.dict(os.environ, {'SESSION_ARCHIVE_REMOTE': str(self.remote)}))
        for key in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_SQLITE_HOME', 'CLAUDE_CODE_SESSION_ID',
                    'CODEX_THREAD_ID', 'ANTIGRAVITY_CONVERSATION_ID'):
            os.environ.pop(key, None)
        self.enter(patch.object(native, 'cli_version', return_value='fixture version'))
        self.enter(patch.object(archive, 'CAPTURE_WAITS', (0, 0)))
        self.at(self.a)

    def enter(self, manager):
        self.addCleanup(manager.stop)
        return manager.start()

    def at(self, path):
        path.mkdir(exist_ok=True)
        os.environ['HOME'] = os.environ['USERPROFILE'] = str(path)

    def command(self, *argv):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['session-archive', *argv]), contextlib.redirect_stdout(output):
            archive.main()
        return output.getvalue()

    def push_then_disconnect(self):
        git = archive.git
        def run(path, *args, **kwargs):
            result = git(path, *args, **kwargs)
            if args[0] == 'push':
                raise subprocess.CalledProcessError(128, ['git', 'push'])
            return result
        return patch.object(archive, 'git', side_effect=run)

    def missing_after_push(self, prior):
        # Records the objects of prior that the scratch repository still lacks after save's push.
        git = archive.git
        missing = []
        def run(path, *args, **kwargs):
            result = git(path, *args, **kwargs)
            if args[0] == 'push':
                listing = git(path, 'rev-list', '--objects', '--missing=print', '--no-object-names', prior)
                missing.extend(line[1:] for line in listing.decode().splitlines() if line.startswith('?'))
            return result
        return patch.object(archive, 'git', side_effect=run), missing

    def forget_receipts(self):
        # As when the archived revision came from another machine: this machine holds no receipt for it. Returns
        # the receipts, for restore_receipts.
        state = Path(os.environ['HOME']) / '.local/state/session-archive'
        receipts = {path: path.read_bytes() for path in state.rglob('*') if path.is_file() and 'copies' not in path.parts}
        for path in receipts:
            path.unlink()
        return receipts

    def restore_receipts(self, receipts):
        for path, data in receipts.items():
            path.write_bytes(data)

    def receipt_text(self, home):
        receipt, = (path for path in (home / '.local/state/session-archive').rglob(UID) if 'save-copies' not in path.parts)
        return receipt.read_text()

    def backups(self, home):
        root = home / '.claude/session-archive-backups'
        return sorted(root.iterdir()) if root.exists() else []

    def revision(self, spec):
        return subprocess.check_output(['git', '--git-dir', self.remote, 'rev-parse', spec], text=True).strip()

    def patch_recursive_json(self):
        real_loads = json.loads

        def recursive_loads(text):
            if (b'trigger_recursion' if isinstance(text, bytes) else 'trigger_recursion') in text:
                raise RecursionError('deeply nested')
            return real_loads(text)

        return patch.object(native.json, 'loads', side_effect=recursive_loads)

    def codex(self):
        folder = self.a / '.codex/sessions/2026/12/01'
        folder.mkdir(parents=True)
        path = folder / f'rollout-2026-12-01T12-34-56-{UID}.jsonl'
        path.write_text('\n'.join(json.dumps(row) for row in [
            {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/repo'}},
            {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}]) + '\n')
        return path

    def claude(self):
        root = self.a / '.claude/projects/-repo'
        root.mkdir(parents=True)
        path = root / (UID + '.jsonl')
        path.write_text(json.dumps({'sessionId': UID, 'type': 'assistant', 'cwd': '/repo', 'effort': 'high',
                                    'message': {'model': 'test-model'}}) + '\n')
        return path

    def test_claude_roundtrip_and_stale_save(self):
        transcript = self.claude()
        side = transcript.parent / UID / 'tool-results' / 'output'
        side.parent.mkdir(parents=True)
        side.write_bytes(bytes(range(256)))
        unrelated = transcript.with_name(CHILD + '.jsonl')
        unrelated.write_text('unrelated private data')
        (self.a / '.claude/.credentials.json').write_text('a private credential')
        with patch.object(archive, 'CHUNK', 64):
            self.command('save', UID)
            self.assertIn(UID + '\tclaude\t', self.command('list'))
            reachable = subprocess.check_output(['git', '--git-dir', self.remote, 'rev-list', '--objects', '--all'])
            contents = b''.join(subprocess.check_output(['git', '--git-dir', self.remote, 'cat-file', '-p', line.split()[0]])
                                for line in reachable.splitlines())
            self.assertNotIn(b'a private credential', contents)
            self.assertNotIn(b'unrelated private data', contents)
            self.assertIn(side.read_bytes()[:64], contents)
            first = archive.refs(str(self.remote))
            self.command('save', UID)
            self.assertEqual(archive.refs(str(self.remote)), first)
            self.at(self.b)
            output = self.command('restore', UID)
            self.assertIn(archive.shell_command(['claude', '--resume', UID, '--model', 'test-model',
                                                 '--effort', 'high'], os.name == 'nt'), output)
            self.command('restore', UID)
            self.assertEqual((self.b / side.relative_to(self.a)).read_bytes(), side.read_bytes())
            self.assertFalse((self.b / unrelated.relative_to(self.a)).exists())
            self.assertFalse((self.b / '.claude/.credentials.json').exists())
            local = self.b / transcript.relative_to(self.a)
            with local.open('a') as stream:
                stream.write('{}\n')
            self.command('save', UID)
            new_refs = archive.refs(str(self.remote))
            self.assertNotEqual(new_refs, first)
            self.at(self.a)
            # After a save from inside the session, the CLI appends the save's tool result and the next
            # reply, which the saved revision does not hold.
            with transcript.open('a') as stream:
                stream.write('{"tail": "a"}\n')
            previous = transcript.read_bytes()
            with self.assertRaisesRegex(native.ArchiveError, "did not save or restore.*Restore moves this machine's version of "
                                                             "the session to a backup"):
                self.command('save', UID)
            self.assertEqual(archive.refs(str(self.remote)), new_refs)
            output = self.command('restore', UID)
            self.assertEqual(transcript.read_bytes(), local.read_bytes())
            self.assertEqual(self.receipt_text(self.a), new_refs['claude', UID])
            backup, = self.backups(self.a)
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o700)
            self.assertIn(str(backup), output)
            self.assertEqual((backup / transcript.relative_to(self.a / '.claude')).read_bytes(), previous)
            self.assertEqual((backup / side.relative_to(self.a / '.claude')).read_bytes(), side.read_bytes())
            self.assertEqual(unrelated.read_text(), 'unrelated private data')
            self.assertEqual((self.a / '.claude/.credentials.json').read_text(), 'a private credential')
            with transcript.open('a') as stream:
                stream.write('{"turn": "a"}\n')
            self.command('save', UID)
            self.assertEqual(self.revision(f'refs/heads/sessions/claude/{UID}^'), new_refs['claude', UID])

    def test_restore_refuses_local_changes_after_revision(self):
        transcript = self.claude()
        self.command('save', UID)
        with transcript.open('a') as stream:
            stream.write('{"tail": "a"}\n')
        before = transcript.read_bytes()
        with self.assertRaisesRegex(native.ArchiveError, 'changed .* after revision.*CLAUDE_CONFIG_DIR'):
            self.command('restore', UID)
        self.assertEqual(transcript.read_bytes(), before)
        self.assertEqual(self.backups(self.a), [])

    def test_restore_moves_version_from_another_project(self):
        self.claude()
        self.command('save', UID)
        self.at(self.b)
        other = self.b / '.claude/projects/-other' / (UID + '.jsonl')
        other.parent.mkdir(parents=True)
        other.write_text('{"local": "b"}\n')
        self.command('restore', UID)
        self.assertEqual(list((self.b / '.claude/projects').glob('*/' + UID + '.jsonl')),
                         [self.b / '.claude/projects/-repo' / (UID + '.jsonl')])
        backup, = self.backups(self.b)
        self.assertEqual((backup / 'projects/-other' / (UID + '.jsonl')).read_text(), '{"local": "b"}\n')

    def test_failed_replace_returns_local_version(self):
        transcript = self.claude()
        archived = transcript.with_suffix('') / 'tool-results/output'
        archived.parent.mkdir(parents=True)
        archived.write_text('archived')
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        extra = self.b / archived.relative_to(self.a).with_name('extra')
        extra.parent.mkdir(parents=True)
        extra.write_text('local only')
        publish = archive.publish
        def fail_at_primary(path, source):
            if path.suffix == '.jsonl':
                raise OSError('interrupted restore')
            publish(path, source)
        with patch.object(archive, 'publish', side_effect=fail_at_primary):
            with self.assertRaisesRegex(native.ArchiveError, 'interrupted restore.*back in place'):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(extra.read_text(), 'local only')
        self.assertFalse(extra.with_name('output').exists())
        self.assertFalse((self.b / '.claude/session-archive-backups').exists())

    def test_failed_replace_keeps_earlier_backups(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "first"}\n')
        self.command('restore', UID)
        earlier, = self.backups(self.b)
        local.write_text('{"local": "second"}\n')
        receipts = self.b / '.local/state/session-archive'
        def fail_publish(path, source):
            raise OSError('interrupted restore')
        for receipt in receipts.rglob(UID):
            receipt.unlink()
        with patch.object(archive, 'publish', side_effect=fail_publish):
            with self.assertRaisesRegex(native.ArchiveError, 'back in place'):
                self.command('restore', UID)
        self.assertEqual(self.backups(self.b), [earlier])
        self.assertEqual((earlier / local.relative_to(self.b / '.claude')).read_text(), '{"local": "first"}\n')
        self.assertEqual(local.read_text(), '{"local": "second"}\n')

    def test_restore_refuses_to_replace_current_session(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': UID}):
            with self.assertRaisesRegex(native.ArchiveError, 'CLAUDE_CODE_SESSION_ID is .* outside that session'):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(self.backups(self.b), [])

    def test_restore_refuses_while_records_show_open_session(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        registry = self.b / '.claude/sessions'
        registry.mkdir()
        finished = subprocess.Popen([sys.executable, '-c', 'pass'])
        finished.wait()
        # Claude Code writes these pidDomain values on each system. On Linux the test fixes the machine ID,
        # because some systems have none.
        if native.pid_domain() is not None:
            self.assertRegex(native.pid_domain(), r'^linux:[0-9a-f]*:(pid:\[\d+\])?$')
            fixed = 'linux:0123abcd:' + native.pid_domain().split(':', 2)[2]
            self.enter(patch.object(native, 'pid_domain', return_value=fixed))
        domain = native.pid_domain() or ('linux:host' if os.name == 'nt' else 'linux')
        stale = registry / f'{finished.pid}.json'
        stale.write_text(json.dumps({'pid': finished.pid, 'sessionId': UID, 'pidDomain': domain}))
        (registry / 'other.json').write_text(json.dumps({'pid': os.getpid(), 'sessionId': CHILD, 'pidDomain': domain}))
        # Systems do not assign a PID this large in practice. Older records have no pidDomain.
        (registry / 'unused.json').write_text(json.dumps({'pid': 2**31 - 4, 'sessionId': UID}))
        running = {'pid': os.getpid(), 'sessionId': UID, 'pidDomain': domain}
        open_records = [registry / f'{os.getpid()}.json']
        proc_stat = Path('/proc/self/stat')
        if proc_stat.is_file():
            running['procStart'] = proc_stat.read_text().rsplit(')', 1)[1].split()[19]
            reused = dict(running, procStart=running['procStart'] + '0')
            (registry / 'reused.json').write_text(json.dumps(reused))
            # The PID of a finished process here can name a running process in another PID namespace.
            elsewhere = {'pid': finished.pid, 'sessionId': UID, 'pidDomain': running['pidDomain'] + '-elsewhere'}
            open_records.append(registry / 'elsewhere.json')
            open_records[-1].write_text(json.dumps(elsewhere))
            # A process that started before this system booted cannot be running.
            booted = native.boot_time() or 10**9
            self.enter(patch.object(native, 'boot_time', return_value=booted))
            before_boot = dict(elsewhere, startedAt=(booted - 60) * 1000)
            (registry / 'before-boot.json').write_text(json.dumps(before_boot))
            other_machine = dict(before_boot, pidDomain='linux:0000:pid:[1]')
            open_records.append(registry / 'other-machine.json')
            open_records[-1].write_text(json.dumps(other_machine))
        open_records[0].write_text(json.dumps(running))
        with self.assertRaises(native.ArchiveError) as raised:
            self.command('restore', UID)
        self.assertEqual({name for name in os.listdir(registry) if str(registry / name) in str(raised.exception)},
                         {path.name for path in open_records})
        self.assertIn(f'{open_records[0]} (process {os.getpid()} is running)', str(raised.exception))
        if proc_stat.is_file():
            self.assertIn(f'{registry / "elsewhere.json"} (process {finished.pid} belongs to another PID namespace',
                          str(raised.exception))
            self.assertIn('check from inside that container or sandbox', str(raised.exception))
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(self.backups(self.b), [])
        for path in open_records:
            path.unlink()
        self.command('restore', UID)
        self.assertEqual(local.read_bytes(), transcript.read_bytes())

    def test_partial_return_names_backup(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        tasks = self.b / '.claude/tasks' / UID / 'list.json'
        tasks.parent.mkdir(parents=True)
        tasks.write_text('[]')
        replace = os.replace
        def stick(source, target):
            if Path(target) == tasks.parent:
                raise PermissionError('in use')
            replace(source, target)
        def fail(path, source):
            raise OSError('interrupted restore')
        with patch.object(archive, 'publish', side_effect=fail), patch.object(archive.os, 'replace', side_effect=stick):
            with self.assertRaisesRegex(native.ArchiveError, 'still in') as raised:
                self.command('restore', UID)
        backup, = self.backups(self.b)
        self.assertIn(str(backup), str(raised.exception))
        self.assertEqual((backup / 'tasks' / UID / 'list.json').read_text(), '[]')
        self.assertEqual(local.read_text(), '{"local": "b"}\n')

    def test_interrupted_replace_returns_local_copy(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        tasks = self.b / '.claude/tasks' / UID / 'list.json'
        tasks.parent.mkdir(parents=True)
        tasks.write_text('[]')
        def interrupt(path, source):
            raise KeyboardInterrupt
        with patch.object(archive, 'publish', side_effect=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(tasks.read_text(), '[]')
        self.assertEqual(self.backups(self.b), [])
        replace = os.replace
        def stick(source, target):
            if Path(target) == tasks.parent:
                raise PermissionError('in use')
            replace(source, target)
        errors = io.StringIO()
        with patch.object(archive, 'publish', side_effect=interrupt), patch.object(archive.os, 'replace', side_effect=stick):
            with contextlib.redirect_stderr(errors), self.assertRaises(KeyboardInterrupt):
                self.command('restore', UID)
        backup, = self.backups(self.b)
        self.assertIn(str(backup), errors.getvalue())
        self.assertEqual((backup / 'tasks' / UID / 'list.json').read_text(), '[]')
        self.assertEqual(local.read_text(), '{"local": "b"}\n')

    def test_failed_replace_keeps_file_written_after_move(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        def write_then_fail(path, source):
            local.write_text('{"written": "during restore"}\n')
            raise OSError('interrupted restore')
        with patch.object(archive, 'publish', side_effect=write_then_fail):
            with self.assertRaisesRegex(native.ArchiveError, 'still in'):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"written": "during restore"}\n')
        backup, = self.backups(self.b)
        self.assertEqual((backup / local.relative_to(self.b / '.claude')).read_text(), '{"local": "b"}\n')

    def test_failed_replace_keeps_folder_written_after_move(self):
        transcript = self.claude()
        archived = transcript.with_suffix('') / 'tool-results/output'
        archived.parent.mkdir(parents=True)
        archived.write_text('archived')
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        old = local.with_suffix('') / 'tool-results/old'
        old.parent.mkdir(parents=True)
        old.write_text('old')
        local.write_text('{"local": "b"}\n')
        new = local.with_suffix('') / 'new'
        publish = archive.publish
        def write_then_fail(path, source):
            if path.suffix == '.jsonl':
                new.write_text('written during restore')
                raise OSError('interrupted restore')
            publish(path, source)
        with patch.object(archive, 'publish', side_effect=write_then_fail):
            with self.assertRaisesRegex(native.ArchiveError, 'still in'):
                self.command('restore', UID)
        self.assertEqual(new.read_text(), 'written during restore')
        backup, = self.backups(self.b)
        self.assertEqual((backup / old.relative_to(self.b / '.claude')).read_text(), 'old')

    def test_codex_restore_refuses_additional_artifacts(self):
        self.codex()
        self.command('save', UID)
        self.at(self.b)
        self.command('restore', UID)
        extra = self.b / '.codex/generated_images' / UID / 'local.png'
        extra.parent.mkdir(parents=True)
        extra.write_bytes(b'local only')
        with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision .* Save it instead'):
            self.command('restore', UID)
        self.forget_receipts()
        with self.assertRaisesRegex(native.ArchiveError, 'additional.*fresh profile.*CODEX_HOME.*--as-copy'):
            self.command('restore', UID)
        self.assertEqual(extra.read_bytes(), b'local only')
        self.assertFalse((self.b / '.codex/session-archive-backups').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows junctions')
    def test_restore_refuses_junction_in_side_folder(self):
        import _winapi
        self.claude()
        self.command('save', UID)
        self.at(self.b)
        outside = self.b / 'outside'
        outside.mkdir()
        tasks = self.b / '.claude/tasks' / UID
        tasks.mkdir(parents=True)
        _winapi.CreateJunction(str(outside), str(tasks / 'link'))
        with self.assertRaisesRegex(native.ArchiveError, 'Refusing'):
            self.command('restore', UID)
        self.assertEqual(self.backups(self.b), [])

    def test_continues_compares_every_chunk(self):
        import random
        rng = random.Random(7)
        local, archived = self.a / 'local', self.a / 'archived'
        sizes = [0, 1, 3, 4, 5, 8, 9, 12]
        with patch.object(archive, 'CHUNK', 4):
            for _ in range(300):
                prefix = bytes(rng.randrange(2) for _ in range(rng.choice(sizes)))
                longer = bytearray(prefix + bytes(rng.randrange(2) for _ in range(rng.choice(sizes))))
                if longer and rng.random() < 0.3:
                    longer[rng.randrange(len(longer))] ^= 1
                archived.write_bytes(prefix)
                local.write_bytes(bytes(longer))
                expected = 0 < len(prefix) < len(longer) and bytes(longer).startswith(prefix)
                self.assertEqual(archive.continues(local, archived), expected, (bytes(longer), prefix))

    @unittest.skipUnless(os.name == 'nt', 'Windows process query')
    def test_process_running_counts_access_denied(self):
        import ctypes
        with patch.object(ctypes, 'get_last_error', return_value=5):
            self.assertTrue(native.process_running(2**31 - 4, None))
        with patch.object(ctypes, 'get_last_error', return_value=87):
            self.assertFalse(native.process_running(2**31 - 4, None))

    def test_restore_backs_up_older_version(self):
        transcript = self.claude()
        self.command('save', UID)
        older = transcript.read_bytes()
        self.at(self.b)
        self.command('restore', UID)
        local = self.b / transcript.relative_to(self.a)
        with local.open('a') as stream:
            stream.write('{"turn": "b"}\n')
        self.command('save', UID)
        self.at(self.a)
        self.command('restore', UID)
        self.assertEqual(transcript.read_bytes(), local.read_bytes())
        backup, = self.backups(self.a)
        self.assertEqual((backup / transcript.relative_to(self.a / '.claude')).read_bytes(), older)

    def test_restore_refuses_two_local_transcripts(self):
        transcript = self.claude()
        self.command('save', UID)
        with transcript.open('a') as stream:
            stream.write('{"turn": "newer"}\n')
        other = self.a / '.claude/projects/-other' / (UID + '.jsonl')
        other.parent.mkdir(parents=True)
        other.write_bytes(transcript.read_bytes())
        for receipt in (self.a / '.local/state/session-archive').rglob(UID):
            receipt.unlink()
        with self.assertRaisesRegex(native.ArchiveError, 'more than one transcript.*fresh profile.*CLAUDE_CONFIG_DIR'):
            self.command('restore', UID)
        self.assertEqual(self.backups(self.a), [])

    def test_save_reports_receipt_failure_after_push(self):
        self.claude()
        write_receipt = archive.write_receipt
        def fail_final_write(path, revisions):
            if len(revisions) == 1 and archive.refs(str(self.remote)):
                raise OSError('disk full')
            write_receipt(path, revisions)
        with patch.object(archive, 'write_receipt', side_effect=fail_final_write):
            with self.assertRaisesRegex(native.ArchiveError, 'Saved claude .* could not record this revision'):
                self.command('save', UID)
        self.assertIn(('claude', UID), archive.refs(str(self.remote)))

    def test_missing_cli_is_not_reported_as_change(self):
        self.claude()
        with patch.object(native, 'cli_version', side_effect=FileNotFoundError(2, 'No such file', 'claude')), \
                patch.object(archive, 'snapshot', wraps=archive.snapshot) as snapshot:
            with self.assertRaises(FileNotFoundError):
                self.command('save', UID)
        self.assertEqual(snapshot.call_count, 0)

    @unittest.skipUnless(Path('/proc/stat').is_file(), 'Linux boot time')
    def test_empty_machine_id_is_not_this_machine(self):
        registry = self.a / '.claude/sessions'
        registry.mkdir(parents=True)
        record = registry / 'other-host.json'
        started = (native.boot_time() - 60) * 1000
        record.write_text(json.dumps({'pid': 2**31 - 4, 'sessionId': UID, 'pidDomain': 'linux::pid:[1]',
                                      'startedAt': started}))
        with patch.object(native, 'pid_domain', return_value='linux::pid:[2]'):
            self.assertEqual([path for path, *_ in native.claude_open_records(self.a / '.claude', UID)], [record])
        with patch.object(native, 'pid_domain', return_value='linux:abc:pid:[2]'):
            record.write_text(json.dumps({'pid': 2**31 - 4, 'sessionId': UID, 'pidDomain': 'linux:abc:pid:[1]',
                                          'startedAt': started}))
            self.assertEqual(native.claude_open_records(self.a / '.claude', UID), [])

    def test_open_record_message_without_namespace_advice(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        registry = self.b / '.claude/sessions'
        registry.mkdir()
        (registry / f'{os.getpid()}.json').write_text(json.dumps({'pid': os.getpid(), 'sessionId': UID}))
        with self.assertRaisesRegex(native.ArchiveError, 'is running') as raised:
            self.command('restore', UID)
        self.assertNotIn('container or sandbox', str(raised.exception))

    def test_restore_from_another_session(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': ' ' + UID.upper() + ' '}):
            with self.assertRaisesRegex(native.ArchiveError, 'outside that session'):
                self.command('restore', UID)
        with patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': CHILD}):
            self.command('restore', UID)
        self.assertEqual(local.read_bytes(), transcript.read_bytes())
        self.assertEqual(len(self.backups(self.b)), 1)

    def test_restore_replaces_side_folders_after_transcript_is_gone(self):
        transcript = self.claude()
        self.command('save', UID)
        transcript.unlink()
        tasks = self.a / '.claude/tasks' / UID / 'list.json'
        tasks.parent.mkdir(parents=True)
        tasks.write_text('[]')
        self.command('restore', UID)
        self.assertTrue(transcript.is_file())
        self.assertFalse(tasks.exists())
        backup, = self.backups(self.a)
        self.assertEqual((backup / 'tasks' / UID / 'list.json').read_text(), '[]')

    def test_save_reports_receipt_failure_before_push(self):
        self.claude()
        with patch.object(archive, 'write_receipt', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(native.ArchiveError, 'could not record revision .*did not change the archive'):
                self.command('save', UID)
        self.assertEqual(archive.refs(str(self.remote)), {})

    def test_save_retries_when_codex_history_prefix_changes(self):
        root = self.a / '.codex/sessions/2026/12/01'
        root.mkdir(parents=True)
        def record(ordinal, kind, **payload):
            return (json.dumps({'ordinal': ordinal, 'type': kind, 'payload': payload}) + '\n').encode()
        def history(uid):
            return root / f'rollout-2026-12-01T12-34-56-{uid}.jsonl'
        prefix = record(0, 'session_meta', id=CHILD) + record(1, 'turn_context', model='old', effort='high')
        history(CHILD).write_bytes(prefix)
        base = dict(thread_id=CHILD, end_byte_offset=len(prefix), end_ordinal_exclusive=2)
        history(UID).write_bytes(record(2, 'session_meta', id=UID, history_base=base)
                                 + record(3, 'turn_context', model='new', effort='high'))
        encode_file = archive.encode_file
        writes = []
        def replace_prefix_during_first_capture(repo, stream, objects):
            pieces = encode_file(repo, stream, objects)
            if not writes:
                replacement = history(CHILD).with_name('replacement')
                replacement.write_bytes(prefix.replace(b'"old"', b'"olx"'))
                os.replace(replacement, history(CHILD))
                writes.append(True)
            return pieces
        with patch.object(archive, 'encode_file', side_effect=replace_prefix_during_first_capture):
            self.command('save', UID)
        self.at(self.b)
        self.command('restore', UID)
        self.assertIn(b'"olx"', (self.b / history(UID).relative_to(self.a)).read_bytes())

    def test_record_edge_cases(self):
        registry = self.a / '.claude/sessions'
        registry.mkdir(parents=True)
        record = registry / 'edge.json'
        record.write_text(' ' * (native.RECORD_LIMIT - 2) + '{}')
        self.assertEqual(native.read_record(record), {})
        try:
            (registry / 'link.json').symlink_to(record)
        except OSError:
            pass
        else:
            self.assertIs(native.read_record(registry / 'link.json'), native.UNREADABLE)
        stale = {'pid': 2**31 - 4, 'sessionId': UID, 'procStart': 7, 'startedAt': True, 'pidDomain': 'linux:abc:pid:[1]'}
        record.write_text(json.dumps(stale))
        with patch.object(native, 'pid_domain', return_value='linux:abc:pid:[2]'), \
                patch.object(native, 'boot_time', return_value=10**10):
            self.assertEqual([path for path, *_ in native.claude_open_records(self.a / '.claude', UID)], [record])

    def test_save_fetches_only_the_prior_tree(self):
        transcript = self.claude()
        side = transcript.with_suffix('') / 'tool-results/output'
        side.parent.mkdir(parents=True)
        side.write_bytes(b'only in the first revision')
        self.command('save', UID)
        ref = f'refs/heads/sessions/claude/{UID}'
        prior = self.revision(ref)
        prior_manifest = self.revision(f'{ref}:manifest.json')
        prior_side = self.revision(f"{ref}:{hashlib.sha256(b'only in the first revision').hexdigest()}")
        side.write_bytes(b'only in the second revision')
        with transcript.open('a') as stream:
            stream.write('{"turn": 2}\n')
        recording, missing = self.missing_after_push(prior)
        with recording:
            self.command('save', UID)
        self.assertEqual(self.revision(f'{ref}^'), prior)
        self.assertIn(prior_side, missing)
        self.assertIn(prior_manifest, missing)
        subprocess.run(['git', '--git-dir', self.remote, 'fsck', '--no-dangling'], check=True, capture_output=True)

    def test_only_a_local_archive_overrides_upload_pack(self):
        repo = self.base / 'scratch.git'
        archive.git_init(repo)
        run = archive.run
        def private_repo(args, **kwargs):
            return b'PRIVATE\n' if args[0] == 'gh' else run(args, **kwargs)
        with patch.dict(os.environ, {'SESSION_ARCHIVE_REMOTE': 'git@github.com:someone/archive.git'}), \
                patch.object(archive, 'run', side_effect=private_repo):
            archive.archive_remote(repo)
        result = subprocess.run(['git', '--git-dir', repo, 'config', '--get', 'remote.archive.uploadpack'],
                                capture_output=True)
        self.assertEqual(result.returncode, 1)
        local = self.base / 'local-scratch.git'
        archive.git_init(local)
        archive.archive_remote(local)
        self.assertIn(b'uploadpack.allowFilter=true',
                      subprocess.check_output(['git', '--git-dir', local, 'config', '--get', 'remote.archive.uploadpack']))

    def codex_family(self, suffix=''):
        folder = self.a / '.codex/sessions/2026/12/01'
        folder.mkdir(parents=True)
        # Each window ID except the first appears in only one field, as after a trimmed or forked history.
        windows = ['33333333-2222-4333-8444-55555555555' + str(i) for i in range(5)]
        image = str(self.a / '.codex/generated_images' / UID / 'cat.png')
        child_image = str(self.a / '.codex/generated_images' / CHILD / 'dog.png')
        windows_image = f'C:\\Users\\me\\.codex\\generated_images\\{UID}\\cat.png'
        parent = [
            {'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID, 'cwd': '/repo', 'source': 'vscode',
                                                 'context_window': {'window_id': windows[0]}}},
            {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}},
            {'type': 'event_msg', 'payload': {'type': 'item_completed', 'thread_id': UID,
                                              'item': {'agent_thread_id': CHILD, 'saved_path': image,
                                                       'windows_path': windows_image,
                                                       'window_path': f'/x/generated_images/{windows[0]}/y',
                                                       'folder': str(self.a / '.codex/generated_images' / UID)}}},
            {'type': 'compacted', 'payload': {'window_id': windows[1], 'first_window_id': windows[0],
                                              'previous_window_id': windows[0], UID: 'a key that names the thread'}},
            {'type': 'compacted', 'payload': {'window_id': windows[2], 'first_window_id': windows[3],
                                              'previous_window_id': windows[4]}},
            {'type': 'response_item', 'payload': {'output': {'window_id': OTHER, 'value': '1'}}},
            {'type': 'response_item', 'payload': {'text': f'resume with codex resume {UID} or "{UID}"'}},
        ]
        child = [
            {'type': 'session_meta', 'payload': {'id': CHILD, 'session_id': UID, 'parent_thread_id': UID,
                                                 'source': {'subagent': {'thread_spawn': {'parent_thread_id': UID}}},
                                                 'context_window': {'window_id': CHILD_WINDOW},
                                                 'multi_agent_version': 'v2'}},
            {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}},
            {'type': 'event_msg', 'payload': {'item': {'saved_path': child_image}}},
        ]
        for uid, rows, extra in ((UID, parent, suffix), (CHILD, child, '')):
            (folder / f'rollout-2026-12-01T12-34-56-{uid}{extra}.jsonl').write_text(
                ''.join(json.dumps(row) + '\n' for row in rows))
        (self.a / '.codex/generated_images' / UID).mkdir(parents=True)
        (self.a / '.codex/generated_images' / UID / 'cat.png').write_bytes(b'png')
        (self.a / '.codex/generated_images' / CHILD).mkdir(parents=True)
        (self.a / '.codex/generated_images' / CHILD / 'dog.png').write_bytes(b'dog')
        with contextlib.closing(sqlite3.connect(self.a / '.codex/state_5.sqlite')) as db, db:
            db.execute('create table thread_spawn_edges(parent_thread_id text,child_thread_id text)')
            db.execute('insert into thread_spawn_edges values (?,?)', (UID, CHILD))
        with contextlib.closing(sqlite3.connect(self.a / '.codex/goals_1.sqlite')) as db, db:
            db.execute('create table thread_goals(thread_id text primary key, tokens_used integer)')
            db.execute('insert into thread_goals values (?,?)', (UID, 7))
            db.execute('create table thread_goal_continuation_deferrals(thread_id text primary key, reason text)')
            db.execute('insert into thread_goal_continuation_deferrals values (?,?)', (CHILD, 'waiting'))
        return folder, windows

    def codex_rollout(self, uid, header, records=()):
        folder = self.a / '.codex/sessions/2026/12/02'
        folder.mkdir(parents=True, exist_ok=True)
        rows = [{'type': 'session_meta', 'payload': {'id': uid, **header}},
                {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}, *records]
        (folder / f'rollout-2026-12-02T12-34-56-{uid}.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))

    def copy_id(self, output):
        return re.search(r'as a new session ([0-9a-f-]{36})', output)[1]

    def diverged_codex(self):
        # This machine (B) changed the session after restoring it, and A saved a later revision.
        folder, _ = self.codex_family()
        self.command('save', UID)
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', UID)
        local, = (self.b / '.codex').rglob(f'rollout-*{UID}.jsonl')
        with local.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'work on b'}}) + '\n')
        self.at(self.a)
        remote, = folder.glob(f'rollout-*{UID}.jsonl')
        with remote.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'work on a'}}) + '\n')
        self.command('save', UID)
        self.at(self.b)
        return local

    def test_save_as_copy_keeps_this_machines_work_after_divergence(self):
        local = self.diverged_codex()
        with self.assertRaisesRegex(native.ArchiveError, f'run save {UID} --as-copy'):
            self.command('save', UID)
        refs = archive.refs(str(self.remote))
        before = {path: path.read_bytes() for path in (self.b / '.codex').rglob('*') if path.is_file()
                  and 'sqlite' not in path.name}
        receipt = self.receipt_text(self.b)
        # save --as-copy usually runs inside the session that it copies.
        os.environ['CODEX_THREAD_ID'] = UID
        output = self.command('save', UID, '--as-copy')
        new_id = self.copy_id(output)
        self.assertIn(f"Copied this machine's version of codex {UID} as a new session {new_id}.", output)
        self.assertIn(f'Saved codex {new_id} at ', output)
        self.assertIn(f"Later work in {UID} is not in the copy. Stop work in {UID}. Continue this machine's work in "
                      f"{new_id} with the command below.", output)
        self.assertIn('This history ends with the command that made this copy. That command finished. Do not run it '
                      'again.', output.splitlines()[-1])
        self.assertIn(f'This session is a copy of Codex session {UID}.', output.splitlines()[-1])
        # The output ends with the copy's resume command.
        last = output.splitlines()[-1]
        self.assertTrue(last.startswith(("codex 'resume'", "& 'codex' 'resume'")), last)
        self.assertIn(new_id, last)
        self.assertLess(output.index('Saved codex'), output.index(f'Later work in {UID}'))
        self.assertEqual(output.count('Start the copy the first time'), 1)
        self.assertIn('looks like the original. Tell the two apart by their IDs.', output)
        self.assertLess(output.index('Saved codex'), output.index('Start the copy the first time'))
        # The original's archive entry, receipt and local files do not change.
        after = archive.refs(str(self.remote))
        self.assertEqual(after[('codex', UID)], refs[('codex', UID)])
        self.assertEqual(self.receipt_text(self.b), receipt)
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertIn(('codex', new_id), after)
        manifest = self.archived_manifest(new_id)
        self.assertEqual(manifest['copied_from'], sorted([UID, CHILD]))
        copy, = (self.b / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        self.assertIn('work on b', copy.read_text())
        self.assertNotIn('work on a', copy.read_text())
        self.assertNotIn(UID + '"', copy.read_text().split('\n')[0])
        self.assertIn('Already saved', self.command('save', new_id))
        with local.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'more on b'}}) + '\n')
        # Later, the refusal names the copy and says that later work in the original is not in it.
        with self.assertRaisesRegex(native.ArchiveError, f'This machine already copied its version of {UID} with save '
                                    f'--as-copy to {new_id}. Work in {UID} after the last copy, {new_id}, is not in '
                                    f'any copy. If this machine has such work, tell Sean, then run save {UID} '
                                    '--as-copy'):
            self.command('save', UID)

    def test_save_as_copy_without_divergence_and_with_settings(self):
        self.codex_family()
        output = self.command('save', UID, '--as-copy', '--model', 'other-model', '--effort', 'low')
        new_id = self.copy_id(output)
        manifest = self.archived_manifest(new_id)
        self.assertEqual((manifest['model'], manifest['effort']), ('other-model', 'low'))
        self.assertNotIn(('codex', UID), archive.refs(str(self.remote)))

    def test_save_as_copy_refuses_other_clis(self):
        self.claude()
        with self.assertRaisesRegex(native.ArchiveError, '--as-copy supports only Codex sessions'):
            self.command('save', UID, '--as-copy')
        self.assertEqual(archive.refs(str(self.remote)), {})

    def test_save_as_copy_of_sub_agent_names_save_of_its_main_session(self):
        self.codex_family()
        with self.assertRaisesRegex(native.ArchiveError, f'{CHILD} is a sub-agent of the Codex session {UID}.*'
                                    f'If {UID} is on this machine, run save {UID} --as-copy') as raised:
            self.command('save', CHILD, '--as-copy')
        self.assertNotIn('restore', str(raised.exception).lower())
        self.assertEqual(archive.refs(str(self.remote)), {})

    def test_save_as_copy_inside_a_copy_refuses_the_original(self):
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        os.environ['CODEX_THREAD_ID'] = new_id
        with self.assertRaisesRegex(native.ArchiveError, f'comes from a copy of a session that includes {UID}'):
            self.command('save', UID, '--as-copy')

    def failing_push(self, error):
        def git(repo, *args, **kwargs):
            if args[:1] == ('push',):
                raise error
            return ORIGINAL_GIT(repo, *args, **kwargs)
        return patch.object(archive, 'git', side_effect=git)

    def command_output(self, *argv):
        # Like command, but also returns what the failed command printed before it raised.
        output = io.StringIO()
        with patch.object(sys, 'argv', ['session-archive', *argv]), contextlib.redirect_stdout(output):
            try:
                archive.main()
            except native.ArchiveError as exc:
                return output.getvalue(), exc
        self.fail('the command did not fail')

    def test_save_as_copy_reports_installed_copy_when_its_save_fails(self):
        self.codex_family()
        receipts = archive.write_receipt
        def fail_after_push(path, revisions):
            # The copy's second receipt write comes after its push.
            if path.name != UID and len(revisions) == 1 and path.exists():
                raise OSError('disk full')
            return receipts(path, revisions)
        with patch.object(archive, 'write_receipt', side_effect=fail_after_push):
            output, error = self.command_output('save', UID, '--as-copy')
        self.assertRegex(str(error), 'could not record this revision on this machine: disk full. The copy .* is '
                         'installed. Run save .* before you continue.')
        new_id = re.search(r'Run save ([0-9a-f-]{36})', str(error))[1]
        # The advice still comes, and the copy's first message names the original.
        self.assertIn('Start the copy the first time', output)
        self.assertIn(new_id, output.splitlines()[-1])
        self.assertIn(f'This session is a copy of Codex session {UID}.', output.splitlines()[-1])
        self.assertTrue(list((self.a / '.codex').rglob(f'rollout-*{new_id}.jsonl')))
        self.assertIn('Already saved', self.command('save', new_id))
        with self.failing_push(native.ArchiveError('push rejected')):
            output, error = self.command_output('save', UID, '--as-copy')
        self.assertRegex(str(error), 'push rejected. The copy .* is installed. Run save')
        unsaved = re.search(r'Run save ([0-9a-f-]{36})', str(error))[1]
        # A retry does not make another copy while the last one has no archive entry.
        with self.assertRaisesRegex(native.ArchiveError, f'This machine already copied its version of {UID} with save '
                                    f'--as-copy to {unsaved}, which has no archive entry. Run save {unsaved} before you '
                                    'make another copy.'):
            self.command('save', UID, '--as-copy')
        self.command('save', unsaved)
        # git can fail a push with CalledProcessError, not only with ArchiveError.
        with self.failing_push(subprocess.CalledProcessError(1, ['git', 'push'])):
            with self.assertRaisesRegex(native.ArchiveError, 'The copy .* is installed. Run save'):
                self.command('save', UID, '--as-copy')

    def test_interrupted_save_of_copy_says_the_copy_is_installed(self):
        self.codex_family()
        output = io.StringIO()
        with self.failing_push(KeyboardInterrupt()), self.assertRaises(KeyboardInterrupt), \
                patch.object(sys, 'argv', ['session-archive', 'save', UID, '--as-copy']), \
                contextlib.redirect_stdout(output):
            archive.main()
        # The note comes last, after the advice.
        self.assertRegex(output.getvalue().splitlines()[-1], 'The copy [0-9a-f-]{36} is installed. Run save')

    def test_save_as_copy_refusals_never_say_restore(self):
        cases = (({'id': UID, 'session_id': UID, 'forked_from_id': OTHER, 'attached_thread': True}, (),
                  'is a side chat'),
                 ({'id': UID, 'session_id': UID}, [{'type': 'response_item', 'payload': {
                     'type': 'function_call', 'name': 'send_input', 'namespace': 'multi_agent_v1',
                     'arguments': '{}'}}], 'The session .* has sub-agents or tool calls'))
        for header, records, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(native.ArchiveError, message) as raised:
                    self.copy_one(header, records, mode=SAVE_MODE)
                self.assertNotIn('estore', str(raised.exception))
                self.assertNotIn('fresh profile', str(raised.exception))
                self.assertNotIn('archive', str(raised.exception))
                self.assertIn("Without --as-copy, only plain save can save this machine's version", str(raised.exception))
                self.assertEqual(str(raised.exception), str(raised.exception).rstrip())

    def test_removed_unsaved_copy_does_not_block_another(self):
        self.codex_family()
        with self.failing_push(native.ArchiveError('push rejected')):
            _, error = self.command_output('save', UID, '--as-copy')
        unsaved = re.search(r'Run save ([0-9a-f-]{36})', str(error))[1]
        for path in list((self.a / '.codex').rglob(f'rollout-*{unsaved}.jsonl')):
            path.unlink()
        self.assertIn(('codex', self.copy_id(self.command('save', UID, '--as-copy'))), archive.refs(str(self.remote)))

    def test_failed_record_write_still_reports_the_installed_copy(self):
        self.codex_family()
        with patch.object(archive, 'record_save_copy', side_effect=OSError('disk full')):
            output, error = self.command_output('save', UID, '--as-copy', '--model', 'other-model')
        self.assertRegex(str(error), 'disk full. The copy [0-9a-f-]{36} is installed. Run save [0-9a-f-]{36} --model '
                         'other-model before you continue.')
        self.assertIn('Start the copy the first time', output)
        self.assertTrue(output.splitlines()[-1].startswith(("codex 'resume'", "& 'codex' 'resume'")))

    def test_hint_points_to_an_unsaved_copy(self):
        self.diverged_codex()
        with self.failing_push(native.ArchiveError('push rejected')):
            _, error = self.command_output('save', UID, '--as-copy')
        unsaved = re.search(r'Run save ([0-9a-f-]{36})', str(error))[1]
        with self.assertRaisesRegex(native.ArchiveError, f'already copied its version of {UID} with save --as-copy to '
                                    f'{unsaved}, which has no archive entry. Run save {unsaved} before') as raised:
            self.command('save', UID)
        self.assertNotIn('tell Sean', str(raised.exception))

    def test_retry_refusal_names_every_unsaved_copy(self):
        self.codex_family()
        unsaved = []
        for _ in range(2):
            with self.failing_push(native.ArchiveError('push rejected')):
                _, error = self.command_output('save', UID, '--as-copy')
            unsaved.append(re.search(r'Run save ([0-9a-f-]{36})', str(error))[1])
            # Hide the first copy from the record, so that the second run can make another one.
            archive.save_copy_record(UID).write_text('')
        archive.save_copy_record(UID).write_text('\n'.join(unsaved))
        with self.assertRaisesRegex(native.ArchiveError, f'to {unsaved[0]}, {unsaved[1]}, which have no archive '
                                    f'entry. Run save {unsaved[0]} and save {unsaved[1]} before'):
            self.command('save', UID, '--as-copy')

    def test_damaged_record_line_keeps_the_other_lines(self):
        self.codex_family()
        with self.failing_push(native.ArchiveError('push rejected')):
            _, error = self.command_output('save', UID, '--as-copy')
        unsaved = re.search(r'Run save ([0-9a-f-]{36})', str(error))[1]
        record = archive.save_copy_record(UID)
        record.write_bytes(b'*\n\xc3\xa9garbage\n' + record.read_bytes())
        with self.assertRaisesRegex(native.ArchiveError, f'Run save {unsaved} before'):
            self.command('save', UID, '--as-copy')
        record.write_bytes(b'*\n')
        self.assertIn('Saved codex', self.command('save', UID, '--as-copy'))
        self.assertEqual(len(archive.listed_save_copies(UID)), 1)

    def test_hint_names_every_saved_copy(self):
        local = self.diverged_codex()
        first = self.copy_id(self.command('save', UID, '--as-copy'))
        with local.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'later'}}) + '\n')
        second = self.copy_id(self.command('save', UID, '--as-copy'))
        with self.assertRaisesRegex(native.ArchiveError, f'with save --as-copy to {first}, {second}. Work in {UID} '
                                    f'after the last copy, {second}, is not in any copy.'):
            self.command('save', UID)

    def test_save_as_copy_refuses_antigravity(self):
        root = self.a / '.gemini/antigravity-cli'
        (root / 'conversations').mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(root / f'conversations/{UID}.db')) as db, db:
            db.execute('create table steps(marker text)')
        with self.assertRaisesRegex(native.ArchiveError, '--as-copy supports only Codex sessions'):
            self.command('save', UID, '--as-copy')

    def test_restore_copy_does_not_count_as_this_machines_copy(self):
        # restore --as-copy holds the archived revision, so it neither blocks save --as-copy nor appears in the hint.
        local = self.diverged_codex()
        restored = self.copy_id(self.command('restore', UID, '--as-copy'))
        with self.assertRaises(native.ArchiveError) as raised:
            self.command('save', UID)
        self.assertNotIn(restored, str(raised.exception))
        self.assertIn(f'tell Sean, then run save {UID} --as-copy', str(raised.exception))
        new_id = self.copy_id(self.command('save', UID, '--as-copy'))
        copy, = (self.b / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        self.assertIn('work on b', copy.read_text())
        self.assertTrue(local.exists())

    def test_first_message_mentions_the_command_only_when_run_inside_the_session(self):
        self.codex_family()
        sentence = 'This history ends with the command that made this copy.'
        # A sub-agent's call ends the sub-agent's history, not the main copy's.
        for current, expected in ((None, False), (CHILD, False), (UID, True)):
            with self.subTest(current=current):
                os.environ.pop('CODEX_THREAD_ID', None)
                if current:
                    os.environ['CODEX_THREAD_ID'] = current
                self.assertEqual(sentence in self.command('save', UID, '--as-copy').splitlines()[-1], expected)

    def test_save_as_copy_settings_reach_the_resume_command(self):
        self.codex_family()
        output = self.command('save', UID, '--as-copy', '--model', 'other-model', '--effort', 'low')
        self.assertIn('other-model', output.splitlines()[-1])

    def test_save_mode_refusals_with_mode_text(self):
        child = self.base / 'child-rollout'
        child.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': CHILD, 'session_id': UID, 'parent_thread_id': OTHER, 'multi_agent_version': 'v2'}}) + '\n')
        root = self.base / 'root-rollout'
        root.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}) + '\n')
        manifest = {'id': UID, 'members': [UID, CHILD], 'rows': {}, 'files': {}}
        staged = {f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{UID}.jsonl': root,
                  f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{CHILD}.jsonl': child}
        header = json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID,
                                                                 'context_window': {'window_id': CHILD_WINDOW}}})
        escaped = '{"type":"event_msg","payload":{"window":"\\u0039' + CHILD_WINDOW[1:] + '"}}'
        cases = {
            'outside': (lambda: archive.codex_copy(manifest, staged, Path(tempfile.mkdtemp(dir=self.base)), SAVE_MODE),
                        f'session {UID} has the sub-agent {CHILD}, whose header names a parent that is not part of'),
            'old ids': (lambda: self.copy_one(staged=(header + '\n' + escaped + '\n').encode(), mode=SAVE_MODE),
                        'cannot copy the rollout .*form that --as-copy cannot replace. Without --as-copy, only plain save can save '
                        "this machine's version"),
            'header': (lambda: self.copy_one({'id': CHILD, 'session_id': CHILD}, mode=SAVE_MODE),
                       'cannot copy the rollout .*Its header has the ID'),
        }
        for name, (call, message) in cases.items():
            with self.subTest(name):
                with self.assertRaisesRegex(native.ArchiveError, message) as raised:
                    call()
                text = str(raised.exception)
                self.assertNotIn('estore', text)
                self.assertNotIn('fresh profile', text)
                self.assertNotIn('archive', text)
                self.assertEqual(text, text.rstrip())

    def test_save_as_copy_that_fails_to_install_pushes_nothing(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        refs = archive.refs(str(self.remote))
        receipt = self.receipt_text(self.a)
        before = sorted(path.name for path in folder.iterdir())
        with patch.object(archive, 'publish', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.command('save', UID, '--as-copy')
        self.assertEqual(archive.refs(str(self.remote)), refs)
        self.assertEqual(self.receipt_text(self.a), receipt)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), before)
        self.assertEqual(list(archive.copy_markers('codex').glob('*.copy-of')), [])
        with patch.object(archive, 'write_copy_markers', side_effect=OSError('read-only')):
            with self.assertRaisesRegex(native.ArchiveError, 'Save could not record on this machine .*Save did not '
                                        'install anything') as raised:
                self.command('save', UID, '--as-copy')
        self.assertNotIn('Restore', str(raised.exception))
        self.assertEqual(archive.refs(str(self.remote)), refs)

    def test_save_as_copy_install_conflict_does_not_say_restore(self):
        self.codex_family()
        with patch.object(native, 'install_rows', side_effect=native.LocalConflict('Conflicting local row.')):
            with self.assertRaisesRegex(native.ArchiveError, 'Conflicting local row. The copy.s new IDs conflict with '
                                        f'this profile. Run save {UID} --as-copy again.') as raised:
                self.command('save', UID, '--as-copy')
        self.assertNotIn('Restore', str(raised.exception))

    def test_save_as_copy_of_a_copy_keeps_its_originals(self):
        new_id, _ = self.saved_copy()
        second = self.copy_id(self.command('save', new_id, '--as-copy'))
        manifest = self.archived_manifest(second)
        self.assertTrue({UID, CHILD, new_id} <= set(manifest['copied_from']))
        self.assertTrue({UID, CHILD, new_id} <= set(archive.copy_marker('codex', second).read_text().split()[1:]))

    @unittest.skipUnless(shutil.which('zstd'), 'zstd unavailable')
    def test_save_as_copy_of_compressed_rollout(self):
        folder, _ = self.codex_family()
        rollout, = folder.glob(f'rollout-*{UID}.jsonl')
        subprocess.run(['zstd', '-q', '--rm', str(rollout)], check=True)
        new_id = self.copy_id(self.command('save', UID, '--as-copy'))
        copy, = (self.a / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        self.assertIn(new_id, copy.read_text().split('\n')[0])

    def test_save_as_copy_of_fork_with_history_base(self):
        folder = self.a / '.codex/sessions/2026/12/03'
        folder.mkdir(parents=True)
        prefix_id, fork = '55555555-2222-4333-8444-555555555555', '44444444-2222-4333-8444-555555555555'
        def record(ordinal, kind, **payload):
            return (json.dumps({'ordinal': ordinal, 'type': kind, 'payload': payload}) + '\n').encode()
        prefix = record(0, 'session_meta', id=prefix_id) + record(1, 'turn_context', model='m', effort='high')
        (folder / f'rollout-2026-12-03T12-34-56-{prefix_id}.jsonl').write_bytes(prefix)
        base = dict(thread_id=prefix_id, end_byte_offset=len(prefix), end_ordinal_exclusive=2)
        (folder / f'rollout-2026-12-03T12-34-57-{fork}.jsonl').write_bytes(
            record(2, 'session_meta', id=fork, session_id=fork, history_base=base)
            + record(3, 'turn_context', model='m', effort='high') + record(4, 'response_item', text='fork work'))
        new_id = self.copy_id(self.command('save', fork, '--as-copy'))
        copy, = (self.a / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        self.assertIn('fork work', copy.read_text())
        self.assertNotIn('history_base', copy.read_text().split('\n')[0])

    def test_restore_codex_as_copy(self):
        folder, windows = self.codex_family()
        self.command('save', UID)
        # The requested session's new ID sorts after its sub-agent's, so the test fails if the resume command
        # names the sub-agent.
        fresh = iter(uuid.UUID(f'{n:08x}-0000-4000-8000-000000000000') for n in (9, 1, *range(20, 40)))
        self.enter(patch.object(archive.uuid, 'uuid4', side_effect=lambda: next(fresh)))
        originals = {path: path.read_bytes() for path in (self.a / '.codex').rglob('*') if path.is_file()
                     and 'sqlite' not in path.name}
        receipt = self.receipt_text(self.a)
        output = self.command('restore', UID, '--as-copy')
        new_id = self.copy_id(output)
        self.assertIn(f"history can still mention {UID} in text. The history can name the Zulip bot profile", output)
        self.assertIn("in another checkout, such as a new git worktree. Add -C <another checkout> to the command", output)
        self.assertIn(f'looks like the original. So resume {UID} by its ID.', output)
        self.assertIn("The command's last argument is the copy's first message, with rules that tell the copy to stay "
                      f"away from {UID}.", output)
        self.assertNotIn('unarchive', output)
        self.assertIn("Original checkout: '/repo'", output)
        self.assertLess(output.index(f'Installing a copy of codex {UID} as {new_id}.'), output.index('Restored'))
        prompt = (f'This session is a copy of Codex session {UID}. Use your own CODEX_THREAD_ID, not an ID from this '
                  'history. Use your CODEX_THREAD_ID to save this session, to enroll your own Zulip bot, and to make '
                  f'your restart command. Do not use the Zulip bot profile, agent-roster topic, or reservations of '
                  f'{UID}. /repo is the working directory of {UID}. Do not change files in /repo unless they are in your '
                  'own checkout. Work only in your own checkout. Work on a new branch. Ask Sean before you push to a branch or pull request that this history names. Do not '
                  f'use agent tools to resume, message, wait on, or close {UID} or any other session ID from this '
                  'history. Wait for Sean before you continue any task.')
        # The fixed text must survive both shells, because a copy can be made on either system.
        self.assertTrue(native.shell_safe(prompt, False) and native.shell_safe(prompt, True))
        self.assertEqual(output.splitlines()[-1], archive.shell_command(
            ['codex', 'resume', new_id, '--model', 'test-model', '-c', 'model_reasoning_effort="high"', prompt],
            os.name == 'nt'))

        for path, data in originals.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual(self.receipt_text(self.a), receipt)
        new_files = [path for path in folder.glob('rollout-*.jsonl') if UID not in path.name and CHILD not in path.name]
        self.assertEqual(len(new_files), 2)
        parent_copy, = [path for path in new_files if new_id in path.name]
        child_copy, = [path for path in new_files if path is not parent_copy]
        self.assertEqual(parent_copy.stat().st_size, next(folder.glob(f'rollout-*{UID}.jsonl')).stat().st_size)
        text = parent_copy.read_text()
        parent_rows = [json.loads(line) for line in text.splitlines()]
        child_rows = [json.loads(line) for line in child_copy.read_text().splitlines()]
        child_id = child_rows[0]['payload']['id']
        new_windows = [parent_rows[0]['payload']['context_window']['window_id'],
                       parent_rows[3]['payload']['window_id'], parent_rows[4]['payload']['window_id'],
                       parent_rows[4]['payload']['first_window_id'], parent_rows[4]['payload']['previous_window_id']]
        self.assertEqual(len(set(new_windows) | set(windows)), 10)
        self.assertEqual([parent_rows[3]['payload'][key] for key in ('first_window_id', 'previous_window_id')],
                         [new_windows[0]] * 2)
        for old in windows:
            # Only the old first window ID stays, in the image path, because a window ID is not a thread ID.
            self.assertEqual(text.count(old), 1 if old == windows[0] else 0)
        self.assertEqual(parent_rows[0]['payload'], {'id': new_id, 'session_id': new_id, 'cwd': '/repo',
                                                     'source': 'vscode',
                                                     'context_window': {'window_id': new_windows[0]}})
        item = parent_rows[2]['payload']['item']
        self.assertEqual(parent_rows[2]['payload']['thread_id'], new_id)
        self.assertEqual(item['agent_thread_id'], child_id)
        self.assertEqual(item['saved_path'], str(self.a / '.codex/generated_images' / new_id / 'cat.png'))
        self.assertEqual(item['windows_path'], f'C:\\Users\\me\\.codex\\generated_images\\{new_id}\\cat.png')
        self.assertEqual(item['folder'], str(self.a / '.codex/generated_images' / new_id))
        self.assertEqual(item['window_path'], f'/x/generated_images/{windows[0]}/y')
        self.assertIn(new_id, parent_rows[3]['payload'])
        self.assertEqual(parent_rows[5]['payload']['output'], {'window_id': OTHER, 'value': '1'})
        self.assertEqual(parent_rows[6]['payload']['text'], f'resume with codex resume {UID} or "{UID}"')
        child_image = child_rows[2]['payload']['item']['saved_path']
        self.assertEqual(child_image, str(self.a / '.codex/generated_images' / child_id / 'dog.png'))
        self.assertEqual(Path(child_image).read_bytes(), b'dog')
        child_window = child_rows[0]['payload']['context_window']['window_id']
        self.assertNotIn(child_window, [CHILD_WINDOW, *windows, *new_windows])
        self.assertEqual(child_rows[0]['payload']['session_id'], new_id)
        self.assertEqual(child_rows[0]['payload']['parent_thread_id'], new_id)
        self.assertEqual(child_rows[0]['payload']['source']['subagent']['thread_spawn']['parent_thread_id'], new_id)
        self.assertEqual((self.a / '.codex/generated_images' / new_id / 'cat.png').read_bytes(), b'png')
        with contextlib.closing(sqlite3.connect(self.a / '.codex/goals_1.sqlite')) as db:
            self.assertEqual(list(db.execute('select * from thread_goals')), [(UID, 7)])
            self.assertEqual(list(db.execute('select * from thread_goal_continuation_deferrals')),
                             [(CHILD, 'waiting')])
        with contextlib.closing(sqlite3.connect(self.a / '.codex/state_5.sqlite')) as db:
            self.assertEqual(sorted(db.execute('select * from thread_spawn_edges')),
                             sorted([(UID, CHILD), (new_id, child_id)]))
        self.command('save', new_id)
        self.assertIn(('codex', new_id), archive.refs(str(self.remote)))

    def test_restore_as_copy_names_copy_before_install_fails(self):
        self.codex_family()
        self.command('save', UID)
        output = io.StringIO()
        with patch.object(archive, 'publish', side_effect=OSError('disk full')), \
                patch.object(sys, 'argv', ['session-archive', 'restore', UID, '--as-copy']), \
                contextlib.redirect_stdout(output), self.assertRaises(OSError):
            archive.main()
        self.assertRegex(output.getvalue(), f'Installing a copy of codex {UID} as [0-9a-f-]{{36}}')

    def test_restore_as_copy_install_failure_gives_fresh_profile_hint(self):
        self.codex_family()
        self.command('save', UID)
        with patch.object(native, 'install_rows', side_effect=native.LocalConflict('Conflicting local row.')):
            with self.assertRaisesRegex(native.ArchiveError, 'fresh profile to keep both versions. For that, set CODEX_HOME') as raised:
                self.command('restore', UID, '--as-copy')
        self.assertNotIn('--as-copy', str(raised.exception))

    def test_restore_as_copy_failure_leaves_no_copy(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        before = sorted(path.name for path in folder.iterdir())
        calls = []
        real_publish = archive.publish
        def publish(path, source):
            calls.append(path)
            if path.name.endswith('.jsonl') and native.CODEX_ROLLOUT.fullmatch(path.name)['thread'] not in (UID, CHILD) \
                    and len([call for call in calls if call.name.endswith('.jsonl')]) == 2:
                raise OSError('disk full')
            real_publish(path, source)
        with patch.object(archive, 'publish', side_effect=publish), self.assertRaises(OSError):
            self.command('restore', UID, '--as-copy')
        self.assertEqual(sorted(path.name for path in folder.iterdir()), before)
        self.assertEqual(sorted(path for path in (self.a / '.codex/generated_images').rglob('*') if path.is_file()),
                         [self.a / '.codex/generated_images' / UID / 'cat.png',
                          self.a / '.codex/generated_images' / CHILD / 'dog.png'])
        with contextlib.closing(sqlite3.connect(self.a / '.codex/state_5.sqlite')) as db:
            self.assertEqual(list(db.execute('select * from thread_spawn_edges')), [(UID, CHILD)])

    def test_restore_as_copy_of_plain_rollouts_without_zstd(self):
        self.codex_family()
        self.command('save', UID)
        with patch.object(native.shutil, 'which', return_value=None):
            self.copy_id(self.command('restore', UID, '--as-copy'))

    def test_restore_as_copy_twice_makes_two_copies(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        first_output = self.command('restore', UID, '--as-copy')
        self.assertNotIn('records as coming from', first_output)
        first = self.copy_id(first_output)
        second_output = self.command('restore', UID, '--as-copy')
        self.assertIn(f'Sessions in this profile that this machine records as coming from {UID}: {first}. This run makes '
                      'another copy.', second_output)
        second = self.copy_id(second_output)
        self.assertNotEqual(first, second)
        self.assertEqual(len(list(folder.glob('rollout-*.jsonl'))), 6)

    def test_save_allows_ids_the_current_session_does_not_copy(self):
        self.codex_family()
        self.codex_rollout(OTHER, {'session_id': OTHER})
        os.environ['CODEX_THREAD_ID'] = OTHER
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        os.environ['CODEX_THREAD_ID'] = new_id
        self.command('save', OTHER)

    def test_save_ignores_codex_thread_id_that_is_not_a_uuid(self):
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        os.environ['CODEX_THREAD_ID'] = '../codex/' + new_id
        self.command('save', UID)

    def test_save_from_copied_sub_agent_or_copy_of_copy_refuses_original_id(self):
        self.codex_family()
        self.command('save', UID)
        output = self.command('restore', UID, '--as-copy')
        new_id = self.copy_id(output)
        threads = {native.CODEX_ROLLOUT.fullmatch(path.name)['thread']
                   for path in (self.a / '.codex/sessions').rglob('rollout-*.jsonl')}
        copied_child, = threads - {UID, CHILD, new_id}
        os.environ['CODEX_THREAD_ID'] = copied_child
        with self.assertRaisesRegex(native.ArchiveError, f'comes from a copy of a session that includes {CHILD}. To save this session, run save {new_id}'):
            self.command('save', CHILD)
        self.command('save', new_id)
        self.assertIn(('codex', new_id), archive.refs(str(self.remote)))
        second_output = self.command('restore', new_id, '--as-copy')
        self.assertNotIn('records as coming from', second_output)
        second = self.copy_id(second_output)
        os.environ['CODEX_THREAD_ID'] = second
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {second}, comes from a copy of a session that includes {UID}. To save this session, run save {second}'):
            self.command('save', UID)

    def test_restore_as_copy_refuses_when_marker_cannot_be_written(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        before = sorted(path.name for path in folder.iterdir())
        blocker = self.base / 'blocker'
        blocker.write_text('file')
        with patch.object(archive, 'copy_markers', return_value=blocker / 'copies'):
            with self.assertRaisesRegex(native.ArchiveError, 'could not record on this machine that .* is a copy of '
                                        f'{UID}.*did not install anything'):
                self.command('restore', UID, '--as-copy')
        self.assertEqual(sorted(path.name for path in folder.iterdir()), before)

    def test_save_ignores_copy_marker_with_a_damaged_line(self):
        self.codex_family()
        self.command('save', UID)
        markers = archive.copy_markers('codex')
        markers.mkdir(parents=True)
        # A reader that dropped the damaged line and read the other lines by position would take UID as the copy
        # and CHILD as an original.
        (markers / (OTHER + '.copy-of')).write_text(f'{OTHER[:-1]}\n{UID}\n{CHILD}')
        os.environ['CODEX_THREAD_ID'] = OTHER
        self.assertIn('Already saved', self.command('save', UID))
        self.command('save', CHILD)

    def test_save_ignores_copy_markers_that_loop_or_cannot_be_decoded(self):
        self.codex_family()
        self.command('save', UID)
        markers = archive.copy_markers('codex')
        markers.mkdir(parents=True)
        (markers / (OTHER + '.copy-of')).write_text(f'{OTHER}\n{OTHER}\n{CHILD_WINDOW}')
        (markers / (CHILD_WINDOW + '.copy-of')).write_text(f'{CHILD_WINDOW}\n{OTHER}')
        os.environ['CODEX_THREAD_ID'] = OTHER
        self.assertIn('Already saved', self.command('save', UID))
        (markers / (OTHER + '.copy-of')).write_bytes(b'\xff\xfe junk')
        self.assertIn('Already saved', self.command('save', UID))
        # A stray byte inside an ID damages the whole file, even though the ID reads as valid without it.
        (markers / (OTHER + '.copy-of')).write_bytes(f'{OTHER}\n{UID[:4]}\xff{UID[4:]}'.encode('latin-1'))
        self.assertIn('Already saved', self.command('save', UID))

    def test_save_from_copy_refuses_every_id_of_the_original_family(self):
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        threads = {native.CODEX_ROLLOUT.fullmatch(path.name)['thread']
                   for path in (self.a / '.codex/sessions').rglob('rollout-*.jsonl')}
        copied_child, = threads - {UID, CHILD, new_id}
        os.environ['CODEX_THREAD_ID'] = copied_child
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {copied_child}, comes from a copy of a session that includes {UID}. To save this session, run save {new_id}'):
            self.command('save', UID)
        os.environ['CODEX_THREAD_ID'] = new_id
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {new_id}, comes from a copy of a session that includes {CHILD}'):
            self.command('save', CHILD)

    def test_save_from_copy_refuses_in_another_profile(self):
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        self.command('save', new_id)
        second = self.base / 'second-profile'
        second.mkdir()
        self.init_codex(second)
        os.environ['CODEX_HOME'] = str(second / '.codex')
        self.command('restore', new_id)
        self.command('restore', UID)
        os.environ['CODEX_THREAD_ID'] = new_id
        with self.assertRaisesRegex(native.ArchiveError, f'comes from a copy of a session that includes {UID}'):
            self.command('save', UID)
        # A copied sub-agent whose rollout is not in this profile: its .copy-of file names the session to save.
        copied_child, = (path.stem for path in archive.copy_markers('codex').glob('*.copy-of') if path.stem != new_id)
        rollout, = (second / '.codex').rglob(f'rollout-*{copied_child}.jsonl')
        rollout.rename(rollout.with_name('moved'))
        os.environ['CODEX_THREAD_ID'] = copied_child
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {new_id}'):
            self.command('save', UID)

    def archived_manifest(self, uid):
        return json.loads(subprocess.check_output(['git', '--git-dir', self.remote, 'show',
                                                   f'refs/heads/sessions/codex/{uid}:manifest.json']))

    def saved_copy(self):
        # A copy of the UID family, saved from this machine. Returns the copy's ID and its copied sub-agent.
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        self.command('save', new_id)
        copied_child = next(path for path in archive.copy_markers('codex').glob('*.copy-of')
                            if path.stem != new_id).stem
        return new_id, copied_child

    def test_save_records_copy_link_only_for_a_copy(self):
        new_id, _ = self.saved_copy()
        self.assertEqual(self.archived_manifest(new_id)['copied_from'], sorted([UID, CHILD]))
        self.assertNotIn('copied_from', self.archived_manifest(UID))

    def test_copy_restored_on_another_machine_refuses_original_ids(self):
        new_id, copied_child = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        self.assertIn('Restored', self.command('restore', new_id))
        # Install the original too: save of a session that is not in this profile fails for another reason.
        self.command('restore', UID)
        for member in (new_id, copied_child):
            self.assertEqual(archive.copy_marker('codex', member).read_text().split(), [new_id, *sorted([UID, CHILD])])
        os.environ['CODEX_THREAD_ID'] = new_id
        for original in (UID, CHILD):
            with self.subTest(original=original):
                with self.assertRaisesRegex(native.ArchiveError, f'This session, {new_id}, comes from a copy of a session that '
                                            f'includes {original}. To save this session, run save {new_id}'):
                    self.command('save', original)
        # The link is the same on both machines, so an unchanged copy needs no new revision.
        self.assertIn('Already saved', self.command('save', new_id))

    def test_plain_restore_without_copy_link_writes_no_markers(self):
        self.codex_family()
        self.command('save', UID)
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', UID)
        self.assertFalse(archive.copy_markers('codex').exists())

    def test_plain_restore_merges_existing_marker(self):
        new_id, _ = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        marker = archive.copy_marker('codex', new_id)
        marker.parent.mkdir(parents=True)
        marker.write_text(f'{OTHER}\n{CHILD_WINDOW}')
        self.command('restore', new_id)
        self.assertEqual(marker.read_text().split(), [OTHER, *sorted([UID, CHILD, CHILD_WINDOW])])

    def test_plain_restore_refuses_when_marker_cannot_be_written(self):
        new_id, _ = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        blocker = self.base / 'blocker'
        blocker.write_text('file')
        with patch.object(archive, 'copy_markers', return_value=blocker / 'copies'):
            with self.assertRaisesRegex(native.ArchiveError, f'could not record on this machine that {new_id} comes '
                                        'from a copy.*did not install anything'):
                self.command('restore', new_id)
        self.assertEqual(list((self.b / '.codex').rglob('rollout-*')), [])

    def test_plain_restored_copy_is_listed_before_another_copy(self):
        new_id, _ = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', new_id)
        self.assertIn(f'Sessions in this profile that this machine records as coming from {UID}: {new_id}.',
                      self.command('restore', UID, '--as-copy'))

    def test_copy_of_a_restored_copy_refuses_first_original(self):
        new_id, _ = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        second = self.copy_id(self.command('restore', new_id, '--as-copy'))
        self.command('restore', UID)
        os.environ['CODEX_THREAD_ID'] = second
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {second}, comes from a copy of a session that '
                                    f'includes {UID}'):
            self.command('save', UID)

    def test_fork_of_copy_refuses_original_ids_on_every_machine(self):
        new_id, _ = self.saved_copy()
        fork = '44444444-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': new_id})
        os.environ['CODEX_THREAD_ID'] = fork
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {fork}, comes from a copy of a session that '
                                    f'includes {UID}. To save this session, run save {fork}'):
            self.command('save', UID)
        self.command('save', fork)
        self.assertEqual(self.archived_manifest(fork)['copied_from'], sorted([UID, CHILD]))
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', fork)
        self.command('restore', UID)
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {fork}, comes from a copy of a session that '
                                    f'includes {UID}. To save this session, run save {fork}'):
            self.command('save', UID)

    def test_later_sub_agents_of_copy_refuse_original_ids(self):
        new_id, _ = self.saved_copy()
        missing = '55555555-2222-4333-8444-555555555555'
        later = '44444444-2222-4333-8444-555555555555'
        grandchild = '66666666-2222-4333-8444-555555555555'
        legacy = '88888888-2222-4333-8444-555555555555'
        # A v2 sub-agent; a v2 grandchild whose parent has no local rollout, so only session_id reaches the copy;
        # and a legacy sub-agent with its own session_id and only the thread_spawn parent.
        self.codex_rollout(later, {'session_id': new_id, 'parent_thread_id': new_id, 'multi_agent_version': 'v2'})
        self.codex_rollout(grandchild, {'session_id': new_id, 'parent_thread_id': missing,
                                        'multi_agent_version': 'v2'})
        self.codex_rollout(legacy, {'session_id': legacy,
                                    'source': {'subagent': {'thread_spawn': {'parent_thread_id': new_id}}}})
        for current in (later, grandchild, legacy):
            with self.subTest(current=current):
                os.environ['CODEX_THREAD_ID'] = current
                with self.assertRaisesRegex(native.ArchiveError, f'This session, {current}, comes from a copy of a '
                                            f'session that includes {UID}. To save this session, run save {new_id}'):
                    self.command('save', UID)

    def test_unreadable_ancestor_refuses_only_where_copies_exist(self):
        self.codex_family()
        broken = '44444444-2222-4333-8444-555555555555'
        fork = '66666666-2222-4333-8444-555555555555'
        (self.a / '.codex/sessions/2026/12/02').mkdir(parents=True)
        path = self.a / f'.codex/sessions/2026/12/02/rollout-2026-12-02T12-00-00-{broken}.jsonl'
        path.write_text('not json\n')
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': broken})
        self.assertIn('Saved', self.command('save', fork))
        markers = archive.copy_markers('codex')
        markers.mkdir(parents=True)
        (markers / (OTHER + '.copy-of')).write_text(f'{OTHER}\n{CHILD_WINDOW}')
        with self.assertRaisesRegex(native.ArchiveError, f'Cannot read the header of Codex session {broken} at '):
            self.command('save', fork)

    def test_unreadable_index_refuses_save_where_copies_exist(self):
        new_id, _ = self.saved_copy()
        os.environ['CODEX_THREAD_ID'] = new_id
        with patch.object(native, 'selected_rollout', side_effect=sqlite3.OperationalError('disk image is malformed')):
            with self.assertRaisesRegex(native.ArchiveError, f'Cannot look up the rollout of Codex session {new_id}: '
                                        'disk image is malformed. This machine has .copy-of files'):
                self.command('save', UID)

    def test_header_id_that_is_not_a_uuid_refuses_where_copies_exist(self):
        self.codex_family()
        middle = '55555555-2222-4333-8444-555555555555'
        fork = '66666666-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': middle})
        markers = archive.copy_markers('codex')
        for field, value in (('forked_from_id', 'not-a-uuid'), ('parent_thread_id', 'thread-xyz')):
            with self.subTest(field=field):
                self.codex_rollout(middle, {'session_id': middle, field: value})
                with contextlib.suppress(FileNotFoundError):
                    (markers / (OTHER + '.copy-of')).unlink()
                # The second subtest's save finds the archive entry from the first.
                self.assertRegex(self.command('save', fork), '^(Saved|Already saved) ')
                markers.mkdir(parents=True, exist_ok=True)
                (markers / (OTHER + '.copy-of')).write_text(f'{OTHER}\n{CHILD_WINDOW}')
                with self.assertRaisesRegex(native.ArchiveError, f'Cannot read the header of Codex session {middle} '
                                            f'at .*rollout-.*{middle}.jsonl: A Codex rollout header has a '):
                    self.command('save', fork)

    def test_looped_marker_on_a_member_stays_out_of_the_link(self):
        new_id, _ = self.saved_copy()
        marker = archive.copy_marker('codex', new_id)
        marker.write_text(marker.read_text() + f'\n{new_id}')
        local, = (self.a / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        with local.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'more'}}) + '\n')
        self.command('save', new_id)
        self.assertEqual(self.archived_manifest(new_id)['copied_from'], sorted([UID, CHILD]))
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', new_id)

    def test_older_fork_with_source_as_session_id_is_told_to_save_itself(self):
        new_id, _ = self.saved_copy()
        fork = '44444444-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': new_id, 'forked_from_id': new_id})
        os.environ['CODEX_THREAD_ID'] = fork
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {fork}'):
            self.command('save', UID)

    def test_forked_sub_agent_of_copy_is_told_to_save_the_copy(self):
        new_id, _ = self.saved_copy()
        later = '44444444-2222-4333-8444-555555555555'
        self.codex_rollout(later, {'session_id': new_id, 'parent_thread_id': new_id, 'forked_from_id': new_id,
                                   'multi_agent_version': 'v2'})
        os.environ['CODEX_THREAD_ID'] = later
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {new_id}'):
            self.command('save', UID)

    def test_marker_that_lists_its_main_session_does_not_block_saving_it(self):
        new_id, copied_child = self.saved_copy()
        marker = archive.copy_marker('codex', copied_child)
        marker.write_text(marker.read_text() + f'\n{new_id}')
        os.environ['CODEX_THREAD_ID'] = copied_child
        self.assertIn('Already saved', self.command('save', new_id))

    def test_session_reached_as_original_is_still_walked_as_ancestor(self):
        # The fork's .copy-of file lists OTHER, and OTHER is also the fork's source, a fork of the copy. Reaching
        # OTHER first as an original must not stop the walk through its header.
        new_id, _ = self.saved_copy()
        fork = '44444444-2222-4333-8444-555555555555'
        (archive.copy_markers('codex') / (fork + '.copy-of')).write_text(f'{fork}\n{OTHER}')
        self.codex_rollout(OTHER, {'session_id': OTHER, 'forked_from_id': new_id})
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': OTHER})
        self.assertEqual(archive.copy_lineage(self.a / '.codex', fork), {OTHER, UID, CHILD})

    def test_restore_again_records_link_even_when_it_refuses(self):
        new_id, _ = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', new_id)
        marker = archive.copy_marker('codex', new_id)
        marker.unlink()
        local, = (self.b / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        with local.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'more'}}) + '\n')
        with self.assertRaisesRegex(native.ArchiveError, 'Save it instead'):
            self.command('restore', new_id)
        self.assertEqual(marker.read_text().split()[0], new_id)

    def test_sub_agents_that_name_each_other_as_parent_do_not_loop(self):
        new_id, _ = self.saved_copy()
        x, y = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(x, {'session_id': new_id, 'parent_thread_id': y, 'multi_agent_version': 'v2'})
        self.codex_rollout(y, {'session_id': new_id, 'parent_thread_id': x, 'multi_agent_version': 'v2'})
        os.environ['CODEX_THREAD_ID'] = x
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {new_id}'):
            self.command('save', UID)

    def test_merge_gives_nested_sub_agents_the_main_session(self):
        main, middle, deep = new_ids = ['30000000-2222-4333-8444-555555555555', '40000000-2222-4333-8444-555555555555',
                                        '50000000-2222-4333-8444-555555555555']
        archive.merge_copy_markers('codex', [deep], deep, [UID])
        archive.merge_copy_markers('codex', [middle, deep], middle, [UID])
        archive.merge_copy_markers('codex', new_ids, main, [UID])
        for session in new_ids:
            self.assertEqual(archive.copy_marker('codex', session).read_text().split()[0], main)

    def test_copy_saved_without_link_gets_it_at_next_save(self):
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        with patch.object(archive, 'copy_lineage', return_value=set()):
            self.command('save', new_id)
        self.assertNotIn('copied_from', self.archived_manifest(new_id))
        # The link alone adds a revision.
        self.assertIn('Saved', self.command('save', new_id))
        self.assertEqual(self.archived_manifest(new_id)['copied_from'], sorted([UID, CHILD]))

    def test_restore_again_brings_back_lost_link(self):
        new_id, _ = self.saved_copy()
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', new_id)
        marker = archive.copy_marker('codex', new_id)
        marker.unlink()
        self.command('restore', new_id)
        self.assertEqual(marker.read_text().split()[0], new_id)

    def test_fork_of_copy_with_history_base_records_link(self):
        new_id, _ = self.saved_copy()
        folder = self.a / '.codex/sessions/2026/12/03'
        folder.mkdir(parents=True)
        prefix_id, fork = '55555555-2222-4333-8444-555555555555', '44444444-2222-4333-8444-555555555555'
        def record(ordinal, kind, **payload):
            return (json.dumps({'ordinal': ordinal, 'type': kind, 'payload': payload}) + '\n').encode()
        prefix = record(0, 'session_meta', id=prefix_id) + record(1, 'turn_context', model='m', effort='high')
        (folder / f'rollout-2026-12-03T12-34-56-{prefix_id}.jsonl').write_bytes(prefix)
        base = dict(thread_id=prefix_id, end_byte_offset=len(prefix), end_ordinal_exclusive=2)
        (folder / f'rollout-2026-12-03T12-34-57-{fork}.jsonl').write_bytes(
            record(2, 'session_meta', id=fork, session_id=fork, forked_from_id=new_id, history_base=base)
            + record(3, 'turn_context', model='m', effort='high'))
        self.command('save', fork)
        self.assertEqual(self.archived_manifest(fork)['copied_from'], sorted([UID, CHILD]))

    def test_sub_agent_of_older_style_fork_is_told_to_save_the_fork(self):
        new_id, _ = self.saved_copy()
        fork = '44444444-2222-4333-8444-555555555555'
        sub_agent = '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': new_id, 'forked_from_id': new_id})
        self.codex_rollout(sub_agent, {'session_id': new_id, 'parent_thread_id': fork, 'multi_agent_version': 'v2'})
        os.environ['CODEX_THREAD_ID'] = sub_agent
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {fork}'):
            self.command('save', UID)

    def test_legacy_forked_sub_agent_is_told_to_save_its_parent(self):
        new_id, _ = self.saved_copy()
        legacy = '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(legacy, {'session_id': legacy, 'forked_from_id': new_id,
                                    'source': {'subagent': {'thread_spawn': {'parent_thread_id': new_id}}}})
        os.environ['CODEX_THREAD_ID'] = legacy
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {new_id}'):
            self.command('save', UID)

    def test_sub_agent_walk_takes_the_lowest_parent(self):
        new_id, _ = self.saved_copy()
        low, high = '30000000-2222-4333-8444-555555555555', 'e0000000-2222-4333-8444-555555555555'
        legacy = '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(low, {'session_id': low, 'forked_from_id': new_id})
        self.codex_rollout(high, {'session_id': high, 'forked_from_id': new_id})
        self.codex_rollout(legacy, {'session_id': legacy, 'parent_thread_id': high,
                                    'source': {'subagent': {'thread_spawn': {'parent_thread_id': low}}}})
        os.environ['CODEX_THREAD_ID'] = legacy
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {low}'):
            self.command('save', UID)

    def test_sub_agent_walk_uses_copy_of_file_of_a_parent_not_on_this_machine(self):
        new_id, copied_child = self.saved_copy()
        legacy = '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(legacy, {'session_id': legacy,
                                    'source': {'subagent': {'thread_spawn': {'parent_thread_id': copied_child}}}})
        rollout, = (self.a / '.codex').rglob(f'rollout-*{copied_child}.jsonl')
        rollout.rename(rollout.with_name('moved'))
        os.environ['CODEX_THREAD_ID'] = legacy
        with self.assertRaisesRegex(native.ArchiveError, f'To save this session, run save {new_id}'):
            self.command('save', UID)

    def test_sub_agent_entry_restored_first_gets_its_main_session_later(self):
        new_id, copied_child = self.saved_copy()
        self.command('save', copied_child)
        self.at(self.b)
        self.init_codex(self.b)
        self.command('restore', copied_child)
        marker = archive.copy_marker('codex', copied_child)
        self.assertEqual(marker.read_text().split()[0], copied_child)
        self.command('restore', new_id)
        self.assertEqual(marker.read_text().split()[0], new_id)

    def test_only_valid_copy_of_files_turn_on_header_reads(self):
        self.codex_family()
        broken = '44444444-2222-4333-8444-555555555555'
        fork = '66666666-2222-4333-8444-555555555555'
        (self.a / '.codex/sessions/2026/12/02').mkdir(parents=True)
        (self.a / f'.codex/sessions/2026/12/02/rollout-2026-12-02T12-00-00-{broken}.jsonl').write_text('not json\n')
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': broken})
        markers = archive.copy_markers('codex')
        markers.mkdir(parents=True)
        (markers / (OTHER + '.copy-of')).write_text('')
        # A temporary file from an interrupted write holds valid lines but is not a .copy-of file.
        (markers / 'tmpabc123').write_text(f'{OTHER}\n{CHILD_WINDOW}')
        self.assertIn('Saved', self.command('save', fork))

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'needs POSIX permissions without root')
    def test_unreadable_copies_folder_refuses_save(self):
        new_id, _ = self.saved_copy()
        markers = archive.copy_markers('codex')
        markers.chmod(0)
        self.addCleanup(markers.chmod, 0o755)
        with self.assertRaisesRegex(native.ArchiveError, f'Cannot read {re.escape(str(markers))}: '):
            self.command('save', new_id)

    def test_compressed_ancestor_without_zstd_says_to_install_zstd(self):
        new_id, _ = self.saved_copy()
        fork = '66666666-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': new_id})
        rollout, = (self.a / '.codex').rglob(f'rollout-*{new_id}.jsonl')
        rollout.rename(rollout.with_name(rollout.name + '.zst'))
        with patch.object(native.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(native.ArchiveError, '^Codex compressed rollouts need zstd'):
                self.command('save', fork)

    def fork_refusal(self, current, uid):
        os.environ['CODEX_THREAD_ID'] = current
        return self.assertRaisesRegex(native.ArchiveError, f'This session, {current.strip()}, comes from a fork of {uid} or of '
                                      f'one of its sub-agents. Saving {uid} does not save this session.')

    def test_fork_refuses_saving_its_source(self):
        self.codex_family()
        fork, side = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': UID})
        self.codex_rollout(side, {'session_id': side, 'forked_from_id': UID, 'attached_thread': True})
        for current in (fork, side):
            with self.subTest(current=current):
                with self.fork_refusal(current, UID) as raised:
                    self.command('save', UID)
                self.assertIn(f'To save this session, run save {current}.', str(raised.exception))
                with self.fork_refusal(current, UID):
                    self.command('save', UID, '--as-copy')
                self.assertRegex(self.command('save', current), '^(Saved|Already saved)')
        # A sub-agent of the source saves its main session, which includes the sub-agent.
        os.environ['CODEX_THREAD_ID'] = CHILD
        self.assertRegex(self.command('save', UID), '^(Saved|Already saved)')

    def test_sub_agent_of_fork_and_fork_of_fork_and_fork_of_sub_agent(self):
        self.codex_family()
        fork, fork_child = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        second, of_child = '66666666-2222-4333-8444-555555555555', '88888888-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': UID})
        self.codex_rollout(fork_child, {'session_id': fork, 'parent_thread_id': fork, 'multi_agent_version': 'v2'})
        self.codex_rollout(second, {'session_id': second, 'forked_from_id': fork})
        self.codex_rollout(of_child, {'session_id': of_child, 'forked_from_id': CHILD})
        for current, uid, target in ((fork_child, UID, fork), (second, UID, second), (second, fork, second),
                                     (of_child, UID, of_child), (of_child, CHILD, of_child)):
            with self.subTest(current=current, uid=uid):
                with self.fork_refusal(current, uid) as raised:
                    self.command('save', uid)
                self.assertIn(f'run save {target}.', str(raised.exception))
        os.environ['CODEX_THREAD_ID'] = fork_child
        self.assertRegex(self.command('save', fork), '^(Saved|Already saved)')

    def spawn_edge(self, parent, child):
        with contextlib.closing(sqlite3.connect(self.a / '.codex/state_5.sqlite')) as db, db:
            db.execute('insert into thread_spawn_edges values (?,?)', (parent, child))

    def test_forked_sub_agents_save_their_parents(self):
        self.codex_family()
        v2, legacy = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(v2, {'session_id': UID, 'parent_thread_id': CHILD, 'forked_from_id': CHILD,
                                'multi_agent_version': 'v2'})
        self.codex_rollout(legacy, {'session_id': legacy, 'forked_from_id': CHILD,
                                    'source': {'subagent': {'thread_spawn': {'parent_thread_id': CHILD}}}})
        self.spawn_edge(CHILD, v2)
        self.spawn_edge(CHILD, legacy)
        for current in (v2, legacy):
            for uid in (CHILD, UID):
                with self.subTest(current=current, uid=uid):
                    os.environ['CODEX_THREAD_ID'] = current
                    self.assertRegex(self.command('save', uid), '^(Saved|Already saved)')
                    self.assertIn(current, self.archived_manifest(uid)['members'])

    def test_older_style_fork_and_its_sub_agent_refuse_the_source(self):
        self.codex_family()
        fork, child = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': UID, 'forked_from_id': UID})
        self.codex_rollout(child, {'session_id': UID, 'parent_thread_id': fork, 'multi_agent_version': 'v2'})
        for current, target in ((fork, fork), (child, fork)):
            with self.subTest(current=current):
                with self.fork_refusal(current, UID) as raised:
                    self.command('save', UID)
                self.assertIn(f'run save {target}.', str(raised.exception))

    def test_fork_refusal_fails_open(self):
        self.codex_family()
        fork, child = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        broken = '66666666-2222-4333-8444-555555555555'
        # The fork is not on this machine, so the walk from its sub-agent stops at the fork and cannot find UID.
        self.codex_rollout(child, {'session_id': fork, 'parent_thread_id': fork, 'multi_agent_version': 'v2'})
        self.codex_rollout(broken, {'session_id': broken, 'forked_from_id': 'not-a-uuid'})
        # A fork of a session whose header has a parent that is not a UUID.
        bad_parent, fork_of_bad = '77777777-3333-4333-8444-555555555555', '99999999-3333-4333-8444-555555555555'
        self.codex_rollout(bad_parent, {'session_id': bad_parent, 'parent_thread_id': 'not-a-uuid'})
        self.codex_rollout(fork_of_bad, {'session_id': fork_of_bad, 'forked_from_id': bad_parent})
        for current in (child, broken, fork_of_bad):
            with self.subTest(current=current):
                os.environ['CODEX_THREAD_ID'] = current
                self.assertRegex(self.command('save', UID), '^(Saved|Already saved)')
        os.environ.pop('CODEX_THREAD_ID')
        self.assertRegex(self.command('save', UID), '^(Saved|Already saved)')

    def garbage_rollout(self, session):
        folder = self.a / '.codex/sessions/2026/12/02'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'rollout-2026-12-02T12-00-00-{session}.jsonl').write_text('not json\n')

    def test_unreadable_ancestor_does_not_block_an_unrelated_save(self):
        self.codex_family()
        fork, broken = '44444444-2222-4333-8444-555555555555', '66666666-2222-4333-8444-555555555555'
        self.garbage_rollout(broken)
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': broken})
        os.environ['CODEX_THREAD_ID'] = fork
        self.assertRegex(self.command('save', UID), '^(Saved|Already saved)')

    def test_fork_refusal_stays_quiet_when_the_session_to_save_is_unknown(self):
        # A legacy sub-agent forked from UID: its parent's header cannot be read, so the session to save is unknown.
        self.codex_family()
        legacy, parent = '44444444-2222-4333-8444-555555555555', '66666666-2222-4333-8444-555555555555'
        self.garbage_rollout(parent)
        self.codex_rollout(legacy, {'session_id': legacy, 'forked_from_id': UID,
                                    'source': {'subagent': {'thread_spawn': {'parent_thread_id': parent}}}})
        os.environ['CODEX_THREAD_ID'] = legacy
        self.assertRegex(self.command('save', UID), '^(Saved|Already saved)')

    def test_sub_agent_saves_its_main_session_reached_through_a_fork(self):
        # The sub-agent's fork source comes from its own main session, and saving that main session includes the
        # sub-agent.
        self.codex_family()
        other_fork, child = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(other_fork, {'session_id': other_fork, 'forked_from_id': UID})
        self.codex_rollout(child, {'session_id': UID, 'parent_thread_id': UID, 'forked_from_id': other_fork,
                                   'multi_agent_version': 'v2'})
        self.spawn_edge(UID, child)
        os.environ['CODEX_THREAD_ID'] = child
        self.assertRegex(self.command('save', UID), '^(Saved|Already saved)')
        # The fork source itself is another session, which saving does not include.
        with self.fork_refusal(child, other_fork) as raised:
            self.command('save', other_fork)
        self.assertIn(f'run save {UID}.', str(raised.exception))

    def test_sub_agent_saves_an_intermediate_parent_reached_through_a_fork(self):
        # G is a sub-agent of CHILD, forked from a fork of CHILD. Saving CHILD includes G through the spawn edge.
        self.codex_family()
        fork, grandchild = '44444444-2222-4333-8444-555555555555', '55555555-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': CHILD})
        self.codex_rollout(grandchild, {'session_id': UID, 'parent_thread_id': CHILD, 'forked_from_id': fork,
                                        'multi_agent_version': 'v2'})
        self.spawn_edge(CHILD, grandchild)
        os.environ['CODEX_THREAD_ID'] = grandchild
        self.assertRegex(self.command('save', CHILD), '^(Saved|Already saved)')
        self.assertIn(grandchild, self.archived_manifest(CHILD)['members'])

    def test_padded_thread_id_still_gets_the_fork_refusal(self):
        self.codex_family()
        fork = '44444444-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': UID})
        with self.fork_refusal(f' {fork}\n', UID):
            self.command('save', UID)

    def test_copy_and_fork_refusals_each_apply_inside_a_fork_of_a_copy(self):
        new_id, _ = self.saved_copy()
        fork = '44444444-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': new_id})
        os.environ['CODEX_THREAD_ID'] = fork
        with self.assertRaisesRegex(native.ArchiveError, f'comes from a copy of a session that includes {UID}'):
            self.command('save', UID)
        with self.fork_refusal(fork, new_id):
            self.command('save', new_id)

    def test_copy_of_a_fork_refuses_the_fork_source(self):
        self.codex_family()
        fork = '44444444-2222-4333-8444-555555555555'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': UID})
        self.command('save', fork)
        copy = self.copy_id(self.command('restore', fork, '--as-copy'))
        with self.fork_refusal(copy, UID) as raised:
            self.command('save', UID)
        self.assertIn(f'run save {copy}.', str(raised.exception))
        self.assertRegex(self.command('save', copy), '^(Saved|Already saved)')

    def test_manifest_copy_link_is_validated(self):
        base = {'format': 1, 'tool': 'codex', 'id': UID, 'members': [UID, CHILD], 'files': {}}
        bad = [('codex', 'x'), ('codex', ['nope']), ('codex', [CHILD]), ('codex', [7]), ('claude', [OTHER])]
        for tool, link in bad:
            with self.subTest(tool=tool, link=link):
                manifest = dict(base, tool=tool, copied_from=link)
                with patch.object(archive, 'blob', return_value=json.dumps(manifest).encode()):
                    with self.assertRaisesRegex(native.ArchiveError, 'Invalid copy link in the archive manifest'):
                        archive.read_manifest(None, tool, UID)
        with patch.object(archive, 'blob', return_value=json.dumps(dict(base, copied_from=[OTHER])).encode()):
            self.assertEqual(archive.read_manifest(None, 'codex', UID)[0]['copied_from'], [OTHER])

    def test_save_ignores_copy_marker_without_a_full_uuid(self):
        self.codex_family()
        self.command('save', UID)
        markers = archive.copy_markers('codex')
        markers.mkdir(parents=True)
        (markers / (OTHER + '.copy-of')).write_text('11111111-22')
        os.environ['CODEX_THREAD_ID'] = OTHER
        self.assertIn('Already saved', self.command('save', UID))

    def test_save_from_copy_refuses_original_id(self):
        self.codex_family()
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        os.environ['CODEX_THREAD_ID'] = f' {new_id}\n'
        with self.assertRaisesRegex(native.ArchiveError, f'This session, {new_id}, comes from a copy of a session that includes {UID}. To save this session, run save {new_id}'):
            self.command('save', UID)
        self.command('save', new_id)
        os.environ['CODEX_THREAD_ID'] = UID
        self.assertIn('Already saved', self.command('save', UID))

    def test_restore_as_copy_of_nested_sub_agents(self):
        folder, _ = self.codex_family()
        grand = '33333333-2222-4333-8444-555555555555'
        rows = [{'type': 'session_meta', 'payload': {'id': grand, 'session_id': UID, 'parent_thread_id': CHILD,
                                                     'source': {'subagent': {'thread_spawn': {'parent_thread_id': CHILD}}},
                                                     'multi_agent_version': 'v2'}},
                {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}]
        (folder / f'rollout-2026-12-01T12-34-57-{grand}.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
        with contextlib.closing(sqlite3.connect(self.a / '.codex/state_5.sqlite')) as db, db:
            db.execute('insert into thread_spawn_edges values (?,?)', (CHILD, grand))
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        with contextlib.closing(sqlite3.connect(self.a / '.codex/state_5.sqlite')) as db:
            edges = set(db.execute('select * from thread_spawn_edges')) - {(UID, CHILD), (CHILD, grand)}
        (parent, child), = [edge for edge in edges if edge[0] == new_id]
        (_, new_grand), = [edge for edge in edges if edge[0] == child]
        copy, = folder.glob(f'rollout-*{new_grand}.jsonl')
        header = json.loads(copy.read_text().splitlines()[0])['payload']
        self.assertEqual((header['parent_thread_id'], header['session_id'],
                          header['source']['subagent']['thread_spawn']['parent_thread_id']), (child, new_id, child))

    def test_restore_as_copy_of_session_archived_in_codex(self):
        folder = self.a / '.codex/archived_sessions'
        folder.mkdir(parents=True)
        rows = [{'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID, 'cwd': '/repo'}},
                {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}]
        (folder / f'rollout-2026-12-01T12-34-56-{UID}.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
        self.command('save', UID)
        output = self.command('restore', UID, '--as-copy')
        new_id = self.copy_id(output)
        self.assertTrue((folder / f'rollout-2026-12-01T12-34-56-{new_id}.jsonl').is_file())
        self.assertIn(f'Run codex unarchive {new_id} before the command below.', output)

    def last_argument(self, line):
        # The last argument of a printed resume command, as the shell passes it.
        if os.name != 'nt':
            return shlex.split(line)[-1]
        last = re.findall("'((?:[^'\u2018-\u201b]|(['\u2018-\u201b])\\2)*)'", line)[-1][0]
        return re.sub("(['\u2018-\u201b])\\1", r'\1', last)

    def test_restore_as_copy_prompt_names_checkout_only_when_the_shell_keeps_it(self):
        # (archived cwd, named on POSIX, named on Windows)
        cases = (('/repo\x1b[31m', False, False), ("/tmp/a\\'b'; echo INJECTED; #", False, True),
                 ('/tmp/it\u2019s', True, True), ("/tmp/o'neil", True, True), ('/tmp/"q"', True, False),
                 ('C:\\Users\\me\\repo', False, True), ('C:\\my repo\\', False, True))
        for index, (cwd, posix, windows) in enumerate(cases):
            with self.subTest(cwd=cwd):
                uid = f'5555555{index}-2222-4333-8444-555555555555'
                self.codex_rollout(uid, {'session_id': uid, 'cwd': cwd})
                self.command('save', uid)
                line = self.command('restore', uid, '--as-copy').splitlines()[-1]
                named = windows if os.name == 'nt' else posix
                prompt = self.last_argument(line)
                if named:
                    self.assertIn(f'{cwd} is the working directory of {uid}. Do not change files in {cwd} unless', prompt)
                else:
                    self.assertIn(f'reservations of {uid}. Do not change files in the checkout of {uid}. Work', prompt)
                self.assertTrue(native.shell_safe(prompt, os.name == 'nt'))
                self.assertNotIn('\x1b', line)

    def test_model_with_backslash_or_double_quote_is_refused(self):
        for model in ('m\\x', 'm"x'):
            with self.subTest(model=model), self.assertRaises(native.ArchiveError):
                native.resume_args('codex', UID, model, 'high')

    def test_shell_safe_rules(self):
        self.assertFalse(native.shell_safe('/tmp/a\\b', False))
        self.assertTrue(native.shell_safe('/tmp/a\\b', True))
        self.assertTrue(native.shell_safe("/tmp/o'neil it\u2019s", False))
        self.assertTrue(native.shell_safe('/tmp/"q"', False))
        self.assertFalse(native.shell_safe('/tmp/"q"', True))
        self.assertFalse(native.shell_safe('/tmp/\x1b[31m', False))

    def test_failed_copy_leaves_no_markers(self):
        self.codex_family()
        self.command('save', UID)
        self.at(self.b)
        (self.b / '.codex').mkdir()
        with self.assertRaisesRegex(native.ArchiveError, 'Initialize codex once'):
            self.command('restore', UID, '--as-copy')
        self.assertEqual(list(archive.copy_markers('codex').glob('*')), [])
        with contextlib.closing(sqlite3.connect(self.b / '.codex/state_5.sqlite')) as db, db:
            db.execute('create table thread_spawn_edges(parent_thread_id text,child_thread_id text)')
        with contextlib.closing(sqlite3.connect(self.b / '.codex/goals_1.sqlite')) as db, db:
            db.execute('create table thread_goals(thread_id text primary key, tokens_used integer)')
            db.execute('create table thread_goal_continuation_deferrals(thread_id text primary key, reason text)')
        self.assertNotIn('records as coming from', self.command('restore', UID, '--as-copy'))

    def test_partial_marker_write_leaves_no_markers(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        before = sorted(path.name for path in folder.iterdir())
        real = archive.write_lines
        calls = []
        def write_lines(path, lines):
            calls.append(path)
            if path.name.endswith('.copy-of') and len([call for call in calls if call.name.endswith('.copy-of')]) == 2:
                raise OSError('disk full')
            real(path, lines)
        with patch.object(archive, 'write_lines', side_effect=write_lines):
            with self.assertRaisesRegex(native.ArchiveError, 'did not install anything'):
                self.command('restore', UID, '--as-copy')
        self.assertEqual(list(archive.copy_markers('codex').glob('*')), [])
        self.assertEqual(sorted(path.name for path in folder.iterdir()), before)

    def test_earlier_copy_counts_only_when_installed_in_this_profile(self):
        self.codex_family()
        self.command('save', UID)
        markers = archive.copy_markers('codex')
        markers.mkdir(parents=True)
        (markers / (OTHER + '.copy-of')).write_text(f'{OTHER}\n{UID}\n{CHILD}')
        self.assertNotIn('records as coming from', self.command('restore', UID, '--as-copy'))

    def test_interrupted_copy_leaves_no_markers(self):
        self.codex_family()
        self.command('save', UID)
        with patch.object(archive, 'publish', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.command('restore', UID, '--as-copy')
        self.assertEqual(list(archive.copy_markers('codex').glob('*')), [])

    def test_restore_as_copy_with_only_a_sub_agent_archived(self):
        folder, _ = self.codex_family()
        archived = self.a / '.codex/archived_sessions'
        archived.mkdir()
        child = next(folder.glob(f'rollout-*{CHILD}.jsonl'))
        child.rename(archived / child.name)
        self.command('save', UID)
        self.assertNotIn('unarchive', self.command('restore', UID, '--as-copy'))

    def test_restore_as_copy_next_to_changed_local_version(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        local = next(folder.glob(f'rollout-*{UID}.jsonl'))
        with local.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {'text': 'local work'}}) + '\n')
        before = {path: path.read_bytes() for path in folder.iterdir()}
        with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision .* Save it instead') as raised:
            self.command('restore', UID)
        self.assertNotIn('--as-copy', str(raised.exception))
        self.forget_receipts()
        with self.assertRaisesRegex(native.ArchiveError, 'differs.*--as-copy'):
            self.command('restore', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)
        copy, = folder.glob(f'rollout-*{new_id}.jsonl')
        self.assertNotIn('local work', copy.read_text())

    def test_restore_as_copy_drops_physical_rollout_id(self):
        folder, _ = self.codex_family(suffix='_44444444-2222-4333-8444-555555555555')
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        self.assertEqual([path.name for path in folder.glob(f'rollout-*{new_id}*')],
                         [f'rollout-2026-12-01T12-34-56-{new_id}.jsonl'])

    def test_restore_as_copy_without_local_version(self):
        self.codex_family()
        self.command('save', UID)
        self.at(self.b)
        self.init_codex(self.b)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        names = [path.name for path in (self.b / '.codex/sessions').rglob('*.jsonl')]
        self.assertEqual(len(names), 2)
        self.assertIn(f'rollout-2026-12-01T12-34-56-{new_id}.jsonl', names)
        self.assertFalse(any(UID in name or CHILD in name for name in names))
        self.assertEqual(list((self.b / '.local/state/session-archive').rglob(UID)), [])

    def test_restore_as_copy_writes_no_receipt_for_original(self):
        folder, _ = self.codex_family()
        self.command('save', UID)
        self.at(self.b)
        self.init_codex(self.b)
        local = self.b / '.codex' / folder.relative_to(self.a / '.codex') / f'rollout-2026-12-01T12-34-56-{UID}.jsonl'
        local.parent.mkdir(parents=True)
        local.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}) + '\n' +
                         json.dumps({'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}) + '\n')
        self.copy_id(self.command('restore', UID, '--as-copy'))
        with self.assertRaisesRegex(native.ArchiveError, 'did not save or restore'):
            self.command('save', UID)

    def init_codex(self, home):
        (home / '.codex').mkdir()
        with contextlib.closing(sqlite3.connect(home / '.codex/state_5.sqlite')) as db, db:
            db.execute('create table thread_spawn_edges(parent_thread_id text,child_thread_id text)')
        with contextlib.closing(sqlite3.connect(home / '.codex/goals_1.sqlite')) as db, db:
            db.execute('create table thread_goals(thread_id text primary key, tokens_used integer)')
            db.execute('create table thread_goal_continuation_deferrals(thread_id text primary key, reason text)')

    def test_restore_as_copy_refuses_sub_agent(self):
        headers = {
            'session_id': {'session_id': UID},
            'parent_thread_id': {'parent_thread_id': UID},
            'thread_spawn': {'source': {'subagent': {'thread_spawn': {'parent_thread_id': UID}}}},
        }
        for index, (field, header) in enumerate(headers.items()):
            with self.subTest(field):
                uid = f'5555555{index}-2222-4333-8444-555555555555'
                self.codex_rollout(uid, header)
                self.command('save', uid)
                before = sorted(path.name for path in (self.a / '.codex/sessions').rglob('*'))
                with self.assertRaisesRegex(native.ArchiveError, f'sub-agent of the Codex session {UID}'):
                    self.command('restore', uid, '--as-copy')
                self.assertEqual(sorted(path.name for path in (self.a / '.codex/sessions').rglob('*')), before)

    def test_restore_as_copy_refuses_older_multi_agent_family(self):
        for version in (None, 'v1'):
            with self.subTest(version=version):
                self.a = self.base / f'a-{version}'
                self.at(self.a)
                self.remote = self.base / f'remote-{version}.git'
                subprocess.run(['git', 'init', '--quiet', '--bare', self.remote], check=True)
                os.environ['SESSION_ARCHIVE_REMOTE'] = str(self.remote)
                folder, _ = self.codex_family()
                child = next(folder.glob(f'rollout-*{CHILD}.jsonl'))
                rows = [json.loads(line) for line in child.read_text().splitlines()]
                if version is None:
                    del rows[0]['payload']['multi_agent_version']
                else:
                    rows[0]['payload']['multi_agent_version'] = version
                child.write_text(''.join(json.dumps(row) + '\n' for row in rows))
                self.command('save', UID)
                before = sorted(path.name for path in folder.iterdir())
                with self.assertRaisesRegex(native.ArchiveError, f'session {UID} has sub-agents or tool calls from a Codex '
                                            'multi-agent version other than v2.*Restore into a fresh profile instead'):
                    self.command('restore', UID, '--as-copy')
                self.assertEqual(sorted(path.name for path in folder.iterdir()), before)

    def test_copy_refuses_older_multi_agent_tool_calls(self):
        call = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'send_input',
                                                     'arguments': json.dumps({'id': CHILD})}}
        with self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
            self.copy_one({'id': UID, 'session_id': UID}, [call, {'type': 'response_item', 'payload': {'type': 'message'}}])
        custom = {'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'name': 'close_agent',
                                                       'input': CHILD}}
        with self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
            self.copy_one({'id': UID, 'session_id': UID}, [custom])
        v2_call = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'send_message',
                                                        'arguments': '{}'}}
        self.copy_one({'id': UID, 'session_id': UID}, [v2_call])
        older_wait = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'wait_agent',
                                                           'arguments': json.dumps({'ids': [CHILD]})}}
        with self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
            self.copy_one({'id': UID, 'session_id': UID}, [older_wait])
        custom_wait = {'type': 'response_item', 'payload': {'type': 'custom_tool_call', 'name': 'wait_agent',
                                                            'input': json.dumps({'ids': [CHILD]})}}
        with self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
            self.copy_one({'id': UID, 'session_id': UID}, [custom_wait])
        for arguments in ('not json', '5', '["ids"]', {'ids': [CHILD]}):
            with self.subTest(arguments=arguments):
                odd_wait = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'wait_agent',
                                                                 'arguments': arguments}}
                self.copy_one({'id': UID, 'session_id': UID}, [odd_wait])
        v2_wait = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'wait_agent',
                                                        'namespace': 'collaboration',
                                                        'arguments': json.dumps({'timeout_ms': 1000})}}
        self.copy_one({'id': UID, 'session_id': UID}, [v2_wait])
        for older in ({'type': 'custom_tool_call', 'name': 'exec',
                       'input': 'await tools.multi_agent_v1__resume_agent({"id": "x"})'},
                      {'type': 'function_call', 'name': 'exec',
                       'arguments': json.dumps({'code': 'tools["multi_agent_v1__close_agent"]({})'})},
                      {'type': 'custom_tool_call', 'name': 'exec', 'input': "tools['multi_agent_v1__send_input']({})"},
                      {'type': 'custom_tool_call', 'name': 'exec', 'input': 'tools [ "multi_agent_v1__wait_agent"]({})'},
                      {'type': 'function_call', 'name': 'spawn_agent', 'namespace': 'multi_agent_v1', 'arguments': '{}'},
                      {'type': 'function_call', 'name': 'wait_agent', 'arguments': json.dumps({'targets': [CHILD]})}):
            with self.subTest(older=older), self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
                self.copy_one({'id': UID, 'session_id': UID}, [{'type': 'response_item', 'payload': older}])
        for mention in ({'type': 'function_call', 'name': 'exec_command',
                         'arguments': json.dumps({'cmd': 'rg -n multi_agent_v1__ native.py'})},
                        {'type': 'custom_tool_call', 'name': 'apply_patch', 'input': '+ multi_agent_v1__ in text'},
                        {'type': 'custom_tool_call', 'name': 'exec',
                         'input': 'await tools.exec_command({"cmd": "rg -n multi_agent_v1__ native.py"})'},
                        {'type': 'custom_tool_call', 'name': 'exec', 'namespace': 'terminal',
                         'input': 'tools.multi_agent_v1__x'},
                        {'type': 'function_call', 'name': 'send_message', 'namespace': 'collaboration',
                         'arguments': json.dumps({'message': 'see tools.multi_agent_v1__spawn_agent'})}):
            with self.subTest(mention=mention):
                self.copy_one({'id': UID, 'session_id': UID}, [{'type': 'response_item', 'payload': mention}])
        deep = '[' * 200000 + ']' * 200000
        self.copy_one({'id': UID, 'session_id': UID}, [{'type': 'response_item', 'payload': {
            'type': 'function_call', 'name': 'wait_agent', 'arguments': deep}}])
        mcp_call = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'send_input',
                                                         'namespace': 'terminal', 'arguments': '{}'}}
        self.copy_one({'id': UID, 'session_id': UID}, [mcp_call])
        for near_miss in ({'type': 'event_msg', 'payload': {'type': 'function_call', 'name': 'send_input'}},
                          {'type': 'response_item', 'payload': {'type': 'function_call_output', 'name': 'close_agent'}}):
            self.copy_one({'id': UID, 'session_id': UID}, [near_miss])
        namespaced = {'type': 'response_item', 'payload': {'type': 'function_call', 'name': 'resume_agent',
                                                           'namespace': 'collaboration', 'arguments': '{}'}}
        with self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
            self.copy_one({'id': UID, 'session_id': UID}, [namespaced])

    def test_restore_as_copy_refuses_older_tool_call_in_sub_agent(self):
        folder, _ = self.codex_family()
        child = next(folder.glob(f'rollout-*{CHILD}.jsonl'))
        with child.open('a') as stream:
            stream.write(json.dumps({'type': 'response_item', 'payload': {
                'type': 'function_call', 'name': 'send_input', 'arguments': '{}'}}) + '\n')
        self.command('save', UID)
        with self.assertRaisesRegex(native.ArchiveError, 'multi-agent version other than v2'):
            self.command('restore', UID, '--as-copy')

    def test_copy_refuses_side_chat_sub_agent(self):
        child = self.base / 'child-rollout'
        child.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': CHILD, 'session_id': CHILD, 'forked_from_id': OTHER, 'attached_thread': True,
            'multi_agent_version': 'v2'}}) + '\n')
        root = self.base / 'root-rollout'
        root.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}) + '\n')
        manifest = {'id': UID, 'members': [UID, CHILD], 'rows': {}, 'files': {}}
        staged = {f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{UID}.jsonl': root,
                  f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{CHILD}.jsonl': child}
        with self.assertRaisesRegex(native.ArchiveError, f'{CHILD} is a side chat'):
            archive.codex_copy(manifest, staged, Path(tempfile.mkdtemp(dir=self.base)), RESTORE_MODE)

    def test_copy_checks_sub_agent_headers(self):
        root = self.base / 'root-rollout'
        root.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}) + '\n')
        manifest = {'id': UID, 'members': [UID, CHILD], 'rows': {}, 'files': {}}
        for payload, message in (({'id': OTHER, 'session_id': UID, 'parent_thread_id': UID}, 'Its header has the ID'),
                                 ({'id': CHILD, 'session_id': UID, 'parent_thread_id': UID,
                                   'history_base': {'thread_id': OTHER}}, 'Its history starts in another rollout')):
            with self.subTest(message):
                child = self.base / 'child-rollout'
                child.write_text(json.dumps({'type': 'session_meta', 'payload': {
                    **payload, 'multi_agent_version': 'v2'}}) + '\n')
                staged = {f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{UID}.jsonl': root,
                          f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{CHILD}.jsonl': child}
                with self.assertRaisesRegex(native.ArchiveError, f'{CHILD}.jsonl. {message}'):
                    archive.codex_copy(manifest, staged, Path(tempfile.mkdtemp(dir=self.base)), RESTORE_MODE)

    def test_copy_ignores_multi_agent_version_of_requested_session(self):
        # The requested session's header records the multi-agent version of the model that made it, even when the
        # session has no sub-agents.
        for version in ('v1', 'v2', None):
            with self.subTest(version=version):
                self.copy_one({'id': UID, 'session_id': UID, 'multi_agent_version': version})

    def test_copy_names_and_decompression_without_real_zstd(self):
        self.assertEqual(native.codex_copy_name(f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{UID}.jsonl.zst',
                                                {UID: OTHER}),
                         f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{OTHER}.jsonl')
        with patch.object(native.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(native.ArchiveError, 'need zstd'):
                self.copy_one(staged=b'x', suffix='.zst')
        failed = subprocess.CompletedProcess([], 1)
        with patch.object(native.shutil, 'which', return_value='/usr/bin/zstd'), \
                patch.object(native.subprocess, 'run', return_value=failed):
            with self.assertRaisesRegex(native.ArchiveError, 'zstd could not decompress'):
                self.copy_one(staged=b'x', suffix='.zst')

    @unittest.skipUnless(os.name == 'nt' and shutil.which('powershell'), 'Windows PowerShell only')
    def test_windows_command_keeps_quotes_in_powershell(self):
        argument = "it's it\u2018s it\u2019s it\u201as it\u201bs"
        command = archive.shell_command([sys.executable, '-c', 'import sys, json; print(json.dumps(sys.argv[1:]))',
                                         argument], True)
        result = subprocess.run(['powershell', '-NoProfile', '-Command', command], capture_output=True, text=True,
                                check=True, encoding='utf-8')
        self.assertEqual(json.loads(result.stdout), [argument])

    def test_posix_command_quotes_every_argument(self):
        self.assertEqual(archive.shell_command(['codex', '%self', '=ls', 'a b', "it's"], False),
                         "codex '%self' '=ls' 'a b' 'it'\"'\"'s'")
        self.assertEqual(archive.shell_command(['/x y/python', 'a'], False), "'/x y/python' 'a'")

    def test_posix_command_keeps_arguments_in_sh_and_zsh(self):
        arguments = ["it's", '/tmp/"q"', '%self', '=ls', 'x==ls', 'a=b', '$HOME *']
        command = archive.shell_command(['printf', '%s\\n', *arguments], False)
        for shell in (['sh', '-c'], ['zsh', '-f', '-o', 'magic_equal_subst', '-c']):
            with self.subTest(shell=shell[0]):
                if os.name == 'nt' or not shutil.which(shell[0]):
                    self.skipTest(f'needs {shell[0]}')
                result = subprocess.run([*shell, command], capture_output=True, text=True, check=True)
                self.assertEqual(result.stdout.splitlines(), arguments)

    @unittest.skipUnless(shutil.which('fish'), 'needs fish')
    def test_posix_command_keeps_arguments_in_fish(self):
        # Every argument that native.shell_safe accepts for POSIX comes through fish unchanged.
        arguments = ["it's", 'it\u2019s', '/tmp/"q"', "/tmp/a'b'; echo INJECTED; #", '$HOME (x) *', '%self', '=ls']
        for argument in arguments:
            with self.subTest(argument=argument):
                self.assertTrue(native.shell_safe(argument, False))
                command = archive.shell_command([sys.executable, '-c', 'import sys, json; print(json.dumps(sys.argv[1:]))',
                                                 argument], False)
                result = subprocess.run(['fish', '--no-config', '-c', command], capture_output=True, text=True,
                                        check=True, encoding='utf-8')
                self.assertEqual(json.loads(result.stdout), [argument])

    @unittest.skipUnless(os.name == 'nt' and shutil.which('powershell'), 'Windows PowerShell')
    def test_windows_shell_safe_matches_powershell(self):
        # What native.shell_safe accepts comes through Windows PowerShell intact, and what its trailing-backslash
        # rule refuses does not.
        candidates = ['a\\b', 'my model\\', 'a\\', 'x y\\z', 'x y\\\\', 'C:\\x y\\', 'it"s', 'a b']
        accepted = [text for text in candidates if native.shell_safe(text, True)]
        self.assertIn('a\\b', accepted)
        command = archive.shell_command([sys.executable, '-c', 'import sys, json; print(json.dumps(sys.argv[1:]))',
                                         *accepted], True)
        result = subprocess.run(['powershell', '-NoProfile', '-Command', command], capture_output=True, text=True,
                                check=True, encoding='utf-8')
        self.assertEqual(json.loads(result.stdout), accepted)
        for refused in ('my model\\', 'C:\\x y\\'):
            with self.subTest(refused=refused):
                self.assertFalse(native.shell_safe(refused, True))
                command = archive.shell_command([sys.executable, '-c', 'import sys, json; print(json.dumps(sys.argv[1:]))',
                                                 refused, 'next'], True)
                result = subprocess.run(['powershell', '-NoProfile', '-Command', command], capture_output=True,
                                        text=True, check=True, encoding='utf-8')
                self.assertNotEqual(json.loads(result.stdout), [refused, 'next'])

    def test_shell_safe_refuses_trailing_backslash_with_whitespace_on_windows(self):
        self.assertFalse(native.shell_safe('my model\\', True))
        self.assertTrue(native.shell_safe('my\\model', True))
        self.assertTrue(native.shell_safe('model\\', True))

    def test_windows_command_doubles_every_single_quote(self):
        command = archive.shell_command(['codex', "it's", 'it\u2018s it\u2019s it\u201as it\u201bs'], True)
        self.assertEqual(command, "& 'codex' 'it''s' 'it\u2018\u2018s it\u2019\u2019s it\u201a\u201as it\u201b\u201bs'")

    def test_copy_refuses_side_chat(self):
        with self.assertRaisesRegex(native.ArchiveError, f'{UID} is a side chat of the Codex session {OTHER}'):
            self.copy_one({'id': UID, 'session_id': UID, 'forked_from_id': OTHER, 'attached_thread': True})
        for source in (None, '\x1b]0;title\x07'):
            with self.subTest(source=source):
                with self.assertRaisesRegex(native.ArchiveError, f'{UID} is a side chat. --as-copy cannot.*'
                                            'Restore into a fresh profile instead'):
                    self.copy_one({'id': UID, 'session_id': UID, 'forked_from_id': source, 'attached_thread': True})
        self.copy_one({'id': UID, 'session_id': UID, 'forked_from_id': OTHER, 'attached_thread': False})

    def test_copy_names_requested_session_for_foreign_sub_agent(self):
        path = self.base / 'child-rollout'
        path.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': CHILD, 'session_id': UID, 'parent_thread_id': OTHER, 'multi_agent_version': 'v2'}}) + '\n')
        root = self.base / 'root-rollout'
        root.write_text(json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}) + '\n')
        scratch = self.base / 'copy-scratch'
        scratch.mkdir()
        manifest = {'id': UID, 'members': [UID, CHILD], 'rows': {}, 'files': {}}
        staged = {f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{UID}.jsonl': root,
                  f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{CHILD}.jsonl': path}
        with self.assertRaisesRegex(native.ArchiveError, f'session {UID} has the sub-agent {CHILD}, whose header'):
            archive.codex_copy(manifest, staged, scratch, RESTORE_MODE)

    def test_codex_restore_differing_rows_suggest_copy(self):
        self.codex_family()
        self.command('save', UID)
        with contextlib.closing(sqlite3.connect(self.a / '.codex/goals_1.sqlite')) as db, db:
            db.execute('update thread_goals set tokens_used=99 where thread_id=?', (UID,))
        with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision .* Save it instead, or '
                                    'restore into a fresh profile.*CODEX_HOME') as raised:
            self.command('restore', UID)
        self.assertNotIn('--as-copy', str(raised.exception))
        self.forget_receipts()
        with self.assertRaisesRegex(native.ArchiveError, f'thread_goals data differs.*restore {UID} --as-copy'):
            self.command('restore', UID)
        self.copy_id(self.command('restore', UID, '--as-copy'))

    def test_codex_restore_of_held_revision_without_local_session_suggests_copy(self):
        # Save cannot help when this machine has no rollout of the session, only a changed row.
        folder, _ = self.codex_family()
        self.command('save', UID)
        for path in list(folder.glob('rollout-*')):
            path.unlink()
        with contextlib.closing(sqlite3.connect(self.a / '.codex/goals_1.sqlite')) as db, db:
            db.execute('update thread_goals set tokens_used=99 where thread_id=?', (UID,))
        with self.assertRaisesRegex(native.ArchiveError, f'thread_goals.*restore {UID} --as-copy') as raised:
            self.command('restore', UID)
        self.assertNotIn('Save it instead', str(raised.exception))

    def test_codex_restore_conflicting_row_suggests_copy(self):
        self.codex_family()
        self.command('save', UID)
        self.at(self.b)
        self.init_codex(self.b)
        with contextlib.closing(sqlite3.connect(self.b / '.codex/goals_1.sqlite')) as db, db:
            db.execute('insert into thread_goals values (?,?)', (UID, 99))
        with self.assertRaisesRegex(native.ArchiveError, f'Conflicting local thread_goals.*restore {UID} --as-copy'):
            self.command('restore', UID)
        self.assertEqual(list((self.b / '.codex').rglob('rollout-*')), [])

    def test_copy_names_root_of_nested_sub_agent(self):
        with self.assertRaisesRegex(native.ArchiveError, f'session {OTHER}. .* On the machine that saved {UID}, '
                                    f'save {OTHER}. Then restore {OTHER} here'):
            self.copy_one({'id': UID, 'session_id': OTHER, 'parent_thread_id': CHILD})

    def test_copy_refuses_parent_id_that_is_not_a_uuid(self):
        with self.assertRaisesRegex(native.ArchiveError, 'rollout-.*jsonl. A Codex rollout header has a parent .* not a UUID'):
            self.copy_one({'id': UID, 'session_id': UID, 'parent_thread_id': '\x1b]0;title\x07'})

    def test_restore_as_copy_of_fork(self):
        fork = '66666666-2222-4333-8444-555555555555'
        image = f'/home/me/.codex/generated_images/{UID}/cat.png'
        self.codex_rollout(fork, {'session_id': fork, 'forked_from_id': UID}, [{'type': 'x', 'payload': {'path': image}}])
        self.command('save', fork)
        new_id = self.copy_id(self.command('restore', fork, '--as-copy'))
        copy, = (self.a / '.codex/sessions').rglob(f'rollout-*{new_id}.jsonl')
        rows = [json.loads(line) for line in copy.read_text().splitlines()]
        self.assertEqual(rows[0]['payload'], {'id': new_id, 'session_id': new_id, 'forked_from_id': UID})
        self.assertEqual(rows[2]['payload']['path'], image)

    def test_restore_as_copy_refuses_other_tools(self):
        self.claude()
        self.command('save', UID)
        with self.assertRaisesRegex(native.ArchiveError, f'{UID} is from Claude Code'):
            self.command('restore', UID, '--as-copy')
        data = self.a / '.gemini/antigravity-cli/conversations' / (CHILD + '.db')
        data.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(data)) as db, db:
            db.execute('create table steps(marker text)')
        self.command('save', CHILD, '--model', 'gemini-4-neon-low', '--effort', 'low')
        with self.assertRaisesRegex(native.ArchiveError, f'{CHILD} is from Antigravity'):
            self.command('restore', CHILD, '--as-copy')

    def save_with_settings(self, uid, model, effort):
        # Writes an archive with settings that save refuses.
        with patch.object(native, 'resume_args', return_value=[]):
            self.command('save', uid, f'--model={model}', f'--effort={effort}')

    def test_restore_as_copy_checks_settings_before_installing(self):
        folder, _ = self.codex_family()
        self.save_with_settings(UID, 'test-model', 'Not An Effort')
        before = sorted(path.name for path in folder.iterdir())
        with self.assertRaisesRegex(native.ArchiveError, 'Invalid codex reasoning effort'):
            self.command('restore', UID, '--as-copy')
        self.assertEqual(sorted(path.name for path in folder.iterdir()), before)

    def test_restore_installs_archive_whose_model_this_shell_cannot_keep(self):
        windows = os.name == 'nt'
        for index, (model, kept) in enumerate((('a\\b', windows), ('a"b', not windows))):
            for as_copy in (False, True):
                with self.subTest(model=model, as_copy=as_copy):
                    self.at(self.a)
                    uid = f'5555555{index}-2222-4333-8444-55555555555{int(as_copy)}'
                    self.codex_rollout(uid, {'session_id': uid, 'cwd': '/repo'})
                    self.save_with_settings(uid, model, 'high')
                    self.at(self.b)
                    with contextlib.suppress(FileExistsError):
                        self.init_codex(self.b)
                    output = self.command('restore', uid, *(['--as-copy'] if as_copy else []))
                    self.at(self.a)
                    self.assertIn('Restored codex', output)
                    command = output.splitlines()[-1]
                    args = re.findall("'((?:[^']|'')*)'", command) if windows else shlex.split(command)
                    if kept:
                        self.assertEqual(args[args.index('--model') + 1], model)
                        self.assertNotIn('Archived model', output)
                    else:
                        self.assertNotIn('--model', args)
                        self.assertIn("The command below does not include the archived model, because this machine's "
                                      'shell can change the model name in a command. After the CLI starts, choose the '
                                      'archived model in the CLI. The effort in the command is the effort recorded '
                                      'with the archived model.', output)
                        self.assertEqual('so that message runs on another model' in output, as_copy)
                        self.assertIn(f'\nArchived model: {model}\n', output)
                        self.assertLess(output.index('Archived model'), output.index(command))

    def test_note_mentions_effort_only_when_the_command_has_one(self):
        model = 'a"b' if os.name == 'nt' else 'a\\b'
        self.codex_rollout(UID, {'session_id': UID})
        self.save_with_settings(UID, model, 'model-default')
        self.at(self.b)
        self.init_codex(self.b)
        output = self.command('restore', UID)
        self.assertIn(f'choose the archived model in the CLI.\nArchived model: {model}\n', output)

    def test_restore_still_refuses_other_bad_settings_before_installing(self):
        cases = (('x\u2019y', 'high', 'Invalid model'), ('-x', 'high', 'Invalid model'),
                 ('\x1b[31m', 'high', 'Invalid model'), ('test-model', 'Not An Effort', 'Invalid codex reasoning effort'))
        for index, (model, effort, message) in enumerate(cases):
            with self.subTest(model=model, effort=effort):
                self.at(self.a)
                uid = f'6666666{index}-2222-4333-8444-555555555555'
                self.codex_rollout(uid, {'session_id': uid})
                self.save_with_settings(uid, model, effort)
                self.at(self.b)
                with contextlib.suppress(FileExistsError):
                    self.init_codex(self.b)
                with self.assertRaisesRegex(native.ArchiveError, message):
                    self.command('restore', uid)
                self.assertEqual(list((self.b / '.codex').rglob(f'rollout-*{uid}*')), [])
                self.at(self.a)

    def test_resume_command_keeps_the_model_per_shell(self):
        for model, posix, windows in (('a"b', True, False), ('a\\b', False, True), ('gpt-5', True, True)):
            with self.subTest(model=model):
                self.assertEqual(native.resume_command('codex', UID, model, 'high', False)[1], posix)
                self.assertEqual(native.resume_command('codex', UID, model, 'high', True)[1], windows)
        self.assertEqual(native.resume_command('codex', UID, 'a"b', 'high', True)[0],
                         ['codex', 'resume', UID, '-c', 'model_reasoning_effort="high"'])
        for model in (None, 'a\x00b', ' x'):
            with self.subTest(model=model), self.assertRaises(native.ArchiveError):
                native.resume_command('codex', UID, model, 'high', False)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd unavailable')
    def test_restore_as_copy_of_compressed_rollout(self):
        folder, _ = self.codex_family()
        for path in folder.glob('rollout-*.jsonl'):
            subprocess.run(['zstd', '-q', '--rm', str(path)], check=True)
        self.command('save', UID)
        new_id = self.copy_id(self.command('restore', UID, '--as-copy'))
        copy, = folder.glob(f'rollout-*{new_id}.jsonl')
        self.assertEqual(json.loads(copy.read_text().splitlines()[0])['payload']['id'], new_id)

    @unittest.skipUnless(shutil.which('zstd'), 'zstd unavailable')
    def test_copy_refuses_truncated_compressed_rollout(self):
        source = self.base / 'rollout.jsonl'
        rows = [{'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}]
        rows += [{'type': 'x', 'n': i} for i in range(20000)]
        source.write_bytes(b''.join(json.dumps(row).encode() + b'\n' for row in rows))
        subprocess.run(['zstd', '-q', str(source)], check=True)
        with self.assertRaisesRegex(native.ArchiveError, f'rollout sessions/.*{UID}.jsonl.zst. zstd could not decompress'):
            self.copy_one(staged=Path(str(source) + '.zst').read_bytes()[:-50], suffix='.zst')

    @unittest.skipUnless(shutil.which('zstd'), 'zstd unavailable')
    def test_restore_as_copy_without_zstd(self):
        folder, _ = self.codex_family()
        for path in folder.glob('rollout-*.jsonl'):
            subprocess.run(['zstd', '-q', '--rm', str(path)], check=True)
        self.command('save', UID)
        before = sorted(path.name for path in folder.iterdir())
        with patch.object(native.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(native.ArchiveError, 'need zstd'):
                self.command('restore', UID, '--as-copy')
        self.assertEqual(sorted(path.name for path in folder.iterdir()), before)

    def copy_one(self, header=None, records=(), staged=None, suffix='', rows=None, folder='sessions/2026/12/01/',
                 extra=None, mode=None):
        mode = mode or RESTORE_MODE
        path = self.base / 'staged-rollout'
        if staged is None:
            lines = [{'type': 'session_meta', 'payload': header}, *records]
            staged = ''.join(json.dumps(line) + '\n' for line in lines).encode()
        path.write_bytes(staged)
        manifest = {'id': UID, 'members': [UID], 'rows': {} if rows is None else rows, 'files': {}, **(extra or {})}
        scratch = Path(tempfile.mkdtemp(dir=self.base))
        return archive.codex_copy(
            manifest, {f'{folder}rollout-2026-12-01T12-34-56-{UID}.jsonl{suffix}': path}, scratch, mode)[:2]

    def test_copy_manifest_has_no_copy_link(self):
        # The archived copied_from lists what the original comes from, not what the copy comes from.
        manifest, _ = self.copy_one({'id': UID, 'session_id': UID}, extra={'copied_from': [OTHER]})
        self.assertNotIn('copied_from', manifest)

    def test_copy_refuses_rollout_of_another_session(self):
        with self.assertRaisesRegex(native.ArchiveError, f'Its header has the ID .{CHILD}., not {UID}'):
            self.copy_one({'id': CHILD, 'session_id': CHILD})

    def test_copy_refuses_header_id_it_cannot_rewrite(self):
        escaped = '"\\u0031' + UID[1:] + '"'
        plain = '"' + UID + '"'
        for field in ('id', 'session_id'):
            with self.subTest(field):
                header = {'id': plain, 'session_id': plain}
                header[field] = escaped
                line = '{"type":"session_meta","payload":{"id":%(id)s,"session_id":%(session_id)s}}\n' % header
                with self.assertRaisesRegex(native.ArchiveError, 'ID from the original in a form that --as-copy cannot replace. Restore into a fresh profile'):
                    self.copy_one(staged=line.encode())

    def test_copy_refuses_escaped_window_id_outside_header(self):
        window = CHILD_WINDOW
        header = json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID,
                                                                 'context_window': {'window_id': window}}})
        event = '{"type":"event_msg","payload":{"window":"\\u0039' + window[1:] + '"}}'
        with self.assertRaisesRegex(native.ArchiveError, 'ID from the original in a form that --as-copy cannot replace. Restore into a fresh profile'):
            self.copy_one(staged=(header + '\n' + event + '\n').encode())

    def test_copy_skips_lines_that_are_not_records(self):
        header = json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}).encode() + b'\n'
        for line in (b'[]\n', b'1\n', b'{"type":"compacted","payload":"x"}\n'):
            with self.subTest(line):
                self.copy_one(staged=header + line)
        with self.patch_recursive_json():
            self.copy_one(staged=header + b'{"payload":"trigger_recursion"}\n')

    def test_copy_refuses_rollout_with_history_in_another(self):
        header = {'id': UID, 'session_id': UID, 'history_base': {'thread_id': OTHER, 'byte_offset': 10}}
        with self.assertRaisesRegex(native.ArchiveError, 'history starts in another rollout'):
            self.copy_one(header)

    def test_copy_rewrites_windows_image_path_in_nested_json(self):
        nested = json.dumps({'path': f'C:\\me\\generated_images\\{UID}\\cat.png'})
        manifest, copied = self.copy_one({'id': UID, 'session_id': UID},
                                         [{'type': 'x', 'payload': {'output': nested}}])
        output = json.loads(next(iter(copied.values())).read_text().splitlines()[1])['payload']['output']
        self.assertEqual(json.loads(output)['path'], f'C:\\me\\generated_images\\{manifest["id"]}\\cat.png')

    def test_copy_takes_window_ids_only_from_window_records(self):
        record = {'type': 'event_msg', 'payload': {'type': 'x', 'window_id': OTHER}}
        manifest, copied = self.copy_one({'id': UID, 'session_id': UID}, [record])
        line = next(iter(copied.values())).read_text().splitlines()[1]
        self.assertEqual(json.loads(line)['payload']['window_id'], OTHER)

    def test_copy_accepts_null_history_base(self):
        manifest, copied = self.copy_one({'id': UID, 'session_id': UID, 'history_base': None})
        self.assertIsNone(json.loads(next(iter(copied.values())).read_text().splitlines()[0])['payload']['history_base'])

    def test_rewrite_keeps_longer_hex_after_image_folder(self):
        line = json.dumps({'path': f'/x/generated_images/{UID}a/cat.png'}).encode() + b'\n'
        self.assertEqual(native.rewrite_codex_ids(line, {UID: OTHER}, {UID}), line)

    def test_copy_accepts_headers_and_records_without_ids(self):
        for header, records in (({'id': UID, 'session_id': UID, 'source': {'subagent': 'review'}}, []),
                                ({'id': UID, 'session_id': UID, 'context_window': {}},
                                 [{'type': 'compacted', 'payload': {'message': 'x'}}])):
            with self.subTest(header=header):
                self.copy_one(header, records)

    def test_copy_refuses_escaped_old_id_as_key(self):
        header = json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}})
        for event in ('{"type":"x","payload":{"\\u0031' + UID[1:] + '":1}}',
                      '{"type":"x","payload":{"list":["\\u0031' + UID[1:] + '"]}}'):
            with self.subTest(event=event), self.assertRaisesRegex(
                    native.ArchiveError, 'ID from the original in a form that --as-copy cannot replace'):
                self.copy_one(staged=(header + '\n' + event + '\n').encode())

    def test_rewrite_changes_only_generated_images_folders(self):
        for path, changed in ((f'/x/generated_images/{UID}/a.png', True),
                              (f'/srv/old_generated_images/{UID}/a.png', False),
                              (f'generated_images/{UID}/a.png', False)):
            with self.subTest(path=path):
                line = json.dumps({'path': path}).encode() + b'\n'
                rewritten = native.rewrite_codex_ids(line, {UID: OTHER}, {UID})
                self.assertEqual(rewritten != line, changed)

    def test_copy_refuses_table_that_is_not_rows(self):
        for rows in ({'thread_spawn_edges': 'x'}, {'thread_spawn_edges': [1]}):
            with self.subTest(rows=rows), self.assertRaisesRegex(native.ArchiveError, 'Unsupported native index'):
                self.copy_one({'id': UID, 'session_id': UID}, rows=rows)

    def test_copy_of_archived_session_rollout(self):
        manifest, copied = self.copy_one({'id': UID, 'session_id': UID}, folder='archived_sessions/')
        name, path = next(iter(copied.items()))
        self.assertEqual(name, f"archived_sessions/rollout-2026-12-01T12-34-56-{manifest['id']}.jsonl")
        self.assertEqual(json.loads(path.read_text().splitlines()[0])['payload']['id'], manifest['id'])

    def test_copy_refuses_files_other_than_rollouts_and_images(self):
        path = self.base / 'index'
        path.write_text('{}\n')
        scratch = self.base / 'copy-scratch'
        scratch.mkdir()
        manifest = {'id': UID, 'members': [UID], 'rows': {}, 'files': {}}
        with self.assertRaisesRegex(native.ArchiveError, 'cannot copy session_index.jsonl. It copies only rollouts'):
            archive.codex_copy(manifest, {'session_index.jsonl': path}, scratch, RESTORE_MODE)

    def test_copy_rewrites_whole_ids_in_a_line_it_cannot_parse(self):
        cut = ('{"type":"compacted","payload":{"thread_id":"' + UID + '","window_id":"' + CHILD_WINDOW).encode() + b'\n'
        header = json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'session_id': UID}}).encode() + b'\n'
        manifest, copied = self.copy_one(staged=header + cut)
        line = next(iter(copied.values())).read_bytes().splitlines()[1]
        self.assertEqual(line, cut.rstrip().replace(UID.encode(), manifest['id'].encode()))

    def test_copy_checks_requested_session_first(self):
        child = self.base / 'child-rollout'
        child.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': CHILD, 'session_id': OTHER, 'parent_thread_id': UID, 'multi_agent_version': 'v2'}}) + '\n')
        root = self.base / 'root-rollout'
        root.write_text(json.dumps({'type': 'session_meta', 'payload': {
            'id': UID, 'session_id': OTHER, 'parent_thread_id': OTHER}}) + '\n')
        scratch = self.base / 'copy-scratch'
        scratch.mkdir()
        manifest = {'id': UID, 'members': [UID, CHILD], 'rows': {}, 'files': {}}
        staged = {f'archived_sessions/rollout-2026-12-01T12-34-56-{CHILD}.jsonl': child,
                  f'sessions/2026/12/01/rollout-2026-12-01T12-34-56-{UID}.jsonl': root}
        with self.assertRaisesRegex(native.ArchiveError, f'{UID} is a sub-agent of the Codex session {OTHER}'):
            archive.codex_copy(manifest, staged, scratch, RESTORE_MODE)

    def test_agy_save_refusal_suggests_fresh_profile(self):
        data = self.a / '.gemini/antigravity-cli/conversations' / (UID + '.db')
        data.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(data)) as db, db:
            db.execute('create table steps(marker text)')
        self.command('save', UID, '--model', 'gemini-4-neon-low', '--effort', 'low')
        self.at(self.b)
        other = self.b / data.relative_to(self.a)
        other.parent.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(other)) as db, db:
            db.execute('create table steps(marker text)')
            db.execute("insert into steps values ('local')")
        with self.assertRaisesRegex(native.ArchiveError, f'cannot add this machine.s changes to {UID}.*different OS user') as raised:
            self.command('save', UID, '--model', 'gemini-4-neon-low', '--effort', 'low')
        self.assertNotIn('--as-copy', str(raised.exception))

    def test_agy_restore_conflicting_row_suggests_fresh_profile(self):
        root = self.a / '.gemini/antigravity-cli'
        (root / 'conversations').mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(root / 'conversations' / (UID + '.db'))) as db, db:
            db.execute('create table steps(marker text)')
        with contextlib.closing(sqlite3.connect(root / 'conversation_summaries.db')) as db, db:
            db.execute('create table conversation_summaries(conversation_id text primary key, '
                       'parent_conversation_id text, title text)')
            db.execute('insert into conversation_summaries values (?, ?, ?)', (UID, None, 'saved'))
        self.command('save', UID, '--model', 'gemini-4-neon-low', '--effort', 'low')
        self.at(self.b)
        other = self.b / '.gemini/antigravity-cli'
        other.mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(other / 'conversation_summaries.db')) as db, db:
            db.execute('create table conversation_summaries(conversation_id text primary key, '
                       'parent_conversation_id text, title text)')
            db.execute('insert into conversation_summaries values (?, ?, ?)', (UID, None, 'local'))
        with self.assertRaisesRegex(native.ArchiveError,
                                    'Conflicting local conversation_summaries.*different OS user') as raised:
            self.command('restore', UID)
        self.assertNotIn('--as-copy', str(raised.exception))

    def test_copy_refuses_rows_that_are_not_tables(self):
        with self.assertRaisesRegex(native.ArchiveError, 'Unsupported native index'):
            self.copy_one({'id': UID, 'session_id': UID}, rows=[])

    def test_copy_refuses_window_id_that_is_not_a_uuid(self):
        with self.assertRaisesRegex(native.ArchiveError, 'context window ID .* is not a UUID'):
            self.copy_one({'id': UID, 'session_id': UID, 'context_window': {'window_id': 'w-1'}})

    def test_copy_rewrites_only_whole_json_strings(self):
        escaped = json.dumps({'id': UID})
        quoted = '"' + UID
        manifest, copied = self.copy_one({'id': UID, 'session_id': UID},
                                         [{'type': 'x', 'payload': {'nested': escaped, 'quoted': quoted, 'list': [UID]}}])
        line = next(iter(copied.values())).read_text().splitlines()[1]
        self.assertEqual(json.loads(line)['payload'], {'nested': escaped, 'quoted': quoted, 'list': [manifest['id']]})

    def test_rewrite_matches_structural_replacement(self):
        # Random JSON with IDs as values, keys, and inside text, escapes, and nested JSON strings.
        # WINDOW is mapped but is not a thread, and UNMAPPED is not mapped, so image paths keep both.
        rng = random.Random(266)
        window, unmapped = '77777777-2222-4333-8444-555555555555', '66666666-2222-4333-8444-555555555555'
        threads = {UID, CHILD}
        old = [UID, CHILD, window, unmapped]
        ids = {UID: OTHER, CHILD: '88888888-2222-4333-8444-555555555555', window: '99999999-2222-4333-8444-555555555555'}
        def text():
            return rng.choice(['', 'a', '\\', '"', 'é', ' ', '\n', UID, CHILD, '\\"' + UID, UID + '"', json.dumps(UID),
                               '/x/generated_images/' + window + '/y', 'generated_images\\' + unmapped,
                               'generated_images/', 'generated_images\\', UID + 'a',
                               '/x/generated_images/' + UID + '/y', 'C:\\x\\generated_images\\' + CHILD,
                               json.dumps('C:\\generated_images\\' + UID), 'generated_images/' + UID + 'f'])
        def value(depth):
            kind = rng.randrange(6 if depth < 3 else 3)
            if kind == 0:
                return rng.choice(old)
            if kind == 1:
                return ''.join(text() for _ in range(rng.randrange(4)))
            if kind == 2:
                return rng.choice([1, None, True])
            if kind == 3:
                return [value(depth + 1) for _ in range(rng.randrange(3))]
            if kind == 4:
                return {rng.choice(old + ['k', 'q"']): value(depth + 1) for _ in range(rng.randrange(3))}
            return json.dumps(value(depth + 1))
        images = re.compile(r'(?<=[/\\])(generated_images(?:/|\\+))(' + native.UUID_PATTERN + r')(?![0-9a-f-])')
        def text_of(string):
            if string in ids:
                return ids[string]
            return images.sub(lambda match: match[1] + (ids[match[2]] if match[2] in threads else match[2]), string)
        def replace(item):
            if isinstance(item, dict):
                return {text_of(key): replace(val) for key, val in item.items()}
            if isinstance(item, list):
                return [replace(val) for val in item]
            return text_of(item) if isinstance(item, str) else item
        for _ in range(2000):
            record = {'payload': value(0)}
            line = json.dumps(record, ensure_ascii=rng.random() < 0.5, separators=rng.choice([None, (',', ':')]))
            line = line.encode() + b'\n'
            rewritten = native.rewrite_codex_ids(line, ids, threads)
            self.assertEqual(len(rewritten), len(line))
            self.assertEqual(json.loads(rewritten), replace(record))

    def test_restore_holds_profile_lock_while_fetching(self):
        self.claude()
        self.command('save', UID)
        self.at(self.b)
        git = archive.git
        attempts = []
        def fetch_under_lock(path, *args, **kwargs):
            if args[0] == 'fetch':
                try:
                    with archive.profile_lock(self.b / '.claude'):
                        attempts.append('acquired')
                except native.ArchiveError:
                    attempts.append('refused')
            return git(path, *args, **kwargs)
        with patch.object(archive, 'git', side_effect=fetch_under_lock):
            self.command('restore', UID)
        self.assertEqual(attempts, ['refused'])

    def test_read_record_retry_and_unreadable_files(self):
        record = self.a / 'record.json'
        record.write_text('{"sessionId": "' + UID + '"}')
        loads = json.loads
        calls = []
        def partial_first(text):
            calls.append(text)
            if len(calls) == 1:
                raise ValueError('partial record')
            return loads(text)
        with patch.object(native.json, 'loads', side_effect=partial_first), patch.object(native.time, 'sleep'):
            self.assertEqual(native.read_record(record), {'sessionId': UID})
        self.assertEqual(len(calls), 2)
        self.assertIsNone(native.read_record(self.a / 'missing.json'))
        record.write_text('[]')
        self.assertIs(native.read_record(record), native.UNREADABLE)
        record.write_text(' ' * (native.RECORD_LIMIT + 1) + '{}')
        self.assertIs(native.read_record(record), native.UNREADABLE)
        if hasattr(os, 'mkfifo'):
            fifo = self.a / 'fifo.json'
            os.mkfifo(fifo)
            self.assertIs(native.read_record(fifo), native.UNREADABLE)

    def test_persistent_capture_error_is_not_retried(self):
        root = self.a / '.claude/projects/-repo'
        root.mkdir(parents=True)
        (root / (UID + '.jsonl')).write_text(json.dumps({'sessionId': UID, 'type': 'assistant',
                                                         'message': {'model': 'test-model'}}) + '\n')
        with patch.object(archive, 'capture', wraps=archive.capture) as capture:
            with self.assertRaises(native.ArchiveError) as raised:
                self.command('save', UID)
        self.assertIn('Supply --effort', str(raised.exception))
        self.assertNotIn('changed during capture', str(raised.exception))
        self.assertEqual(capture.call_count, 1)

    def test_first_save_push_landed_before_disconnect(self):
        # Save checks whether a Claude Code transcript continues the archived one, but not a Codex rollout,
        # so only the receipt lets this save continue.
        transcript = self.codex()
        with self.push_then_disconnect():
            with self.assertRaises(subprocess.CalledProcessError):
                self.command('save', UID)
        landed = self.revision(f'refs/heads/sessions/codex/{UID}')
        with transcript.open('a') as stream:
            stream.write(json.dumps({'type': 'event_msg', 'payload': {'turn': 1}}) + '\n')
        self.command('save', UID)
        self.assertEqual(self.revision(f'refs/heads/sessions/codex/{UID}^'), landed)

    def test_failed_move_aside_returns_local_version(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        tasks = self.b / '.claude/tasks' / UID / 'list.json'
        tasks.parent.mkdir(parents=True)
        tasks.write_text('[]')
        replace = os.replace
        def in_use(source, target):
            if Path(source) == tasks.parent:
                raise PermissionError('in use')
            replace(source, target)
        with patch.object(archive.os, 'replace', side_effect=in_use):
            with self.assertRaisesRegex(native.ArchiveError, 'in use.*back in place'):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(tasks.read_text(), '[]')
        self.assertEqual(self.backups(self.b), [])

    def test_capture_check_error_counts_as_change(self):
        self.claude()
        discover = native.discover
        calls = []
        def vanish_during_first_check(*args):
            calls.append(args)
            if len(calls) == 2:
                raise FileNotFoundError('removed during capture')
            return discover(*args)
        with patch.object(native, 'discover', side_effect=vanish_during_first_check), \
                patch.object(archive, 'snapshot', wraps=archive.snapshot) as snapshot:
            self.command('save', UID)
        self.assertIn(('claude', UID), archive.refs(str(self.remote)))
        self.assertEqual(snapshot.call_count, 2)

    def test_file_gone_while_listing_is_retried(self):
        transcript = self.claude()
        discover = native.discover
        calls = []
        def vanish_while_listing(*args):
            calls.append(args)
            if len(calls) == 1:
                raise FileNotFoundError(2, 'No such file or directory', str(transcript.with_suffix('') / 'gone'))
            return discover(*args)
        with patch.object(native, 'discover', side_effect=vanish_while_listing), \
                patch.object(archive, 'snapshot', wraps=archive.snapshot) as snapshot:
            self.command('save', UID)
        self.assertIn(('claude', UID), archive.refs(str(self.remote)))
        self.assertEqual(snapshot.call_count, 2)

    def test_missing_program_while_listing_is_not_retried(self):
        self.claude()
        def missing_program(*args):
            raise FileNotFoundError(2, 'No such file or directory', 'zstd')
        with patch.object(native, 'discover', side_effect=missing_program), \
                patch.object(archive, 'snapshot', wraps=archive.snapshot) as snapshot:
            with self.assertRaises(FileNotFoundError) as raised:
                self.command('save', UID)
        self.assertNotIn('changed during capture', str(raised.exception))
        self.assertEqual(snapshot.call_count, 1)

    def test_compressed_rollout_without_zstd(self):
        rollout = self.codex()
        compressed = rollout.with_name(rollout.name + '.zst')
        rollout.rename(compressed)
        with patch.object(native.shutil, 'which', return_value=None), \
                patch.object(archive, 'snapshot', wraps=archive.snapshot) as snapshot:
            with self.assertRaisesRegex(native.ArchiveError, 'need zstd') as raised:
                self.command('save', UID)
        self.assertNotIn('changed during capture', str(raised.exception))
        self.assertEqual(snapshot.call_count, 1)

    def test_restore_replaces_version_with_same_transcript(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_bytes(transcript.read_bytes())
        extra = local.with_suffix('') / 'tool-results/local-only'
        extra.parent.mkdir(parents=True)
        extra.write_text('local only')
        self.command('restore', UID)
        backup, = self.backups(self.b)
        self.assertEqual((backup / extra.relative_to(self.b / '.claude')).read_text(), 'local only')
        self.assertFalse(extra.exists())

    def test_restore_moves_side_folders_without_transcript(self):
        self.claude()
        self.command('save', UID)
        self.at(self.b)
        tasks = self.b / '.claude/tasks' / UID / 'local-only.json'
        tasks.parent.mkdir(parents=True)
        tasks.write_text('[]')
        history = self.b / '.claude/file-history' / UID / 'edit@v1'
        history.parent.mkdir(parents=True)
        history.write_text('before edit')
        output = self.command('restore', UID)
        backup, = self.backups(self.b)
        self.assertIn(str(backup), output)
        self.assertEqual((backup / 'tasks' / UID / 'local-only.json').read_text(), '[]')
        self.assertEqual((backup / 'file-history' / UID / 'edit@v1').read_text(), 'before edit')
        self.assertFalse(tasks.exists())
        self.assertFalse(history.exists())

    def test_restore_project_differing_only_in_case(self):
        (self.base / 'CaseProbe').write_text('')
        if not (self.base / 'caseprobe').exists():
            self.skipTest('case-sensitive filesystem')
        root = self.a / '.claude/projects/-Repo'
        root.mkdir(parents=True)
        (root / (UID + '.jsonl')).write_text(json.dumps({'sessionId': UID, 'type': 'assistant', 'cwd': '/Repo',
                                                         'effort': 'high', 'message': {'model': 'test-model'}}) + '\n')
        self.command('save', UID)
        self.at(self.b)
        local = self.b / '.claude/projects/-repo' / (UID + '.jsonl')
        (local.with_suffix('') / 'tool-results').mkdir(parents=True)
        (local.with_suffix('') / 'tool-results/old').write_text('old')
        local.write_text('{"local": "b"}\n')
        self.command('restore', UID)
        backup, = self.backups(self.b)
        self.assertEqual((backup / 'projects/-repo' / (UID + '.jsonl')).read_text(), '{"local": "b"}\n')
        self.assertEqual((backup / 'projects/-repo' / UID / 'tool-results/old').read_text(), 'old')
        installed, = (self.b / '.claude/projects').glob('*/' + UID + '.jsonl')
        self.assertEqual(installed.read_bytes(), (root / (UID + '.jsonl')).read_bytes())
        self.assertIn('Restored', self.command('restore', UID))
        self.assertEqual(len(self.backups(self.b)), 1)

    def test_restore_refuses_link_in_side_folder(self):
        self.claude()
        self.command('save', UID)
        self.at(self.b)
        outside = self.b / 'outside'
        outside.mkdir()
        tasks = self.b / '.claude/tasks' / UID
        tasks.mkdir(parents=True)
        try:
            (tasks / 'link').symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        with self.assertRaisesRegex(native.ArchiveError, 'Refusing a link'):
            self.command('restore', UID)
        self.assertTrue((tasks / 'link').is_symlink())
        self.assertEqual(self.backups(self.b), [])

    def test_restore_ignores_folder_without_transcript_in_other_project(self):
        transcript = self.claude()
        stray = self.a / '.claude/projects/-other' / UID / 'tool-results/old'
        stray.parent.mkdir(parents=True)
        stray.write_text('left behind')
        self.command('save', UID)
        self.assertIn('Already saved', self.command('save', UID))
        self.assertIn('Restored', self.command('restore', UID))
        self.assertEqual(stray.read_text(), 'left behind')
        self.assertEqual(self.backups(self.a), [])

    def test_restore_reports_backup_when_receipt_fails(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        output = io.StringIO()
        with patch.object(archive, 'write_receipt', side_effect=OSError('disk full')):
            with patch.object(sys, 'argv', ['session-archive', 'restore', UID]), contextlib.redirect_stdout(output):
                with self.assertRaisesRegex(native.ArchiveError, 'disk full.*Run restore again'):
                    archive.main()
        backup, = self.backups(self.b)
        self.assertIn(f'Moving the previous local version of session {UID} to {backup}.', output.getvalue())
        self.command('restore', UID)
        self.assertEqual(self.backups(self.b), [backup])

    def test_transcript_that_continues_archive_without_receipt(self):
        for version in ('0', '2'):
            with self.subTest(protocol=version):
                self.setUp()
                transcript = self.claude()
                side = transcript.with_suffix('') / 'tool-results/output'
                side.parent.mkdir(parents=True)
                side.write_bytes(b'side ' + version.encode())
                self.command('save', UID)
                ref = f'refs/heads/sessions/claude/{UID}'
                first = self.revision(ref)
                prior_side = self.revision(f"{ref}:{hashlib.sha256(b'side ' + version.encode()).hexdigest()}")
                side.write_bytes(b'changed side ' + version.encode())
                with transcript.open('a') as stream:
                    stream.write('{"turn": "newer"}\n')
                for receipt in (self.a / '.local/state/session-archive').rglob(UID):
                    receipt.unlink()
                protocol = {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'protocol.version',
                            'GIT_CONFIG_VALUE_0': version}
                with patch.dict(os.environ, protocol):
                    with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision'):
                        self.command('restore', UID)
                    self.assertEqual(self.backups(self.a), [])
                    recording, missing = self.missing_after_push(first)
                    with recording:
                        self.command('save', UID)
                self.assertEqual(self.revision(f'{ref}^'), first)
                # The lineage check reads the manifest and transcript, not the other archived files.
                self.assertIn(prior_side, missing)

    def test_open_records_that_cannot_be_checked(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        registry = self.b / '.claude/sessions'
        registry.mkdir()
        finished = subprocess.Popen([sys.executable, '-c', 'pass'])
        finished.wait()
        (registry / f'{finished.pid}.json').write_text('{"sessionId": ')
        torn = registry / f'{os.getpid()}.json'
        torn.write_text('{"sessionId": ')
        for name in ('0.json', f'{2**31}.json', 'not-a-pid.json'):
            (registry / name).write_text('{"sessionId": ')
        no_pid = registry / 'no-pid.json'
        no_pid.write_text(json.dumps({'pid': 'unknown', 'sessionId': UID}))
        zero = registry / 'zero.json'
        zero.write_text(json.dumps({'pid': 0, 'sessionId': UID}))
        huge = registry / 'huge.json'
        huge.write_text(json.dumps({'pid': 2**31, 'sessionId': UID}))
        # A three-field Linux pidDomain names a PID namespace, here one this process cannot check.
        container = registry / 'container.json'
        container.write_text(json.dumps({'pid': 2**31 - 4, 'sessionId': UID, 'pidDomain': 'linux:0000:pid:[1]'}))
        expected = {torn.name, no_pid.name, zero.name, huge.name, container.name}
        if os.name != 'nt':
            # PID 1 runs on Linux and macOS. On macOS this process may not signal it. process_running
            # treats that as running. Some Linux sandboxes hide /proc/1.
            if not Path('/proc/self/stat').is_file() or os.access('/proc/1/stat', os.R_OK):
                (registry / 'init.json').write_text(json.dumps({'pid': 1, 'sessionId': UID}))
                expected.add('init.json')
        with patch.object(native.time, 'sleep'):
            with self.assertRaises(native.ArchiveError) as raised:
                self.command('restore', UID)
        self.assertEqual({name for name in os.listdir(registry) if str(registry / name) in str(raised.exception)},
                         expected)
        message = str(raised.exception)
        self.assertIn(f'{zero} (the record has no valid process ID)', message)
        self.assertIn(f'{torn} (the record cannot be read and process {os.getpid()} is running)', message)
        self.assertIn(f'{container} (process {2**31 - 4} belongs to another PID namespace', message)
        self.assertEqual(self.backups(self.b), [])

    def test_interrupt_after_move_returns_entry(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        replace = os.replace
        def interrupt_after_move(source, target):
            replace(source, target)
            if Path(source) == local:
                raise KeyboardInterrupt
        errors = io.StringIO()
        with patch.object(archive.os, 'replace', side_effect=interrupt_after_move):
            with contextlib.redirect_stderr(errors), self.assertRaises(KeyboardInterrupt):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(errors.getvalue(), '')
        self.assertEqual(self.backups(self.b), [])

    def test_restore_replaces_project_folder_without_transcript(self):
        transcript = self.claude()
        archived = transcript.with_suffix('') / 'tool-results/output'
        archived.parent.mkdir(parents=True)
        archived.write_text('archived')
        self.command('save', UID)
        self.at(self.b)
        local = self.b / archived.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('local')
        local.with_name('local-only').write_text('local only')
        self.command('restore', UID)
        self.assertEqual(local.read_text(), 'archived')
        self.assertFalse(local.with_name('local-only').exists())
        backup, = self.backups(self.b)
        folder = backup / local.parent.relative_to(self.b / '.claude')
        self.assertEqual((folder / 'output').read_text(), 'local')
        self.assertEqual((folder / 'local-only').read_text(), 'local only')

    def test_restore_checks_settings_before_moving(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        with patch.object(native, 'check_model', side_effect=native.ArchiveError('Invalid model in session settings.')):
            with self.assertRaisesRegex(native.ArchiveError, 'Invalid model'):
                self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertFalse((self.b / '.claude/session-archive-backups').exists())

    def test_restore_refuses_redirected_backup_folder(self):
        transcript = self.claude()
        self.command('save', UID)
        self.at(self.b)
        local = self.b / transcript.relative_to(self.a)
        local.parent.mkdir(parents=True)
        local.write_text('{"local": "b"}\n')
        elsewhere = self.b / 'elsewhere'
        elsewhere.mkdir()
        try:
            (self.b / '.claude/session-archive-backups').symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            self.skipTest('symlinks unavailable')
        with self.assertRaisesRegex(native.ArchiveError, 'redirected'):
            self.command('restore', UID)
        self.assertEqual(local.read_text(), '{"local": "b"}\n')
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_save_after_push_landed_before_disconnect(self):
        # Save checks whether a Claude Code transcript continues the archived one, but not a Codex rollout,
        # so only the receipt lets this save continue.
        transcript = self.codex()
        self.command('save', UID)
        with transcript.open('a') as stream:
            stream.write(json.dumps({'type': 'event_msg', 'payload': {'turn': 1}}) + '\n')
        with self.push_then_disconnect():
            with self.assertRaises(subprocess.CalledProcessError):
                self.command('save', UID)
        landed = self.revision(f'refs/heads/sessions/codex/{UID}')
        with transcript.open('a') as stream:
            stream.write(json.dumps({'type': 'event_msg', 'payload': {'turn': 2}}) + '\n')
        self.command('save', UID)
        self.assertEqual(self.revision(f'refs/heads/sessions/codex/{UID}^'), landed)

    def test_save_after_push_failed(self):
        transcript = self.claude()
        self.command('save', UID)
        first = self.revision(f'refs/heads/sessions/claude/{UID}')
        git = archive.git
        def refuse_push(path, *args, **kwargs):
            if args[0] == 'push':
                raise subprocess.CalledProcessError(128, ['git', 'push'])
            return git(path, *args, **kwargs)
        with transcript.open('a') as stream:
            stream.write('{"turn": 1}\n')
        self.assertEqual(self.receipt_text(self.a), first)
        with patch.object(archive, 'git', side_effect=refuse_push):
            with self.assertRaises(subprocess.CalledProcessError):
                self.command('save', UID)
        self.assertEqual(self.revision(f'refs/heads/sessions/claude/{UID}'), first)
        lines = self.receipt_text(self.a).split('\n')
        self.assertEqual(len(lines), 2)
        self.assertIn(first, lines)
        # Rewrite the transcript so that it no longer continues the archived one; only the receipt
        # then shows that this machine holds the archived revision.
        transcript.write_text(json.dumps({'sessionId': UID, 'type': 'assistant', 'cwd': '/repo', 'effort': 'high',
                                          'message': {'model': 'test-model'}, 'rewritten': True}) + '\n')
        with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision'):
            self.command('restore', UID)
        self.assertEqual(self.backups(self.a), [])
        with transcript.open('a') as stream:
            stream.write('{"turn": 2}\n')
        self.command('save', UID)
        self.assertEqual(self.revision(f'refs/heads/sessions/claude/{UID}^'), first)
        head = self.revision(f'refs/heads/sessions/claude/{UID}')
        self.assertEqual(self.receipt_text(self.a), head)
        receipt, = (self.a / '.local/state/session-archive').rglob(UID)
        receipt.write_text(f'{first}\n{head}')
        self.assertIn('Already saved', self.command('save', UID))
        self.assertEqual(self.receipt_text(self.a), head)

    def test_codex_children_and_goal(self):
        root = self.a / '.codex'
        folder = root / 'sessions/2026/12/01'
        folder.mkdir(parents=True)
        for uid in (UID, CHILD):
            path = folder / f'rollout-2026-12-01T12-34-56-{uid}.jsonl'
            path.write_text('\n'.join(json.dumps(row) for row in [
                {'type': 'session_meta', 'payload': {'id': uid, 'cwd': '/repo'}},
                {'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}]) + '\n')
        with contextlib.closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('create table thread_spawn_edges(parent_thread_id text,child_thread_id text)')
            db.execute('insert into thread_spawn_edges values (?,?)', (UID, CHILD))
        schema = 'create table thread_goals(thread_id text primary key, tokens_used integer)'
        with contextlib.closing(sqlite3.connect(root / 'goals_1.sqlite')) as db, db:
            db.execute(schema)
            db.execute('insert into thread_goals values (?,?)', (UID, 33))
            db.execute("insert into thread_goals values ('unrelated',100)")
        self.command('save', UID)
        self.at(self.b)
        target = self.b / '.codex'
        target.mkdir()
        with contextlib.closing(sqlite3.connect(target / 'goals_1.sqlite')) as db, db:
            db.execute(schema)
        with contextlib.closing(sqlite3.connect(target / 'state_5.sqlite')) as db, db:
            db.execute('create table thread_spawn_edges(parent_thread_id text,child_thread_id text)')
        command = self.command('restore', UID)
        self.assertIn('model_reasoning_effort', command)
        self.command('save', UID)
        manifest = self.archived_manifest(UID)
        self.assertEqual(set(manifest['members']), {UID, CHILD})
        with contextlib.closing(sqlite3.connect(target / 'goals_1.sqlite')) as db, db:
            self.assertEqual(db.execute('select * from thread_goals').fetchall(), [(UID, 33)])
        self.assertEqual(len(list(target.rglob('rollout-*.jsonl'))), 2)
        restored, = target.rglob(f'rollout-*-{UID}.jsonl')
        with restored.open('a') as stream:
            stream.write(json.dumps({'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}) + '\n')
        with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision .* Save it instead'):
            self.command('restore', UID)
        receipts = self.forget_receipts()
        with self.assertRaisesRegex(native.ArchiveError, 'differs.*CODEX_HOME'):
            self.command('restore', UID)
        self.restore_receipts(receipts)
        self.assertFalse((target / 'session-archive-backups').exists())
        self.command('save', UID)
        self.at(self.a)
        with self.assertRaisesRegex(native.ArchiveError, f'cannot add this machine.s changes to {UID}.*'
                                    'restore it into a fresh profile.*CODEX_HOME.*codex login.*'
                                    f'restore {UID} --as-copy.*If this machine has work in {UID} that is not in the '
                                    f'archive, tell Sean, then run save {UID} --as-copy'):
            self.command('save', UID)

    def test_agy_live_wal_and_model_override(self):
        root = self.a / '.gemini/antigravity-cli'
        data = root / 'conversations' / (UID + '.db')
        data.parent.mkdir(parents=True)
        transcript = root / 'brain' / UID / '.system_generated/logs/transcript.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{"type":"PLANNER_RESPONSE","model":"gemini-4-neon-low"}\n')
        db = sqlite3.connect(data)
        self.addCleanup(db.close)
        db.execute('pragma journal_mode=wal')
        db.execute('create table steps(marker text)')
        db.execute("insert into steps values ('saved from WAL')")
        db.commit()
        self.assertTrue(Path(str(data) + '-wal').is_file())
        self.command('save', UID)
        self.at(self.b)
        output = self.command('restore', UID)
        self.assertIn(archive.shell_command(['agy', '--conversation', UID, '--model', 'gemini-4-neon-low',
                                             '--effort', 'low'], os.name == 'nt'), output)
        Path(str(self.b / data.relative_to(self.a)) + '-wal').touch()
        self.command('restore', UID)
        with contextlib.closing(sqlite3.connect(self.b / data.relative_to(self.a))) as dest, dest:
            self.assertEqual(dest.execute('select marker from steps').fetchone(), ('saved from WAL',))
        with (self.b / transcript.relative_to(self.a)).open('a') as stream:
            stream.write('{"type":"PLANNER_RESPONSE","model":"gemini-4-neon-high"}\n')
        with self.assertRaisesRegex(native.ArchiveError, 'changed session .* after revision .* Save it instead'):
            self.command('restore', UID)
        self.forget_receipts()
        with self.assertRaisesRegex(native.ArchiveError, 'differs.*different OS user'):
            self.command('restore', UID)
        self.assertFalse((self.b / root.relative_to(self.a) / 'session-archive-backups').exists())

    def test_refuse_ambiguous_id_and_moving_files(self):
        primary = self.claude()
        with patch.object(archive, 'encode_file', wraps=archive.encode_file) as copy:
            original = copy._mock_wraps
            def racing(repo, stream, objects):
                pieces = original(repo, stream, objects)
                with primary.open('a') as writer:
                    writer.write('{}\n')
                return pieces
            copy.side_effect = racing
            with patch.object(archive.time, 'sleep') as sleep, patch.object(archive, 'CAPTURE_WAITS', (0.25, 0.75)):
                with self.assertRaisesRegex(native.ArchiveError, 'changed during capture'):
                    self.command('save', UID)
            self.assertEqual(copy.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.25, 0.75])
        self.assertFalse(archive.refs(str(self.remote)))
        other = self.a / '.gemini/antigravity-cli/conversations' / (UID + '.db')
        other.parent.mkdir(parents=True)
        other.touch()
        with self.assertRaisesRegex(native.ArchiveError, '2 local sessions'):
            self.command('save', UID)

    def test_private_remote_and_paths(self):
        for visibility in (b'PUBLIC', b'INTERNAL', b''):
            with patch.dict(os.environ, {'SESSION_ARCHIVE_REMOTE': 'git@github.com:someone/archive.git'}):
                with patch.object(archive, 'run', return_value=visibility) as run:
                    with self.assertRaisesRegex(native.ArchiveError, 'private'):
                        self.command('save', UID)
                    self.assertEqual(run.call_args.args[0][0], 'gh')
                    self.assertFalse(any('push' in args[0] for args, _ in run.call_args_list))
        for path in (f'brain/{UID}/../../.credentials.json', f'brain/{UID}/CON', '/etc/passwd'):
            with self.assertRaises(native.ArchiveError):
                native.is_allowed('agy', path, {UID}, None)
        self.assertFalse(native.is_allowed('agy', 'settings.json', {UID}, None))

    def test_failed_restore_removes_only_new_files(self):
        primary = self.claude()
        artifact = primary.parent / UID / 'tool-results/old'
        artifact.parent.mkdir(parents=True)
        artifact.write_text('keep')
        artifact.with_name('extra').write_text('fixture')
        self.command('save', UID)
        self.at(self.b)
        keep = self.b / artifact.relative_to(self.a)
        keep.parent.mkdir(parents=True)
        keep.write_text('keep')
        publish = archive.publish
        def fail_at_primary(path, source):
            if path.suffix == '.jsonl':
                raise OSError('interrupted restore')
            publish(path, source)
        with patch.object(archive, 'publish', side_effect=fail_at_primary):
            with self.assertRaisesRegex(OSError, 'interrupted restore'):
                self.command('restore', UID)
        self.assertFalse(keep.with_name('extra').exists())
        self.assertEqual(keep.read_text(), 'keep')
        self.command('restore', UID)
        keep.with_name('unarchived').write_text('local work')
        with self.assertRaisesRegex(native.ArchiveError, 'changed .* after revision'):
            self.command('restore', UID)

    def test_remote_redirect_and_manifest_size(self):
        self.claude()
        subprocess.run(['git', 'config', '--file', self.a / '.gitconfig',
                        'url.' + str(self.base / 'wrong') + '.pushInsteadOf', str(self.remote)], check=True)
        with self.assertRaisesRegex(native.ArchiveError, 'redirects'):
            self.command('save', UID)
        (self.a / '.gitconfig').unlink()
        with patch.object(archive, 'MANIFEST_LIMIT', 32):
            with self.assertRaisesRegex(native.ArchiveError, 'manifest size'):
                self.command('save', UID)
        self.assertEqual(archive.refs(str(self.remote)), {})

    def test_quoted_command_and_new_efforts(self):
        for effort in ('max', 'ultra'):
            argv = native.resume_args('codex', UID, 'example', effort)
            self.assertEqual(shlex.split(archive.shell_command(argv, False)), argv)
            self.assertIn(f"""'model_reasoning_effort="{effort}"'""", archive.shell_command(argv, True))
        self.assertIn("model ''Q", archive.shell_command(['agy', "model 'Q'"], True))
        self.assertNotIn('--effort', native.resume_args('agy', UID, 'fixed-model', 'model-default'))

    def test_profile_lock_serializes_installation(self):
        with archive.profile_lock(self.a):
            with self.assertRaisesRegex(native.ArchiveError, 'Another archive operation'):
                with archive.profile_lock(self.a):
                    self.fail('Acquired the occupied native profile')
        with archive.profile_lock(self.a):
            pass

    def test_distinct_profile_receipts(self):
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.a / 'one')}):
            one = archive.receipt_path('somewhere', 'claude', UID)
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(self.a / 'two')}):
            self.assertNotEqual(one, archive.receipt_path('somewhere', 'claude', UID))


    def test_codex_fork_excludes_parent_future(self):
        root = self.a / '.codex/sessions/2026/12/01'
        root.mkdir(parents=True)
        def record(ordinal, kind, **payload):
            return (json.dumps({'ordinal': ordinal, 'type': kind, 'payload': payload}) + '\n').encode()
        def history(uid):
            return root / f'rollout-2026-12-01T12-34-56-{uid}.jsonl'
        prefix = record(0, 'session_meta', id=CHILD) + record(1, 'turn_context', model='old', effort='high')
        history(CHILD).write_bytes(prefix + record(2, 'response_item', text='unrelated later turn'))
        base = dict(thread_id=CHILD, end_byte_offset=len(prefix), end_ordinal_exclusive=2)
        history(UID).write_bytes(record(2, 'session_meta', id=UID, history_base=base)
                                 + record(3, 'turn_context', model='new', effort='ultra'))
        self.command('save', UID)
        self.command('restore', UID)
        self.at(self.b)
        self.command('restore', UID)
        self.assertFalse((self.b / history(CHILD).relative_to(self.a)).exists())
        restored = self.b / history(UID).relative_to(self.a)
        rows = list(native.read_jsonl(restored))
        self.assertEqual([r['ordinal'] for r in rows], [0, 1, 2])
        self.assertNotIn('history_base', rows[0]['payload'])
        self.assertEqual([r['payload'].get('model') for r in rows], [None, 'old', 'new'])
        self.assertNotIn(b'unrelated later turn', restored.read_bytes())

    def test_save_retries_capture_while_session_writes(self):
        root = self.a / '.codex/sessions/2026/12/01'
        root.mkdir(parents=True)
        def record(ordinal, kind, **payload):
            return (json.dumps({'ordinal': ordinal, 'type': kind, 'payload': payload}) + '\n').encode()
        def history(uid):
            return root / f'rollout-2026-12-01T12-34-56-{uid}.jsonl'
        prefix = record(0, 'session_meta', id=CHILD) + record(1, 'turn_context', model='old', effort='high')
        history(CHILD).write_bytes(prefix)
        base = dict(thread_id=CHILD, end_byte_offset=len(prefix), end_ordinal_exclusive=2)
        history(UID).write_bytes(record(2, 'session_meta', id=UID, history_base=base)
                                 + record(3, 'turn_context', model='new', effort='high'))
        encode_file = archive.encode_file
        writes = []
        def write_during_first_capture(repo, stream, objects):
            pieces = encode_file(repo, stream, objects)
            if not writes:
                with history(UID).open('ab') as writer:
                    writer.write(record(4, 'response_item', text='written during capture'))
                writes.append(True)
            return pieces
        with patch.object(archive, 'encode_file', side_effect=write_during_first_capture):
            self.command('save', UID)
        self.at(self.b)
        self.command('restore', UID)
        self.assertIn(b'written during capture', (self.b / history(UID).relative_to(self.a)).read_bytes())

    def test_save_retries_capture_error_while_session_writes(self):
        transcript = self.claude()
        native_settings = native.native_settings
        def fail_during_write(tool, uid, primary, home):
            if not writes:
                writes.append(True)
                with transcript.open('a') as writer:
                    writer.write('{"turn": "written during capture"}\n')
                raise native.ArchiveError('Incomplete or invalid JSON record')
            return native_settings(tool, uid, primary, home)
        writes = []
        with patch.object(native, 'native_settings', side_effect=fail_during_write):
            self.command('save', UID)
        self.at(self.b)
        self.command('restore', UID)
        self.assertIn(b'written during capture', (self.b / transcript.relative_to(self.a)).read_bytes())

    def test_save_reports_last_error_when_session_keeps_changing(self):
        transcript = self.claude()
        def always_fail_during_write(tool, uid, primary, home):
            with transcript.open('a') as writer:
                writer.write('{"turn": "still writing"}\n')
            raise native.ArchiveError('Incomplete or invalid JSON record')
        with patch.object(native, 'native_settings', side_effect=always_fail_during_write):
            with self.assertRaisesRegex(native.ArchiveError, 'changed during capture.*Last error: Incomplete'):
                self.command('save', UID)

    def test_homes_env_overrides_and_empty_fallback(self):
        custom_claude = self.base / 'custom-claude'
        custom_codex = self.base / 'custom-codex'
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': str(custom_claude), 'CODEX_HOME': str(custom_codex)}):
            resolved = native.homes()
        self.assertEqual(resolved['claude'], custom_claude)
        self.assertEqual(resolved['codex'], custom_codex)

        self.claude()
        with patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': '', 'CODEX_HOME': ''}):
            resolved = native.homes()
            self.assertEqual(resolved['claude'], self.a / '.claude')
            self.assertEqual(resolved['codex'], self.a / '.codex')
            self.command('save', UID)
        self.assertIn(UID + '\tclaude\t', self.command('list'))

    def test_codex_dual_session_meta_and_invalid_first_meta(self):
        root = self.a / '.codex'
        folder = root / 'sessions/2026/12/01'
        folder.mkdir(parents=True)
        rollout = folder / f'rollout-2026-12-01T12-34-56-{UID}.jsonl'
        rollout.write_text('\n'.join(json.dumps(row) for row in [
            {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/child'}},
            {'type': 'session_meta', 'payload': {'id': CHILD, 'cwd': '/parent'}},
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
        ]) + '\n', encoding='utf-8')
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'high', '/child'))
        self.command('save', UID)
        self.at(self.b)
        output = self.command('restore', UID)
        self.assertIn("Source working directory: '/child'", output)
        self.at(self.a)

        for payload in (
            {'id': UID, 'cwd': ''},
            {'id': UID, 'cwd': '   '},
            {'id': UID, 'cwd': 123},
            {'id': UID, 'cwd': None},
            {'id': UID},
        ):
            with self.subTest(meta_payload=payload):
                rollout.write_text('\n'.join(json.dumps(row) for row in [
                    {'type': 'session_meta', 'payload': payload},
                    {'type': 'session_meta', 'payload': {'id': CHILD, 'cwd': '/parent'}},
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                ]) + '\n', encoding='utf-8')
                self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'high', None))

        rollout.write_text('\n'.join(json.dumps(row) for row in [
            {'type': 'turn_context', 'payload': {'id': UID, 'model': 'gpt-6.2', 'effort': 'high', 'cwd': '/newer'}},
            {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/initial'}},
        ]) + '\n', encoding='utf-8')
        with self.assertRaisesRegex(native.ArchiveError, 'Missing rollout metadata'):
            native.rollout_header(rollout)
        with self.assertRaisesRegex(native.ArchiveError, 'does not match'):
            native.native_settings('codex', UID, rollout, root)
        with self.assertRaisesRegex(native.ArchiveError, 'Missing rollout metadata'):
            self.command('save', UID)

        bad_cases = (
            (
                [
                    {'type': 'session_meta', 'payload': {'id': CHILD, 'cwd': '/other'}},
                    {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/parent'}},
                ],
                'Rollout identity differs',
            ),
            (
                [
                    {'type': 'session_meta', 'payload': {'id': None, 'cwd': '/other'}},
                    {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/parent'}},
                ],
                'Rollout identity differs',
            ),
            (
                [
                    {'type': 'session_meta', 'payload': None},
                    {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/parent'}},
                ],
                'Missing rollout metadata',
            ),
            (
                [
                    {'type': 'session_meta', 'payload': []},
                    {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/parent'}},
                ],
                'Missing rollout metadata',
            ),
            (
                [
                    {'type': 'session_meta', 'payload': 'not-a-dict'},
                    {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/parent'}},
                ],
                'Missing rollout metadata',
            ),
            (
                [
                    {'type': 'session_meta'},
                    {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/parent'}},
                ],
                'Missing rollout metadata',
            ),
            (
                [
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                ],
                'Missing rollout metadata',
            ),
        )
        for rows, save_pattern in bad_cases:
            with self.subTest(first_row=rows[0]):
                rollout.write_text('\n'.join(json.dumps(row) for row in rows) + '\n', encoding='utf-8')
                with self.assertRaisesRegex(native.ArchiveError, 'does not match'):
                    native.native_settings('codex', UID, rollout, root)
                with self.assertRaisesRegex(native.ArchiveError, save_pattern):
                    self.command('save', UID)

        for raw, pattern in (
            ('', 'Missing rollout metadata'),
            ('{broken\n', 'Incomplete or invalid JSON record'),
            ('123\n', 'Invalid record'),
            ('[]\n', 'Invalid record'),
        ):
            with self.subTest(raw=raw):
                rollout.write_text(raw, encoding='utf-8')
                with self.assertRaisesRegex(native.ArchiveError, pattern):
                    native.rollout_header(rollout)
                with self.assertRaisesRegex(native.ArchiveError, pattern):
                    self.command('save', UID)

        rollout.write_text('{"trigger_recursion": 1}\n', encoding='utf-8')
        with self.patch_recursive_json():
            with self.assertRaisesRegex(native.ArchiveError, 'Incomplete or invalid JSON record'):
                native.rollout_header(rollout)
            with self.assertRaisesRegex(native.ArchiveError, 'Incomplete or invalid JSON record'):
                self.command('save', UID)

        rollout.write_text(
            json.dumps({'type': 'session_meta', 'payload': {'id': CHILD, 'cwd': '/other'}}) + '\n{broken\n',
            encoding='utf-8',
        )
        with self.assertRaisesRegex(native.ArchiveError, 'does not match'):
            native.native_settings('codex', UID, rollout, root)

        rollout.write_text(
            json.dumps({'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/child'}})
            + '\n{"trigger_recursion": 1}\n',
            encoding='utf-8',
        )
        with self.patch_recursive_json():
            with self.assertRaisesRegex(native.ArchiveError, 'Incomplete or invalid JSON record'):
                native.native_settings('codex', UID, rollout, root)

    def test_codex_discover_and_standalone_reject_non_regular(self):
        root = self.a / '.codex'
        folder = root / 'sessions/2026/12/01'
        folder.mkdir(parents=True)
        rollout = folder / f'rollout-2026-12-01T12-34-56-{UID}.jsonl'
        rollout.mkdir()
        scratch = self.base / 'scratch'
        scratch.mkdir()
        with self.assertRaisesRegex(native.ArchiveError, 'Expected a regular file'):
            self.command('save', UID)
        with self.assertRaisesRegex(native.ArchiveError, 'Expected a regular file'):
            native.standalone_rollout(root, rollout, scratch, {})

    def test_codex_discover_and_standalone_reject_symlinks(self):
        root = self.a / '.codex'
        folder = root / 'sessions/2026/12/01'
        folder.mkdir(parents=True)
        scratch = self.base / 'scratch'
        scratch.mkdir()
        rollout = folder / f'rollout-2026-12-01T12-34-56-{UID}.jsonl'
        rollout.write_text('\n'.join(json.dumps(row) for row in [
            {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/repo'}},
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
        ]) + '\n', encoding='utf-8')
        outside = self.base / 'outside.jsonl'
        outside.write_text('not-json\n', encoding='utf-8')
        child_link = folder / f'rollout-2026-12-01T12-34-56-{CHILD}.jsonl'
        try:
            child_link.symlink_to(outside)
        except OSError as exc:
            self.skipTest(f'symlinks unavailable: {exc}')
        with contextlib.closing(sqlite3.connect(root / 'state_5.sqlite')) as db, db:
            db.execute('create table thread_spawn_edges(parent_thread_id text,child_thread_id text)')
            db.execute('insert into thread_spawn_edges values (?,?)', (UID, CHILD))
        with self.assertRaisesRegex(native.ArchiveError, 'Refusing a redirected path'):
            self.command('save', UID)
        with self.assertRaisesRegex(native.ArchiveError, 'Refusing a redirected path'):
            native.standalone_rollout(root, child_link, scratch, {})

        child_link.unlink()
        child_link.symlink_to(self.base / 'missing.jsonl')
        with self.assertRaisesRegex(native.ArchiveError, 'Refusing a redirected path'):
            self.command('save', UID)
        with self.assertRaisesRegex(native.ArchiveError, 'Refusing a redirected path'):
            native.standalone_rollout(root, child_link, scratch, {})

    def test_codex_standalone_rollout_malformed_inputs(self):
        root = self.a / '.codex'
        folder = root / 'sessions/2026/12/01'
        folder.mkdir(parents=True)
        scratch = self.base / 'scratch'
        scratch.mkdir()

        def record(ordinal, kind, **payload):
            return (json.dumps({'ordinal': ordinal, 'type': kind, 'payload': payload}) + '\n').encode()

        def history(uid):
            return folder / f'rollout-2026-12-01T12-34-56-{uid}.jsonl'

        for bad_base, pattern in (
            (True, 'Invalid Codex history prefix boundary'),
            ([], 'Invalid Codex history prefix boundary'),
            ('bad', 'Invalid Codex history prefix boundary'),
            ({}, 'Invalid Codex history prefix thread ID'),
            ({'thread_id': 'not-a-uuid'}, 'Invalid Codex history prefix thread ID'),
            ({'thread_id': CHILD}, 'Invalid Codex history prefix boundary'),
            ({'thread_id': CHILD, 'end_byte_offset': 10}, 'Invalid Codex history prefix boundary'),
            ({'thread_id': CHILD, 'end_byte_offset': True, 'end_ordinal_exclusive': 2}, 'Invalid Codex history prefix boundary'),
            ({'thread_id': CHILD, 'end_byte_offset': 0, 'end_ordinal_exclusive': 2}, 'Invalid Codex history prefix boundary'),
            ({'thread_id': CHILD, 'end_byte_offset': 10, 'end_ordinal_exclusive': True}, 'Invalid Codex history prefix boundary'),
            ({'thread_id': CHILD, 'end_byte_offset': 10, 'end_ordinal_exclusive': 0}, 'Invalid Codex history prefix boundary'),
        ):
            with self.subTest(bad_base=bad_base):
                history(UID).write_bytes(
                    record(0, 'session_meta', id=UID, history_base=bad_base)
                    + record(1, 'turn_context', model='gpt-6.2', effort='high')
                )
                with self.assertRaisesRegex(native.ArchiveError, pattern):
                    self.command('save', UID)

        prefix = record(0, 'session_meta', id=CHILD) + record(1, 'turn_context', model='old', effort='high')
        base = dict(thread_id=CHILD, end_byte_offset=len(prefix), end_ordinal_exclusive=2)
        for bad_segment, pattern in (
            (b'not-json\n', 'Incomplete or invalid JSON record'),
            (b'123\n', 'Invalid record'),
            ((json.dumps({'ordinal': True, 'type': 'turn_context', 'payload': {'model': 'old', 'effort': 'high'}}) + '\n').encode(),
             'Non-contiguous Codex history ordinals'),
        ):
            with self.subTest(bad_segment=bad_segment):
                bad_prefix = record(0, 'session_meta', id=CHILD) + bad_segment
                history(CHILD).write_bytes(bad_prefix)
                bad_base = dict(thread_id=CHILD, end_byte_offset=len(bad_prefix), end_ordinal_exclusive=2)
                history(UID).write_bytes(
                    record(2, 'session_meta', id=UID, history_base=bad_base)
                    + record(3, 'turn_context', model='new', effort='high')
                )
                with self.assertRaisesRegex(native.ArchiveError, pattern):
                    self.command('save', UID)

        bad_prefix = record(0, 'session_meta', id=CHILD) + b'{"trigger_recursion": 1}\n'
        history(CHILD).write_bytes(bad_prefix)
        bad_base = dict(thread_id=CHILD, end_byte_offset=len(bad_prefix), end_ordinal_exclusive=2)
        history(UID).write_bytes(
            record(2, 'session_meta', id=UID, history_base=bad_base)
            + record(3, 'turn_context', model='new', effort='high')
        )
        with self.patch_recursive_json():
            with self.assertRaisesRegex(native.ArchiveError, 'Incomplete or invalid JSON record'):
                self.command('save', UID)

        history(CHILD).write_bytes((json.dumps({'ordinal': 0, 'type': 'session_meta', 'payload': None}) + '\n').encode())
        history(UID).write_bytes(
            record(2, 'session_meta', id=UID, history_base=base)
            + record(3, 'turn_context', model='new', effort='high')
        )
        with self.assertRaisesRegex(native.ArchiveError, 'Missing rollout metadata'):
            self.command('save', UID)

        history(CHILD).unlink()
        decoy = folder / f'rollout-0000-bad-{CHILD}.jsonl'
        decoy_bytes = (
            (json.dumps({'ordinal': 0, 'type': 'session_meta', 'payload': {}}) + '\n').encode()
            + record(1, 'turn_context', model='wrong', effort='low')
        )
        decoy.write_bytes(decoy_bytes)
        decoy_base = dict(thread_id=CHILD, end_byte_offset=len(decoy_bytes), end_ordinal_exclusive=2)
        history(UID).write_bytes(
            record(2, 'session_meta', id=UID, history_base=decoy_base)
            + record(3, 'turn_context', model='new', effort='high')
        )
        with self.assertRaisesRegex(native.ArchiveError, 'Missing Codex history prefix'):
            self.command('save', UID)

        history(CHILD).write_bytes(prefix)
        history(UID).write_bytes(
            record(2, 'session_meta', id=UID, history_base=base)
            + record(3, 'turn_context', model='new', effort='high')
        )
        flattened = native.standalone_rollout(root, history(UID), scratch, {})
        self.assertEqual(native.native_settings('codex', UID, flattened, root), ('new', 'high', None))
        self.assertNotIn(b'wrong', flattened.read_bytes())

        non_rollout = folder / f'rollout-0000-bad-{UID}.jsonl'
        non_rollout.write_bytes(
            (json.dumps({'ordinal': 2, 'type': 'session_meta', 'payload': {'history_base': base}}) + '\n').encode()
            + record(3, 'turn_context', model='new', effort='high')
        )
        with self.assertRaisesRegex(native.ArchiveError, 'wrong thread ID'):
            native.standalone_rollout(root, non_rollout, scratch, {})

    def test_resume_args_rejects_unsafe_models(self):
        self.assertEqual(
            native.resume_args('codex', UID, 'anthropic/claude-opus-4-6[1m]', 'high'),
            ['codex', 'resume', UID, '--model', 'anthropic/claude-opus-4-6[1m]', '-c', 'model_reasoning_effort="high"'],
        )
        for bad_model in (
            None,
            123,
            '',
            '   ',
            '-flag',
            ' -flag',
            ' gpt-6.2 ',
            'gpt-6.2 ',
            'gpt-6.2\n',
            'a\x00b',
            'a\x1fb',
            'a\x7fb',
            'a\x85b',
            'a\x9bb',
            'a\x9fb',
            'a\u2028b',
            'a\u2029b',
            'a\u061cb',
            'a\u200eb',
            'a\u200fb',
            'a\u202ab',
            'a\u202eb',
            'a\u2066b',
            'a\u2069b',
            'a\ud800b',
            'a\udfffb',
            'x\u2018y',
            'x\u2019; calc; \u2018',
            'x\u201ay',
            'x\u201by',
        ):
            with self.subTest(bad_model=bad_model):
                with self.assertRaisesRegex(native.ArchiveError, 'Invalid model'):
                    native.resume_args('codex', UID, bad_model, 'high')
                # Restore checks with resume_command, and prints a model that it leaves out of the command.
                for windows in (False, True):
                    with self.assertRaisesRegex(native.ArchiveError, 'Invalid model'):
                        native.resume_command('codex', UID, bad_model, 'high', windows)

    def test_codex_effort_precedence_clearing_and_malformed_records(self):
        root = self.a / '.codex'
        folder = root / 'sessions/2026/12/01'
        folder.mkdir(parents=True)
        rollout = folder / f'rollout-2026-12-01T12-34-56-{UID}.jsonl'
        header = {'type': 'session_meta', 'payload': {'id': UID, 'cwd': '/repo'}}

        def write_rollout(*rows):
            rollout.write_text('\n'.join(json.dumps(row) for row in (header, *rows)) + '\n', encoding='utf-8')

        write_rollout(
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
            {'type': 'event_msg', 'payload': {
                'type': 'thread_settings_applied',
                'thread_settings': {
                    'model': 'gpt-6.2',
                    'collaboration_mode': {'settings': {'reasoning_effort': None}},
                },
            }},
        )
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', None, '/repo'))
        with self.assertRaisesRegex(native.ArchiveError, 'Supply --effort'):
            self.command('save', UID)

        for next_model in ('gpt-6.3', 'gpt-6.2'):
            with self.subTest(record='thread_settings_applied', next_model=next_model):
                write_rollout(
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                    {'type': 'event_msg', 'payload': {
                        'type': 'thread_settings_applied',
                        'thread_settings': {'model': next_model},
                    }},
                )
                self.assertEqual(native.native_settings('codex', UID, rollout, root), (next_model, None, '/repo'))

            with self.subTest(record='turn_context', next_model=next_model):
                write_rollout(
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                    {'type': 'turn_context', 'payload': {'model': next_model}},
                )
                self.assertEqual(native.native_settings('codex', UID, rollout, root), (next_model, None, '/repo'))

        write_rollout(
            {'type': 'turn_context', 'payload': {'model': ' gpt-6.2 ', 'effort': ' high ', 'cwd': ' /spaced dir '}},
        )
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'high', ' /spaced dir '))

        write_rollout(
            {'type': 'turn_context', 'payload': {'model': ' -flag', 'effort': 'high'}},
        )
        model, effort, _ = native.native_settings('codex', UID, rollout, root)
        self.assertEqual((model, effort), ('-flag', 'high'))
        with self.assertRaisesRegex(native.ArchiveError, 'Invalid model'):
            native.resume_args('codex', UID, model, effort)

        write_rollout(
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.3\n', 'effort': 'high'}},
        )
        with self.assertRaisesRegex(native.ArchiveError, 'Invalid model'):
            self.command('save', UID)

        write_rollout(
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.3', 'effort': 'low\r\n'}},
        )
        with self.assertRaisesRegex(native.ArchiveError, 'Invalid codex reasoning effort'):
            self.command('save', UID)

        write_rollout(
            {'type': 'turn_context', 'payload': {
                'model': 'gpt-6.2',
                'collaboration_mode': {'settings': {'reasoning_effort': 'xhigh'}},
            }},
        )
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'xhigh', '/repo'))

        write_rollout(
            {'type': 'event_msg', 'payload': {
                'type': 'thread_settings_applied',
                'thread_settings': {
                    'model': 'gpt-6.2',
                    'collaboration_mode': {'settings': {'reasoning_effort': ' medium '}},
                },
            }},
        )
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'medium', '/repo'))

        write_rollout(
            {'type': 'event_msg', 'payload': {
                'type': 'thread_settings_applied',
                'thread_settings': {'model': 'gpt-6.2', 'effort': 'low'},
            }},
        )
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'low', '/repo'))

        for precedence_row, expected_effort in (
            (
                {'type': 'event_msg', 'payload': {
                    'type': 'thread_settings_applied',
                    'thread_settings': {
                        'model': 'gpt-6.2',
                        'reasoning_effort': 'xhigh',
                        'effort': 'low',
                        'collaboration_mode': {'settings': {'reasoning_effort': 'medium'}},
                    },
                }},
                'xhigh',
            ),
            (
                {'type': 'event_msg', 'payload': {
                    'type': 'thread_settings_applied',
                    'thread_settings': {
                        'model': 'gpt-6.2',
                        'effort': 'low',
                        'collaboration_mode': {'settings': {'reasoning_effort': 'medium'}},
                    },
                }},
                'low',
            ),
            (
                {'type': 'turn_context', 'payload': {
                    'model': 'gpt-6.2',
                    'reasoning_effort': 'xhigh',
                    'effort': 'low',
                    'collaboration_mode': {'settings': {'reasoning_effort': 'medium'}},
                }},
                'low',
            ),
            (
                {'type': 'turn_context', 'payload': {
                    'model': 'gpt-6.2',
                    'reasoning_effort': None,
                    'collaboration_mode': {'settings': {'reasoning_effort': 'medium'}},
                }},
                'medium',
            ),
        ):
            with self.subTest(precedence_row=precedence_row):
                write_rollout(precedence_row)
                self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', expected_effort, '/repo'))

        for bad_primary in (None, '', '   ', 123):
            with self.subTest(record='turn_context', bad_primary=bad_primary):
                write_rollout(
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                    {'type': 'turn_context', 'payload': {
                        'model': 'gpt-6.2',
                        'effort': bad_primary,
                        'collaboration_mode': {'settings': {'reasoning_effort': 'high'}},
                    }},
                )
                self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', None, '/repo'))

            with self.subTest(record='thread_settings_applied', bad_primary=bad_primary):
                write_rollout(
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                    {'type': 'event_msg', 'payload': {
                        'type': 'thread_settings_applied',
                        'thread_settings': {
                            'model': 'gpt-6.2',
                            'reasoning_effort': bad_primary,
                            'effort': 'high',
                            'collaboration_mode': {'settings': {'reasoning_effort': 'high'}},
                        },
                    }},
                )
                self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', None, '/repo'))

            with self.subTest(record='thread_settings_effort_shadows_collab', bad_primary=bad_primary):
                write_rollout(
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                    {'type': 'event_msg', 'payload': {
                        'type': 'thread_settings_applied',
                        'thread_settings': {
                            'effort': bad_primary,
                            'collaboration_mode': {'settings': {'reasoning_effort': 'high'}},
                        },
                    }},
                )
                self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', None, '/repo'))

            for collab_clear in (
                {'type': 'turn_context', 'payload': {'collaboration_mode': {'settings': {'reasoning_effort': bad_primary}}}},
                {'type': 'event_msg', 'payload': {
                    'type': 'thread_settings_applied',
                    'thread_settings': {'collaboration_mode': {'settings': {'reasoning_effort': bad_primary}}},
                }},
            ):
                with self.subTest(collab_clear=collab_clear):
                    write_rollout(
                        {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                        collab_clear,
                    )
                    self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', None, '/repo'))

            for effort_clear in (
                {'type': 'turn_context', 'payload': {'effort': bad_primary}},
                {'type': 'turn_context', 'payload': {'model': None, 'effort': bad_primary}},
                {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'reasoning_effort': bad_primary}}},
                {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'model': None, 'reasoning_effort': bad_primary}}},
                {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'effort': bad_primary}}},
            ):
                with self.subTest(effort_clear=effort_clear):
                    write_rollout(
                        {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                        effort_clear,
                    )
                    self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', None, '/repo'))

        for effort_only in (
            {'type': 'turn_context', 'payload': {'effort': 'low'}},
            {'type': 'turn_context', 'payload': {'model': None, 'effort': ' low '}},
            {'type': 'turn_context', 'payload': {'collaboration_mode': {'settings': {'reasoning_effort': 'low'}}}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'reasoning_effort': 'low'}}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'model': None, 'reasoning_effort': 'low'}}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'effort': 'low'}}},
            {'type': 'event_msg', 'payload': {
                'type': 'thread_settings_applied',
                'thread_settings': {'collaboration_mode': {'settings': {'reasoning_effort': 'low'}}},
            }},
        ):
            with self.subTest(effort_only=effort_only):
                write_rollout(
                    {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high'}},
                    effort_only,
                )
                self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'low', '/repo'))

        write_rollout(
            {'type': 'turn_context', 'payload': {'model': 'gpt-6.2', 'effort': 'high', 'cwd': '/work'}},
            {'type': 'event_msg', 'payload': {
                'type': 'thread_settings_applied',
                'thread_settings': {'cwd': ' /settings dir '},
            }},
            {'type': 'turn_context', 'payload': {}},
            {'type': 'turn_context', 'payload': None},
            {'type': 'turn_context', 'payload': []},
            {'type': 'turn_context', 'payload': 'not-a-dict'},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied'}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': None}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': []}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': 'not-a-dict'}},
            {'type': 'event_msg', 'payload': {
                'type': 'agent_message',
                'thread_settings': {'model': 'wrong', 'reasoning_effort': 'low', 'cwd': '/bad'},
            }},
            {'type': 'response_item', 'payload': {'model': 'wrong', 'effort': 'low', 'cwd': '/bad'}},
            {'type': 'turn_context', 'payload': {'model': 123, 'effort': 'low', 'cwd': '/bad'}},
            {'type': 'turn_context', 'payload': {'model': '', 'effort': 'low', 'cwd': '/bad'}},
            {'type': 'turn_context', 'payload': {'model': '   ', 'effort': 'low', 'cwd': '/bad'}},
            {'type': 'turn_context', 'payload': {'cwd': 123}},
            {'type': 'turn_context', 'payload': {'cwd': ''}},
            {'type': 'turn_context', 'payload': {'cwd': '   '}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'cwd': 123}}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'cwd': ''}}},
            {'type': 'event_msg', 'payload': {'type': 'thread_settings_applied', 'thread_settings': {'cwd': '   '}}},
            {'type': 'turn_context', 'payload': {'collaboration_mode': 'not-a-dict'}},
            {'type': 'turn_context', 'payload': {'collaboration_mode': {'settings': 'not-a-dict'}}},
            {'type': 'turn_context', 'payload': {'collaboration_mode': {'settings': {'mode': 'default'}}}},
            {'type': 'event_msg', 'payload': {
                'type': 'thread_settings_applied',
                'thread_settings': {'collaboration_mode': {'settings': {'mode': 'default'}}},
            }},
        )
        self.assertEqual(native.native_settings('codex', UID, rollout, root), ('gpt-6.2', 'high', ' /settings dir '))

    def test_claude_settings_validation_and_whitespace(self):
        root = self.a / '.claude'
        project = root / 'projects/-repo'
        project.mkdir(parents=True)
        transcript = project / (UID + '.jsonl')

        def write_transcript(*rows):
            transcript.write_text('\n'.join(json.dumps(row) for row in rows) + '\n', encoding='utf-8')

        write_transcript(
            {'sessionId': UID, 'type': 'assistant', 'cwd': ' /spaced dir ', 'effort': ' high ',
             'message': {'model': ' claude-opus-4-6 '}},
            {'sessionId': UID, 'type': 'assistant', 'isSidechain': True, 'cwd': '/worktree', 'effort': 'low',
             'message': {'model': 'claude-haiku-4-5'}},
            {'sessionId': UID, 'type': 'assistant', 'cwd': 123, 'message': {'model': 123}},
            {'sessionId': UID, 'type': 'assistant', 'cwd': '', 'message': {'model': ''}},
            {'sessionId': UID, 'type': 'assistant', 'cwd': '   ', 'message': {'model': '   '}},
            {'sessionId': UID, 'type': 'assistant', 'message': {'model': '<synthetic>'}},
            {'sessionId': UID, 'type': 'assistant', 'message': {'model': ' <synthetic>'}},
            {'sessionId': UID, 'type': 'assistant', 'message': None},
            {'sessionId': UID, 'type': 'assistant', 'message': []},
            {'sessionId': UID, 'type': 'assistant', 'message': 'not-a-dict'},
        )
        self.assertEqual(native.native_settings('claude', UID, transcript, root), ('claude-opus-4-6', 'high', ' /spaced dir '))

        for bad_effort in (None, '', '   ', 123):
            with self.subTest(bad_effort=bad_effort):
                write_transcript(
                    {'sessionId': UID, 'type': 'assistant', 'cwd': '/repo', 'effort': 'high',
                     'message': {'model': 'claude-opus-4-6'}},
                    {'sessionId': UID, 'type': 'assistant', 'effort': bad_effort,
                     'message': {'model': 'claude-opus-4-6'}},
                )
                self.assertEqual(native.native_settings('claude', UID, transcript, root), ('claude-opus-4-6', None, '/repo'))
                with self.assertRaisesRegex(native.ArchiveError, 'Supply --effort'):
                    self.command('save', UID)

    def test_agy_settings_planner_response_and_summaries_validation(self):
        root = self.a / '.gemini/antigravity-cli'
        primary = root / 'conversations' / (UID + '.db')
        transcript = root / 'brain' / UID / '.system_generated/logs/transcript.jsonl'
        transcript.parent.mkdir(parents=True)

        def write_transcript(*rows):
            transcript.write_text('\n'.join(json.dumps(row) for row in rows) + '\n', encoding='utf-8')

        write_transcript(
            {'type': 'PLANNER_RESPONSE', 'model': ' gemini-4-neon-high '},
            {'type': 'USER_INPUT', 'model': 'gemini-4-neon-low'},
            {'type': 'TOOL_RESULT', 'model': 'claude-opus-5-5-medium'},
            {'type': 'PLANNER_RESPONSE', 'model': ''},
            {'type': 'PLANNER_RESPONSE', 'model': '   '},
            {'type': 'PLANNER_RESPONSE', 'model': 123},
        )
        self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-4-neon-high', 'high', None))

        write_transcript(
            {'type': 'USER_INPUT', 'model': 'gemini-4-neon-high'},
            {'type': 'GENERIC', 'model': 'claude-opus-5-5-low'},
        )
        self.assertEqual(native.native_settings('agy', UID, primary, root), (None, None, None))

        write_transcript(
            {'type': 'PLANNER_RESPONSE', 'model': 'gemini-4-neon-xhigh'},
            {'type': 'PLANNER_RESPONSE', 'model': 'gemini-pro-orchestrator-neon'},
        )
        self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-pro-orchestrator-neon', None, None))

        summaries = root / 'conversation_summaries.db'
        with contextlib.closing(sqlite3.connect(summaries)) as db, db:
            pass
        self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-pro-orchestrator-neon', None, None))

        with contextlib.closing(sqlite3.connect(summaries)) as db, db:
            db.execute('create table conversation_summaries(conversation_id text primary key)')
            db.execute('insert into conversation_summaries values (?)', (UID,))
        self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-pro-orchestrator-neon', None, None))

        with contextlib.closing(sqlite3.connect(summaries)) as db, db:
            db.execute('drop table conversation_summaries')
            db.execute('create table conversation_summaries(conversation_id text primary key, workspace_uris text)')
            db.execute('insert into conversation_summaries values (?, ?)', (UID, '[123]'))
        self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-pro-orchestrator-neon', None, None))

        with contextlib.closing(sqlite3.connect(summaries)) as db, db:
            db.execute(
                'update conversation_summaries set workspace_uris=? where conversation_id=?',
                ('["trigger_recursion"]', UID),
            )
        with self.patch_recursive_json():
            self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-pro-orchestrator-neon', None, None))

        with contextlib.closing(sqlite3.connect(summaries)) as db, db:
            db.execute('update conversation_summaries set workspace_uris=? where conversation_id=?', ('["file:///repo"]', UID))
        self.assertEqual(native.native_settings('agy', UID, primary, root), ('gemini-pro-orchestrator-neon', None, 'file:///repo'))


if __name__ == '__main__':
    unittest.main()
