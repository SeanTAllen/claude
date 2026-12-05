import collections
import importlib.util
import re
import subprocess
import sys
import unittest
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "skills/zulip/zulip-name.py"
BROKER_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9 ._-]{0,55}\Z")
WORD_RE = re.compile(r"\A[A-Z][a-z]+\Z")
EXCLUDED = frozenset(
    {
        "admin",
        "agent",
        "allen",
        "antigravity",
        "bot",
        "claude",
        "clebsch",
        "codex",
        "gemini",
        "pony",
        "sean",
        "sylvan",
        "system",
        "zulip",
    }
)


def load_module():
    spec = importlib.util.spec_from_file_location("zulip_name", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ZulipNameTests(unittest.TestCase):
    def setUp(self):
        self.mod = load_module()

    def test_pools_are_immutable_unique_balanced_valid_and_exclude_confusable_names(self):
        for label, pool in (
            ("FIRST_NAMES", self.mod.FIRST_NAMES),
            ("LAST_NAMES", self.mod.LAST_NAMES),
        ):
            with self.subTest(pool=label):
                self.assertIsInstance(pool, tuple)
                self.assertGreaterEqual(len(pool), 300)
                folded = [name.casefold() for name in pool]
                self.assertEqual(len(folded), len(set(folded)))
                for name in pool:
                    self.assertRegex(name, WORD_RE)
                    self.assertNotIn(name.casefold(), EXCLUDED)
                by_letter = collections.Counter(name[0] for name in pool)
                max_share = max(by_letter.values()) / len(pool)
                self.assertLessEqual(max_share, 0.20)
        self.assertGreaterEqual(len(self.mod.FIRST_NAMES) * len(self.mod.LAST_NAMES), 100_000)

    def test_every_possible_pair_matches_broker_name_format(self):
        max_first = max(self.mod.FIRST_NAMES, key=len)
        max_last = max(self.mod.LAST_NAMES, key=len)
        self.assertRegex(f"{max_first} {max_last}", BROKER_NAME_RE)
        for first in self.mod.FIRST_NAMES:
            self.assertRegex(f"{first} {max_last}", BROKER_NAME_RE)
        for last in self.mod.LAST_NAMES:
            self.assertRegex(f"{max_first} {last}", BROKER_NAME_RE)

    def test_generate_name_draws_valid_varied_pairs_from_both_pools(self):
        firsts = set(self.mod.FIRST_NAMES)
        lasts = set(self.mod.LAST_NAMES)
        seen_firsts = set()
        seen_lasts = set()
        for _ in range(100):
            sample = self.mod.generate_name()
            self.assertRegex(sample, BROKER_NAME_RE)
            parts = sample.split(" ")
            self.assertEqual(len(parts), 2)
            self.assertIn(parts[0], firsts)
            self.assertIn(parts[1], lasts)
            seen_firsts.add(parts[0])
            seen_lasts.add(parts[1])
        self.assertGreater(len(seen_firsts), 1)
        self.assertGreater(len(seen_lasts), 1)

    def test_cli_prints_one_valid_name_and_rejects_extra_args(self):
        ok = subprocess.run(
            [sys.executable, str(SCRIPT)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(ok.returncode, 0)
        self.assertEqual(ok.stderr, "")
        self.assertTrue(ok.stdout.endswith("\n"))
        lines = ok.stdout.splitlines()
        self.assertEqual(len(lines), 1)
        parts = lines[0].split(" ")
        self.assertEqual(len(parts), 2)
        self.assertIn(parts[0], self.mod.FIRST_NAMES)
        self.assertIn(parts[1], self.mod.LAST_NAMES)

        bad = subprocess.run(
            [sys.executable, str(SCRIPT), "unexpected"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(bad.stdout, "")
        self.assertNotEqual(bad.stderr.strip(), "")


if __name__ == "__main__":
    unittest.main()
