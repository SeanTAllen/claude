import hashlib
import io
import stat
import shlex
import json
import os
import contextlib
import sqlite3
import subprocess
import sys
import tempfile
import unittest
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
native = archive.native

UID = '11111111-2222-4333-8444-555555555555'
CHILD = '22222222-2222-4333-8444-555555555555'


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

    def receipt_text(self, home):
        receipt, = (home / '.local/state/session-archive').rglob(UID)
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
            with self.assertRaisesRegex(native.ArchiveError, "did not save or restore.*Restore moves this machine's copy of "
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

    def test_restore_moves_copy_from_another_project(self):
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

    def test_failed_replace_returns_local_copy(self):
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
        with self.assertRaisesRegex(native.ArchiveError, 'additional.*fresh profile.*CODEX_HOME'):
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

    def test_restore_backs_up_older_copy(self):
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

    def test_failed_move_aside_returns_local_copy(self):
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

    def test_restore_replaces_copy_with_same_transcript(self):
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
        self.assertIn(f'Moving the previous local copy of session {UID} to {backup}.', output.getvalue())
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
        with patch.object(native, 'resume_args', side_effect=native.ArchiveError('Invalid model in session settings.')):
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
        manifest = json.loads(subprocess.check_output(['git', '--git-dir', self.remote, 'show',
                                                       f'refs/heads/sessions/codex/{UID}:manifest.json']))
        self.assertEqual(set(manifest['members']), {UID, CHILD})
        with contextlib.closing(sqlite3.connect(target / 'goals_1.sqlite')) as db, db:
            self.assertEqual(db.execute('select * from thread_goals').fetchall(), [(UID, 33)])
        self.assertEqual(len(list(target.rglob('rollout-*.jsonl'))), 2)
        restored, = target.rglob(f'rollout-*-{UID}.jsonl')
        with restored.open('a') as stream:
            stream.write(json.dumps({'type': 'turn_context', 'payload': {'model': 'test-model', 'effort': 'high'}}) + '\n')
        with self.assertRaisesRegex(native.ArchiveError, 'differs.*CODEX_HOME'):
            self.command('restore', UID)
        self.assertFalse((target / 'session-archive-backups').exists())
        self.command('save', UID)
        self.at(self.a)
        with self.assertRaisesRegex(native.ArchiveError, 'restore it into a fresh profile.*CODEX_HOME.*codex login'):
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
