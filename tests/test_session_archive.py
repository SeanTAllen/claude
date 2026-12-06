import io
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
        for key in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'CODEX_SQLITE_HOME'):
            os.environ.pop(key, None)
        self.enter(patch.object(native, 'cli_version', return_value='fixture version'))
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
            with self.assertRaisesRegex(native.ArchiveError, 'older or unknown'):
                self.command('save', UID)
            self.assertEqual(archive.refs(str(self.remote)), new_refs)
            with self.assertRaisesRegex(native.ArchiveError, 'differs'):
                self.command('restore', UID)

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
            with self.assertRaisesRegex(native.ArchiveError, 'changed during capture'):
                self.command('save', UID)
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
        with self.assertRaisesRegex(native.ArchiveError, 'additional'):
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


if __name__ == '__main__':
    unittest.main()
