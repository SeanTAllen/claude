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

    def patch_recursive_json(self):
        real_loads = json.loads

        def recursive_loads(text):
            if (b'trigger_recursion' if isinstance(text, bytes) else 'trigger_recursion') in text:
                raise RecursionError('deeply nested')
            return real_loads(text)

        return patch.object(native.json, 'loads', side_effect=recursive_loads)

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
