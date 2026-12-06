import base64
import contextlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import tomllib
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


class ArchiveError(Exception):
    pass


def session_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value):
        raise ArchiveError("Supply a full lowercase session UUID.")
    return str(uuid.UUID(value))


def safe_relative(name):
    if not isinstance(name, str) or not name or '\\' in name or ':' in name:
        raise ArchiveError("Invalid archive member path.")
    fields = name.split('/')
    for field in fields:
        if (field in ('', '.', '..') or field.casefold() == '.git' or
                field.endswith((' ', '.')) or any(ord(c) < 32 for c in field) or
                PurePosixPath(field).is_absolute() or
                re.fullmatch(r'(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', field, re.I)):
            raise ArchiveError("Invalid archive member path.")
    return fields


def redirected(path):
    if path.is_symlink():
        return True
    if os.name == 'nt' and path.exists():
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return False


def check_path(path):
    for item in (*reversed(path.parents), path):
        if redirected(item):
            raise ArchiveError(f"Refusing a redirected path: {item}")


# Coupled with skills/zulip/zulip-session-info.py (_HARNESS_SPECS): both map
# CLAUDE_CONFIG_DIR, CODEX_HOME, and default harness subdirectories. Updating
# only this file leaves zulip-session-info.py missing session transcripts.
def homes():
    home = Path.home()
    return {
        'claude': Path(os.environ.get('CLAUDE_CONFIG_DIR', home / '.claude')),
        'codex': Path(os.environ.get('CODEX_HOME', home / '.codex')),
        'agy': home / '.gemini/antigravity-cli',
    }


def db_home(tool, home):
    if tool != 'codex':
        return home
    path = home / 'config.toml'
    settings = tomllib.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    directory = Path(settings.get('sqlite_home') or os.environ.get('CODEX_SQLITE_HOME') or home).expanduser()
    check_path(directory)
    return directory.resolve()


# Coupled with skills/zulip/zulip-session-info.py (_find_claude_transcript,
# _matches_codex_transcript_name, _find_codex_transcript): both match Claude
# Code projects/*/<id>.jsonl paths and Codex sessions/ rollout filenames with
# optional _<uuid> suffixes. Updating only this file leaves
# zulip-session-info.py reporting unknown model and effort.
def primary_id(tool, name):
    if tool == 'codex' and name.startswith(('sessions/', 'archived_sessions/')):
        match = re.fullmatch(r'rollout-[0-9T.:-]+-([a-f0-9-]{36})(?:_[a-f0-9-]{36})?\.jsonl(?:\.zst)?', name.split('/')[-1])
        return match[1] if match else None
    if tool == 'claude' and name.startswith('projects/') and name.count('/') == 2:
        return Path(name).stem if name.endswith('.jsonl') else None
    if tool == 'agy' and name.startswith('conversations/') and name.endswith('.db'):
        return Path(name).stem
    return None


@contextlib.contextmanager
def rollout_stream(path):
    if path.suffix != '.zst':
        with path.open('rb') as stream:
            yield stream
        return
    with subprocess.Popen(['zstd', '-dcq', '--', str(path)], stdout=subprocess.PIPE) as proc:
        try:
            yield proc.stdout
        finally:
            proc.stdout.close()


def read_jsonl(path):
    with rollout_stream(path) as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError as exc:
                raise ArchiveError(f"Incomplete or invalid JSON record in {path.name}") from exc
            if not isinstance(row, dict):
                raise ArchiveError(f"Invalid record in {path.name}")
            yield row


@contextlib.contextmanager
def database(path):
    check_path(path)
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


# Coupled with skills/zulip/zulip-session-info.py (_find_claude_transcript,
# _find_codex_transcript): both locate Claude Code transcripts under projects/
# and Codex rollouts under sessions/. Updating only this file leaves
# zulip-session-info.py reporting unknown model and effort.
def root_files(tool, home, uid):
    if tool == 'agy':
        path = home / 'conversations' / (uid + '.db')
        return [path] if path.exists() else []
    if tool == 'claude':
        return list(home.glob('projects/*/' + uid + '.jsonl'))
    return [p for prefix in ('sessions', 'archived_sessions') for p in
            (home / prefix).rglob('rollout-*-' + uid + '*.jsonl*')
            if primary_id('codex', p.relative_to(home).as_posix()) == uid]


def locate(uid):
    found = []
    for tool, home in homes().items():
        matching = root_files(tool, home, uid)
        if tool == 'codex' and len(matching) > 1:
            matching = [selected_rollout(home, uid, matching)]
        for path in matching:
            check_path(path)
            found.append((tool, home, path))
    if len(found) != 1:
        raise ArchiveError(f"Found {len(found)} local sessions for {uid}. Expected exactly one.")
    return found[0]


def file_stamp(path):
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ArchiveError(f"Expected a regular file: {path}")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def add_tree(files, root, path):
    check_path(path)
    if not path.exists():
        return
    paths = [path]
    while paths:
        entry = paths.pop()
        if redirected(entry):
            raise ArchiveError(f"Refusing a link in session data: {entry}")
        if entry.is_dir():
            paths.extend(entry.iterdir())
        else:
            name = entry.relative_to(root).as_posix()
            safe_relative(name)
            files[name] = file_stamp(entry)


def children(index, parent_col, child_col, table, uid):
    if not index.exists():
        return [uid]
    with database(index) as db:
        names = db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
        if not names:
            return [uid]
        query = f"""WITH RECURSIVE family(id) AS (
            SELECT ? UNION SELECT c.{child_col} FROM {table} AS c JOIN family ON c.{parent_col}=family.id
        ) SELECT id FROM family"""
        return sorted(session_id(row[0]) for row in db.execute(query, (uid,)))


def selected_rollout(home, uid, candidates):
    index = db_home('codex', home) / 'state_5.sqlite'
    if index.exists():
        with database(index) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='threads' AND type='table'").fetchone():
                row = db.execute('SELECT rollout_path FROM threads WHERE id=?', (uid,)).fetchone()
                if row and row[0]:
                    for path in sorted(candidates, key=lambda p: p.suffix == '.zst'):
                        if str(path) == row[0] or str(path) == row[0] + '.zst':
                            return path
    return max(candidates, key=lambda p: (p.name.removesuffix('.zst'), p.suffix != '.zst'))


def discover(tool, home, uid):
    files = {}
    members = [uid]
    if tool == 'codex':
        members = children(db_home(tool, home) / 'state_5.sqlite', 'parent_thread_id', 'child_thread_id', 'thread_spawn_edges', uid)
    if tool == 'agy':
        members = children(home / 'conversation_summaries.db', 'parent_conversation_id',
                           'conversation_id', 'conversation_summaries', uid)
    wanted = set(members)
    paths = {}
    if tool == 'codex':
        for storage in ('sessions', 'archived_sessions'):
            for path in (home / storage).rglob('rollout-*.jsonl*'):
                member = primary_id(tool, path.relative_to(home).as_posix())
                if member in wanted:
                    paths.setdefault(member, []).append(path)
    for member in members:
        if tool == 'codex':
            found = [selected_rollout(home, member, paths[member])] if member in paths else []
        else:
            found = root_files(tool, home, member)
        if len(found) != 1:
            raise ArchiveError(f"Missing or ambiguous native session {member}.")
        path = found[0]
        if tool == 'codex':
            if path.suffix == '.zst':
                subprocess.run(['zstd', '-tq', '--', str(path)], check=True)
            native_meta = next(read_jsonl(path), {}).get('payload', {})
            if native_meta.get('id') != member:
                raise ArchiveError(f"Rollout identity differs from its filename: {member}")
        add_tree(files, home, path)
        if tool == 'claude':
            for folder in (path.with_suffix(''), home / 'file-history' / member, home / 'tasks' / member):
                add_tree(files, home, folder)
        elif tool == 'agy':
            for part in (home / 'brain' / member, home / 'annotations' / (member + '.pbtxt')):
                add_tree(files, home, part)
        else:
            add_tree(files, home, home / 'generated_images' / member)
    return members, files


# Coupled with skills/zulip/zulip-session-info.py (_find_claude_transcript,
# _find_codex_transcript, MAX_CODEX_SESSIONS_DEPTH, _find_antigravity_transcript):
# both enforce Claude Code projects/*/<id>.jsonl, 3-level Codex
# sessions/YYYY/MM/DD/ nesting, and Antigravity brain/<id>/ layouts. Updating
# only this file leaves zulip-session-info.py reporting unknown model and effort.
def is_allowed(tool, name, members, project):
    parts = safe_relative(name)
    if tool == 'claude':
        if parts[0] == 'projects' and len(parts) >= 3 and parts[1] == project:
            return ((len(parts) == 3 and parts[2].endswith('.jsonl') and parts[2][:-6] in members)
                    or (len(parts) >= 4 and parts[2] in members))
        return len(parts) >= 3 and parts[0] in ('tasks', 'file-history') and parts[1] in members
    if tool == 'agy':
        if len(parts) == 2:
            suffix = {'annotations': '.pbtxt', 'conversations': '.db'}.get(parts[0])
            return bool(suffix and parts[1].endswith(suffix) and parts[1][:-len(suffix)] in members)
        return len(parts) >= 3 and parts[0] == 'brain' and parts[1] in members
    if parts[0] == 'generated_images':
        return len(parts) >= 3 and parts[1] in members
    if parts[0] == 'sessions':
        if len(parts) != 5 or not re.fullmatch(r'\d{4}/\d{2}/\d{2}', '/'.join(parts[1:4])):
            return False
    elif parts[0] != 'archived_sessions' or len(parts) != 2:
        return False
    return primary_id(tool, name) in members


# Coupled with skills/zulip/zulip-session-info.py (_parse_claude_transcript,
# _parse_codex_transcript, _parse_antigravity_transcript,
# _find_antigravity_transcript): both locate Antigravity transcript.jsonl and
# read Claude Code, Codex, and Antigravity transcripts for model and effort.
# Updating only this file leaves zulip-session-info.py reporting unknown or
# stale values.
def native_settings(tool, uid, primary, home):
    model = effort = cwd = None
    if tool == 'claude':
        for row in read_jsonl(primary):
            if row.get('sessionId') not in (None, uid):
                # Forked histories can retain the source ID in earlier messages.
                continue
            cwd = row.get('cwd') or cwd
            message = row.get('message') or {}
            if row.get('type') == 'assistant' and not row.get('isSidechain') and isinstance(message, dict):
                candidate = message.get('model')
                if candidate and not candidate.startswith('<'):
                    model = candidate
                    effort = row.get('effort')
    elif tool == 'codex':
        seen = False
        for row in read_jsonl(primary):
            data = row.get('payload') or {}
            if row.get('type') == 'session_meta':
                seen = data.get('id') == uid
                cwd = data.get('cwd')
            elif row.get('type') == 'event_msg' and data.get('type') == 'thread_settings_applied':
                settings = data['thread_settings']
                model = settings.get('model') or model
                effort = settings.get('reasoning_effort', effort)
                cwd = settings.get('cwd') or cwd
            elif row.get('type') == 'turn_context':
                model, effort = data.get('model'), data.get('effort')
                cwd = data.get('cwd') or cwd
        if not seen:
            raise ArchiveError("Codex rollout metadata does not match the selected ID.")
    else:
        transcript = home / 'brain' / uid / '.system_generated/logs/transcript.jsonl'
        if transcript.is_file():
            for row in read_jsonl(transcript):
                model = row.get('model') or model
        if isinstance(model, str):
            variant = re.fullmatch(r'(?:gemini|claude)-[a-z0-9.-]+-(low|medium|high|xhigh|max)', model)
            if variant:
                effort = variant[1]
        summaries = home / 'conversation_summaries.db'
        if summaries.is_file():
            with database(summaries) as db:
                row = db.execute('SELECT workspace_uris FROM conversation_summaries WHERE conversation_id=?',(uid,)).fetchone()
                if row and row[0]:
                    try:
                        uris = json.loads(row[0])
                        if isinstance(uris, list) and uris and urlsplit(uris[0]).scheme == 'file':
                            cwd = uris[0]
                    except (TypeError, ValueError):
                        pass
    return model, effort, cwd


def cli_version(tool):
    result = subprocess.run([tool, '--version'], capture_output=True, text=True, check=True)
    return (result.stdout or result.stderr).strip().splitlines()[0]


# Coupled with skills/zulip/zulip-session-info.py (_restart_command_for): both
# format CLI resume commands for Claude Code, Codex, and Antigravity. Updating
# only this file leaves zulip-session-info.py printing invalid restart commands.
def resume_args(tool, uid, model, effort):
    if not isinstance(model, str) or not model.strip() or model.startswith('-') or any(ord(c) < 32 for c in model):
        raise ArchiveError("Invalid model in session settings.")
    if not isinstance(effort, str) or not re.fullmatch(r'[a-z][a-z0-9-]{0,31}', effort):
        raise ArchiveError(f"Invalid {tool} reasoning effort: {effort!r}")
    args = {'claude': ['claude', '--resume', uid], 'codex': ['codex', 'resume', uid],
            'agy': ['agy', '--conversation', uid]}[tool]
    args.extend(['--model', model])
    if effort != 'model-default':
        if tool == 'codex':
            args.extend(['-c', 'model_reasoning_effort=' + json.dumps(effort)])
        else:
            args.extend(['--effort', effort])
    return args

# The destination CLI owns its database schema and migrations.
TABLES = {
    'agy': [('conversation_summaries.db', 'conversation_summaries', 'conversation_id')],
    'codex': [('state_5.sqlite', 'thread_spawn_edges', 'child_thread_id'),
              ('goals_1.sqlite', 'thread_goals', 'thread_id'),
              ('goals_1.sqlite', 'thread_goal_continuation_deferrals', 'thread_id')],
    'claude': [],
}


def json_value(value):
    return {'base64': base64.b64encode(value).decode('ascii')} if isinstance(value, bytes) else value


def sql_value(value):
    if isinstance(value, dict) and value.keys() == {'base64'}:
        return base64.b64decode(value['base64'], validate=True)
    if value is None or isinstance(value, (str, int, float)):
        return value
    raise ArchiveError("Invalid database value in archive.")


def scoped_rows(tool, home, members):
    stored = {}
    for filename, table, key in TABLES[tool]:
        path = db_home(tool, home) / filename
        if not path.exists():
            continue
        with database(path) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                continue
            rows = []
            for member in members:
                for row in db.execute(f'SELECT * FROM {table} WHERE {key}=?', (member,)):
                    if table == 'thread_spawn_edges' and row['parent_thread_id'] not in members:
                        continue
                    rows.append({k: json_value(row[k]) for k in row.keys()})
            if rows:
                stored[table] = rows
    return stored


@contextlib.contextmanager
def install_rows(tool, home, members, data):
    allowed = {t for _, t, _ in TABLES[tool]}
    if not isinstance(data, dict) or set(data) - allowed:
        raise ArchiveError("Unsupported native index in archive.")
    tables = [spec for spec in TABLES[tool] if spec[1] in data]
    if not tables:
        yield
        return
    with contextlib.closing(sqlite3.connect(':memory:', uri=True)) as db:
        db.row_factory = sqlite3.Row
        aliases = {}
        for filename, _, _ in tables:
            if filename in aliases:
                continue
            path = db_home(tool, home) / filename
            check_path(path)
            if not path.is_file():
                raise ArchiveError(f"Initialize {tool} once on this machine to create {filename}, then restore again.")
            alias = f'native{len(aliases)}'
            db.execute(f'ATTACH DATABASE ? AS {alias}', (path.resolve().as_uri() + '?mode=rw',))
            aliases[filename] = alias
        db.execute('BEGIN IMMEDIATE')
        for filename, table, key in tables:
            alias = aliases[filename]
            cols = [x[1] for x in db.execute(f'PRAGMA {alias}.table_info({table})')]
            if not all(re.fullmatch(r'[a-zA-Z_][a-zA-Z_0-9]*', col) for col in cols):
                raise ArchiveError("Unsupported native column name.")
            for source in data[table]:
                if (set(source) != set(cols) or source.get(key) not in members
                        or table == 'thread_spawn_edges' and source.get('parent_thread_id') not in members):
                    raise ArchiveError(f"Incompatible {table} row. Check the source and destination CLI versions.")
                values = tuple(sql_value(source[col]) for col in cols)
                existing = db.execute(f'SELECT * FROM {alias}.{table} WHERE {key}=?', (source[key],)).fetchone()
                if existing is not None:
                    if tuple(existing) != values:
                        raise ArchiveError(f"Conflicting local {table} record for {source[key]}.")
                    continue
                db.execute(f"INSERT INTO {alias}.{table} ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})", values)
        yield
        db.commit()



def rollout_header(path):
    with rollout_stream(path) as stream:
        first = json.loads(stream.readline())
    if first.get('type') != 'session_meta':
        raise ArchiveError(f"Missing rollout metadata in {path.name}")
    return first


def standalone_rollout(home, path, scratch, watched):
    header = rollout_header(path)
    if not header['payload'].get('history_base'):
        return path
    segments = []
    visited = set()
    current = path
    limit = end = None
    while True:
        check_path(current)
        if current in visited:
            raise ArchiveError("Cyclic Codex history prefix.")
        visited.add(current)
        watched[current] = file_stamp(current)
        meta = rollout_header(current)
        owner = primary_id('codex', current.relative_to(home).as_posix())
        if meta['payload'].get('id') != owner:
            raise ArchiveError("A Codex prefix has the wrong thread ID.")
        base = meta['payload'].get('history_base')
        segments.append((current, limit, end, base['end_ordinal_exclusive'] if base else 0))
        if not base:
            break
        physical = session_id(base['thread_id'])
        limit, end = base['end_byte_offset'], base['end_ordinal_exclusive']
        if type(limit) != int or type(end) != int or limit < 1 or end < 1:
            raise ArchiveError("Invalid Codex history prefix boundary.")
        candidates = [p for folder in ('sessions', 'archived_sessions') for p in
                      (home / folder).rglob('rollout-*' + physical + '.jsonl*')
                      if p.name.removesuffix('.zst').endswith(('-' + physical + '.jsonl', '_' + physical + '.jsonl'))]
        if not candidates:
            raise ArchiveError(f"Missing Codex history prefix {physical}.")
        current = min(candidates, key=lambda p: (p.suffix == '.zst', p.name))
    target = scratch / (path.name.removesuffix('.zst'))
    header['payload'].pop('history_base')
    header['ordinal'] = 0
    with target.open('xb') as output:
        output.write(json.dumps(header, separators=(',', ':')).encode() + b'\n')
        ordinal = 1
        for filename, limit, end, start in reversed(segments):
            with rollout_stream(filename) as stream:
                pos = 0
                expected = start
                while limit is None or pos < limit:
                    line = stream.readline()
                    if not line:
                        break
                    pos += len(line)
                    if limit is not None and pos > limit or not line.endswith(b'\n'):
                        raise ArchiveError("Invalid Codex history prefix byte boundary.")
                    record = json.loads(line)
                    if record.get('ordinal') != expected:
                        raise ArchiveError("Non-contiguous Codex history ordinals.")
                    if expected != start:
                        if record.get('type') == 'session_meta':
                            raise ArchiveError("Unexpected session metadata inside a Codex segment.")
                        record['ordinal'] = ordinal
                        output.write(json.dumps(record, separators=(',', ':')).encode() + b'\n')
                        ordinal += 1
                    expected += 1
                if limit is not None and (pos != limit or expected != end):
                    raise ArchiveError("Incomplete Codex history prefix.")
    return target
