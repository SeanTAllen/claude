import base64
import contextlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import time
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
        'claude': Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude'),
        'codex': Path(os.environ.get('CODEX_HOME') or home / '.codex'),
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


def require_zstd():
    if shutil.which('zstd') is None:
        raise ArchiveError("Codex compressed rollouts need zstd on this machine. Install zstd and try again.")


@contextlib.contextmanager
def rollout_stream(path):
    if path.suffix != '.zst':
        with path.open('rb') as stream:
            yield stream
        return
    require_zstd()
    with subprocess.Popen(['zstd', '-dcq', '--', str(path)], stdout=subprocess.PIPE) as proc:
        try:
            yield proc.stdout
        finally:
            proc.stdout.close()


def _parse_json_record(line, path):
    try:
        row = json.loads(line)
    except (ValueError, RecursionError) as exc:
        raise ArchiveError(f"Incomplete or invalid JSON record in {path.name}") from exc
    if not isinstance(row, dict):
        raise ArchiveError(f"Invalid record in {path.name}")
    return row


def read_jsonl(path):
    with rollout_stream(path) as stream:
        for line in stream:
            yield _parse_json_record(line, path)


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


CLAUDE_SIDE_FOLDERS = ('file-history', 'tasks')


def claude_side_folders(home, uid):
    return [home / folder / uid for folder in CLAUDE_SIDE_FOLDERS]


def claude_transcript_name(project, uid):
    name = f'projects/{project}/{uid}.jsonl'
    if len(safe_relative(name)) != 3:
        raise ArchiveError("Invalid archive member path.")
    return name


def claude_files(home, uid, project):
    # Returns the top-level local entries of session uid and the files under them. The entries are
    # each transcript of uid in any project, each transcript's folder, the session folder in the
    # archived copy's project, and the side folders. Unlike discover(), it allows any number of
    # transcripts, including none.
    transcripts = root_files('claude', home, uid)
    candidates = {*transcripts, *(path.with_suffix('') for path in transcripts),
                  home / claude_transcript_name(project, uid).removesuffix('.jsonl'),
                  *claude_side_folders(home, uid)}
    entries, seen = [], {}
    for path in sorted(path for path in candidates if os.path.lexists(path)):
        # On a case-insensitive filesystem two candidates can name one folder. List it once.
        info = path.lstat()
        same = seen.get((info.st_dev, info.st_ino))
        if same is None or str(same).casefold() != str(path).casefold():
            seen[(info.st_dev, info.st_ino)] = path
            entries.append(path)
    files = {}
    for entry in entries:
        add_tree(files, home, entry)
    return entries, files


def claude_open_records(home, uid):
    # Returns (record path, reason) for each record that shows a process that may have session uid
    # open. Claude Code records each running session in sessions/<pid>.json. A record can outlive
    # its process, so a record counts as open only while its process may still run.
    folder = home / 'sessions'
    domain = pid_domain()
    booted = boot_time() if domain else None
    found = []
    for path in sorted(folder.glob('*.json')) if folder.is_dir() else []:
        entry = read_record(path)
        if entry is UNREADABLE:
            # The file name gives the process. The record can belong to any session, so it counts
            # as open while that process runs.
            pid = int(path.stem) if path.stem.isascii() and path.stem.isdigit() else 0
            if valid_pid(pid) and process_running(pid, None):
                found.append((path, f'the record cannot be read and process {pid} is running'))
            continue
        if entry is None or entry.get('sessionId') != uid:
            continue
        pid, started, record_domain = entry.get('pid'), entry.get('procStart'), entry.get('pidDomain')
        if not valid_pid(pid):
            found.append((path, 'the record has no valid process ID'))
        elif other_namespace(domain, record_domain):
            # The record's PID is a number in another PID namespace, so it cannot be looked up
            # here. A process that started before this system booted cannot be running.
            started_at = entry.get('startedAt')
            same_machine = domain is not None and record_domain.split(':')[:2] == domain.split(':')[:2]
            if not (same_machine and booted is not None and isinstance(started_at, (int, float))
                    and not isinstance(started_at, bool) and started_at / 1000 < booted):
                found.append((path, f'process {pid} belongs to another PID namespace and cannot be checked from here'))
        elif process_running(pid, started if isinstance(started, str) else None):
            found.append((path, f'process {pid} is running'))
    return found


def other_namespace(domain, record_domain):
    if not isinstance(record_domain, str):
        return False
    if domain is not None:
        return record_domain != domain
    # This system is not Linux. Claude Code writes a pidDomain with a machine ID and a PID namespace
    # only on Linux, so such a record comes from a Linux container or WSL.
    return record_domain.startswith('linux:') and record_domain.count(':') >= 2


def valid_pid(pid):
    return type(pid) is int and 0 < pid < 2**31


def boot_time():
    try:
        for line in Path('/proc/stat').read_text().splitlines():
            if line.startswith('btime '):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


UNREADABLE = object()


RECORD_LIMIT = 64 * 1024


def read_record(path):
    # Claude Code rewrites a record in place on each status change, so a read can see a partial file.
    for attempt in range(2):
        try:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > RECORD_LIMIT:
                return UNREADABLE
            entry = json.loads(path.read_text(encoding='utf-8'))
            return entry if isinstance(entry, dict) else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError, RecursionError):
            if attempt:
                return UNREADABLE
            time.sleep(0.025)


def pid_domain():
    # On Linux and WSL, Claude Code writes pidDomain as linux:<machine-id>:<PID namespace>, with an
    # empty field for a value it cannot read. Its pidDomain on other systems does not identify the
    # PID namespace, so there is nothing to compare.
    if not sys.platform.startswith('linux'):
        return None
    try:
        machine = Path('/etc/machine-id').read_text().strip()
    except OSError:
        machine = ''
    try:
        namespace = os.readlink('/proc/self/ns/pid')
    except OSError:
        namespace = ''
    return f'linux:{machine}:{namespace}'


def process_running(pid, started):
    if os.name == 'nt':
        # os.kill(pid, 0) sends CTRL_C_EVENT on Windows, so query the process instead.
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        process_query_limited_information, error_access_denied, still_active = 0x1000, 5, 259
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return ctypes.get_last_error() == error_access_denied
        try:
            code = wintypes.DWORD()
            return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    if Path('/proc/self/stat').is_file():
        try:
            fields = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        except FileNotFoundError:
            return False
        except (OSError, IndexError):
            return True
        # The fields after the command name start at field 3, so fields[19] is field 22, the start
        # time. A different start time means the PID now names another process.
        return started is None or (len(fields) > 19 and fields[19] == started)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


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
        check_path(path)
        file_stamp(path)
        if tool == 'codex':
            if path.suffix == '.zst':
                require_zstd()
                subprocess.run(['zstd', '-tq', '--', str(path)], check=True)
            header = rollout_header(path)
            if header['payload'].get('id') != member:
                raise ArchiveError(f"Rollout identity differs from its filename: {member}")
        add_tree(files, home, path)
        if tool == 'claude':
            for folder in (path.with_suffix(''), *claude_side_folders(home, member)):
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
        return len(parts) >= 3 and parts[0] in CLAUDE_SIDE_FOLDERS and parts[1] in members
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


def _clean_token(value):
    if not isinstance(value, str):
        return None
    cleaned = value.strip(' ')
    return cleaned or None


def _non_blank_str(value):
    return value if isinstance(value, str) and value.strip() else None


def _codex_effort(mapping, primary_keys):
    # Stop at the first present key, returning (True, None) for a null or
    # invalid value so the caller clears prior effort.
    for key in primary_keys:
        if key in mapping:
            return True, _clean_token(mapping[key])
    collab = mapping.get('collaboration_mode')
    if isinstance(collab, dict):
        collab_settings = collab.get('settings')
        if isinstance(collab_settings, dict) and 'reasoning_effort' in collab_settings:
            return True, _clean_token(collab_settings['reasoning_effort'])
    return False, None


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
            if row.get('isSidechain'):
                continue
            row_cwd = _non_blank_str(row.get('cwd'))
            if row_cwd is not None:
                cwd = row_cwd
            message = row.get('message')
            if row.get('type') == 'assistant' and isinstance(message, dict):
                candidate = _clean_token(message.get('model'))
                if candidate is not None and not candidate.startswith('<'):
                    model = candidate
                    effort = _clean_token(row.get('effort'))
    elif tool == 'codex':
        matched_id = False
        for index, row in enumerate(read_jsonl(primary)):
            data = row.get('payload')
            if index == 0:
                if row.get('type') != 'session_meta' or not isinstance(data, dict) or data.get('id') != uid:
                    raise ArchiveError("Codex rollout metadata does not match the selected ID.")
                matched_id = True
                cwd = _non_blank_str(data.get('cwd'))
                continue
            if row.get('type') == 'session_meta':
                # Forked rollouts can contain a later parent session_meta line.
                continue
            if not isinstance(data, dict):
                continue
            if row.get('type') == 'event_msg' and data.get('type') == 'thread_settings_applied':
                mapping = data.get('thread_settings')
                if not isinstance(mapping, dict):
                    continue
                primary_keys = ('reasoning_effort', 'effort')
            elif row.get('type') == 'turn_context':
                mapping = data
                primary_keys = ('effort',)
            else:
                continue
            raw_model = mapping.get('model')
            if raw_model is not None:
                new_model = _clean_token(raw_model)
                if new_model is None:
                    continue
            else:
                new_model = None
            has_effort, new_effort = _codex_effort(mapping, primary_keys)
            if new_model is not None:
                model = new_model
                effort = new_effort
            elif has_effort:
                effort = new_effort
            new_cwd = _non_blank_str(mapping.get('cwd'))
            if new_cwd is not None:
                cwd = new_cwd
        if not matched_id:
            raise ArchiveError("Codex rollout metadata does not match the selected ID.")
    else:
        transcript = home / 'brain' / uid / '.system_generated/logs/transcript.jsonl'
        if transcript.is_file():
            for row in read_jsonl(transcript):
                if row.get('type') == 'PLANNER_RESPONSE':
                    candidate = _clean_token(row.get('model'))
                    if candidate is not None:
                        model = candidate
        if isinstance(model, str):
            variant = re.fullmatch(r'(?:gemini|claude)-[a-z0-9.-]+-(low|medium|high|xhigh|max)', model)
            if variant:
                effort = variant[1]
        summaries = home / 'conversation_summaries.db'
        if summaries.is_file():
            with database(summaries) as db:
                columns = {col[1] for col in db.execute("PRAGMA table_info(conversation_summaries)")}
                if {'conversation_id', 'workspace_uris'} <= columns:
                    row = db.execute('SELECT workspace_uris FROM conversation_summaries WHERE conversation_id=?', (uid,)).fetchone()
                    if row and row[0]:
                        try:
                            uris = json.loads(row[0])
                            if isinstance(uris, list) and uris and isinstance(uris[0], str) and urlsplit(uris[0]).scheme == 'file':
                                cwd = uris[0]
                        except (TypeError, ValueError, RecursionError):
                            pass
    return model, effort, cwd


def cli_version(tool):
    result = subprocess.run([tool, '--version'], capture_output=True, text=True, check=True)
    return (result.stdout or result.stderr).strip().splitlines()[0]


def _is_forbidden_model_char(ch):
    code = ord(ch)
    return (
        code < 32
        or 127 <= code <= 159
        or 0xD800 <= code <= 0xDFFF
        or code in (0x061C, 0x200E, 0x200F)
        or 0x202A <= code <= 0x202E
        or 0x2066 <= code <= 0x2069
        # PowerShell treats U+2018-U+201B as single-quote delimiters.
        or 0x2018 <= code <= 0x201B
    )


# Coupled with skills/zulip/zulip-session-info.py (_restart_command_for): both
# format CLI resume commands for Claude Code, Codex, and Antigravity. Updating
# only this file leaves zulip-session-info.py printing invalid restart commands.
def resume_args(tool, uid, model, effort):
    if (not isinstance(model, str) or not model or model != model.strip()
            or model.startswith('-') or model.splitlines() != [model]
            or any(_is_forbidden_model_char(ch) for ch in model)):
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
        line = stream.readline()
    if not line:
        raise ArchiveError(f"Missing rollout metadata in {path.name}")
    first = _parse_json_record(line, path)
    if first.get('type') != 'session_meta' or not isinstance(first.get('payload'), dict):
        raise ArchiveError(f"Missing rollout metadata in {path.name}")
    return first


def standalone_rollout(home, path, scratch, watched):
    check_path(path)
    stamp = file_stamp(path)
    header = rollout_header(path)
    if header['payload'].get('history_base') is None:
        return path
    segments = []
    visited = set()
    current = path
    limit = end = None
    while True:
        if current in visited:
            raise ArchiveError("Cyclic Codex history prefix.")
        visited.add(current)
        if current == path:
            watched[current] = stamp
            meta = header
        else:
            check_path(current)
            watched[current] = file_stamp(current)
            meta = rollout_header(current)
        owner = primary_id('codex', current.relative_to(home).as_posix())
        if owner is None or meta['payload'].get('id') != owner:
            raise ArchiveError("A Codex prefix has the wrong thread ID.")
        base = meta['payload'].get('history_base')
        if base is None:
            segments.append((current, limit, end, 0))
            break
        if not isinstance(base, dict):
            raise ArchiveError("Invalid Codex history prefix boundary.")
        try:
            physical = session_id(base.get('thread_id'))
        except ArchiveError as exc:
            raise ArchiveError("Invalid Codex history prefix thread ID.") from exc
        next_limit, next_end = base.get('end_byte_offset'), base.get('end_ordinal_exclusive')
        if type(next_limit) != int or type(next_end) != int or next_limit < 1 or next_end < 1:
            raise ArchiveError("Invalid Codex history prefix boundary.")
        segments.append((current, limit, end, next_end))
        limit, end = next_limit, next_end
        candidates = [p for folder in ('sessions', 'archived_sessions') for p in
                      (home / folder).rglob('rollout-*' + physical + '.jsonl*')
                      if primary_id('codex', p.relative_to(home).as_posix()) is not None
                      and p.name.removesuffix('.zst').endswith(('-' + physical + '.jsonl', '_' + physical + '.jsonl'))]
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
                    record = _parse_json_record(line, filename)
                    if type(record.get('ordinal')) != int or record['ordinal'] != expected:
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
