import importlib.util
import io
import json
import os
import pathlib
import socket
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock


SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "skills/zulip/zulip-session-info.py"
HARNESS_AND_CONFIG_ENV_VARS = (
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CONFIG_DIR",
    "CODEX_THREAD_ID",
    "CODEX_HOME",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_APP_DATA_DIR",
)
HOME_ENV_VARS = ("HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH")


def load_module():
    spec = importlib.util.spec_from_file_location("zulip_session_info", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["zulip_session_info"] = mod
    spec.loader.exec_module(mod)
    return mod


def write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [record if isinstance(record, str) else json.dumps(record) for record in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_decoy_global_configs(home):
    claude_cfg = home / ".claude/settings.json"
    claude_cfg.parent.mkdir(parents=True, exist_ok=True)
    claude_cfg.write_text(
        json.dumps({"model": "decoy-global-claude", "effortLevel": "xhigh"}),
        encoding="utf-8",
    )
    codex_cfg = home / ".codex/config.toml"
    codex_cfg.parent.mkdir(parents=True, exist_ok=True)
    codex_cfg.write_text(
        'model = "decoy-global-codex"\nmodel_reasoning_effort = "high"\n',
        encoding="utf-8",
    )
    agy_cfg = home / ".gemini/antigravity-cli/settings.json"
    agy_cfg.parent.mkdir(parents=True, exist_ok=True)
    agy_cfg.write_text(
        json.dumps({"model": "Decoy Global (XHigh)"}),
        encoding="utf-8",
    )


def scrubbed_subprocess_env(extra):
    env = dict(os.environ)
    for key in (*HOME_ENV_VARS, *HARNESS_AND_CONFIG_ENV_VARS):
        env.pop(key, None)
    env.update(extra)
    return env


def expected_local_hostname():
    try:
        raw = socket.gethostname()
    except OSError:
        return "unknown"
    stripped = raw.strip()
    return stripped if stripped else "unknown"


class ZulipSessionInfoTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()

    def test_format_session_info_renders_populated_and_none_fields(self):
        # Keep type annotations deferred as strings so str | None imports on Python 3.9.
        self.assertEqual(self.mod.SessionInfo.__annotations__["host"], "str | None")
        populated = self.mod.SessionInfo(
            host="test-host",
            working_directory="/work/repo",
            restart_command="claude --resume abc",
            model="claude-opus-5-5",
            effort="high",
        )
        self.assertEqual(
            self.mod.format_session_info(populated),
            "\n".join(
                (
                    "Host: test-host",
                    "Working directory: /work/repo",
                    "Restart command: claude --resume abc",
                    "Model: claude-opus-5-5",
                    "Effort: high",
                )
            ),
        )
        with_config_dir = self.mod.SessionInfo(
            host="test-host",
            working_directory="/work/repo",
            restart_command="claude --resume abc",
            model="claude-opus-5-5",
            effort="high",
            configuration_directory="CLAUDE_CONFIG_DIR=/alt/claude",
        )
        self.assertEqual(
            self.mod.format_session_info(with_config_dir),
            "\n".join(
                (
                    "Host: test-host",
                    "Working directory: /work/repo",
                    "Restart command: claude --resume abc",
                    "Model: claude-opus-5-5",
                    "Effort: high",
                    "Configuration directory: CLAUDE_CONFIG_DIR=/alt/claude",
                )
            ),
        )
        absent = self.mod.SessionInfo(
            host=None,
            working_directory="/work/repo",
            restart_command=None,
            model=None,
            effort=None,
        )
        self.assertEqual(
            self.mod.format_session_info(absent),
            "\n".join(
                (
                    "Host: unknown",
                    "Working directory: /work/repo",
                    "Restart command: unknown",
                    "Model: unknown",
                    "Effort: unknown",
                )
            ),
        )

    def test_claude_default_home_custom_dir_and_empty_override(self):
        session_id = "11111111-2222-4333-8444-555555555551"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            custom = root / "custom-claude"
            write_jsonl(
                home / ".claude/projects/proj-a" / f"{session_id}.jsonl",
                [
                    {
                        "type": "assistant",
                        "effort": " medium ",
                        "message": {"model": " claude-opus-5-5 "},
                    }
                ],
            )
            write_jsonl(
                custom / "projects/proj-b" / f"{session_id}.jsonl",
                [{"type": "assistant", "effort": "high", "message": {"model": "claude-opus-4-6"}}],
            )

            default_info = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work/repo",
                hostname="other-host",
            )
            self.assertEqual(default_info.host, "other-host")
            self.assertEqual(default_info.working_directory, "/work/repo")
            self.assertEqual(default_info.restart_command, f"claude --resume {session_id}")
            self.assertEqual(default_info.model, "claude-opus-5-5")
            self.assertEqual(default_info.effort, "medium")
            self.assertIsNone(default_info.configuration_directory)

            custom_info = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id, "CLAUDE_CONFIG_DIR": str(custom)},
                home=home,
                cwd="/work/repo",
                hostname="other-host",
            )
            self.assertEqual(custom_info.model, "claude-opus-4-6")
            self.assertEqual(custom_info.effort, "high")
            self.assertEqual(custom_info.configuration_directory, f"CLAUDE_CONFIG_DIR={custom}")

            empty_override = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id, "CLAUDE_CONFIG_DIR": ""},
                home=home,
                cwd="/work/repo",
                hostname="other-host",
            )
            self.assertEqual(empty_override.model, "claude-opus-5-5")
            self.assertEqual(empty_override.effort, "medium")
            self.assertIsNone(empty_override.configuration_directory)

    def test_claude_multiturn_filtering_synthetic_utf8_and_json_limits(self):
        session_id = "11111111-2222-4333-8444-555555555552"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            transcript = home / ".claude/projects/proj" / f"{session_id}.jsonl"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            lines = [
                b"\xff\xfe\n",
                b"\n",
                b"not-json{\n",
                b"null\n",
                b"[]\n",
                b"123\n",
                b'"text"\n',
                b'{"type":"user","big":' + (b"1" * 4400) + b"}\n",
                json.dumps({"type": "assistant", "message": None, "effort": "low"}).encode()
                + b"\n",
                json.dumps(
                    {
                        "sessionId": session_id,
                        "isSidechain": False,
                        "type": "assistant",
                        "effort": "high",
                        "message": {"model": "claude-opus-4-6"},
                    }
                ).encode()
                + b"\n",
                json.dumps(
                    {
                        "sessionId": session_id,
                        "isSidechain": False,
                        "type": "assistant",
                        "effort": "medium",
                        "message": {"model": "claude-opus-5-5"},
                    }
                ).encode()
                + b"\n",
                json.dumps(
                    {
                        "sessionId": session_id,
                        "type": "user",
                        "effort": "low",
                        "message": {"model": "decoy-user-model"},
                    }
                ).encode()
                + b"\n",
                json.dumps(
                    {
                        "sessionId": session_id,
                        "isSidechain": True,
                        "type": "assistant",
                        "effort": "low",
                        "message": {"model": "claude-haiku-sidechain"},
                    }
                ).encode()
                + b"\n",
                json.dumps(
                    {"type": "assistant", "effort": None, "message": {"model": " <synthetic> "}}
                ).encode()
                + b"\n",
                json.dumps({"type": "assistant", "message": None, "effort": "low"}).encode()
                + b"\n",
            ]
            transcript.write_bytes(b"".join(lines))

            info = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(info.host, "test-host")
            self.assertEqual(info.model, "claude-opus-5-5")
            self.assertEqual(info.effort, "medium")

            write_jsonl(
                transcript,
                [
                    {"trigger_recursion": True},
                    {"type": "assistant", "effort": "high", "message": {"model": "claude-opus-5-5"}},
                ],
            )
            real_loads = json.loads

            def flaky_loads(text):
                if "trigger_recursion" in text:
                    raise RecursionError("deeply nested")
                return real_loads(text)

            with unittest.mock.patch.object(json, "loads", side_effect=flaky_loads):
                recovered = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": session_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(recovered.model, "claude-opus-5-5")
            self.assertEqual(recovered.effort, "high")

    def test_claude_forked_session_id_does_not_leak_parent_model_or_effort(self):
        parent_id = "11111111-2222-4333-8444-555555555553"
        child_id = "11111111-2222-4333-8444-555555555554"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            transcript = home / ".claude/projects/proj" / f"{child_id}.jsonl"
            write_jsonl(
                transcript,
                [
                    {
                        "sessionId": parent_id,
                        "type": "assistant",
                        "effort": "high",
                        "message": {"model": "claude-parent-model"},
                    }
                ],
            )
            parent_only = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": child_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertIsNone(parent_only.model)
            self.assertIsNone(parent_only.effort)

            write_jsonl(
                transcript,
                [
                    {
                        "sessionId": parent_id,
                        "type": "assistant",
                        "effort": "high",
                        "message": {"model": "claude-opus-5-5"},
                    },
                    {
                        "sessionId": child_id,
                        "type": "assistant",
                        "message": {"model": "claude-opus-5-5"},
                    },
                ],
            )
            child_turn = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": child_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(child_turn.model, "claude-opus-5-5")
            self.assertIsNone(child_turn.effort)

    def test_claude_effort_clearing_and_malformed_records(self):
        session_id = "11111111-2222-4333-8444-555555555555"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            transcript = home / ".claude/projects/proj" / f"{session_id}.jsonl"

            write_jsonl(
                transcript,
                [
                    {"type": "assistant", "effort": "medium", "message": {"model": "claude-opus-5-5"}},
                    {"type": "assistant", "message": {"model": "claude-opus-5-5"}},
                ],
            )
            cleared_omitted = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(cleared_omitted.model, "claude-opus-5-5")
            self.assertIsNone(cleared_omitted.effort)

            write_jsonl(
                transcript,
                [
                    {"type": "assistant", "effort": "medium", "message": {"model": "claude-opus-5-5"}},
                    {"type": "assistant", "effort": None, "message": {"model": "claude-opus-5-5"}},
                ],
            )
            cleared_null = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(cleared_null.model, "claude-opus-5-5")
            self.assertIsNone(cleared_null.effort)

            write_jsonl(
                transcript,
                [
                    {"type": "assistant", "effort": "high", "message": {"model": "claude-opus-5-5"}},
                    {"type": "assistant", "message": {"model": "claude-haiku-5"}},
                ],
            )
            cleared_switch = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(cleared_switch.model, "claude-haiku-5")
            self.assertIsNone(cleared_switch.effort)

            write_jsonl(
                transcript,
                [
                    {"type": "assistant", "effort": "high", "message": {"model": "claude-opus-5-5"}},
                    {"type": "assistant", "effort": "low", "message": {"model": "   "}},
                    {"type": "assistant", "effort": "low", "message": {"model": "bad\nmodel"}},
                    {"type": "assistant", "effort": "low", "message": {"model": "bad\ud800model"}},
                    {"type": "assistant", "effort": "low", "message": {"model": "bad\u202emodel"}},
                    {"type": "assistant", "effort": "low", "message": {"model": "m" * 257}},
                    {"type": "assistant", "effort": "low", "message": {"model": 123}},
                    {"type": "assistant", "effort": "low", "message": {}},
                ],
            )
            bad_model = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(bad_model.model, "claude-opus-5-5")
            self.assertEqual(bad_model.effort, "high")

            for bad_effort in (
                "bad\nline",
                "bad\u2028line",
                "bad\x1b[31m",
                "bad\ud800effort",
                "bad\u2066effort",
                "e" * 65,
                "   ",
                123,
                ["high"],
            ):
                with self.subTest(bad_effort=bad_effort):
                    write_jsonl(
                        transcript,
                        [
                            {
                                "type": "assistant",
                                "effort": "high",
                                "message": {"model": "claude-opus-5-5"},
                            },
                            {
                                "type": "assistant",
                                "effort": bad_effort,
                                "message": {"model": "claude-opus-5-5"},
                            },
                        ],
                    )
                    fail_closed = self.mod.collect_session_info(
                        env={"CLAUDE_CODE_SESSION_ID": session_id},
                        home=home,
                        cwd="/work",
                        hostname="test-host",
                    )
                    self.assertEqual(fail_closed.model, "claude-opus-5-5")
                    self.assertIsNone(fail_closed.effort)

            write_jsonl(
                transcript,
                [
                    {
                        "type": "assistant",
                        "effort": "e" * 64,
                        "message": {"model": "m" * 256},
                    }
                ],
            )
            max_valid = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(max_valid.model, "m" * 256)
            self.assertEqual(max_valid.effort, "e" * 64)

    def test_claude_newest_match_tiebreak_directory_match_and_errors(self):
        session_id = "11111111-2222-4333-8444-555555555556"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            write_decoy_global_configs(home)
            smaller_path = home / ".claude/projects/proj-a" / f"{session_id}.jsonl"
            larger_path = home / ".claude/projects/proj-b" / f"{session_id}.jsonl"
            dir_match = home / ".claude/projects/proj-c" / f"{session_id}.jsonl"
            write_jsonl(
                smaller_path,
                [{"type": "assistant", "effort": "xhigh", "message": {"model": "newer-model"}}],
            )
            write_jsonl(
                larger_path,
                [{"type": "assistant", "effort": "low", "message": {"model": "older-model"}}],
            )
            dir_match.mkdir(parents=True)
            os.utime(smaller_path, (1_700_000_010, 1_700_000_010))
            os.utime(larger_path, (1_700_000_000, 1_700_000_000))

            info = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": session_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(info.model, "newer-model")
            self.assertEqual(info.effort, "xhigh")

            os.utime(smaller_path, (1_700_000_020, 1_700_000_020))
            os.utime(larger_path, (1_700_000_020, 1_700_000_020))
            self.assertEqual(
                self.mod._newest_regular_file([smaller_path, larger_path]),
                larger_path,
            )
            self.assertEqual(
                self.mod._newest_regular_file([larger_path, smaller_path]),
                larger_path,
            )

            real_lstat = pathlib.Path.lstat

            def flaky_lstat(path_obj, *args, **kwargs):
                if path_obj == larger_path:
                    raise OSError("vanished")
                return real_lstat(path_obj, *args, **kwargs)

            with unittest.mock.patch.object(
                pathlib.Path, "lstat", autospec=True, side_effect=flaky_lstat
            ):
                fallback = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": session_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(fallback.model, "newer-model")
            self.assertEqual(fallback.effort, "xhigh")

            def flaky_dir_lstat(path_obj, *args, **kwargs):
                if path_obj == larger_path.parent:
                    raise OSError("unreadable project dir")
                return real_lstat(path_obj, *args, **kwargs)

            with unittest.mock.patch.object(
                pathlib.Path, "lstat", autospec=True, side_effect=flaky_dir_lstat
            ):
                dir_fallback = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": session_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(dir_fallback.model, "newer-model")
            self.assertEqual(dir_fallback.effort, "xhigh")

            with unittest.mock.patch.object(
                pathlib.Path, "iterdir", side_effect=OSError("permission denied")
            ):
                iterdir_failed = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": session_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(iterdir_failed.restart_command, f"claude --resume {session_id}")
            self.assertIsNone(iterdir_failed.model)
            self.assertIsNone(iterdir_failed.effort)

            with unittest.mock.patch.object(
                self.mod, "_open_transcript", side_effect=OSError("permission denied")
            ):
                unreadable = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": session_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(unreadable.restart_command, f"claude --resume {session_id}")
            self.assertIsNone(unreadable.model)
            self.assertIsNone(unreadable.effort)

            missing = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": "missing-session-id"},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(missing.restart_command, "claude --resume missing-session-id")
            self.assertIsNone(missing.model)
            self.assertIsNone(missing.effort)

    def test_codex_default_home_custom_dir_exact_prefixed_split_and_decoy_filenames(self):
        thread_id = "22222222-2222-4333-8444-555555555551"
        physical_id = "33333333-2222-4333-8444-555555555559"
        other_id = "44444444-2222-4333-8444-555555555559"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            custom = root / "custom-codex"
            real_tx = home / f".codex/sessions/2026/12/06/rollout-2026-12-06-{thread_id}.jsonl"
            decoys = (
                home / f".codex/sessions/2026/12/07/other{thread_id}.jsonl",
                home / f".codex/sessions/2026/12/07/other{thread_id}_{physical_id}.jsonl",
                home / f".codex/sessions/2026/12/07/rollout-2026-12-07-{other_id}_{thread_id}.jsonl",
                home / f".codex/sessions/2026/12/07/rollout-2026-12-07-{thread_id}_notauuid.jsonl",
                home / f".codex/sessions/2026/12/07/rollout-2026-12-07-{thread_id}.jsonx",
                home / f".codex/sessions/2026/12/07/rollout.jsonl-{thread_id}.jsonx",
                home / f".codex/sessions/2026/12/07/rollout-2026-12-07-{thread_id}.jsonl.zst",
            )
            write_jsonl(
                real_tx,
                [{"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}}],
            )
            os.utime(real_tx, (1_700_000_000, 1_700_000_000))
            for decoy in decoys:
                write_jsonl(
                    decoy,
                    [{"type": "turn_context", "payload": {"model": "decoy-model", "effort": "low"}}],
                )
                os.utime(decoy, (1_700_000_020, 1_700_000_020))

            write_jsonl(
                custom / f"sessions/2026/12/06/{thread_id}.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-6.1-sol", "effort": "medium"}}],
            )

            default_info = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(default_info.host, "test-host")
            self.assertEqual(default_info.restart_command, f"codex resume {thread_id}")
            self.assertEqual(default_info.model, "gpt-6.2-astra")
            self.assertEqual(default_info.effort, "high")
            self.assertIsNone(default_info.configuration_directory)

            split_tx = (
                home
                / f".codex/sessions/2026/12/08/rollout-2026-12-08-{thread_id}_{physical_id}.jsonl"
            )
            write_jsonl(
                split_tx,
                [{"type": "turn_context", "payload": {"model": "gpt-6.3-split", "effort": "xhigh"}}],
            )
            os.utime(split_tx, (1_700_000_030, 1_700_000_030))
            split_info = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(split_info.model, "gpt-6.3-split")
            self.assertEqual(split_info.effort, "xhigh")

            underscore_id = "sess_1"
            write_jsonl(
                home / f".codex/sessions/2026/12/08/{underscore_id}_{physical_id}.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-underscore", "effort": "low"}}],
            )
            underscore_info = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": underscore_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(underscore_info.model, "gpt-underscore")
            self.assertEqual(underscore_info.effort, "low")

            custom_info = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id, "CODEX_HOME": str(custom)},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(custom_info.model, "gpt-6.1-sol")
            self.assertEqual(custom_info.effort, "medium")
            self.assertEqual(custom_info.configuration_directory, f"CODEX_HOME={custom}")

            empty_override = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id, "CODEX_HOME": ""},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(empty_override.model, "gpt-6.3-split")
            self.assertEqual(empty_override.effort, "xhigh")
            self.assertIsNone(empty_override.configuration_directory)

    def test_codex_record_filtering_interleaving_effort_only_and_fallbacks(self):
        thread_id = "22222222-2222-4333-8444-555555555552"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            transcript = home / f".codex/sessions/2026/12/06/rollout-{thread_id}.jsonl"

            write_jsonl(
                transcript,
                [
                    "null",
                    "[]",
                    "bad{json",
                    {"type": "turn_context", "payload": None},
                    {
                        "type": "turn_context",
                        "payload": {
                            "model": "gpt-6.2-astra",
                            "collaboration_mode": {"settings": {"reasoning_effort": "xhigh"}},
                        },
                    },
                    {
                        "type": "session_meta",
                        "payload": {"model": "decoy-meta", "effort": "low"},
                    },
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "agent_message",
                            "thread_settings": {"model": "decoy-event", "reasoning_effort": "low"},
                        },
                    },
                    {"type": "turn_context", "payload": None},
                ],
            )
            tc_fallback = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(tc_fallback.model, "gpt-6.2-astra")
            self.assertEqual(tc_fallback.effort, "xhigh")

            write_jsonl(
                transcript,
                [
                    {
                        "type": "turn_context",
                        "payload": {"model": "gpt-6.1-sol", "effort": "low"},
                    },
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {
                                "model": "gpt-6.2-astra",
                                "reasoning_effort": "xhigh",
                                "effort": "low",
                                "collaboration_mode": {"settings": {"reasoning_effort": "low"}},
                            },
                        },
                    },
                    {
                        "type": "turn_context",
                        "payload": {},
                    },
                ],
            )
            interleaved = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(interleaved.model, "gpt-6.2-astra")
            self.assertEqual(interleaved.effort, "xhigh")

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra"}},
                ],
            )
            same_model_cleared = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(same_model_cleared.model, "gpt-6.2-astra")
            self.assertIsNone(same_model_cleared.effort)

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {"reasoning_effort": "low"},
                        },
                    },
                ],
            )
            effort_only_update = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(effort_only_update.model, "gpt-6.2-astra")
            self.assertEqual(effort_only_update.effort, "low")

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {"type": "turn_context", "payload": {"model": None, "effort": None}},
                ],
            )
            model_none_clear = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(model_none_clear.model, "gpt-6.2-astra")
            self.assertIsNone(model_none_clear.effort)

            write_jsonl(
                transcript,
                [
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {"reasoning_effort": "high"},
                        },
                    }
                ],
            )
            effort_only_no_model = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertIsNone(effort_only_no_model.model)
            self.assertEqual(effort_only_no_model.effort, "high")

            write_jsonl(
                transcript,
                [
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {"reasoning_effort": "high"},
                        },
                    },
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra"}},
                ],
            )
            model_snapshot_clears = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(model_snapshot_clears.model, "gpt-6.2-astra")
            self.assertIsNone(model_snapshot_clears.effort)

            write_jsonl(
                transcript,
                [
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {"model": "gpt-6.2-astra", "effort": "high"},
                        },
                    }
                ],
            )
            secondary_effort = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(secondary_effort.model, "gpt-6.2-astra")
            self.assertEqual(secondary_effort.effort, "high")

            write_jsonl(
                transcript,
                [
                    {
                        "type": "event_msg",
                        "payload": {"type": "thread_settings_applied", "thread_settings": []},
                    },
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {
                                "model": "gpt-6.2-astra",
                                "collaboration_mode": {"settings": {"reasoning_effort": "medium"}},
                            },
                        },
                    },
                    {
                        "type": "event_msg",
                        "payload": {"type": "thread_settings_applied", "thread_settings": []},
                    },
                ],
            )
            ts_fallback = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(ts_fallback.model, "gpt-6.2-astra")
            self.assertEqual(ts_fallback.effort, "medium")

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {"model": "gpt-6.3"},
                        },
                    },
                ],
            )
            ts_omitted_effort = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(ts_omitted_effort.model, "gpt-6.3")
            self.assertIsNone(ts_omitted_effort.effort)

    def test_codex_null_precedence_clearing_and_malformed_fields(self):
        thread_id = "22222222-2222-4333-8444-555555555553"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            transcript = home / f".codex/sessions/2026/12/06/rollout-{thread_id}.jsonl"

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {
                        "type": "turn_context",
                        "payload": {
                            "model": "gpt-6.2-astra",
                            "effort": None,
                            "collaboration_mode": {"settings": {"reasoning_effort": "high"}},
                        },
                    },
                ],
            )
            tc_null = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(tc_null.model, "gpt-6.2-astra")
            self.assertIsNone(tc_null.effort)

            for collab_effort in (None, "bad\nline"):
                with self.subTest(collab_effort=collab_effort):
                    write_jsonl(
                        transcript,
                        [
                            {
                                "type": "turn_context",
                                "payload": {"model": "gpt-6.2-astra", "effort": "high"},
                            },
                            {
                                "type": "turn_context",
                                "payload": {
                                    "collaboration_mode": {
                                        "settings": {"reasoning_effort": collab_effort}
                                    }
                                },
                            },
                        ],
                    )
                    collab_clear = self.mod.collect_session_info(
                        env={"CODEX_THREAD_ID": thread_id},
                        home=home,
                        cwd="/work",
                        hostname="test-host",
                    )
                    self.assertEqual(collab_clear.model, "gpt-6.2-astra")
                    self.assertIsNone(collab_clear.effort)

            write_jsonl(
                transcript,
                [
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {"model": "gpt-6.2-astra", "reasoning_effort": "high"},
                        },
                    },
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "thread_settings_applied",
                            "thread_settings": {
                                "model": "gpt-6.2-astra",
                                "reasoning_effort": None,
                                "effort": "high",
                                "collaboration_mode": {"settings": {"reasoning_effort": "high"}},
                            },
                        },
                    },
                ],
            )
            ts_null = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertIsNone(ts_null.effort)

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {
                        "type": "turn_context",
                        "payload": {"model": "gpt-lite", "collaboration_mode": "not-a-dict"},
                    },
                    {
                        "type": "turn_context",
                        "payload": {
                            "model": "gpt-lite",
                            "collaboration_mode": {"settings": "not-a-dict"},
                        },
                    },
                ],
            )
            switched = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(switched.model, "gpt-lite")
            self.assertIsNone(switched.effort)

            write_jsonl(
                transcript,
                [
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}},
                    {"type": "turn_context", "payload": {"model": "bad\nmodel", "effort": "low"}},
                    {"type": "turn_context", "payload": {"model": "   ", "effort": "low"}},
                    {"type": "turn_context", "payload": {"model": 123, "effort": "low"}},
                ],
            )
            bad_model = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(bad_model.model, "gpt-6.2-astra")
            self.assertEqual(bad_model.effort, "high")

            for bad_effort in ("bad\nline", "bad\u2029line", "bad\ud800effort", "   ", 123, True):
                with self.subTest(bad_effort=bad_effort):
                    write_jsonl(
                        transcript,
                        [
                            {
                                "type": "turn_context",
                                "payload": {"model": "gpt-6.2-astra", "effort": "high"},
                            },
                            {
                                "type": "turn_context",
                                "payload": {"model": "gpt-6.2-astra", "effort": bad_effort},
                            },
                        ],
                    )
                    fail_closed = self.mod.collect_session_info(
                        env={"CODEX_THREAD_ID": thread_id},
                        home=home,
                        cwd="/work",
                        hostname="test-host",
                    )
                    self.assertEqual(fail_closed.model, "gpt-6.2-astra")
                    self.assertIsNone(fail_closed.effort)

    def test_codex_newest_match_directory_match_and_errors(self):
        thread_id = "22222222-2222-4333-8444-555555555554"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            write_decoy_global_configs(home)
            smaller_path = home / f".codex/sessions/2026/12/05/rollout-a-{thread_id}.jsonl"
            larger_path = home / f".codex/sessions/2026/12/06/rollout-b-{thread_id}.jsonl"
            dir_match = home / f".codex/sessions/2026/12/07/{thread_id}.jsonl"
            write_jsonl(
                smaller_path,
                [{"type": "turn_context", "payload": {"model": "newer-codex", "effort": "high"}}],
            )
            write_jsonl(
                larger_path,
                [{"type": "turn_context", "payload": {"model": "older-codex", "effort": "low"}}],
            )
            dir_match.mkdir(parents=True)
            os.utime(smaller_path, (1_700_000_010, 1_700_000_010))
            os.utime(larger_path, (1_700_000_000, 1_700_000_000))

            info = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": thread_id}, home=home, cwd="/work", hostname="test-host"
            )
            self.assertEqual(info.model, "newer-codex")
            self.assertEqual(info.effort, "high")

            os.utime(smaller_path, (1_700_000_020, 1_700_000_020))
            os.utime(larger_path, (1_700_000_020, 1_700_000_020))
            self.assertEqual(
                self.mod._ranked_regular_files([smaller_path, larger_path]),
                [larger_path, smaller_path],
            )
            self.assertEqual(
                self.mod._ranked_regular_files([larger_path, smaller_path]),
                [larger_path, smaller_path],
            )

            real_lstat = pathlib.Path.lstat

            def flaky_lstat(path_obj, *args, **kwargs):
                if path_obj == larger_path:
                    raise OSError("unreadable")
                return real_lstat(path_obj, *args, **kwargs)

            with unittest.mock.patch.object(
                pathlib.Path, "lstat", autospec=True, side_effect=flaky_lstat
            ):
                fallback = self.mod.collect_session_info(
                    env={"CODEX_THREAD_ID": thread_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(fallback.model, "newer-codex")
            self.assertEqual(fallback.effort, "high")

            real_open_transcript = self.mod._open_transcript

            def fail_newest_only(path_obj):
                if path_obj == larger_path:
                    raise OSError("io error")
                return real_open_transcript(path_obj)

            with unittest.mock.patch.object(
                self.mod, "_open_transcript", side_effect=fail_newest_only
            ):
                unreadable = self.mod.collect_session_info(
                    env={"CODEX_THREAD_ID": thread_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(unreadable.restart_command, f"codex resume {thread_id}")
            self.assertIsNone(unreadable.model)
            self.assertIsNone(unreadable.effort)

            missing = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": "missing-thread-id"},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(missing.restart_command, "codex resume missing-thread-id")
            self.assertIsNone(missing.model)
            self.assertIsNone(missing.effort)

    def test_antigravity_default_custom_suffixes_edge_cases_and_errors(self):
        conv_id = "33333333-2222-4333-8444-555555555551"
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            write_decoy_global_configs(home)
            custom = root / "custom-agy"
            default_tx = (
                home
                / ".gemini/antigravity-cli/brain"
                / conv_id
                / ".system_generated/logs/transcript.jsonl"
            )
            custom_tx = custom / "brain" / conv_id / ".system_generated/logs/transcript.jsonl"

            for effort in ("low", "medium", "high", "xhigh", "max"):
                with self.subTest(effort=effort):
                    write_jsonl(
                        default_tx,
                        [{"type": "PLANNER_RESPONSE", "model": f" gemini-4-neon-{effort} "}],
                    )
                    info = self.mod.collect_session_info(
                        env={"ANTIGRAVITY_CONVERSATION_ID": conv_id},
                        home=home,
                        cwd="/work",
                        hostname="test-host",
                    )
                    self.assertEqual(info.host, "test-host")
                    self.assertEqual(info.restart_command, f"agy --conversation {conv_id}")
                    self.assertEqual(info.model, "gemini-4-neon")
                    self.assertEqual(info.effort, effort)

            write_jsonl(
                custom_tx,
                [{"type": "PLANNER_RESPONSE", "model": "claude-opus-5-5-medium"}],
            )
            custom_info = self.mod.collect_session_info(
                env={
                    "ANTIGRAVITY_CONVERSATION_ID": conv_id,
                    "ANTIGRAVITY_APP_DATA_DIR": str(custom),
                },
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(custom_info.model, "claude-opus-5-5")
            self.assertEqual(custom_info.effort, "medium")
            self.assertIsNone(custom_info.configuration_directory)

            empty_override = self.mod.collect_session_info(
                env={"ANTIGRAVITY_CONVERSATION_ID": conv_id, "ANTIGRAVITY_APP_DATA_DIR": ""},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(empty_override.model, "gemini-4-neon")
            self.assertEqual(empty_override.effort, "max")
            self.assertIsNone(empty_override.configuration_directory)

            write_jsonl(
                default_tx,
                [
                    "null",
                    "[]",
                    "broken{",
                    {"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-xhigh"},
                    {"type": "PLANNER_RESPONSE", "model": "gemini-pro-orchestrator-neon"},
                    {"type": "USER_INPUT", "model": "decoy-user-low"},
                    {"type": "PLANNER_RESPONSE", "model": "bad\nmodel"},
                    {"type": "PLANNER_RESPONSE", "model": "bad\u2028model"},
                    {"type": "PLANNER_RESPONSE", "model": 123},
                    {"type": "PLANNER_RESPONSE", "model": "   "},
                ],
            )
            suffixless = self.mod.collect_session_info(
                env={"ANTIGRAVITY_CONVERSATION_ID": conv_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(suffixless.model, "gemini-pro-orchestrator-neon")
            self.assertIsNone(suffixless.effort)

            write_jsonl(default_tx, [{"type": "PLANNER_RESPONSE", "model": "-high"}])
            suffix_only = self.mod.collect_session_info(
                env={"ANTIGRAVITY_CONVERSATION_ID": conv_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(suffix_only.model, "-high")
            self.assertIsNone(suffix_only.effort)

            with unittest.mock.patch.object(
                self.mod, "_open_transcript", side_effect=OSError("locked")
            ):
                unreadable = self.mod.collect_session_info(
                    env={"ANTIGRAVITY_CONVERSATION_ID": conv_id},
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                )
            self.assertEqual(unreadable.restart_command, f"agy --conversation {conv_id}")
            self.assertIsNone(unreadable.model)
            self.assertIsNone(unreadable.effort)

            dir_conv = "dir-conv-1"
            (
                home
                / ".gemini/antigravity-cli/brain"
                / dir_conv
                / ".system_generated/logs/transcript.jsonl"
            ).mkdir(parents=True)
            dir_info = self.mod.collect_session_info(
                env={"ANTIGRAVITY_CONVERSATION_ID": dir_conv},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(dir_info.restart_command, f"agy --conversation {dir_conv}")
            self.assertIsNone(dir_info.model)
            self.assertIsNone(dir_info.effort)

            empty_logs_conv = "empty-logs-conv"
            (
                home
                / ".gemini/antigravity-cli/brain"
                / empty_logs_conv
                / ".system_generated/logs"
            ).mkdir(parents=True)
            empty_logs_info = self.mod.collect_session_info(
                env={"ANTIGRAVITY_CONVERSATION_ID": empty_logs_conv},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(
                empty_logs_info.restart_command, f"agy --conversation {empty_logs_conv}"
            )
            self.assertIsNone(empty_logs_info.model)
            self.assertIsNone(empty_logs_info.effort)

            missing = self.mod.collect_session_info(
                env={"ANTIGRAVITY_CONVERSATION_ID": "missing-conv-id"},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(missing.restart_command, "agy --conversation missing-conv-id")
            self.assertIsNone(missing.model)
            self.assertIsNone(missing.effort)

    def test_empty_and_non_matching_readable_transcripts_across_all_harnesses(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            write_decoy_global_configs(home)
            cases = (
                (
                    {"CLAUDE_CODE_SESSION_ID": "cl-empty"},
                    home / ".claude/projects/p/cl-empty.jsonl",
                    [{"type": "user", "message": {"model": "decoy"}}],
                ),
                (
                    {"CODEX_THREAD_ID": "cx-empty"},
                    home / ".codex/sessions/2026/12/06/rollout-cx-empty.jsonl",
                    [{"type": "session_meta", "payload": {"model": "decoy"}}],
                ),
                (
                    {"ANTIGRAVITY_CONVERSATION_ID": "ag-empty"},
                    home / ".gemini/antigravity-cli/brain/ag-empty/.system_generated/logs/transcript.jsonl",
                    [{"type": "USER_INPUT", "model": "decoy-high"}],
                ),
            )
            for env, path, decoy_records in cases:
                with self.subTest(env=env):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("", encoding="utf-8")
                    zero_byte = self.mod.collect_session_info(
                        env=env, home=home, cwd="/work", hostname="test-host"
                    )
                    self.assertIsNone(zero_byte.model)
                    self.assertIsNone(zero_byte.effort)

                    write_jsonl(path, decoy_records)
                    non_matching = self.mod.collect_session_info(
                        env=env, home=home, cwd="/work", hostname="test-host"
                    )
                    self.assertIsNone(non_matching.model)
                    self.assertIsNone(non_matching.effort)

    def test_codex_session_meta_id_matching_dual_meta_and_depth_cap(self):
        short_id = "555555555551"
        other_uuid = f"11111111-2222-4333-8444-{short_id}"
        child_id = "22222222-2222-4333-8444-555555555558"
        parent_id = "99999999-2222-4333-8444-555555555558"
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            colliding = home / f".codex/sessions/2026/12/07/rollout-2026-12-07-{other_uuid}.jsonl"
            write_jsonl(
                colliding,
                [
                    {"type": "session_meta", "payload": {"id": other_uuid}},
                    {"type": "turn_context", "payload": {"model": "wrong-model", "effort": "high"}},
                ],
            )
            os.utime(colliding, (1_700_000_020, 1_700_000_020))

            only_collision = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": short_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertIsNone(only_collision.model)
            self.assertIsNone(only_collision.effort)

            matching = home / f".codex/sessions/2026/12/06/rollout-2026-12-06-{short_id}.jsonl"
            write_jsonl(
                matching,
                [
                    {"type": "session_meta", "payload": {"id": short_id}},
                    {"type": "turn_context", "payload": {"model": "right-model", "effort": "medium"}},
                ],
            )
            os.utime(matching, (1_700_000_010, 1_700_000_010))

            fell_through = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": short_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(fell_through.model, "right-model")
            self.assertEqual(fell_through.effort, "medium")

            newer_matching_empty = (
                home / f".codex/sessions/2026/12/08/rollout-2026-12-08-{short_id}.jsonl"
            )
            write_jsonl(
                newer_matching_empty,
                [{"type": "session_meta", "payload": {"id": short_id}}],
            )
            os.utime(newer_matching_empty, (1_700_000_030, 1_700_000_030))
            does_not_leak_older = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": short_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertIsNone(does_not_leak_older.model)
            self.assertIsNone(does_not_leak_older.effort)

            forked_rollout = (
                home / f".codex/sessions/2026/12/06/rollout-2026-12-06-{child_id}.jsonl"
            )
            write_jsonl(
                forked_rollout,
                [
                    {"type": "session_meta", "payload": {"id": child_id}},
                    {"type": "session_meta", "payload": {"id": parent_id}},
                    {"type": "turn_context", "payload": {"model": "gpt-6.2-fork", "effort": "xhigh"}},
                ],
            )
            forked_info = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": child_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(forked_info.model, "gpt-6.2-fork")
            self.assertEqual(forked_info.effort, "xhigh")

            too_deep = (
                home / f".codex/sessions/2026/12/06/extra/rollout-2026-12-06-{child_id}.jsonl"
            )
            write_jsonl(
                too_deep,
                [
                    {"type": "session_meta", "payload": {"id": child_id}},
                    {"type": "turn_context", "payload": {"model": "too-deep-model", "effort": "low"}},
                ],
            )
            os.utime(forked_rollout, (1_700_000_010, 1_700_000_010))
            os.utime(too_deep, (1_700_000_050, 1_700_000_050))
            depth_capped = self.mod.collect_session_info(
                env={"CODEX_THREAD_ID": child_id},
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(depth_capped.model, "gpt-6.2-fork")
            self.assertEqual(depth_capped.effort, "xhigh")

    def test_iter_json_dicts_skips_oversized_lines_without_unbounded_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "transcript.jsonl"
            small_valid = json.dumps(
                {"type": "assistant", "effort": "high", "message": {"model": "claude-ok"}}
            )
            oversized_mid = json.dumps(
                {
                    "type": "assistant",
                    "effort": "low",
                    "message": {"model": "too-big"},
                    "pad": "x" * 300,
                }
            )
            oversized_eof = json.dumps(
                {
                    "type": "assistant",
                    "effort": "low",
                    "message": {"model": "eof-big"},
                    "pad": "y" * 300,
                }
            )
            smuggled_tail = (" " * (121 + 65536 + 2)) + json.dumps(
                {"type": "assistant", "effort": "low", "message": {"model": "smuggled"}}
            )
            path.write_text(
                f"{oversized_mid}\n{small_valid}\n{smuggled_tail}\n{oversized_eof}",
                encoding="utf-8",
            )

            read_sizes = []
            real_open_transcript = self.mod._open_transcript

            class BoundedSpyHandle:
                def __init__(self, inner):
                    self._inner = inner

                def __enter__(self):
                    return self

                def __exit__(self, *exc_info):
                    return self._inner.__exit__(*exc_info)

                def readline(self, size=-1):
                    read_sizes.append(size)
                    return self._inner.readline(size)

                def __iter__(self):
                    raise AssertionError("Unbounded line iteration must not be used")

            def spy_open(path_obj):
                return BoundedSpyHandle(real_open_transcript(path_obj))

            with unittest.mock.patch.object(self.mod, "MAX_TRANSCRIPT_LINE_CHARS", 120):
                with unittest.mock.patch.object(self.mod, "_open_transcript", side_effect=spy_open):
                    model, effort = self.mod._parse_claude_transcript(path, "sess-1")
            self.assertEqual(model, "claude-ok")
            self.assertEqual(effort, "high")
            self.assertTrue(read_sizes)
            self.assertTrue(
                all(size is not None and 0 < size < len(smuggled_tail) for size in read_sizes)
            )

            exact_limit = json.dumps(
                {"type": "assistant", "effort": "medium", "message": {"model": "exact"}}
            )
            for suffix in ("\n", ""):
                with self.subTest(case="exact_limit", suffix=suffix):
                    path.write_text(exact_limit + suffix, encoding="utf-8")
                    with unittest.mock.patch.object(
                        self.mod, "MAX_TRANSCRIPT_LINE_CHARS", len(exact_limit)
                    ):
                        model, effort = self.mod._parse_claude_transcript(path, "sess-1")
                    self.assertEqual(model, "exact")
                    self.assertEqual(effort, "medium")

            path.write_text(small_valid, encoding="utf-8")
            with unittest.mock.patch.object(
                self.mod, "MAX_TRANSCRIPT_LINE_CHARS", len(small_valid) + 20
            ):
                model, effort = self.mod._parse_claude_transcript(path, "sess-1")
            self.assertEqual(model, "claude-ok")
            self.assertEqual(effort, "high")

            for suffix in ("\n", ""):
                with self.subTest(case="limit_plus_one", suffix=suffix):
                    path.write_text(exact_limit + suffix, encoding="utf-8")
                    with unittest.mock.patch.object(
                        self.mod, "MAX_TRANSCRIPT_LINE_CHARS", len(exact_limit) - 1
                    ):
                        model, effort = self.mod._parse_claude_transcript(path, "sess-1")
                    self.assertIsNone(model)
                    self.assertIsNone(effort)

    def test_open_transcript_and_reparse_point_guards_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            regular = root / "regular.jsonl"
            regular.write_text('{"ok": true}\n', encoding="utf-8")
            subdir = root / "subdir"
            subdir.mkdir()

            with self.assertRaises(OSError):
                self.mod._open_transcript(subdir)

            if hasattr(os, "mkfifo"):
                fifo = root / "pipe.jsonl"
                os.mkfifo(fifo)
                real_close = os.close
                closed_fds = []

                def tracking_close(fd):
                    closed_fds.append(fd)
                    return real_close(fd)

                with unittest.mock.patch.object(os, "close", side_effect=tracking_close):
                    with self.assertRaises(OSError):
                        self.mod._open_transcript(fifo)
                self.assertEqual(len(closed_fds), 1)

            link = root / "link.jsonl"
            try:
                link.symlink_to(regular)
            except OSError:
                link = None
            if link is not None:
                with self.assertRaises(OSError):
                    self.mod._open_transcript(link)

            with unittest.mock.patch.object(self.mod, "_is_windows", return_value=True):
                with self.mod._open_transcript(regular) as win_handle:
                    self.assertEqual(win_handle.read(), '{"ok": true}\n')

                with self.assertRaises(OSError):
                    self.mod._open_transcript(subdir)

                closed_handles = []
                real_open = pathlib.Path.open

                def spy_open(path_obj, *args, **kwargs):
                    handle = real_open(path_obj, *args, **kwargs)
                    orig_close = handle.close

                    def mark_close():
                        closed_handles.append(True)
                        return orig_close()

                    handle.close = mark_close
                    return handle

                regular_stat = regular.lstat()
                fake_fifo_stat = types.SimpleNamespace(
                    st_mode=stat.S_IFIFO | 0o644,
                    st_ino=regular_stat.st_ino,
                    st_dev=regular_stat.st_dev,
                )
                with unittest.mock.patch.object(
                    pathlib.Path, "open", autospec=True, side_effect=spy_open
                ):
                    with unittest.mock.patch.object(os, "fstat", return_value=fake_fifo_stat):
                        with self.assertRaises(OSError):
                            self.mod._open_transcript(regular)
                self.assertEqual(closed_handles, [True])

                closed_handles.clear()
                swapped_stat = types.SimpleNamespace(
                    st_mode=stat.S_IFREG | 0o644,
                    st_ino=regular_stat.st_ino + 1,
                    st_dev=regular_stat.st_dev,
                )
                with unittest.mock.patch.object(
                    pathlib.Path, "open", autospec=True, side_effect=spy_open
                ):
                    with unittest.mock.patch.object(os, "fstat", return_value=swapped_stat):
                        with self.assertRaises(OSError):
                            self.mod._open_transcript(regular)
                self.assertEqual(closed_handles, [True])

            reparse_flag = 0x400
            reparse_file_stat = types.SimpleNamespace(
                st_mode=stat.S_IFREG | 0o644, st_file_attributes=reparse_flag
            )
            reparse_dir_stat = types.SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755, st_file_attributes=reparse_flag
            )
            normal_file_stat = types.SimpleNamespace(
                st_mode=stat.S_IFREG | 0o644, st_file_attributes=0
            )
            with unittest.mock.patch.object(
                stat, "FILE_ATTRIBUTE_REPARSE_POINT", reparse_flag, create=True
            ):
                self.assertTrue(self.mod._is_reparse_point(reparse_file_stat))
                self.assertFalse(self.mod._is_reparse_point(normal_file_stat))
                with unittest.mock.patch.object(
                    pathlib.Path, "lstat", return_value=reparse_file_stat
                ):
                    self.assertIsNone(self.mod._lstat_regular_file(regular))
                    with unittest.mock.patch.object(self.mod, "_is_windows", return_value=True):
                        with self.assertRaises(OSError):
                            self.mod._open_transcript(regular)
                with unittest.mock.patch.object(
                    pathlib.Path, "lstat", return_value=reparse_dir_stat
                ):
                    self.assertFalse(self.mod._lstat_real_dir(subdir))

                codex_home = root / "codex-reparse"
                junction_dir = codex_home / "sessions/2026/12/junction"
                write_jsonl(
                    junction_dir / "rollout-cx-junc.jsonl",
                    [{"type": "turn_context", "payload": {"model": "leaked-junc", "effort": "high"}}],
                )
                real_lstat = pathlib.Path.lstat

                def junction_lstat(path_obj, *args, **kwargs):
                    if path_obj == junction_dir:
                        return reparse_dir_stat
                    return real_lstat(path_obj, *args, **kwargs)

                with unittest.mock.patch.object(
                    pathlib.Path, "lstat", autospec=True, side_effect=junction_lstat
                ):
                    junc_info = self.mod.collect_session_info(
                        env={"CODEX_THREAD_ID": "cx-junc", "CODEX_HOME": str(codex_home)},
                        home=root / "home",
                        cwd="/work",
                        hostname="test-host",
                    )
                self.assertIsNone(junc_info.model)
                self.assertIsNone(junc_info.effort)

    def test_symlinks_rejected_across_all_harnesses_and_intermediate_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            outside = root / "outside"

            claude_target = outside / "claude.jsonl"
            write_jsonl(
                claude_target,
                [{"type": "assistant", "effort": "high", "message": {"model": "leaked-claude"}}],
            )
            outside_proj = outside / "proj"
            write_jsonl(
                outside_proj / "cl-dir-link.jsonl",
                [{"type": "assistant", "effort": "high", "message": {"model": "leaked-proj"}}],
            )
            outside_projects_root = outside / "projects-root"
            write_jsonl(
                outside_projects_root / "p/cl-root-link.jsonl",
                [{"type": "assistant", "effort": "high", "message": {"model": "leaked-root"}}],
            )

            codex_target = outside / "codex.jsonl"
            write_jsonl(
                codex_target,
                [{"type": "turn_context", "payload": {"model": "leaked-codex", "effort": "high"}}],
            )
            outside_codex_dir = outside / "codex-day"
            write_jsonl(
                outside_codex_dir / "rollout-cx-dir-link.jsonl",
                [{"type": "turn_context", "payload": {"model": "leaked-cx-dir", "effort": "high"}}],
            )
            outside_sessions_root = outside / "sessions-root"
            write_jsonl(
                outside_sessions_root / "2026/12/06/rollout-cx-root-link.jsonl",
                [{"type": "turn_context", "payload": {"model": "leaked-cx-root", "effort": "high"}}],
            )

            agy_target = outside / "agy.jsonl"
            write_jsonl(
                agy_target,
                [{"type": "PLANNER_RESPONSE", "model": "leaked-agy-high"}],
            )
            outside_agy_logs = outside / "agy-logs"
            write_jsonl(
                outside_agy_logs / "transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "leaked-agy-logs-high"}],
            )
            outside_agy_conv = outside / "agy-conv"
            write_jsonl(
                outside_agy_conv / ".system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "leaked-agy-conv-high"}],
            )
            outside_agy_brain = outside / "agy-brain"
            write_jsonl(
                outside_agy_brain / "ag-brain/.system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "leaked-agy-brain-high"}],
            )

            try:
                (home / ".claude/projects/proj").mkdir(parents=True)
                (home / ".claude/projects/proj/cl-leaf-link.jsonl").symlink_to(claude_target)
                (home / ".claude/projects/proj-link").symlink_to(
                    outside_proj, target_is_directory=True
                )
                claude_alt = root / "claude-root-link"
                claude_alt.mkdir()
                (claude_alt / "projects").symlink_to(
                    outside_projects_root, target_is_directory=True
                )

                (home / ".codex/sessions/2026/12/06").mkdir(parents=True)
                (home / ".codex/sessions/2026/12/06/rollout-cx-leaf-link.jsonl").symlink_to(
                    codex_target
                )
                (home / ".codex/sessions/2026/12/linked-day").symlink_to(
                    outside_codex_dir, target_is_directory=True
                )
                codex_alt = root / "codex-root-link"
                codex_alt.mkdir()
                (codex_alt / "sessions").symlink_to(
                    outside_sessions_root, target_is_directory=True
                )

                (
                    home / ".gemini/antigravity-cli/brain/ag-leaf/.system_generated/logs"
                ).mkdir(parents=True)
                (
                    home
                    / ".gemini/antigravity-cli/brain/ag-leaf/.system_generated/logs/transcript.jsonl"
                ).symlink_to(agy_target)
                (
                    home / ".gemini/antigravity-cli/brain/ag-logs/.system_generated"
                ).mkdir(parents=True)
                (
                    home / ".gemini/antigravity-cli/brain/ag-logs/.system_generated/logs"
                ).symlink_to(outside_agy_logs, target_is_directory=True)
                (home / ".gemini/antigravity-cli/brain/ag-conv").symlink_to(
                    outside_agy_conv, target_is_directory=True
                )
                agy_alt = root / "agy-brain-link"
                agy_alt.mkdir()
                (agy_alt / "brain").symlink_to(outside_agy_brain, target_is_directory=True)
            except OSError:
                self.skipTest("OS does not permit creating symlinks in this environment")

            cases = (
                {"CLAUDE_CODE_SESSION_ID": "cl-leaf-link"},
                {"CLAUDE_CODE_SESSION_ID": "cl-dir-link"},
                {"CLAUDE_CODE_SESSION_ID": "cl-root-link", "CLAUDE_CONFIG_DIR": str(claude_alt)},
                {"CODEX_THREAD_ID": "cx-leaf-link"},
                {"CODEX_THREAD_ID": "cx-dir-link"},
                {"CODEX_THREAD_ID": "cx-root-link", "CODEX_HOME": str(codex_alt)},
                {"ANTIGRAVITY_CONVERSATION_ID": "ag-leaf"},
                {"ANTIGRAVITY_CONVERSATION_ID": "ag-logs"},
                {"ANTIGRAVITY_CONVERSATION_ID": "ag-conv"},
                {
                    "ANTIGRAVITY_CONVERSATION_ID": "ag-brain",
                    "ANTIGRAVITY_APP_DATA_DIR": str(agy_alt),
                },
            )
            for env in cases:
                with self.subTest(env=env):
                    info = self.mod.collect_session_info(
                        env=env, home=home, cwd="/work", hostname="test-host"
                    )
                    self.assertIsNone(info.model)
                    self.assertIsNone(info.effort)

    def test_configuration_directory_default_equivalence_non_default_and_sanitization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            home = root / "home"
            work = root / "work"
            work.mkdir()
            write_jsonl(
                home / ".claude/projects/p/cl-1.jsonl",
                [{"type": "assistant", "effort": "high", "message": {"model": "claude-default"}}],
            )
            write_jsonl(
                home / ".codex/sessions/2026/12/06/rollout-cx-1.jsonl",
                [{"type": "turn_context", "payload": {"model": "codex-default", "effort": "high"}}],
            )
            write_jsonl(
                home / ".gemini/antigravity-cli/brain/ag-1/.system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "gemini-default-xhigh"}],
            )
            alt_agy = root / "alt-agy"
            write_jsonl(
                alt_agy / "brain/ag-1/.system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "gemini-alt-medium"}],
            )
            rel_claude = work / "rel-claude"
            write_jsonl(
                rel_claude / "projects/p/cl-1.jsonl",
                [{"type": "assistant", "effort": "low", "message": {"model": "claude-rel"}}],
            )
            sibling_claude = root / "sibling-claude"
            write_jsonl(
                sibling_claude / "projects/p/cl-1.jsonl",
                [{"type": "assistant", "effort": "medium", "message": {"model": "claude-sibling"}}],
            )

            default_equiv_cases = (
                (
                    {"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": str(home / ".claude")},
                    "claude-default",
                    "high",
                ),
                (
                    {
                        "CLAUDE_CODE_SESSION_ID": "cl-1",
                        "CLAUDE_CONFIG_DIR": str(home / ".claude") + os.sep,
                    },
                    "claude-default",
                    "high",
                ),
                (
                    {"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "../home/.claude"},
                    "claude-default",
                    "high",
                ),
                (
                    {"CODEX_THREAD_ID": "cx-1", "CODEX_HOME": str(home / ".codex")},
                    "codex-default",
                    "high",
                ),
                (
                    {
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-1",
                        "ANTIGRAVITY_APP_DATA_DIR": str(home / ".gemini/antigravity-cli"),
                    },
                    "gemini-default",
                    "xhigh",
                ),
                (
                    {
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-1",
                        "ANTIGRAVITY_APP_DATA_DIR": str(alt_agy),
                    },
                    "gemini-alt",
                    "medium",
                ),
                (
                    {
                        "CODEX_THREAD_ID": "cx-1",
                        "CLAUDE_CONFIG_DIR": str(root / "unrelated-claude"),
                    },
                    "codex-default",
                    "high",
                ),
                ({"CLAUDE_CONFIG_DIR": str(root / "no-harness-claude")}, None, None),
            )
            for env, expected_model, expected_effort in default_equiv_cases:
                with self.subTest(default_equiv_env=env):
                    info = self.mod.collect_session_info(
                        env=env, home=home, cwd=str(work), hostname="test-host"
                    )
                    self.assertEqual(info.model, expected_model)
                    self.assertEqual(info.effort, expected_effort)
                    self.assertIsNone(info.configuration_directory)
                    self.assertEqual(len(self.mod.format_session_info(info).splitlines()), 5)

            claude_alias = root / "claude-alias"
            try:
                claude_alias.symlink_to(home / ".claude", target_is_directory=True)
            except OSError:
                claude_alias = None
            if claude_alias is not None:
                alias_info = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": str(claude_alias)},
                    home=home,
                    cwd=str(work),
                    hostname="test-host",
                )
                self.assertEqual(alias_info.model, "claude-default")
                self.assertEqual(alias_info.effort, "high")
                self.assertIsNone(alias_info.configuration_directory)
            else:
                real_resolve = pathlib.Path.resolve

                def alias_resolve(path_obj, *args, **kwargs):
                    if path_obj == root / "claude-alias":
                        return home / ".claude"
                    return real_resolve(path_obj, *args, **kwargs)

                with unittest.mock.patch.object(
                    pathlib.Path, "resolve", autospec=True, side_effect=alias_resolve
                ):
                    alias_info = self.mod.collect_session_info(
                        env={
                            "CLAUDE_CODE_SESSION_ID": "cl-1",
                            "CLAUDE_CONFIG_DIR": str(root / "claude-alias"),
                        },
                        home=home,
                        cwd=str(work),
                        hostname="test-host",
                    )
                self.assertIsNone(alias_info.configuration_directory)

            for exc_type in (OSError, RuntimeError):
                with self.subTest(resolve_fallback=exc_type):
                    with unittest.mock.patch.object(
                        pathlib.Path, "resolve", side_effect=exc_type("loop")
                    ):
                        norm_default = self.mod.collect_session_info(
                            env={
                                "CLAUDE_CODE_SESSION_ID": "cl-1",
                                "CLAUDE_CONFIG_DIR": str(home / ".claude") + os.sep,
                            },
                            home=home,
                            cwd=str(work),
                            hostname="test-host",
                        )
                        norm_rel = self.mod.collect_session_info(
                            env={
                                "CLAUDE_CODE_SESSION_ID": "cl-1",
                                "CLAUDE_CONFIG_DIR": "../sibling-claude",
                            },
                            home=home,
                            cwd=str(work),
                            hostname="test-host",
                        )
                    self.assertIsNone(norm_default.configuration_directory)
                    self.assertEqual(
                        norm_rel.configuration_directory,
                        f"CLAUDE_CONFIG_DIR={sibling_claude}",
                    )

            rel_info = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "rel-claude"},
                home=home,
                cwd=str(work),
                hostname="test-host",
            )
            self.assertEqual(rel_info.model, "claude-rel")
            self.assertEqual(rel_info.effort, "low")
            self.assertEqual(rel_info.configuration_directory, f"CLAUDE_CONFIG_DIR={rel_claude}")
            self.assertEqual(len(self.mod.format_session_info(rel_info).splitlines()), 6)

            dotdot_info = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "../sibling-claude"},
                home=home,
                cwd=str(work),
                hostname="test-host",
            )
            self.assertEqual(dotdot_info.model, "claude-sibling")
            self.assertEqual(dotdot_info.effort, "medium")
            self.assertEqual(
                dotdot_info.configuration_directory, f"CLAUDE_CONFIG_DIR={sibling_claude}"
            )

            # Neither claude nor codex expands ~ in CLAUDE_CONFIG_DIR/CODEX_HOME.
            literal_tilde = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "~/.claude"},
                home=home,
                cwd=str(work),
                hostname="test-host",
            )
            self.assertIsNone(literal_tilde.model)
            self.assertIsNone(literal_tilde.effort)
            self.assertEqual(
                literal_tilde.configuration_directory,
                f"CLAUDE_CONFIG_DIR={work / '~' / '.claude'}",
            )

            real_abspath = os.path.abspath
            rel_claude_target = str(pathlib.Path("relative-cwd") / "alt-claude")
            rel_agy_target = str(pathlib.Path("relative-cwd") / "alt-agy")
            anchored_calls = []

            def anchor_relative(path_str):
                if path_str == rel_claude_target:
                    anchored_calls.append(path_str)
                    return str(sibling_claude)
                return real_abspath(path_str)

            with unittest.mock.patch.object(os.path, "abspath", side_effect=anchor_relative):
                anchored = self.mod.collect_session_info(
                    env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "alt-claude"},
                    home=home,
                    cwd="relative-cwd",
                    hostname="test-host",
                )
            self.assertEqual(anchored_calls, [rel_claude_target])
            self.assertEqual(anchored.model, "claude-sibling")
            self.assertEqual(
                anchored.configuration_directory, f"CLAUDE_CONFIG_DIR={sibling_claude}"
            )

            def fail_relative_abspath(path_str):
                if path_str in (rel_claude_target, rel_agy_target):
                    raise OSError("no cwd")
                return real_abspath(path_str)

            with unittest.mock.patch.object(os.path, "abspath", side_effect=fail_relative_abspath):
                with self.assertRaises(self.mod.SessionInfoError) as abspath_err:
                    self.mod.collect_session_info(
                        env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "alt-claude"},
                        home=home,
                        cwd="relative-cwd",
                        hostname="test-host",
                    )
                self.assertIn("CLAUDE_CONFIG_DIR", str(abspath_err.exception))

                agy_abspath_err = self.mod.collect_session_info(
                    env={
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-1",
                        "ANTIGRAVITY_APP_DATA_DIR": "alt-agy",
                    },
                    home=home,
                    cwd="relative-cwd",
                    hostname="test-host",
                )
            self.assertIsNone(agy_abspath_err.model)
            self.assertIsNone(agy_abspath_err.effort)
            self.assertIsNone(agy_abspath_err.configuration_directory)

            with unittest.mock.patch.object(
                pathlib.Path, "resolve", return_value=pathlib.Path("/tmp/secret\nInjected")
            ):
                with self.assertRaises(self.mod.SessionInfoError) as resolved_bad:
                    self.mod.collect_session_info(
                        env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": "rel-claude"},
                        home=home,
                        cwd=str(work),
                        hostname="test-host",
                    )
                self.assertIn("CLAUDE_CONFIG_DIR", str(resolved_bad.exception))
                self.assertNotIn("secret", str(resolved_bad.exception))

                agy_resolved_bad = self.mod.collect_session_info(
                    env={
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-1",
                        "ANTIGRAVITY_APP_DATA_DIR": "rel-agy",
                    },
                    home=home,
                    cwd=str(work),
                    hostname="test-host",
                )
            self.assertIsNone(agy_resolved_bad.model)
            self.assertIsNone(agy_resolved_bad.effort)
            self.assertIsNone(agy_resolved_bad.configuration_directory)

            if os.name != "nt":
                tab_dir = root / "alt\tclaude"
                write_jsonl(
                    tab_dir / "projects/p/cl-1.jsonl",
                    [{"type": "assistant", "effort": "low", "message": {"model": "tainted"}}],
                )
                with self.assertRaises(self.mod.SessionInfoError) as tab_ctx:
                    self.mod.collect_session_info(
                        env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": str(tab_dir)},
                        home=home,
                        cwd=str(work),
                        hostname="test-host",
                    )
                self.assertIn("CLAUDE_CONFIG_DIR", str(tab_ctx.exception))
                self.assertNotIn("alt\tclaude", str(tab_ctx.exception))

            for env_var, id_var, sid in (
                ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_SESSION_ID", "cl-1"),
                ("CODEX_HOME", "CODEX_THREAD_ID", "cx-1"),
            ):
                for bad_dir in (
                    "/tmp/secret\nInjected: yes",
                    "/tmp/secret\x1b[31m",
                    "/tmp/secret\u202edir",
                    "/tmp/secret\x00dir",
                    123,
                ):
                    with self.subTest(env_var=env_var, bad_dir=bad_dir):
                        with self.assertRaises(self.mod.SessionInfoError) as bad_ctx:
                            self.mod.collect_session_info(
                                env={id_var: sid, env_var: bad_dir},
                                home=home,
                                cwd=str(work),
                                hostname="test-host",
                            )
                        msg = str(bad_ctx.exception)
                        self.assertIn(env_var, msg)
                        self.assertNotIn("secret", msg)

            for bad_agy in ("/tmp/alt\nInjected", "/tmp/alt\x00dir", 123):
                with self.subTest(bad_agy=bad_agy):
                    agy_bad = self.mod.collect_session_info(
                        env={
                            "ANTIGRAVITY_CONVERSATION_ID": "ag-1",
                            "ANTIGRAVITY_APP_DATA_DIR": bad_agy,
                        },
                        home=home,
                        cwd=str(work),
                        hostname="test-host",
                    )
                    self.assertIsNone(agy_bad.model)
                    self.assertIsNone(agy_bad.effort)
                    self.assertIsNone(agy_bad.configuration_directory)

            none_override = self.mod.collect_session_info(
                env={"CLAUDE_CODE_SESSION_ID": "cl-1", "CLAUDE_CONFIG_DIR": None},
                home=home,
                cwd=str(work),
                hostname="test-host",
            )
            self.assertEqual(none_override.model, "claude-default")
            self.assertIsNone(none_override.configuration_directory)

    def test_no_harness_conflicts_and_explicit_harness_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            for env in (
                {},
                {
                    "CLAUDE_CODE_SESSION_ID": "",
                    "CODEX_THREAD_ID": "",
                    "ANTIGRAVITY_CONVERSATION_ID": "",
                },
                {
                    "CLAUDE_CODE_SESSION_ID": None,
                    "CODEX_THREAD_ID": None,
                    "ANTIGRAVITY_CONVERSATION_ID": None,
                },
            ):
                info = self.mod.collect_session_info(
                    env=env, home=home, cwd="/work", hostname="test-host"
                )
                self.assertIsNone(info.restart_command)
                self.assertIsNone(info.model)
                self.assertIsNone(info.effort)

            single = self.mod.collect_session_info(
                env={
                    "CLAUDE_CODE_SESSION_ID": "sess-1",
                    "CODEX_THREAD_ID": "",
                    "ANTIGRAVITY_CONVERSATION_ID": None,
                },
                home=home,
                cwd="/work",
                hostname="test-host",
            )
            self.assertEqual(single.restart_command, "claude --resume sess-1")

            for bad_non_str_id in (123, ["sess-1"]):
                with self.assertRaises(self.mod.SessionInfoError):
                    self.mod.collect_session_info(
                        env={"CLAUDE_CODE_SESSION_ID": bad_non_str_id},
                        home=home,
                        cwd="/work",
                        hostname="test-host",
                    )

            multi_env = {
                "CLAUDE_CODE_SESSION_ID": "claude-1",
                "CODEX_THREAD_ID": "codex-1",
                "ANTIGRAVITY_CONVERSATION_ID": "agy-1",
            }
            with self.assertRaises(self.mod.SessionInfoError) as ctx:
                self.mod.collect_session_info(
                    env=multi_env, home=home, cwd="/work", hostname="test-host"
                )
            msg = str(ctx.exception)
            self.assertIn("CLAUDE_CODE_SESSION_ID", msg)
            self.assertIn("CODEX_THREAD_ID", msg)
            self.assertIn("ANTIGRAVITY_CONVERSATION_ID", msg)
            self.assertIn("--harness claude, --harness codex, or --harness antigravity", msg)

            self.assertEqual(
                self.mod.collect_session_info(
                    env=multi_env, home=home, cwd="/work", hostname="test-host", harness="claude"
                ).restart_command,
                "claude --resume claude-1",
            )
            self.assertEqual(
                self.mod.collect_session_info(
                    env=multi_env, home=home, cwd="/work", hostname="test-host", harness="codex"
                ).restart_command,
                "codex resume codex-1",
            )
            self.assertEqual(
                self.mod.collect_session_info(
                    env=multi_env,
                    home=home,
                    cwd="/work",
                    hostname="test-host",
                    harness="antigravity",
                ).restart_command,
                "agy --conversation agy-1",
            )

            with self.assertRaises(self.mod.SessionInfoError):
                self.mod.collect_session_info(
                    env=multi_env, home=home, cwd="/work", hostname="test-host", harness="bogus"
                )

            for harness, env_var in self.mod.HARNESS_ENV_VARS:
                for env in ({}, {env_var: ""}, {env_var: None}):
                    with self.assertRaises(self.mod.SessionInfoError) as missing_ctx:
                        self.mod.collect_session_info(
                            env=env, home=home, cwd="/work", hostname="test-host", harness=harness
                        )
                    missing_msg = str(missing_ctx.exception)
                    self.assertIn(env_var, missing_msg)
                    self.assertIn(f"is not set for --harness {harness}", missing_msg)

                with self.assertRaises(self.mod.SessionInfoError) as bad_explicit_ctx:
                    self.mod.collect_session_info(
                        env={env_var: "../secret-explicit"},
                        home=home,
                        cwd="/work",
                        hostname="test-host",
                        harness=harness,
                    )
                self.assertIn(env_var, str(bad_explicit_ctx.exception))
                self.assertNotIn("secret-explicit", str(bad_explicit_ctx.exception))

    def test_session_id_validation_boundaries_and_ascii_sweep(self):
        expected_prefixes = {
            "claude": "claude --resume ",
            "codex": "codex resume ",
            "antigravity": "agy --conversation ",
        }
        valid_ids = ("a", "A1._-b2", "a" * 128)
        invalid_ids = (
            "a" * 129,
            ".hidden",
            "-flag",
            "_leading",
            "   ",
            "a/b",
            "a\\b",
            "a..b",
            "trailing.",
            "has space",
            "glob*",
            "glob?",
            "glob[0]",
            "a;rm",
            "a|b",
            "a&b",
            "a$b",
            "a`b",
            "a'b",
            'a"b',
            "line\nbreak",
            "valid\n",
            "a\x00b",
            "caf\u00e9",
        )
        with tempfile.TemporaryDirectory() as tmp:
            home = pathlib.Path(tmp)
            for harness, env_var in self.mod.HARNESS_ENV_VARS:
                for valid in valid_ids:
                    with self.subTest(env_var=env_var, valid=valid):
                        info = self.mod.collect_session_info(
                            env={env_var: valid}, home=home, cwd="/work", hostname="test-host"
                        )
                        self.assertEqual(
                            info.restart_command, f"{expected_prefixes[harness]}{valid}"
                        )
                for bad in invalid_ids:
                    with self.subTest(env_var=env_var, bad=bad):
                        with self.assertRaises(self.mod.SessionInfoError) as ctx:
                            self.mod.collect_session_info(
                                env={env_var: bad}, home=home, cwd="/work", hostname="test-host"
                            )
                        msg = str(ctx.exception)
                        self.assertIn(env_var, msg)
                        if bad.strip():
                            self.assertNotIn(bad, msg)

            for code in range(128):
                ch = chr(code)
                start_allowed = ch.isascii() and ch.isalnum()
                inner_allowed = start_allowed or ch in "._-"
                if start_allowed:
                    self.assertEqual(
                        self.mod.collect_session_info(
                            env={"CLAUDE_CODE_SESSION_ID": ch},
                            home=home,
                            cwd="/work",
                            hostname="test-host",
                        ).restart_command,
                        f"claude --resume {ch}",
                    )
                else:
                    with self.assertRaises(self.mod.SessionInfoError):
                        self.mod.collect_session_info(
                            env={"CLAUDE_CODE_SESSION_ID": ch},
                            home=home,
                            cwd="/work",
                            hostname="test-host",
                        )
                interior = f"a{ch}b"
                if inner_allowed:
                    self.assertEqual(
                        self.mod.collect_session_info(
                            env={"CLAUDE_CODE_SESSION_ID": interior},
                            home=home,
                            cwd="/work",
                            hostname="test-host",
                        ).restart_command,
                        f"claude --resume {interior}",
                    )
                else:
                    with self.assertRaises(self.mod.SessionInfoError):
                        self.mod.collect_session_info(
                            env={"CLAUDE_CODE_SESSION_ID": interior},
                            home=home,
                            cwd="/work",
                            hostname="test-host",
                        )

    def test_host_cwd_character_sweep_and_home_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            home = root / "home"
            write_jsonl(
                home / ".claude/projects/p/cl-1.jsonl",
                [{"type": "assistant", "effort": "high", "message": {"model": "claude-opus-5-5"}}],
            )
            write_jsonl(
                home / ".codex/sessions/2026/12/06/rollout-cx-1.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}}],
            )
            write_jsonl(
                home / ".gemini/antigravity-cli/brain/ag-1/.system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-xhigh"}],
            )

            with unittest.mock.patch.object(socket, "gethostname", return_value="  trimmed-host  "):
                self.assertEqual(
                    self.mod.collect_session_info(env={}, cwd="/work").host,
                    "trimmed-host",
                )
            with unittest.mock.patch.object(socket, "gethostname", side_effect=OSError("no host")):
                self.assertIsNone(self.mod.collect_session_info(env={}, cwd="/work").host)

            max_host_info = self.mod.collect_session_info(
                env={}, cwd="/work/caf\u00e9", hostname="h" * 256
            )
            self.assertEqual(max_host_info.working_directory, "/work/caf\u00e9")
            self.assertEqual(max_host_info.host, "h" * 256)
            self.assertEqual(
                self.mod.collect_session_info(env={}, cwd="/" + "a" * 300, hostname="test-host")
                .working_directory,
                "/" + "a" * 300,
            )
            self.assertIsNone(
                self.mod.collect_session_info(env={}, cwd="/work", hostname="h" * 257).host
            )

            for code in range(256):
                sample = f"x{chr(code)}y"
                forbidden = code < 32 or 127 <= code <= 159
                if forbidden:
                    self.assertIsNone(
                        self.mod.collect_session_info(env={}, cwd="/work", hostname=sample).host
                    )
                    with self.assertRaises(self.mod.SessionInfoError):
                        self.mod.collect_session_info(env={}, cwd=sample, hostname="test-host")
                else:
                    self.assertEqual(
                        self.mod.collect_session_info(env={}, cwd="/work", hostname=sample).host,
                        sample,
                    )
                    self.assertEqual(
                        self.mod.collect_session_info(env={}, cwd=sample, hostname="test-host")
                        .working_directory,
                        sample,
                    )

            for bad_val in (
                "",
                "bad\u2028",
                "bad\u2028mid",
                "bad\u2029mid",
                "bad\ud800sur",
                "bad\udcffsur",
                "bad\udfffsur",
                "bad\u061cbidi",
                "bad\u200ebidi",
                "bad\u200fbidi",
                "bad\u202abidi",
                "bad\u202ebidi",
                "bad\u2066bidi",
                "bad\u2069bidi",
            ):
                with self.subTest(bad_val=bad_val):
                    self.assertIsNone(
                        self.mod.collect_session_info(env={}, cwd="/work", hostname=bad_val).host
                    )
                    with self.assertRaises(self.mod.SessionInfoError):
                        self.mod.collect_session_info(env={}, cwd=bad_val, hostname="test-host")

            with self.assertRaises(self.mod.SessionInfoError):
                self.mod.collect_session_info(env={}, cwd=123, hostname="test-host")

            for allowed_neighbor in (
                "ok\ud7ffok",
                "ok\ue000ok",
                "ok\u202fok",
                "ok\u2065ok",
                "ok\u206aok",
            ):
                with self.subTest(allowed_neighbor=allowed_neighbor):
                    neighbor_info = self.mod.collect_session_info(
                        env={}, cwd=allowed_neighbor, hostname=allowed_neighbor
                    )
                    self.assertEqual(neighbor_info.host, allowed_neighbor)
                    self.assertEqual(neighbor_info.working_directory, allowed_neighbor)

            with unittest.mock.patch.object(os, "getcwd", side_effect=OSError("deleted cwd")):
                with self.assertRaises(self.mod.SessionInfoError):
                    self.mod.collect_session_info(env={}, hostname="test-host")

            with unittest.mock.patch.object(pathlib.Path, "home", return_value=home):
                for env, expected_model, expected_effort in (
                    ({"CLAUDE_CODE_SESSION_ID": "cl-1"}, "claude-opus-5-5", "high"),
                    ({"CODEX_THREAD_ID": "cx-1"}, "gpt-6.2-astra", "high"),
                    ({"ANTIGRAVITY_CONVERSATION_ID": "ag-1"}, "gemini-4-neon", "xhigh"),
                ):
                    with self.subTest(default_home_env=env):
                        found = self.mod.collect_session_info(
                            env=env, cwd="/work", hostname="test-host"
                        )
                        self.assertEqual(found.model, expected_model)
                        self.assertEqual(found.effort, expected_effort)

            with unittest.mock.patch.object(
                pathlib.Path, "home", side_effect=RuntimeError("no home directory")
            ):
                no_harness = self.mod.collect_session_info(
                    env={}, cwd="/work", hostname="test-host"
                )
                self.assertIsNone(no_harness.restart_command)

                claude_ok = self.mod.collect_session_info(
                    env={
                        "CLAUDE_CODE_SESSION_ID": "cl-1",
                        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
                    },
                    cwd="/work",
                    hostname="test-host",
                )
                self.assertEqual(claude_ok.model, "claude-opus-5-5")
                self.assertEqual(
                    claude_ok.configuration_directory, f"CLAUDE_CONFIG_DIR={home / '.claude'}"
                )

                codex_ok = self.mod.collect_session_info(
                    env={"CODEX_THREAD_ID": "cx-1", "CODEX_HOME": str(home / ".codex")},
                    cwd="/work",
                    hostname="test-host",
                )
                self.assertEqual(codex_ok.model, "gpt-6.2-astra")
                self.assertEqual(codex_ok.configuration_directory, f"CODEX_HOME={home / '.codex'}")

                agy_ok = self.mod.collect_session_info(
                    env={
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-1",
                        "ANTIGRAVITY_APP_DATA_DIR": str(home / ".gemini/antigravity-cli"),
                    },
                    cwd="/work",
                    hostname="test-host",
                )
                self.assertEqual(agy_ok.model, "gemini-4-neon")
                self.assertIsNone(agy_ok.configuration_directory)

                for env, expected_cmd in (
                    ({"CLAUDE_CODE_SESSION_ID": "cl-1"}, "claude --resume cl-1"),
                    ({"CODEX_THREAD_ID": "cx-1"}, "codex resume cx-1"),
                    ({"ANTIGRAVITY_CONVERSATION_ID": "ag-1"}, "agy --conversation ag-1"),
                ):
                    with self.subTest(expected_cmd=expected_cmd):
                        degraded = self.mod.collect_session_info(
                            env=env, cwd="/work", hostname="test-host"
                        )
                        self.assertEqual(degraded.restart_command, expected_cmd)
                        self.assertIsNone(degraded.model)
                        self.assertIsNone(degraded.effort)

    def test_main_handles_stdout_and_stderr_encoding_edge_cases(self):
        fake_info = self.mod.SessionInfo(
            host="test-host",
            working_directory="/work/caf\u00e9",
            restart_command=None,
            model=None,
            effort=None,
        )
        stderr_buf = io.StringIO()

        class FailingStdout:
            def write(self, _text):
                raise UnicodeEncodeError("cp1252", "/work/caf\u00e9", 0, 1, "unencodable")

        with unittest.mock.patch.object(self.mod, "collect_session_info", return_value=fake_info):
            with unittest.mock.patch.object(sys, "stdout", FailingStdout()):
                with unittest.mock.patch.object(sys, "stderr", stderr_buf):
                    rc = self.mod.main([])
        self.assertEqual(rc, 1)
        self.assertIn("PYTHONUTF8=1", stderr_buf.getvalue())

        raw_err = io.BytesIO()
        strict_ascii_stderr = io.TextIOWrapper(
            raw_err, encoding="ascii", errors="strict", newline="\n"
        )
        with unittest.mock.patch.object(
            self.mod,
            "collect_session_info",
            side_effect=self.mod.SessionInfoError("failed at caf\u00e9"),
        ):
            with unittest.mock.patch.object(sys, "stderr", strict_ascii_stderr):
                rc = self.mod.main([])
        strict_ascii_stderr.flush()
        self.assertEqual(rc, 1)
        self.assertEqual(raw_err.getvalue(), b"Error: failed at caf?\n")

        for exc_type in (OSError, ValueError):
            with self.subTest(exc_type=exc_type):
                stdout_buf = io.StringIO()

                class BrokenReconfigureStderr(io.StringIO):
                    def reconfigure(self, **_kwargs):
                        raise exc_type("cannot reconfigure")

                with unittest.mock.patch.object(
                    self.mod, "collect_session_info", return_value=fake_info
                ):
                    with unittest.mock.patch.object(sys, "stdout", stdout_buf):
                        with unittest.mock.patch.object(
                            sys, "stderr", BrokenReconfigureStderr()
                        ):
                            rc = self.mod.main([])
                self.assertEqual(rc, 0)
                self.assertIn("Working directory: /work/caf\u00e9\n", stdout_buf.getvalue())

    def test_cli_subprocess_default_home_overrides_and_error_exits(self):
        expected_host = expected_local_hostname()
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            work = root / "workspace"
            work.mkdir()
            home = root / "home"
            write_jsonl(
                home / ".claude/projects/p/cl-home.jsonl",
                [{"type": "assistant", "effort": "high", "message": {"model": "claude-home"}}],
            )
            write_jsonl(
                home / ".codex/sessions/2026/12/06/rollout-cx-home.jsonl",
                [{"type": "turn_context", "payload": {"model": "codex-home", "effort": "medium"}}],
            )
            write_jsonl(
                home
                / ".gemini/antigravity-cli/brain/ag-home/.system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "gemini-home-xhigh"}],
            )

            claude_dir = root / "claude"
            codex_dir = root / "codex"
            agy_dir = root / "agy"
            write_jsonl(
                claude_dir / "projects/p/cl-sub.jsonl",
                [{"type": "assistant", "effort": "medium", "message": {"model": "claude-opus-5-5"}}],
            )
            write_jsonl(
                codex_dir / "sessions/2026/12/06/rollout-cx-sub.jsonl",
                [{"type": "turn_context", "payload": {"model": "gpt-6.2-astra", "effort": "high"}}],
            )
            write_jsonl(
                agy_dir / "brain/ag-sub/.system_generated/logs/transcript.jsonl",
                [{"type": "PLANNER_RESPONSE", "model": "gemini-4-neon-xhigh"}],
            )

            home_env = {"HOME": str(home), "USERPROFILE": str(home)}
            all_three_env = {
                "CLAUDE_CODE_SESSION_ID": "cl-sub",
                "CLAUDE_CONFIG_DIR": str(claude_dir),
                "CODEX_THREAD_ID": "cx-sub",
                "CODEX_HOME": str(codex_dir),
                "ANTIGRAVITY_CONVERSATION_ID": "ag-sub",
                "ANTIGRAVITY_APP_DATA_DIR": str(agy_dir),
            }
            cases = (
                (
                    [],
                    {**home_env, "CLAUDE_CODE_SESSION_ID": "cl-home"},
                    "claude --resume cl-home",
                    "claude-home",
                    "high",
                    None,
                ),
                (
                    [],
                    {**home_env, "CODEX_THREAD_ID": "cx-home"},
                    "codex resume cx-home",
                    "codex-home",
                    "medium",
                    None,
                ),
                (
                    [],
                    {**home_env, "ANTIGRAVITY_CONVERSATION_ID": "ag-home"},
                    "agy --conversation ag-home",
                    "gemini-home",
                    "xhigh",
                    None,
                ),
                (
                    [],
                    {
                        **home_env,
                        "CLAUDE_CODE_SESSION_ID": "cl-home",
                        "CLAUDE_CONFIG_DIR": str(home / ".claude"),
                    },
                    "claude --resume cl-home",
                    "claude-home",
                    "high",
                    None,
                ),
                (
                    [],
                    {
                        **home_env,
                        "CODEX_THREAD_ID": "cx-home",
                        "CODEX_HOME": str(home / ".codex"),
                    },
                    "codex resume cx-home",
                    "codex-home",
                    "medium",
                    None,
                ),
                (
                    [],
                    {
                        **home_env,
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-home",
                        "ANTIGRAVITY_APP_DATA_DIR": str(home / ".gemini/antigravity-cli"),
                    },
                    "agy --conversation ag-home",
                    "gemini-home",
                    "xhigh",
                    None,
                ),
                (
                    [],
                    {
                        **home_env,
                        "CLAUDE_CODE_SESSION_ID": "cl-sub",
                        "CLAUDE_CONFIG_DIR": "../claude",
                    },
                    "claude --resume cl-sub",
                    "claude-opus-5-5",
                    "medium",
                    f"CLAUDE_CONFIG_DIR={claude_dir}",
                ),
                (
                    [],
                    {"CLAUDE_CODE_SESSION_ID": "cl-sub", "CLAUDE_CONFIG_DIR": str(claude_dir)},
                    "claude --resume cl-sub",
                    "claude-opus-5-5",
                    "medium",
                    f"CLAUDE_CONFIG_DIR={claude_dir}",
                ),
                (
                    [],
                    {"CODEX_THREAD_ID": "cx-sub", "CODEX_HOME": str(codex_dir)},
                    "codex resume cx-sub",
                    "gpt-6.2-astra",
                    "high",
                    f"CODEX_HOME={codex_dir}",
                ),
                (
                    [],
                    {
                        "ANTIGRAVITY_CONVERSATION_ID": "ag-sub",
                        "ANTIGRAVITY_APP_DATA_DIR": str(agy_dir),
                    },
                    "agy --conversation ag-sub",
                    "gemini-4-neon",
                    "xhigh",
                    None,
                ),
                (
                    ["--harness", "claude"],
                    all_three_env,
                    "claude --resume cl-sub",
                    "claude-opus-5-5",
                    "medium",
                    f"CLAUDE_CONFIG_DIR={claude_dir}",
                ),
                (
                    ["--harness", "codex"],
                    all_three_env,
                    "codex resume cx-sub",
                    "gpt-6.2-astra",
                    "high",
                    f"CODEX_HOME={codex_dir}",
                ),
                (
                    ["--harness", "antigravity"],
                    all_three_env,
                    "agy --conversation ag-sub",
                    "gemini-4-neon",
                    "xhigh",
                    None,
                ),
                ([], {}, "unknown", "unknown", "unknown", None),
            )
            for (
                cli_args,
                extra_env,
                expected_cmd,
                expected_model,
                expected_effort,
                expected_config_dir,
            ) in cases:
                with self.subTest(cli_args=cli_args, expected_cmd=expected_cmd):
                    proc = subprocess.run(
                        [sys.executable, str(SCRIPT), *cli_args],
                        cwd=work,
                        env=scrubbed_subprocess_env(extra_env),
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, proc.stderr)
                    self.assertEqual(proc.stderr, "")
                    self.assertTrue(proc.stdout.endswith("\n"))
                    lines = proc.stdout.splitlines()
                    expected_len = 5 if expected_config_dir is None else 6
                    self.assertEqual(len(lines), expected_len)
                    self.assertEqual(lines[0], f"Host: {expected_host}")
                    self.assertEqual(lines[1], f"Working directory: {work}")
                    self.assertEqual(lines[2], f"Restart command: {expected_cmd}")
                    self.assertEqual(lines[3], f"Model: {expected_model}")
                    self.assertEqual(lines[4], f"Effort: {expected_effort}")
                    if expected_config_dir is not None:
                        self.assertEqual(lines[5], f"Configuration directory: {expected_config_dir}")

            conflict = subprocess.run(
                [sys.executable, str(SCRIPT)],
                cwd=work,
                env=scrubbed_subprocess_env(
                    {"CLAUDE_CODE_SESSION_ID": "cl-sub", "CODEX_THREAD_ID": "cx-sub"}
                ),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(conflict.returncode, 0)
            self.assertEqual(conflict.stdout, "")
            self.assertIn("CLAUDE_CODE_SESSION_ID", conflict.stderr)
            self.assertIn("CODEX_THREAD_ID", conflict.stderr)

            missing = subprocess.run(
                [sys.executable, str(SCRIPT), "--harness", "codex"],
                cwd=work,
                env=scrubbed_subprocess_env({}),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(missing.returncode, 0)
            self.assertEqual(missing.stdout, "")
            self.assertIn("CODEX_THREAD_ID", missing.stderr)

            bad_id = subprocess.run(
                [sys.executable, str(SCRIPT)],
                cwd=work,
                env=scrubbed_subprocess_env({"CLAUDE_CODE_SESSION_ID": "../secret-token"}),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_id.returncode, 0)
            self.assertEqual(bad_id.stdout, "")
            self.assertIn("CLAUDE_CODE_SESSION_ID", bad_id.stderr)
            self.assertNotIn("secret-token", bad_id.stderr)

            bad_cfg_dir = subprocess.run(
                [sys.executable, str(SCRIPT)],
                cwd=work,
                env=scrubbed_subprocess_env(
                    {
                        "CLAUDE_CODE_SESSION_ID": "cl-sub",
                        "CLAUDE_CONFIG_DIR": "/tmp/secret-path\nInjected",
                    }
                ),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_cfg_dir.returncode, 0)
            self.assertEqual(bad_cfg_dir.stdout, "")
            self.assertIn("CLAUDE_CONFIG_DIR", bad_cfg_dir.stderr)
            self.assertNotIn("secret-path", bad_cfg_dir.stderr)

            bad_harness = subprocess.run(
                [sys.executable, str(SCRIPT), "--harness", "bogus"],
                cwd=work,
                env=scrubbed_subprocess_env({}),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_harness.returncode, 0)
            self.assertEqual(bad_harness.stdout, "")
            self.assertNotEqual(bad_harness.stderr.strip(), "")

            bad_arg = subprocess.run(
                [sys.executable, str(SCRIPT), "unexpected"],
                cwd=work,
                env=scrubbed_subprocess_env({}),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(bad_arg.returncode, 0)
            self.assertEqual(bad_arg.stdout, "")
            self.assertNotEqual(bad_arg.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
