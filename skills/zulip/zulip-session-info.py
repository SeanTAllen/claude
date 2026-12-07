#!/usr/bin/env python3
"""Inspect the active agent session for Zulip agent-roster registration.

Prints the host, working directory, CLI restart command, active model, and
active effort for Claude Code, Codex CLI, or Antigravity CLI sessions, plus
any non-default configuration directory for Claude Code or Codex CLI. Reads
only allowlisted harness environment variables and the matched session
transcript. Does not fall back to global harness defaults. Does not print
raw transcript lines, invalid session IDs, or invalid configuration directory
values.
"""

from __future__ import annotations

import argparse
import collections.abc
import dataclasses
import json
import os
import pathlib
import re
import socket
import stat
import sys
import types


UNKNOWN = "unknown"
MAX_HOST_OR_MODEL_LEN = 256
MAX_EFFORT_LEN = 64
MAX_TRANSCRIPT_LINE_CHARS = 16 * 1024 * 1024
MAX_CODEX_SESSIONS_DEPTH = 3

HARNESS_ENV_VARS = (
    ("claude", "CLAUDE_CODE_SESSION_ID"),
    ("codex", "CODEX_THREAD_ID"),
    ("antigravity", "ANTIGRAVITY_CONVERSATION_ID"),
)

HARNESS_NAMES = tuple(name for name, _env_var in HARNESS_ENV_VARS)
SESSION_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
CODEX_UUID_RE = re.compile(r"\A[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")
ANTIGRAVITY_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})


class SessionInfoError(RuntimeError):
    """Raised when session detection, validation, or working directory lookup fails."""


@dataclasses.dataclass(frozen=True)
class SessionInfo:
    """Summary of the active agent session for agent-roster registration."""

    host: str | None
    working_directory: str
    restart_command: str | None
    model: str | None
    effort: str | None
    configuration_directory: str | None = None


def _is_forbidden_char(ch):
    code = ord(ch)
    return (
        code < 32
        or 127 <= code <= 159
        or 0xD800 <= code <= 0xDFFF
        or code in (0x061C, 0x200E, 0x200F)
        or 0x202A <= code <= 0x202E
        or 0x2066 <= code <= 0x2069
    )


def _has_control_or_line_break(text):
    return any(_is_forbidden_char(ch) for ch in text) or text.splitlines() != [text]


def _clean_field(value, max_length=MAX_HOST_OR_MODEL_LEN):
    if not isinstance(value, str) or _has_control_or_line_break(value):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_length:
        return None
    return cleaned


def _validate_session_id(env_var, raw_id):
    if (
        not isinstance(raw_id, str)
        or not SESSION_ID_RE.fullmatch(raw_id)
        or ".." in raw_id
        or raw_id.endswith(".")
    ):
        raise SessionInfoError(f"Invalid session ID in {env_var}.")
    return raw_id


def _format_harness_choices():
    flags = [f"--harness {name}" for name in HARNESS_NAMES]
    if len(flags) <= 1:
        return "".join(flags)
    if len(flags) == 2:
        return f"{flags[0]} or {flags[1]}"
    return ", ".join(flags[:-1]) + f", or {flags[-1]}"


def _detect_harness(env, harness=None):
    env_by_harness = dict(HARNESS_ENV_VARS)
    if harness is not None:
        if harness not in env_by_harness:
            raise SessionInfoError(f"Unsupported harness: {harness}.")
        env_var = env_by_harness[harness]
        raw_id = env.get(env_var)
        if raw_id is None or raw_id == "":
            raise SessionInfoError(f"{env_var} is not set for --harness {harness}.")
        return harness, _validate_session_id(env_var, raw_id)

    matches = [
        (name, env_var, env[env_var])
        for name, env_var in HARNESS_ENV_VARS
        if env.get(env_var) not in (None, "")
    ]
    if not matches:
        return None, None
    if len(matches) > 1:
        names = ", ".join(env_var for _name, env_var, _raw in matches)
        raise SessionInfoError(
            f"Multiple harness session IDs are set ({names}). "
            f"Pass {_format_harness_choices()}."
        )
    name, env_var, raw_id = matches[0]
    return name, _validate_session_id(env_var, raw_id)


# Coupled with skills/session-archive/native.py (resume_command): both format CLI
# resume commands for Claude Code, Codex, and Antigravity. Updating only this
# file leaves session-archive emitting invalid resume commands.
# Emit bare resume commands without --model or --effort so
# zulip-mention-listener shell wrappers attach the listener.
def _restart_command_for(harness, session_id):
    if harness == "claude":
        return f"claude --resume {session_id}"
    if harness == "codex":
        return f"codex resume {session_id}"
    if harness == "antigravity":
        return f"agy --conversation {session_id}"
    raise SessionInfoError(f"Unsupported harness: {harness}.")


def _is_reparse_point(stat_result):
    attrs = getattr(stat_result, "st_file_attributes", 0)
    flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(flag and (attrs & flag))


def _lstat_regular_file(path):
    stat_result = path.lstat()
    if _is_reparse_point(stat_result) or not stat.S_ISREG(stat_result.st_mode):
        return None
    return stat_result


def _lstat_real_dir(path):
    try:
        stat_result = path.lstat()
    except OSError:
        return False
    return not _is_reparse_point(stat_result) and stat.S_ISDIR(stat_result.st_mode)


def _is_windows():
    return os.name == "nt"


def _open_transcript(path):
    if _is_windows():
        expected = _lstat_regular_file(path)
        if expected is None:
            raise OSError("Transcript is not a regular file.")
        handle = path.open(encoding="utf-8", errors="replace")
        try:
            actual = os.fstat(handle.fileno())
            if not stat.S_ISREG(actual.st_mode) or not os.path.samestat(expected, actual):
                raise OSError("Transcript is not a regular file.")
        except BaseException:
            handle.close()
            raise
        return handle
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Transcript is not a regular file.")
        return os.fdopen(fd, encoding="utf-8", errors="replace")
    except BaseException:
        os.close(fd)
        raise


def _iter_json_dicts(path):
    limit = MAX_TRANSCRIPT_LINE_CHARS
    with _open_transcript(path) as handle:
        while True:
            line = handle.readline(limit + 1)
            if not line:
                break
            if len(line) > limit and not line.endswith("\n"):
                while True:
                    chunk = handle.readline(65536)
                    if not chunk or chunk.endswith("\n"):
                        break
                continue
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(obj, dict):
                yield obj


def _parse_effort_value(raw_value):
    # Return None for JSON null or malformed values so callers clear prior effort.
    if raw_value is None:
        return None
    return _clean_field(raw_value, max_length=MAX_EFFORT_LEN)


# Coupled with skills/session-archive/native.py (native_settings): both read
# Claude Code assistant records for model and effort. Updating only this file
# leaves session-archive raising ArchiveError or archiving stale Claude settings.
def _parse_claude_transcript(path, session_id):
    model = None
    effort = None
    for obj in _iter_json_dicts(path):
        if obj.get("type") != "assistant" or obj.get("isSidechain"):
            continue
        if obj.get("sessionId") not in (None, session_id):
            continue
        msg = obj.get("message")
        if not isinstance(msg, dict):
            continue
        raw_model = msg.get("model")
        # Skip <synthetic> error records to keep prior model and effort.
        if isinstance(raw_model, str) and raw_model.strip().startswith("<"):
            continue
        new_model = _clean_field(raw_model)
        if new_model is None:
            continue
        model = new_model
        effort = _parse_effort_value(obj.get("effort"))
    return model, effort


def _extract_codex_effort(mapping, primary_keys):
    for key in primary_keys:
        if key in mapping:
            return True, _parse_effort_value(mapping[key])
    collab = mapping.get("collaboration_mode")
    if isinstance(collab, dict):
        settings = collab.get("settings")
        if isinstance(settings, dict) and "reasoning_effort" in settings:
            return True, _parse_effort_value(settings["reasoning_effort"])
    return False, None


# Coupled with skills/session-archive/native.py (native_settings): both read
# Codex rollout records for model and effort. Updating only this file leaves
# session-archive raising ArchiveError or archiving stale Codex settings.
def _parse_codex_transcript(path, session_id):
    model = None
    effort = None
    checked_session_meta = False
    for obj in _iter_json_dicts(path):
        record_type = obj.get("type")
        payload = obj.get("payload")
        if not isinstance(payload, dict):
            continue
        if record_type == "session_meta":
            # Check only the first session_meta ID. Forked rollouts contain a later parent session_meta line.
            if not checked_session_meta:
                meta_id = payload.get("id")
                if meta_id is not None:
                    checked_session_meta = True
                    if meta_id != session_id:
                        return None
            continue
        if record_type == "turn_context":
            mapping = payload
            primary_keys = ("effort",)
        elif record_type == "event_msg" and payload.get("type") == "thread_settings_applied":
            thread_settings = payload.get("thread_settings")
            if not isinstance(thread_settings, dict):
                continue
            mapping = thread_settings
            primary_keys = ("reasoning_effort", "effort")
        else:
            continue

        if "model" in mapping and mapping["model"] is not None:
            new_model = _clean_field(mapping["model"])
            if new_model is None:
                continue
        else:
            new_model = None

        has_effort, new_effort = _extract_codex_effort(mapping, primary_keys)
        if new_model is not None:
            model = new_model
            effort = new_effort
        elif has_effort:
            effort = new_effort
    return model, effort


# Coupled with skills/session-archive/native.py (native_settings): both read
# Antigravity transcript.jsonl model strings and effort suffixes. Updating only
# this file leaves session-archive raising ArchiveError or archiving stale settings.
def _parse_antigravity_transcript(path, _session_id):
    model = None
    effort = None
    for obj in _iter_json_dicts(path):
        if obj.get("type") != "PLANNER_RESPONSE":
            continue
        cleaned = _clean_field(obj.get("model"))
        if cleaned is None:
            continue
        prefix, sep, suffix = cleaned.rpartition("-")
        if sep and prefix and suffix in ANTIGRAVITY_EFFORTS:
            model = prefix
            effort = suffix
        else:
            model = cleaned
            effort = None
    return model, effort


def _normalize_path_for_compare(path):
    try:
        resolved = path.resolve(strict=False)
    except (OSError, RuntimeError):
        resolved = path
    return os.path.normcase(os.path.normpath(str(resolved)))


def _invalid_config_dir(spec):
    if spec.report_config_dir:
        raise SessionInfoError(f"Invalid configuration directory in {spec.config_env_var}.")
    return None, None


def _resolve_base_dir(env, spec, home, cwd=None):
    override = env.get(spec.config_env_var)
    if override is not None and override != "":
        if not isinstance(override, str) or _has_control_or_line_break(override):
            return _invalid_config_dir(spec)
        base = pathlib.Path(override)
        if not base.is_absolute():
            if cwd is not None:
                base = pathlib.Path(cwd) / base
            if not base.is_absolute():
                try:
                    base = pathlib.Path(os.path.abspath(str(base)))
                except OSError:
                    return _invalid_config_dir(spec)
            try:
                base = base.resolve(strict=False)
            except (OSError, RuntimeError):
                base = pathlib.Path(os.path.normpath(str(base)))
        display_path = str(base)
        if not display_path or _has_control_or_line_break(display_path):
            return _invalid_config_dir(spec)
        if not spec.report_config_dir:
            return base, None
        if home is not None:
            default_dir = pathlib.Path(home).joinpath(*spec.default_parts)
        else:
            try:
                default_dir = pathlib.Path.home().joinpath(*spec.default_parts)
            except RuntimeError:
                default_dir = None
        if default_dir is not None and (
            _normalize_path_for_compare(base) == _normalize_path_for_compare(default_dir)
        ):
            return base, None
        return base, f"{spec.config_env_var}={display_path}"
    if home is None:
        try:
            base_home = pathlib.Path.home()
        except RuntimeError:
            return None, None
    else:
        base_home = pathlib.Path(home)
    return base_home.joinpath(*spec.default_parts), None


def _ranked_regular_files(candidates):
    ranked = []
    for path in candidates:
        try:
            stat_result = _lstat_regular_file(path)
        except OSError:
            continue
        if stat_result is None:
            continue
        ranked.append(((stat_result.st_mtime_ns, str(path)), path))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [path for _key, path in ranked]


def _newest_regular_file(candidates):
    ranked = _ranked_regular_files(candidates)
    return ranked[0] if ranked else None


# Coupled with skills/session-archive/native.py (primary_id, root_files,
# is_allowed): both locate and validate Claude Code transcripts at
# projects/*/<id>.jsonl. Updating only this file leaves session-archive
# failing to locate or validate Claude transcripts.
def _find_claude_transcript(base, session_id):
    if base is None:
        return []
    projects = base / "projects"
    if not _lstat_real_dir(projects):
        return []
    try:
        entries = list(projects.iterdir())
    except OSError:
        return []
    filename = f"{session_id}.jsonl"
    candidates = [entry / filename for entry in entries if _lstat_real_dir(entry)]
    newest = _newest_regular_file(candidates)
    return [newest] if newest is not None else []


# Coupled with skills/session-archive/native.py (CODEX_ROLLOUT): both match Codex
# rollout filenames with optional _<uuid> suffixes. Updating only this file
# leaves session-archive failing to locate or validate matching Codex rollouts.
def _matches_codex_transcript_name(name, session_id):
    if not name.endswith(".jsonl"):
        return False
    stem = name[:-6]
    if stem == session_id or stem.endswith(f"-{session_id}"):
        return True
    head, sep, tail = stem.rpartition("_")
    return bool(
        sep
        and (head == session_id or head.endswith(f"-{session_id}"))
        and CODEX_UUID_RE.fullmatch(tail)
    )


# Coupled with skills/session-archive/native.py (primary_id, root_files,
# is_allowed): both locate and validate Codex rollouts under 3-level
# sessions/YYYY/MM/DD/ directories (matching MAX_CODEX_SESSIONS_DEPTH).
# Updating only this file leaves session-archive failing to locate or validate
# matching Codex rollouts.
def _find_codex_transcript(base, session_id):
    if base is None:
        return []
    sessions = base / "sessions"
    if not _lstat_real_dir(sessions):
        return []
    candidates = []
    for dirpath, dirnames, filenames in os.walk(sessions, onerror=lambda _exc: None):
        current = pathlib.Path(dirpath)
        depth = len(current.relative_to(sessions).parts)
        if depth >= MAX_CODEX_SESSIONS_DEPTH:
            dirnames.clear()
        else:
            dirnames[:] = [name for name in dirnames if _lstat_real_dir(current / name)]
        for name in filenames:
            if _matches_codex_transcript_name(name, session_id):
                candidates.append(current / name)
    return _ranked_regular_files(candidates)


# Coupled with skills/session-archive/native.py (native_settings, is_allowed):
# both locate and validate Antigravity transcripts at
# brain/<id>/.system_generated/logs/transcript.jsonl. Updating only this file
# leaves session-archive missing or rejecting Antigravity transcripts.
def _find_antigravity_transcript(base, session_id):
    if base is None:
        return []
    current = base
    for part in ("brain", session_id, ".system_generated", "logs"):
        current = current / part
        if not _lstat_real_dir(current):
            return []
    candidate = current / "transcript.jsonl"
    try:
        stat_result = _lstat_regular_file(candidate)
    except OSError:
        return []
    return [candidate] if stat_result is not None else []


@dataclasses.dataclass(frozen=True)
class _HarnessSpec:
    config_env_var: str
    default_parts: tuple[str, ...]
    report_config_dir: bool
    find_transcript: collections.abc.Callable[[pathlib.Path | None, str], list[pathlib.Path]]
    parse_transcript: collections.abc.Callable[
        [pathlib.Path, str], tuple[str | None, str | None] | None
    ]


# Coupled with skills/session-archive/native.py (homes): both map
# CLAUDE_CONFIG_DIR, CODEX_HOME, and default harness subdirectories. Updating
# only this file leaves session-archive missing session directories.
_HARNESS_SPECS = types.MappingProxyType(
    {
        "claude": _HarnessSpec(
            config_env_var="CLAUDE_CONFIG_DIR",
            default_parts=(".claude",),
            report_config_dir=True,
            find_transcript=_find_claude_transcript,
            parse_transcript=_parse_claude_transcript,
        ),
        "codex": _HarnessSpec(
            config_env_var="CODEX_HOME",
            default_parts=(".codex",),
            report_config_dir=True,
            find_transcript=_find_codex_transcript,
            parse_transcript=_parse_codex_transcript,
        ),
        "antigravity": _HarnessSpec(
            config_env_var="ANTIGRAVITY_APP_DATA_DIR",
            default_parts=(".gemini", "antigravity-cli"),
            report_config_dir=False,
            find_transcript=_find_antigravity_transcript,
            parse_transcript=_parse_antigravity_transcript,
        ),
    }
)


def collect_session_info(env=None, home=None, cwd=None, hostname=None, harness=None):
    """Collect session details and any non-default configuration directory.

    Returns a SessionInfo with None for unavailable optional fields without
    falling back to global harness defaults. Raises SessionInfoError for an
    invalid or conflicting session ID, a missing session ID for an explicit
    harness, an unsupported harness, an unreadable or invalid working
    directory, or an invalid CLAUDE_CONFIG_DIR or CODEX_HOME value.
    """
    env_map = os.environ if env is None else env

    if hostname is None:
        try:
            raw_host = socket.gethostname()
        except OSError:
            raw_host = None
    else:
        raw_host = hostname
    host = _clean_field(raw_host)

    if cwd is None:
        try:
            raw_cwd = os.getcwd()
        except OSError as exc:
            raise SessionInfoError(f"Cannot determine working directory: {exc}") from None
    else:
        raw_cwd = cwd
    if not isinstance(raw_cwd, str) or not raw_cwd or _has_control_or_line_break(raw_cwd):
        raise SessionInfoError(
            "Working directory is empty or contains a control, line-break, "
            "bidirectional, or surrogate character."
        )

    detected_harness, session_id = _detect_harness(env_map, harness=harness)
    if detected_harness is None:
        return SessionInfo(
            host=host,
            working_directory=raw_cwd,
            restart_command=None,
            model=None,
            effort=None,
            configuration_directory=None,
        )

    restart_cmd = _restart_command_for(detected_harness, session_id)
    spec = _HARNESS_SPECS[detected_harness]
    base_dir, config_dir = _resolve_base_dir(env_map, spec, home, cwd=raw_cwd)
    model, effort = None, None
    for transcript in spec.find_transcript(base_dir, session_id):
        try:
            parsed = spec.parse_transcript(transcript, session_id)
        except OSError:
            break
        if parsed is not None:
            model, effort = parsed
            break

    return SessionInfo(
        host=host,
        working_directory=raw_cwd,
        restart_command=restart_cmd,
        model=model,
        effort=effort,
        configuration_directory=config_dir,
    )


def format_session_info(info):
    """Format SessionInfo for agent-roster registration."""
    lines = [
        f"Host: {info.host if info.host is not None else UNKNOWN}",
        f"Working directory: {info.working_directory}",
        f"Restart command: {info.restart_command if info.restart_command is not None else UNKNOWN}",
        f"Model: {info.model if info.model is not None else UNKNOWN}",
        f"Effort: {info.effort if info.effort is not None else UNKNOWN}",
    ]
    if info.configuration_directory is not None:
        lines.append(f"Configuration directory: {info.configuration_directory}")
    return "\n".join(lines)


def build_parser():
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description=(
            "Print host, working directory, CLI restart command, model, effort, "
            "and non-default configuration directory for the active session."
        )
    )
    parser.add_argument(
        "--harness",
        choices=HARNESS_NAMES,
        help="Select the harness explicitly when multiple session IDs are set.",
    )
    return parser


def main(argv=None):
    """Run the CLI and return a process exit status."""
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(errors="replace")
        except (OSError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        info = collect_session_info(harness=args.harness)
    except SessionInfoError as exc:
        sys.stderr.write(f"Error: {exc}\n")
        return 1
    try:
        sys.stdout.write(format_session_info(info) + "\n")
    except UnicodeEncodeError:
        sys.stderr.write(
            "Error: The stdout encoding cannot encode all output characters. Set PYTHONUTF8=1.\n"
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
