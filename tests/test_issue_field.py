import contextlib
import importlib.util
import io
import json
import subprocess
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills/graphql-bash/issue-field.py"


def load_module():
    spec = importlib.util.spec_from_file_location("issue_field", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fake_runner(responses):
    calls = []
    it = iter(responses)

    def run(cmd, capture_output=True, text=True, check=False):
        calls.append(cmd)
        resp = next(it)
        if isinstance(resp, tuple):
            code, stdout, stderr = resp
        else:
            code, stdout, stderr = 0, json.dumps(resp), ""
        return subprocess.CompletedProcess(cmd, code, stdout=stdout, stderr=stderr)

    return run, calls


class IssueFieldTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()

    def run_cmd(self, argv, responses):
        runner, calls = fake_runner(responses)
        parser = self.mod.build_parser()
        args = parser.parse_args(argv)
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            args.func(args, runner=runner)
        return out.getvalue(), err.getvalue(), calls

    def test_get_single_and_all(self):
        payload = {
            "data": {
                "repository": {
                    "issue": {
                        "id": "I_1",
                        "issueFieldValues": {
                            "nodes": [
                                {},
                                {"field": {"name": "Review Level"}, "name": "High"},
                                {"field": {"name": "Priority"}, "name": "Medium"},
                            ]
                        },
                    }
                }
            }
        }
        out, _, _ = self.run_cmd(["get", "ponylang/ponyc", "123", "Review Level"], [payload])
        self.assertEqual(out.strip(), "High")

        out, _, _ = self.run_cmd(["get", "ponylang/ponyc", "123", "Missing"], [payload])
        self.assertEqual(out, "")

        out, _, _ = self.run_cmd(["get", "ponylang/ponyc", "123"], [payload])
        self.assertEqual(json.loads(out), {"Priority": "Medium", "Review Level": "High"})

    def test_options_all_and_single(self):
        payload = {
            "data": {
                "repository": {
                    "issueFields": {
                        "nodes": [
                            {},
                            {
                                "id": "F_RL",
                                "name": "Review Level",
                                "options": [
                                    {"id": "O_H", "name": "High"},
                                    {"id": "O_L", "name": "Low"},
                                ],
                            },
                        ]
                    }
                }
            }
        }
        out, _, _ = self.run_cmd(["options", "ponylang/ponyc"], [payload])
        self.assertEqual(json.loads(out), {"Review Level": ["High", "Low"]})

        out, _, _ = self.run_cmd(["options", "ponylang/ponyc", "Review Level"], [payload])
        self.assertEqual(out.splitlines(), ["High", "Low"])

        with self.assertRaises(self.mod.IssueFieldError):
            self.run_cmd(["options", "ponylang/ponyc", "Unknown"], [payload])

    def test_set_resolves_mutates_and_confirms(self):
        resolve = {
            "data": {
                "repository": {
                    "issueFields": {
                        "nodes": [
                            {
                                "id": "F_RL",
                                "name": "Review Level",
                                "options": [
                                    {"id": "O_H", "name": "High"},
                                    {"id": "O_M", "name": "Medium"},
                                ],
                            }
                        ]
                    },
                    "issue": {"id": "I_42"},
                }
            }
        }
        mutate = {
            "data": {
                "setIssueFieldValue": {
                    "issueFieldValues": [
                        {"field": {"name": "Review Level"}, "name": "High"}
                    ]
                }
            }
        }
        out, _, calls = self.run_cmd(
            ["set", "ponylang/ponyc", "42", "Review Level", "High", "--rationale", "Core type system"],
            [resolve, mutate],
        )
        self.assertEqual(out.strip(), "High")
        self.assertEqual(len(calls), 2)
        self.assertIn("issueId=I_42", calls[1])
        self.assertIn("fieldId=F_RL", calls[1])
        self.assertIn("optionId=O_H", calls[1])
        self.assertIn("rationale=Core type system", calls[1])

    def test_set_rejects_bad_option_long_rationale_and_mismatch(self):
        with self.assertRaises(self.mod.IssueFieldError):
            self.run_cmd(
                ["set", "ponylang/ponyc", "42", "Review Level", "High", "--rationale", "x" * 281],
                [],
            )

        resolve = {
            "data": {
                "repository": {
                    "issueFields": {
                        "nodes": [
                            {
                                "id": "F_RL",
                                "name": "Review Level",
                                "options": [{"id": "O_H", "name": "High"}],
                            }
                        ]
                    },
                    "issue": {"id": "I_42"},
                }
            }
        }
        with self.assertRaises(self.mod.IssueFieldError):
            self.run_cmd(["set", "ponylang/ponyc", "42", "Review Level", "Bogus"], [resolve])

        bad_mutate = {"data": {"setIssueFieldValue": {"issueFieldValues": []}}}
        with self.assertRaises(self.mod.IssueFieldError):
            self.run_cmd(["set", "ponylang/ponyc", "42", "Review Level", "High"], [resolve, bad_mutate])

    def test_list_paginates_and_filters(self):
        page1 = {
            "data": {
                "repository": {
                    "issues": {
                        "pageInfo": {"hasNextPage": True, "endCursor": "CUR1"},
                        "nodes": [
                            {
                                "id": "I_1",
                                "number": 1,
                                "title": "Old unset",
                                "createdAt": "2026-11-01T00:00:00Z",
                                "updatedAt": "2026-11-01T00:00:00Z",
                                "labels": {"nodes": []},
                                "issueFieldValues": {"nodes": []},
                            }
                        ],
                    }
                }
            }
        }
        page2 = {
            "data": {
                "repository": {
                    "issues": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "I_2",
                                "number": 2,
                                "title": "New set",
                                "createdAt": "2026-12-02T00:00:00Z",
                                "updatedAt": "2026-12-02T00:00:00Z",
                                "labels": {"nodes": [{"name": "bug"}]},
                                "issueFieldValues": {
                                    "nodes": [{"field": {"name": "Review Level"}, "name": "Low"}]
                                },
                            },
                            {
                                "id": "I_3",
                                "number": 3,
                                "title": "New unset",
                                "createdAt": "2026-12-02T01:00:00Z",
                                "updatedAt": "2026-12-02T01:00:00Z",
                                "labels": {"nodes": []},
                                "issueFieldValues": {"nodes": []},
                            },
                        ],
                    }
                }
            }
        }
        out, _, calls = self.run_cmd(
            ["list", "ponylang/ponyc", "--field", "Review Level", "--unset", "--since", "2026-12-01"],
            [page1, page2],
        )
        items = json.loads(out)
        self.assertEqual([i["number"] for i in items], [3])
        self.assertIn("cursor=CUR1", calls[1])

    def test_list_org_warns_above_900_and_emits_jsonl(self):
        page = {
            "data": {
                "search": {
                    "issueCount": 950,
                    "pageInfo": {"hasNextPage": False, "endCursor": None},
                    "nodes": [
                        {
                            "id": "I_9",
                            "number": 9,
                            "title": "Org issue",
                            "createdAt": "2026-12-02T00:00:00Z",
                            "updatedAt": "2026-12-02T00:00:00Z",
                            "repository": {"nameWithOwner": "ponylang/glob"},
                            "labels": {"nodes": []},
                            "issueFieldValues": {"nodes": []},
                        }
                    ],
                }
            }
        }
        out, err, calls = self.run_cmd(
            ["list-org", "ponylang", "--since", "2026-12-01", "--jsonl"],
            [page],
        )
        self.assertIn("WARNING: GitHub Search matched 950 issues", err)
        parsed = [json.loads(line) for line in out.strip().splitlines()]
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["repo"], "ponylang/glob")
        self.assertIn("searchQuery=org:ponylang is:issue is:open archived:false created:>=2026-12-01", calls[0])

    def test_graphql_error_and_unset_without_field(self):
        with self.assertRaises(self.mod.IssueFieldError):
            self.run_cmd(["list", "ponylang/ponyc", "--unset"], [])
        with self.assertRaises(self.mod.IssueFieldError):
            self.run_cmd(
                ["get", "ponylang/ponyc", "1"],
                [{"errors": [{"message": "something failed"}]}],
            )


if __name__ == "__main__":
    unittest.main()
