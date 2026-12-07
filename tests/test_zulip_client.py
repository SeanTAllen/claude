import base64
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills/zulip/zulip-client.py"


def load_module():
    spec = importlib.util.spec_from_file_location("zulip_client", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeResponse:
    def __init__(self, payload):
        self.raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_opener(responses):
    calls = []
    it = iter(responses)

    def opener(req, timeout=30):
        calls.append(req)
        item = next(it)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item)

    return opener, calls


class ZulipClientTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()
        self.td = tempfile.TemporaryDirectory()
        self.cfg = Path(self.td.name) / "zuliprc"
        self.cfg.write_text(
            "[api]\nsite=https://zulip.example.test/\nemail=bot@example.test\nkey=secretkey123\n",
            encoding="utf-8",
        )

    def tearDown(self):
        self.td.cleanup()

    def run_cmd(self, argv, responses):
        opener, calls = make_opener(responses)
        self.last_calls = calls
        parser = self.mod.build_parser()
        args = parser.parse_args(argv)
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args.func(args, opener=opener)
        return out.getvalue(), err.getvalue(), calls

    def test_read_sends_basic_auth_narrow_and_pagination_hint(self):
        resp = {
            "result": "success",
            "found_oldest": False,
            "messages": [
                {
                    "id": 101,
                    "timestamp": 1700000000,
                    "sender_full_name": "Sean T Allen",
                    "sender_id": 7,
                    "subject": "perf-tester",
                    "content": "hello world",
                }
            ],
        }
        out, err, calls = self.run_cmd(
            [
                "read",
                "--config",
                str(self.cfg),
                "--channel",
                "machines",
                "--topic",
                "perf-tester",
                "--anchor",
                "200",
                "--exclude-anchor",
            ],
            [resp],
        )
        req = calls[0]
        self.assertEqual(req.get_method(), "GET")
        expected_auth = "Basic " + base64.b64encode(b"bot@example.test:secretkey123").decode("ascii")
        self.assertEqual(req.get_header("Authorization"), expected_auth)
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
        self.assertEqual(qs["anchor"], ["200"])
        self.assertEqual(qs["include_anchor"], ["false"])
        self.assertEqual(qs["apply_markdown"], ["false"])
        self.assertEqual(
            json.loads(qs["narrow"][0]),
            [
                {"operator": "channel", "operand": "machines"},
                {"operator": "topic", "operand": "perf-tester"},
            ],
        )
        self.assertIn("[101] 1700000000 Sean T Allen (id=7)", out)
        self.assertIn("--anchor 101 --exclude-anchor", err)

    def test_follow_and_unfollow_use_selected_account_and_existing_channel(self):
        for cmd, policy in (("follow", "3"), ("unfollow", "0")):
            with self.subTest(command=cmd):
                responses = [{"result": "success", "stream_id": 17}]
                if cmd == "follow":
                    responses.extend([{"result": "success"}, {"result": "success", "stream_id": 17}])
                responses.append({"result": "success"})
                out, _, calls = self.run_cmd(
                    [cmd, "--config", str(self.cfg), "--channel", "tools", "--topic", "draft & review", "--json"],
                    responses,
                )
                self.assertEqual(json.loads(out)["result"], "success")
                self.assertTrue(calls[0].full_url.endswith("/get_stream_id?stream=tools"))
                endpoints = [r.full_url.split("/api/v1/")[1] for r in calls[1:]]
                expected = ["users/me/subscriptions", "get_stream_id?stream=tools", "user_topics"] if cmd == "follow" else ["user_topics"]
                self.assertEqual(endpoints, expected)
                auth = "Basic " + base64.b64encode(b"bot@example.test:secretkey123").decode()
                for request in calls:
                    self.assertEqual(urllib.parse.urlsplit(request.full_url).netloc, "zulip.example.test")
                    self.assertEqual(request.get_header("Authorization"), auth)
                self.assertEqual(calls[-1].get_method(), "POST")
                self.assertEqual(urllib.parse.parse_qs(calls[-1].data.decode()),
                                 {"stream_id": ["17"], "topic": ["draft & review"], "visibility_policy": [policy]})

    def test_follow_stops_if_channel_changes_during_subscription(self):
        with self.assertRaisesRegex(self.mod.ZulipError, "channel changed"):
            self.run_cmd(["follow", "--config", str(self.cfg), "--channel", "tools", "--topic", "build"],
                         [{"result": "success", "stream_id": 17}, {"result": "success"},
                          {"result": "success", "stream_id": 22}])
        self.assertEqual(len(self.last_calls), 3)

    def test_send_from_content_file_and_dm(self):
        msg_file = Path(self.td.name) / "msg.md"
        msg_file.write_text("Check `backticks` & newlines\nline 2", encoding="utf-8")
        out, _, calls = self.run_cmd(
            [
                "send",
                "--config",
                str(self.cfg),
                "--channel",
                "issues",
                "--topic",
                "ponylang/ponyc#1",
                "--content-file",
                str(msg_file),
            ],
            [
                {"result": "success", "stream_id": 13},
                {"result": "success", "subscribed": {}, "already_subscribed": {"bot@example.test": ["issues"]}},
                {"result": "success", "id": 555},
            ],
        )
        self.assertEqual(out.strip(), "555")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].get_method(), "GET")
        self.assertTrue(calls[0].full_url.endswith("/api/v1/get_stream_id?stream=issues"))
        self.assertEqual(calls[1].get_method(), "POST")
        self.assertTrue(calls[1].full_url.endswith("/api/v1/users/me/subscriptions"))
        sub_body = urllib.parse.parse_qs(calls[1].data.decode("utf-8"))
        self.assertEqual(json.loads(sub_body["subscriptions"][0]), [{"name": "issues"}])
        self.assertEqual(sub_body["authorization_errors_fatal"], ["true"])
        self.assertEqual(calls[2].get_method(), "POST")
        self.assertTrue(calls[2].full_url.endswith("/api/v1/messages"))
        body = urllib.parse.parse_qs(calls[2].data.decode("utf-8"))
        self.assertEqual(body["type"], ["channel"])
        self.assertEqual(body["to"], ["issues"])
        self.assertEqual(body["topic"], ["ponylang/ponyc#1"])
        self.assertEqual(body["content"], ["Check `backticks` & newlines\nline 2"])

        out, _, calls = self.run_cmd(
            ["dm", "--config", str(self.cfg), "--to", "7", "8", "--content", "hi"],
            [{"result": "success", "id": 556}],
        )
        self.assertEqual(out.strip(), "556")
        self.assertEqual(len(calls), 1)
        body = urllib.parse.parse_qs(calls[0].data.decode("utf-8"))
        self.assertEqual(body["type"], ["direct"])
        self.assertEqual(json.loads(body["to"][0]), [7, 8])

    def test_send_rejects_missing_channel_without_subscribing_or_posting(self):
        http_err = urllib.error.HTTPError(
            "https://zulip.example.test/api/v1/get_stream_id?stream=machnies",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"result":"error","msg":"Invalid channel name \'machnies\'"}'),
        )
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(
                [
                    "send",
                    "--config",
                    str(self.cfg),
                    "--channel",
                    "machnies",
                    "--topic",
                    "perf-tester",
                    "--content",
                    "reserving",
                ],
                [http_err],
            )
        self.assertIn("Invalid channel name", str(ctx.exception))
        self.assertEqual(len(self.last_calls), 1)
        self.assertEqual(self.last_calls[0].get_method(), "GET")
        self.assertTrue(self.last_calls[0].full_url.endswith("/api/v1/get_stream_id?stream=machnies"))

    def test_send_missing_content_file_makes_no_requests(self):
        missing = Path(self.td.name) / "does-not-exist.md"
        with self.assertRaises(self.mod.ZulipError):
            self.run_cmd(
                [
                    "send",
                    "--config",
                    str(self.cfg),
                    "--channel",
                    "machines",
                    "--topic",
                    "perf-tester",
                    "--content-file",
                    str(missing),
                ],
                [],
            )
        self.assertEqual(len(self.last_calls), 0)

    def test_send_subscribe_failure_does_not_post(self):
        http_err = urllib.error.HTTPError(
            "https://zulip.example.test/api/v1/users/me/subscriptions",
            400,
            "Bad Request",
            {},
            io.BytesIO(b'{"result":"error","msg":"Unable to access channel (private-room)"}'),
        )
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(
                [
                    "send",
                    "--config",
                    str(self.cfg),
                    "--channel",
                    "private-room",
                    "--topic",
                    "notes",
                    "--content",
                    "hello",
                ],
                [
                    {"result": "success", "stream_id": 99},
                    http_err,
                ],
            )
        self.assertIn("Unable to access channel", str(ctx.exception))
        self.assertEqual(len(self.last_calls), 2)
        self.assertEqual(self.last_calls[0].get_method(), "GET")
        self.assertEqual(self.last_calls[1].get_method(), "POST")
        self.assertTrue(self.last_calls[1].full_url.endswith("/api/v1/users/me/subscriptions"))

    def test_resolve_unresolve_and_idempotency(self):
        out, _, calls = self.run_cmd(
            ["resolve", "--config", str(self.cfg), "--message-id", "12", "--topic", "ponylang/ponyc#1"],
            [{"result": "success"}],
        )
        self.assertEqual(out.strip(), "✔ ponylang/ponyc#1")
        self.assertEqual(calls[0].get_method(), "PATCH")
        self.assertTrue(calls[0].full_url.endswith("/api/v1/messages/12"))
        body = urllib.parse.parse_qs(calls[0].data.decode("utf-8"))
        self.assertEqual(body["topic"], ["✔ ponylang/ponyc#1"])
        self.assertEqual(body["propagate_mode"], ["change_all"])

        # Already resolved makes zero HTTP requests.
        out, _, calls = self.run_cmd(
            ["resolve", "--config", str(self.cfg), "--message-id", "12", "--topic", "✔ ponylang/ponyc#1"],
            [],
        )
        self.assertEqual(out.strip(), "✔ ponylang/ponyc#1")
        self.assertEqual(calls, [])

        out, _, calls = self.run_cmd(
            ["unresolve", "--config", str(self.cfg), "--message-id", "12", "--topic", "✔ ponylang/ponyc#1"],
            [{"result": "success"}],
        )
        self.assertEqual(out.strip(), "ponylang/ponyc#1")
        self.assertEqual(len(calls), 1)

    def test_whoami_text_json_and_error(self):
        resp = {
            "result": "success",
            "user_id": 42,
            "full_name": "Bob Jones",
            "email": "agent-1234-bot@zulip.example.test",
            "is_bot": True,
        }
        out, _, calls = self.run_cmd(
            ["whoami", "--config", str(self.cfg)],
            [resp],
        )
        self.assertEqual(out.strip(), "42\tBob Jones\tagent-1234-bot@zulip.example.test")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].get_method(), "GET")
        self.assertTrue(calls[0].full_url.endswith("/api/v1/users/me"))
        expected_auth = "Basic " + base64.b64encode(b"bot@example.test:secretkey123").decode("ascii")
        self.assertEqual(calls[0].get_header("Authorization"), expected_auth)

        out, _, _ = self.run_cmd(
            ["whoami", "--config", str(self.cfg), "--json"],
            [resp],
        )
        self.assertEqual(json.loads(out), resp)

        http_err = urllib.error.HTTPError(
            "https://zulip.example.test/api/v1/users/me",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"result":"error","msg":"Invalid API key"}'),
        )
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(["whoami", "--config", str(self.cfg)], [http_err])
        self.assertIn("Invalid API key", str(ctx.exception))

    def test_members_channels_topics_subscribe_and_render(self):
        members_resp = {
            "result": "success",
            "members": [
                {"user_id": 7, "full_name": "Sean T Allen", "email": "sean@x", "is_bot": False, "is_active": True},
                {"user_id": 8, "full_name": "Old Bot", "email": "old@x", "is_bot": True, "is_active": False},
            ],
        }
        out, _, _ = self.run_cmd(
            ["members", "--config", str(self.cfg), "--active-only", "--search", "sean"],
            [members_resp],
        )
        self.assertEqual(out.strip(), "7\tSean T Allen\thuman\tactive")

        out, _, calls = self.run_cmd(
            [
                "subscribe",
                "--config",
                str(self.cfg),
                "--channel",
                "issue-triage",
                "--description",
                "Daily triage",
                "--principals",
                "7",
            ],
            [{"result": "success", "subscribed": {"bot@example.test": ["issue-triage"]}, "already_subscribed": {}}],
        )
        body = urllib.parse.parse_qs(calls[0].data.decode("utf-8"))
        self.assertEqual(json.loads(body["subscriptions"][0]), [{"name": "issue-triage", "description": "Daily triage"}])
        self.assertEqual(json.loads(body["principals"][0]), [7])
        self.assertIn("issue-triage", out)

        out, _, calls = self.run_cmd(
            ["topics", "--config", str(self.cfg), "--channel", "issues"],
            [
                {"result": "success", "stream_id": 42},
                {"result": "success", "topics": [{"max_id": 999, "name": "ponylang/ponyc#1"}]},
            ],
        )
        self.assertEqual(out.strip(), "999\tponylang/ponyc#1")
        self.assertTrue(calls[1].full_url.endswith("/api/v1/users/me/42/topics"))

        out, _, _ = self.run_cmd(
            ["render", "--config", str(self.cfg), "--content", "@**Sean T Allen|7**"],
            [{"result": "success", "rendered": '<span class="user-mention" data-user-id="7"></span>'}],
        )
        self.assertIn('data-user-id="7"', out)

    FOLDERS_RESP = {
        "result": "success",
        "channel_folders": [{"id": 1, "name": "Workstream"}, {"id": 2, "name": "Main"}],
    }

    def subscribe_folder_args(self, channel, folder):
        return ["subscribe", "--config", str(self.cfg), "--channel", channel, "--folder", folder]

    def test_subscribe_folder_creates_channel_in_named_folder(self):
        _, _, calls = self.run_cmd(
            self.subscribe_folder_args("ponyc-new-work", "Workstream"),
            [
                self.FOLDERS_RESP,
                {"result": "success", "streams": [{"stream_id": 5, "name": "general"}]},
                {"result": "success", "subscribed": {"bot@example.test": ["ponyc-new-work"]}, "already_subscribed": {}},
            ],
        )
        self.assertIn("include_archived=true", calls[0].full_url)
        self.assertEqual(calls[2].get_method(), "POST")
        body = urllib.parse.parse_qs(calls[2].data.decode("utf-8"))
        self.assertEqual(body["folder_id"], ["1"])
        self.assertEqual(json.loads(body["subscriptions"][0]), [{"name": "ponyc-new-work"}])

    def test_subscribe_folder_rejects_unknown_folder_before_posting(self):
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(self.subscribe_folder_args("ponyc-new-work", "Projects"), [self.FOLDERS_RESP])
        self.assertIn("Main, Workstream", str(ctx.exception))
        self.assertEqual(len(self.last_calls), 1)

    def test_subscribe_folder_rejects_archived_folder_before_posting(self):
        folders = {
            "result": "success",
            "channel_folders": [
                {"id": 2, "name": "Main"},
                {"id": 3, "name": "Projects", "is_archived": True},
            ],
        }
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(self.subscribe_folder_args("ponyc-new-work", "Projects"), [folders])
        self.assertIn("Folders: Main.", str(ctx.exception))
        self.assertEqual(len(self.last_calls), 1)

    def test_subscribe_folder_rejects_existing_channel_before_posting(self):
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(
                self.subscribe_folder_args("Glob", "Workstream"),
                [self.FOLDERS_RESP, {"result": "success", "streams": [{"stream_id": 9, "name": "glob"}]}],
            )
        self.assertIn("already exists", str(ctx.exception))
        self.assertEqual(len(self.last_calls), 2)

    def test_channels_text_output_shows_folder(self):
        streams = {
            "result": "success",
            "streams": [
                {"stream_id": 3, "name": "sandbox", "description": ""},
                {"stream_id": 4, "name": "ci", "description": "CI work", "folder_id": 2},
                {"stream_id": 6, "name": "old-work", "description": "", "folder_id": 7},
            ],
        }
        out, _, _ = self.run_cmd(["channels", "--config", str(self.cfg)], [streams, self.FOLDERS_RESP])
        self.assertEqual(
            out.splitlines(),
            ["4\tMain\tci — CI work", "6\t7\told-work", "3\t-\tsandbox"],
        )

        out, _, calls = self.run_cmd(["channels", "--config", str(self.cfg), "--json"], [streams])
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(out)[1]["folder_id"], 2)

    def test_error_handling_and_http_error(self):
        with self.assertRaises(self.mod.ZulipError):
            self.run_cmd(
                ["channels", "--config", str(self.cfg)],
                [{"result": "error", "msg": "Bad API key"}],
            )

        http_err = urllib.error.HTTPError(
            "https://zulip.example.test/api/v1/streams",
            401,
            "Unauthorized",
            {},
            io.BytesIO(b'{"result":"error","msg":"Invalid API key"}'),
        )
        with self.assertRaises(self.mod.ZulipError) as ctx:
            self.run_cmd(["channels", "--config", str(self.cfg)], [http_err])
        self.assertIn("Invalid API key", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
