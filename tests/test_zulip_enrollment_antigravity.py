import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


SKILL = Path(__file__).resolve().parents[1] / "skills/zulip"


@unittest.skipUnless(sys.platform.startswith("linux"), "The Antigravity listener runs on Linux")
class ListenerEnrollment(unittest.TestCase):
    def test_profile_is_available_to_the_listener_and_the_conversation(self):
        with tempfile.TemporaryDirectory(prefix="installed skills ") as temp:
            skill = Path(temp) / "zulip"
            shutil.copytree(SKILL / "antigravity", skill / "antigravity")
            helper = skill / "zulip-enroll.py"
            helper.write_text(
                "#!/bin/sh\n"
                '[ "$#" = 4 ] && [ "$1" = --session ] && [ "$2" = antigravity:fixture ] && '
                '[ "$3" = -- ] && [ "$4" = "Compiler review" ] || exit 2\n'
                'if [ -n "$FAIL" ]; then echo "Enrollment failed" >&2; exit 7; fi\n'
                'printf "%s\\n" "$HOME/private profile/zuliprc"\n'
            )
            helper.chmod(0o755)
            path = str(skill / "antigravity") + os.pathsep + os.environ["PATH"]
            args = ["zulip-enroll", "--session", "antigravity:fixture", "--", "Compiler review"]
            for fail in ["", "1"]:
                with self.subTest(fail=fail):
                    result = subprocess.run(args, capture_output=True, text=True, timeout=10,
                                            env=dict(os.environ, PATH=path, HOME=temp, FAIL=fail))
                    profile = f"{temp}/private profile/zuliprc"
                    if fail:
                        self.assertEqual(result.returncode, 7)
                        self.assertEqual(result.stdout, "")
                        self.assertEqual(result.stderr, "Enrollment failed\n")
                    else:
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stdout, profile + "\n")
                        self.assertEqual(result.stderr, f"Zulip profile: {profile}\n")
