import json
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHARED = ".agents/AGENTS.md"
INSTRUCTIONS = {"claude": ".claude/CLAUDE.md", "codex": ".codex/AGENTS.md"}
SKILLS = {"claude": ".claude/skills", "codex": ".agents/skills"}
SETTINGS = {"claude": ".claude/settings.json", "codex": ".codex/config.toml"}


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def link(path, target, directory=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target, target_is_directory=directory)


def actions(output):
    return [line for line in output.splitlines() if line.startswith("  ")]


def snapshot(root):
    entries = {}
    for parent, directories, files in os.walk(root):
        for name in directories + files:
            path = Path(parent) / name
            key = path.relative_to(root)
            if path.is_symlink():
                entries[key] = ("link", path.readlink())
            elif path.is_dir():
                entries[key] = ("directory",)
            else:
                entries[key] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return entries


class InstallerTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        shutil.copy2(ROOT / "install.py", self.repo / "install.py")
        for name in ("profiles", "claude", "codex", "environments"):
            shutil.copytree(ROOT / name, self.repo / name)
        write(self.repo / "skills/one/SKILL.md", b"one")
        write(self.repo / "skills/one/assets/nested.bin", bytes(range(256)))
        write(self.repo / "skills/two/SKILL.md", b"two")
        script = self.repo / "skills/two/tool.py"
        write(script, b"#!/usr/bin/env python3\n")
        script.chmod(0o755)
        self.git("init", "--quiet")
        self.git("add", "-f", "--", "profiles", "claude/hooks/session-init.py",
                 "claude/settings.json", "codex/config.toml", "environments", "skills")

    def git(self, *args):
        subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=self.repo,
                       env=dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
                       check=True, capture_output=True, timeout=30)

    def python(self, *args, **overrides):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home),
                   PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
        env.update(overrides)
        return subprocess.run([sys.executable, *args], cwd=self.repo, env=env,
                              capture_output=True, encoding="utf-8", timeout=30)

    def cli(self, *args, success=True):
        result = self.python(self.repo / "install.py", *args)
        output = result.stdout + result.stderr
        if success:
            self.assertEqual(result.returncode, 0, output)
        else:
            self.assertNotEqual(result.returncode, 0, output)
        return output

    def fresh_home(self, name):
        self.home = self.root / name
        self.home.mkdir()

    def profile(self, name):
        return self.repo / "profiles" / name / "AGENTS.md"

    def legacy_install(self):
        link(self.home / SHARED, self.repo / "AGENTS.md")
        for name in INSTRUCTIONS:
            link(self.home / INSTRUCTIONS[name], self.repo / "AGENTS.md")
            link(self.home / SETTINGS[name], self.repo / name / Path(SETTINGS[name]).name)
            for skill in ("one", "two", "retired"):
                link(self.home / SKILLS[name] / skill, self.repo / "skills" / skill, True)
        for name, source in (("hooks", "claude/hooks"), ("environments", "environments")):
            link(self.home / ".claude" / name, self.repo / source, True)

    def test_cli_validates_before_writing(self):
        for args in ((), ("--profile",), ("--profile", "other"), ("--misspelled",)):
            for flags in ((), ("--dry-run",)):
                with self.subTest(args=args, flags=flags):
                    output = self.cli("--claude", *flags, *args, success=False)
                    self.assertIn(args[0] if args else "--profile", output)
                    self.assertEqual(snapshot(self.home), {})
        help_text = self.cli("--help")
        for term in ("--profile", "pony", "antithesis", "~/.claude", "~/.codex", "~/.agents"):
            self.assertIn(term, help_text)
        self.cli("--uninstall")
        self.assertEqual(snapshot(self.home), {})

    def test_harness_detection(self):
        for marker in (".claude", ".codex", ".agents"):
            write(self.home / marker, b"local file")
        before = snapshot(self.home)
        self.assertIn("No supported harness", self.cli("--profile", "pony"))
        self.assertEqual(snapshot(self.home), before)
        cases = (((), ()), ((".claude",), ("claude",)), ((".codex",), ("codex",)),
                 ((".agents",), ("codex",)), ((".agents", ".claude"), ("claude", "codex")))
        for i, (markers, expected) in enumerate(cases):
            with self.subTest(markers=markers):
                self.fresh_home(f"home-{i}")
                for marker in markers:
                    (self.home / marker).mkdir()
                self.cli("--profile", "pony")
                self.assertEqual((self.home / SHARED).is_file(), bool(expected))
                for name, path in INSTRUCTIONS.items():
                    self.assertEqual((self.home / path).is_file(), name in expected)

    def test_installed_profiles_assets_and_hooks(self):
        write(self.repo / "skills/two/__pycache__/tool.cpython-312.pyc", b"cache")
        write(self.repo / "claude/hooks/__pycache__/hook.pyc", b"cache")
        incidental = ("two/.pytest_cache/v/cache/lastfailed", "one/SKILL.md~",
                      "one/.coverage", "two/local.txt", "scratch/SKILL.md")
        for rel in incidental:
            write(self.repo / "skills" / rel, b"untracked")
        link(self.repo / "skills/two/.venv/bin/python", Path(sys.executable))
        write(self.repo / "claude/hooks/local.py", b"local hook")
        write(self.repo / "environments/notes.md", b"local notes")
        write(self.repo / "skills/one/SKILL.md", b"unstaged edit to tracked skill")
        for profile in ("pony", "antithesis"):
            with self.subTest(profile=profile):
                instruction = self.profile(profile)
                check_name = f"Check for {profile}"
                end = b"<!-- /pre-send-checks -->"
                instruction.write_bytes(instruction.read_bytes().replace(
                    end, f"**{check_name}**: Check the draft.\n\n".encode() + end))
                self.cli("--profile", profile, "--claude", "--codex")
                for rel in (SHARED, *INSTRUCTIONS.values()):
                    installed = self.home / rel
                    self.assertFalse(installed.is_symlink(), rel)
                    self.assertEqual(installed.read_bytes(), self.profile(profile).read_bytes())
                for dest in SKILLS.values():
                    for rel in ("one/SKILL.md", "one/assets/nested.bin", "two/SKILL.md", "two/tool.py"):
                        source = self.repo / "skills" / rel
                        installed = self.home / dest / rel
                        self.assertEqual(installed.read_bytes(), source.read_bytes())
                        self.assertFalse(installed.samefile(source), rel)
                    self.assertFalse((self.home / dest / "two/__pycache__").exists())
                    for rel in (*incidental, "two/.venv", "two/.pytest_cache"):
                        self.assertFalse(os.path.lexists(self.home / dest / rel), rel)
                    if os.name != "nt":
                        self.assertEqual((self.home / dest / "two/tool.py").stat().st_mode & 0o111,
                                         0o111)
                hook = self.home / ".claude/hooks/session-init.py"
                self.assertFalse(hook.samefile(self.repo / "claude/hooks/session-init.py"))
                for rel in ("__pycache__", "local.py"):
                    self.assertFalse((hook.parent / rel).exists(), rel)
                self.assertFalse((self.home / ".claude/environments/notes.md").exists())
                if os.name != "nt":
                    self.assertEqual(hook.stat().st_mode & 0o111,
                                     (self.repo / "claude/hooks/session-init.py").stat().st_mode & 0o111)
                source_env = self.repo / "environments/windows.md"
                installed_env = self.home / ".claude/environments/windows.md"
                self.assertEqual(installed_env.read_bytes(), source_env.read_bytes())
                self.assertFalse(installed_env.samefile(source_env))
                hook_env = {"LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONIOENCODING": "ascii"}
                compact = self.python(hook, "claude-md", **hook_env)
                self.assertEqual(compact.returncode, 0, compact.stderr)
                self.assertEqual(compact.stdout, self.profile(profile).read_text(encoding="utf-8"))
                presend = self.python(hook, "pre-send", **hook_env)
                self.assertEqual(presend.returncode, 0, presend.stderr)
                context = json.loads(presend.stdout)["hookSpecificOutput"]
                self.assertEqual(context["hookEventName"], "UserPromptSubmit")
                self.assertIn("Top line first.", context["additionalContext"])
                self.assertIn(check_name + ".", context["additionalContext"])

    def test_settings_write_through_and_edits_to_copies(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        for name, path in SETTINGS.items():
            installed = self.home / path
            source = self.repo / name / installed.name
            self.assertTrue(installed.is_symlink())
            installed.write_bytes(b"edited settings")
            self.assertEqual(source.read_bytes(), b"edited settings")
        for path, source, peer in (
            (INSTRUCTIONS["claude"], self.profile("pony"), SHARED),
            (".claude/skills/one/SKILL.md", self.repo / "skills/one/SKILL.md",
             ".agents/skills/one/SKILL.md"),
        ):
            original = source.read_bytes()
            (self.home / path).write_bytes(b"edited copy")
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual((self.home / peer).read_bytes(), original)
        self.cli("--profile", "pony", "--claude")
        self.assertEqual((self.home / INSTRUCTIONS["claude"]).read_bytes(), self.profile("pony").read_bytes())
        self.assertEqual((self.home / ".claude/skills/one/SKILL.md").read_bytes(), b"one")

    def test_dry_run_reports_install_refresh_and_uninstall(self):
        args = ("--profile", "antithesis", "--codex")
        output = self.cli(*args, "--dry-run")
        instruction = self.home / INSTRUCTIONS["codex"]
        self.assertIn(f"copy: {self.profile('antithesis')} -> {instruction}", output)
        self.assertEqual(snapshot(self.home), {})
        self.cli(*args)
        (self.repo / "skills/two/tool.py").unlink()
        write(self.repo / "skills/three/SKILL.md", b"new")
        self.git("add", "--", "skills/three/SKILL.md")
        before = snapshot(self.home)
        refresh = self.cli(*args, "--dry-run")
        dest = self.home / SKILLS["codex"]
        self.assertIn(f"remove: {dest / 'two/tool.py'}", refresh)
        source = self.repo / "skills/three/SKILL.md"
        self.assertIn(f"copy: {source} -> {dest / 'three/SKILL.md'}", refresh)
        self.assertEqual(snapshot(self.home), before)
        uninstall = self.cli("--codex", "--uninstall", "--dry-run")
        self.assertIn(f"remove: {instruction}", uninstall)
        self.assertEqual(snapshot(self.home), before)

    def test_single_harness_profile_switch(self):
        for name, other in (("claude", "codex"), ("codex", "claude")):
            with self.subTest(selected=name):
                self.fresh_home(name)
                (self.home / f".{other}").mkdir()
                self.cli("--profile", "pony", f"--{name}")
                self.cli("--profile", "antithesis", f"--{name}")
                self.assertFalse((self.home / INSTRUCTIONS[other]).exists())
                expected = self.profile("antithesis").read_bytes()
                for rel in (SHARED, INSTRUCTIONS[name]):
                    self.assertEqual((self.home / rel).read_bytes(), expected)
                self.cli("--profile", "antithesis", f"--{other}")
                peer_skill = self.home / SKILLS[other] / "one/SKILL.md"
                peer_skill.write_bytes(b"peer's edit")
                self.cli("--profile", "antithesis", f"--{name}")
                self.assertEqual(peer_skill.read_bytes(), b"peer's edit")
                before = snapshot(self.home)
                output = self.cli("--profile", "pony", f"--{name}", success=False)
                self.assertIn("both", output.lower())
                self.assertEqual(snapshot(self.home), before)
                self.cli("--profile", "pony", "--claude", "--codex")
                for rel in (SHARED, *INSTRUCTIONS.values()):
                    self.assertEqual((self.home / rel).read_bytes(), self.profile("pony").read_bytes())
                self.cli("--uninstall", f"--{name}")
                self.assertFalse((self.home / INSTRUCTIONS[name]).exists())
                self.assertEqual((self.home / SHARED).read_bytes(), self.profile("pony").read_bytes())
                self.assertEqual((self.home / INSTRUCTIONS[other]).read_bytes(), self.profile("pony").read_bytes())
                self.assertEqual(peer_skill.read_bytes(), b"one")
                self.cli("--uninstall", f"--{other}")
                self.assertFalse((self.home / SHARED).exists())

    def test_migrating_legacy_links(self):
        self.legacy_install()
        outside = self.root / "foreign"
        write(outside / "other/SKILL.md", b"third-party")
        for dest in SKILLS.values():
            link(self.home / dest / "alias", self.repo / "skills/deleted", True)
            link(self.home / dest / "foreign", outside / "other", True)
            link(self.home / dest / "foreign-dangling", outside / "missing", True)
        before = snapshot(self.home)
        args = ("--profile", "antithesis", "--claude", "--codex")
        preview = self.cli(*args, "--dry-run")
        self.assertEqual(snapshot(self.home), before)
        actual = self.cli(*args)
        for rel in SETTINGS.values():
            self.assertIn(f"  already linked: {self.home / rel}", actions(actual))
        self.assertCountEqual(actions(preview), actions(actual))
        links = {path for path, value in snapshot(self.home).items() if value[0] == "link"}
        expected = {Path(path) for path in SETTINGS.values()}
        for dest in SKILLS.values():
            expected.update(Path(dest) / name for name in ("foreign", "foreign-dangling"))
            self.assertEqual((self.home / dest / "one/SKILL.md").read_bytes(), b"one")
        self.assertEqual(links, expected)
        for rel in (SHARED, *INSTRUCTIONS.values()):
            self.assertEqual((self.home / rel).read_bytes(), self.profile("antithesis").read_bytes())
        self.assertFalse((self.repo / "AGENTS.md").exists())
        self.assertEqual((self.home / ".claude/hooks/session-init.py").read_bytes(),
                         (self.repo / "claude/hooks/session-init.py").read_bytes())
        self.assertEqual((self.home / ".claude/environments/windows.md").read_bytes(),
                         (self.repo / "environments/windows.md").read_bytes())

    def test_dry_run_preserves_codex_link_through_migrated_shared_instructions(self):
        for relative in (False, True):
            with self.subTest(relative=relative):
                self.fresh_home(f"home-{relative}")
                shared = self.home / SHARED
                codex = self.home / INSTRUCTIONS["codex"]
                link(shared, self.repo / "AGENTS.md")
                link(codex, Path("..") / SHARED if relative else shared)
                original = codex.readlink()
                args = ("--profile", "pony", "--codex")
                before = snapshot(self.home)
                preview = self.cli(*args, "--dry-run")
                self.assertEqual(snapshot(self.home), before)

                actual = self.cli(*args)
                self.assertEqual(codex.readlink(), original)
                self.assertEqual(codex.read_bytes(), self.profile("pony").read_bytes())
                self.assertIn(f"  skip (existing path): {codex}", actions(actual))
                self.assertEqual(actions(preview), actions(actual))

    def test_dry_run_recognizes_case_alias_for_migrated_shared_instructions(self):
        shared = self.home / SHARED
        link(shared, self.repo / "AGENTS.md")
        alias = self.home / ".AGENTS/agents.md"
        if not alias.is_symlink():
            self.skipTest("requires a case-insensitive destination directory")
        codex = self.home / INSTRUCTIONS["codex"]
        link(codex, alias)
        args = ("--profile", "pony", "--codex")
        preview = self.cli(*args, "--dry-run")
        actual = self.cli(*args)
        self.assertTrue(codex.is_symlink())
        self.assertIn(f"  skip (existing path): {codex}", actions(actual))
        self.assertEqual(actions(preview), actions(actual))

    @unittest.skipUnless(os.name == "posix", "requires hard links to a symlink")
    def test_dry_run_distinguishes_case_sensitive_hard_link_names(self):
        shared = self.home / SHARED
        link(shared, self.repo / "AGENTS.md")
        separate = shared.with_name("agents.md")
        if separate.is_symlink():
            self.skipTest("requires a case-sensitive destination directory")
        os.link(shared, separate, follow_symlinks=False)
        codex = self.home / INSTRUCTIONS["codex"]
        link(codex, separate)
        args = ("--profile", "pony", "--codex")
        preview = self.cli(*args, "--dry-run")
        actual = self.cli(*args)
        self.assertIn(f"  remove: {codex}", actions(actual))
        self.assertEqual(actions(preview), actions(actual))
        self.assertTrue(separate.is_symlink())

    @unittest.skipUnless(os.name == "posix", "requires POSIX directory permissions")
    def test_dry_run_preserves_link_to_inaccessible_target(self):
        outside = self.root / "inaccessible"
        target = outside / "instructions"
        write(target, b"local instructions")
        outside.chmod(0)
        self.addCleanup(outside.chmod, 0o700)
        if os.access(outside, os.X_OK):
            self.skipTest("process can traverse the restricted directory")
        codex = self.home / INSTRUCTIONS["codex"]
        link(codex, target)
        args = ("--profile", "pony", "--codex")
        before = snapshot(self.home)
        preview = self.cli(*args, "--dry-run")
        self.assertEqual(snapshot(self.home), before)
        actual = self.cli(*args)
        self.assertEqual(codex.readlink(), target)
        self.assertIn(f"  skip (existing path): {codex}", actions(actual))
        self.assertEqual(actions(preview), actions(actual))

    def test_unselected_legacy_instruction_alone_blocks_switch(self):
        for selected, other in (("claude", "codex"), ("codex", "claude")):
            with self.subTest(selected=selected):
                self.fresh_home(selected)
                link(self.home / INSTRUCTIONS[other], self.repo / "AGENTS.md")
                before = snapshot(self.home)
                output = self.cli("--profile", "antithesis", f"--{selected}", success=False)
                for flag in ("--claude", "--codex"):
                    self.assertIn(flag, output)
                self.assertEqual(snapshot(self.home), before)

    def test_partial_uninstall_with_a_legacy_peer(self):
        for name, other in (("claude", "codex"), ("codex", "claude")):
            for migrate in (False, True):
                with self.subTest(first=name, migrate=migrate):
                    self.fresh_home(f"{name}-{migrate}")
                    self.legacy_install()
                    if migrate:
                        before = snapshot(self.home)
                        output = self.cli("--profile", "antithesis", f"--{name}", success=False)
                        self.assertIn("both", output.lower())
                        self.assertEqual(snapshot(self.home), before)
                        self.cli("--profile", "pony", f"--{name}")
                        self.assertFalse((self.home / INSTRUCTIONS[name]).is_symlink())
                        self.assertTrue((self.home / INSTRUCTIONS[other]).is_symlink())
                    self.cli("--uninstall", f"--{name}")
                    for rel in (INSTRUCTIONS[name], SETTINGS[name], f"{SKILLS[name]}/retired"):
                        self.assertFalse(os.path.lexists(self.home / rel), rel)
                    self.assertTrue(os.path.lexists(self.home / SHARED))
                    for rel in (INSTRUCTIONS[other], SETTINGS[other], f"{SKILLS[other]}/one"):
                        self.assertTrue((self.home / rel).is_symlink(), rel)
                    self.cli("--uninstall", f"--{other}")
                    for rel in (SHARED, INSTRUCTIONS[other], SETTINGS[other],
                                f"{SKILLS[other]}/retired", ".claude/hooks", ".claude/environments"):
                        self.assertFalse(os.path.lexists(self.home / rel), rel)

    def test_first_install_collisions_and_stale_files(self):
        existing = {
            SHARED: b"local instructions",
            INSTRUCTIONS["claude"]: b"local claude",
            ".agents/skills/one/SKILL.md": b"one",
            ".claude/hooks/session-init.py": b"local hook",
            ".agents/skills/one/assets/extra": b"unrelated extra",
            ".claude/skills/third-party/SKILL.md": b"private skill",
        }
        for rel in SETTINGS.values():
            existing[rel] = b"local settings"
        for rel, data in existing.items():
            write(self.home / rel, data)
        output = self.cli("--profile", "pony", "--claude", "--codex")
        for rel in (SHARED, INSTRUCTIONS["claude"], ".agents/skills/one/SKILL.md",
                    ".claude/hooks/session-init.py", *SETTINGS.values()):
            self.assertTrue(any("skip" in line.lower() and str(self.home / rel) in line
                                for line in output.splitlines()), rel)
        (self.repo / "skills/one/SKILL.md").write_bytes(b"changed at source")
        self.cli("--profile", "pony", "--claude", "--codex")
        for rel, data in existing.items():
            self.assertEqual((self.home / rel).read_bytes(), data)
        self.assertEqual((self.home / ".claude/skills/one/SKILL.md").read_bytes(), b"changed at source")
        shutil.rmtree(self.repo / "skills/one")
        self.git("add", "-A", "--", "skills/one")
        self.cli("--profile", "pony", "--codex")
        self.assertFalse((self.home / ".agents/skills/one/assets/nested.bin").exists())
        self.assertTrue((self.home / ".claude/skills/one/assets/nested.bin").is_file())
        self.cli("--uninstall")
        for rel, data in existing.items():
            self.assertEqual((self.home / rel).read_bytes(), data)
        for dest in SKILLS.values():
            self.assertFalse((self.home / dest / "two/tool.py").exists())

    def test_source_changes_between_file_and_directory(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        rel = Path("one/assets/nested.bin")
        source = self.repo / "skills" / rel
        installed = self.home / SKILLS["codex"] / rel
        source.unlink()
        write(source / "child", b"nested file")
        self.git("add", "-A", "--", "skills")
        self.cli("--profile", "pony", "--claude", "--codex")
        self.assertEqual((installed / "child").read_bytes(), b"nested file")
        write(installed / "local", b"keep")
        shutil.rmtree(source)
        write(source, b"now a file")
        self.git("add", "-A", "--", "skills")
        self.cli("--profile", "pony", "--claude", "--codex")
        self.assertEqual((self.home / SKILLS["claude"] / rel).read_bytes(), b"now a file")
        self.assertEqual((installed / "local").read_bytes(), b"keep")
        self.assertFalse((installed / "child").exists())
        (installed / "local").unlink()
        installed.rmdir()
        self.cli("--profile", "pony", "--claude", "--codex")
        self.assertEqual(installed.read_bytes(), b"now a file")

    def test_preserve_redirected_destinations(self):
        for operation in ("refresh", "stale", "uninstall"):
            for redirected in (".agents/skills", ".agents/skills/one/assets"):
                with self.subTest(operation=operation, redirected=redirected):
                    self.fresh_home(f"{operation}-{Path(redirected).name}")
                    source = self.repo / "skills/one/assets/nested.bin"
                    write(source, b"original")
                    (source.parent / "new").unlink(missing_ok=True)
                    self.git("add", "-A", "--", "skills")
                    self.cli("--profile", "pony", "--codex")
                    destination = self.home / redirected
                    outside = self.home.parent / f"outside-{self.home.name}"
                    destination.rename(outside)
                    link(destination, outside, True)
                    sentinel = self.home / ".agents/skills/one/assets/nested.bin"
                    sentinel.write_bytes(b"external edits")
                    write(outside / "extra", b"extra")
                    write(source.parent / "new", b"new under external directory")
                    before = snapshot(outside)
                    if operation == "stale":
                        source.unlink()
                    self.git("add", "-A", "--", "skills")
                    if operation == "uninstall":
                        self.cli("--uninstall", "--codex")
                    else:
                        self.cli("--profile", "pony", "--codex")
                    self.assertEqual(snapshot(outside), before)
                    self.assertTrue(destination.is_symlink())
                    self.assertTrue(destination.samefile(outside))

    def test_settings_in_redirected_harness_directory(self):
        for name in SETTINGS:
            with self.subTest(harness=name):
                self.fresh_home(name)
                outside = self.root / f"external-{name}"
                write(outside / "personal", b"keep")
                link(self.home / f".{name}", outside, True)
                before = snapshot(outside)
                self.cli("--profile", "pony", f"--{name}")
                self.assertEqual(snapshot(outside), before)
                self.assertTrue((self.home / f".{name}").is_symlink())
                setting = Path(SETTINGS[name]).name
                link(outside / setting, self.repo / name / setting)
                before = snapshot(outside)
                self.cli("--uninstall", f"--{name}")
                self.assertEqual(snapshot(outside), before)
                self.assertTrue((self.home / f".{name}").is_symlink())
                self.assertTrue((self.home / f".{name}").samefile(outside))

    def test_skipping_all_claude_paths_does_not_claim_claude(self):
        external = self.root / "external"
        external.mkdir()
        link(self.home / ".claude", external, True)
        self.cli("--claude", "--profile", "pony")
        self.cli("--codex", "--profile", "antithesis")
        self.cli("--codex", "--uninstall")
        self.assertFalse((self.home / SHARED).exists())

    def interrupt_at_publication(self, phase, destination, *args):
        script = """
import os
import runpy
import sys
from pathlib import Path

phase, watched, *args = sys.argv[1:]
def intercept(operation):
    def publish(source, destination, *op_args, **kwargs):
        matches = Path(destination) == Path(watched)
        if matches and phase == "before":
            os._exit(73)
        if matches and phase == "collision":
            Path(destination).write_bytes(b"local")
        operation(source, destination, *op_args, **kwargs)
        if matches and phase == "after":
            os._exit(73)
    return publish

os.link = intercept(os.link)
os.replace = intercept(os.replace)
sys.argv = ["install.py", *args]
runpy.run_path("install.py", run_name="__main__")
"""
        result = self.python("-c", script, phase, self.home / destination, *args)
        self.assertEqual(result.returncode, 0 if phase == "collision" else 73, result.stdout + result.stderr)

    def test_first_publication_preserves_concurrent_local_file(self):
        self.interrupt_at_publication("collision", SHARED, "--profile", "pony", "--claude")
        self.cli("--uninstall", "--claude")
        self.assertEqual((self.home / SHARED).read_bytes(), b"local")

    def test_repair_after_interrupted_install(self):
        write(self.home / ".agents/skills/one/SKILL.md", b"local")
        self.interrupt_at_publication("after", SHARED, "--profile", "pony", "--codex")
        self.assertEqual((self.home / SHARED).read_bytes(), self.profile("pony").read_bytes())
        before = snapshot(self.home)
        preview = self.cli("--profile", "pony", "--codex", "--dry-run")
        self.assertIn(f"up to date: {self.home / SHARED}", preview)
        self.assertNotIn(f"copy: {self.profile('pony')} -> {self.home / SHARED}", preview)
        self.assertEqual(snapshot(self.home), before)
        write(self.profile("pony"), b"updated after interruption")
        self.cli("--profile", "pony", "--codex")
        self.assertEqual((self.home / SHARED).read_bytes(), b"updated after interruption")
        self.assertEqual((self.home / INSTRUCTIONS["codex"]).read_bytes(), b"updated after interruption")
        self.cli("--uninstall", "--codex")
        self.assertFalse(os.path.lexists(self.home / SHARED))
        self.assertEqual((self.home / ".agents/skills/one/SKILL.md").read_bytes(), b"local")

    def test_interrupted_first_copy_preserves_new_local_file(self):
        args = ("--profile", "pony", "--codex")
        self.interrupt_at_publication("before", SHARED, *args)
        path = self.home / SHARED
        self.assertFalse(os.path.lexists(path))
        write(path, b"created after interruption")
        self.cli(*args)
        self.assertEqual(path.read_bytes(), b"created after interruption")
        self.assertEqual((self.home / INSTRUCTIONS["codex"]).read_bytes(),
                         self.profile("pony").read_bytes())
        self.cli("--uninstall", "--codex")
        self.assertEqual(path.read_bytes(), b"created after interruption")
        files = {rel for rel, value in snapshot(path.parent).items() if value[0] == "file"}
        self.assertEqual(files, {Path(path.name)})

    def test_interrupted_legacy_pony_migration_protects_shared_profile(self):
        self.legacy_install()
        settings = self.home / SETTINGS["claude"]
        settings.unlink()
        settings.write_bytes(b"local settings")
        self.interrupt_at_publication("after", INSTRUCTIONS["claude"],
                                      "--profile", "pony", "--claude")
        self.cli("--profile", "antithesis", "--codex", success=False)
        self.assertEqual((self.home / SHARED).read_bytes(), self.profile("pony").read_bytes())
        self.cli("--profile", "antithesis", "--claude", "--codex")
        self.assertEqual(settings.read_bytes(), b"local settings")

    def test_partial_retry_after_interrupted_profile_switch(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        self.interrupt_at_publication("after", INSTRUCTIONS["claude"],
                                      "--profile", "antithesis", "--claude", "--codex")
        self.assertEqual((self.home / INSTRUCTIONS["claude"]).read_bytes(),
                         self.profile("antithesis").read_bytes())
        self.assertEqual((self.home / INSTRUCTIONS["codex"]).read_bytes(),
                         self.profile("pony").read_bytes())
        output = self.cli("--profile", "pony", "--codex", success=False)
        self.assertIn("both", output.lower())
        self.cli("--profile", "antithesis", "--claude", "--codex")
        self.cli("--profile", "antithesis", "--codex")
        for rel in (SHARED, *INSTRUCTIONS.values()):
            self.assertEqual((self.home / rel).read_bytes(), self.profile("antithesis").read_bytes())

    def test_targeted_uninstall_during_peer_profile_switch(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        self.interrupt_at_publication("after", INSTRUCTIONS["claude"],
                                      "--profile", "antithesis", "--claude", "--codex")
        claude = snapshot(self.home / ".claude")
        self.cli("--uninstall", "--codex")
        self.assertEqual(snapshot(self.home / ".claude"), claude)
        self.assertEqual((self.home / SHARED).read_bytes(), self.profile("antithesis").read_bytes())
        for rel in (INSTRUCTIONS["codex"], SETTINGS["codex"], SKILLS["codex"] + "/one"):
            self.assertFalse(os.path.lexists(self.home / rel), rel)
        self.cli("--profile", "antithesis", "--claude")
        self.assertEqual((self.home / INSTRUCTIONS["claude"]).read_bytes(),
                         self.profile("antithesis").read_bytes())
        self.cli("--uninstall", "--claude")
        self.assertFalse(os.path.lexists(self.home / SHARED))

    def test_uninstall_rejects_profile_before_writing(self):
        self.cli("--profile", "pony", "--codex")
        before = snapshot(self.home)
        for flags in ((), ("--dry-run",)):
            with self.subTest(flags=flags):
                output = self.cli("--uninstall", "--profile", "antithesis", *flags,
                                  success=False)
                for flag in ("--profile", "--uninstall"):
                    self.assertIn(flag, output)
                self.assertEqual(snapshot(self.home), before)

    def test_symlinked_home(self):
        real_home = self.home
        self.home = self.root / "linked-home"
        link(self.home, real_home, True)
        self.cli("--profile", "pony", "--claude")
        for rel in (SHARED, INSTRUCTIONS["claude"]):
            self.assertEqual((real_home / rel).read_bytes(), self.profile("pony").read_bytes())
        self.assertTrue((real_home / SETTINGS["claude"]).is_symlink())
        self.cli("--uninstall", "--claude")
        for rel in (SHARED, INSTRUCTIONS["claude"], SETTINGS["claude"]):
            self.assertFalse(os.path.lexists(real_home / rel), rel)
        self.assertTrue(self.home.is_symlink())

    def test_top_level_legacy_sources(self):
        for migrate in (False, True):
            with self.subTest(migrate=migrate):
                self.fresh_home(f"top-level-{migrate}")
                for rel in (SHARED, INSTRUCTIONS["claude"]):
                    link(self.home / rel, self.repo / "CLAUDE.md")
                settings = self.home / SETTINGS["claude"]
                hooks = self.home / ".claude/hooks"
                link(settings, self.repo / "settings.json")
                link(hooks, self.repo / "hooks", True)
                if migrate:
                    self.cli("--profile", "pony", "--claude")
                    for rel in (SHARED, INSTRUCTIONS["claude"]):
                        self.assertFalse((self.home / rel).is_symlink())
                        self.assertEqual((self.home / rel).read_bytes(),
                                         self.profile("pony").read_bytes())
                    self.assertTrue(settings.is_symlink())
                    self.assertTrue(settings.samefile(self.repo / "claude/settings.json"))
                    self.assertFalse(hooks.is_symlink())
                    self.assertEqual((hooks / "session-init.py").read_bytes(),
                                     (self.repo / "claude/hooks/session-init.py").read_bytes())
                self.cli("--uninstall", "--claude")
                for path in (self.home / SHARED, self.home / INSTRUCTIONS["claude"],
                             settings, hooks):
                    self.assertFalse(os.path.lexists(path), path)

    def test_preserve_redirected_file(self):
        for operation in ("refresh", "stale", "uninstall"):
            with self.subTest(operation=operation):
                self.fresh_home(operation)
                source = self.repo / "skills/one/SKILL.md"
                write(source, b"original")
                self.git("add", "--", "skills/one/SKILL.md")
                self.cli("--profile", "pony", "--codex")
                installed = self.home / SKILLS["codex"] / "one/SKILL.md"
                outside = self.root / f"external-{operation}"
                write(outside, b"foreign")
                installed.unlink()
                link(installed, outside)
                neighbor = installed.parent / "mine"
                write(neighbor, b"local neighbor")
                if operation == "stale":
                    self.git("rm", "-f", "--", "skills/one/SKILL.md")
                if operation == "uninstall":
                    self.cli("--uninstall", "--codex")
                else:
                    self.cli("--profile", "pony", "--codex")
                self.assertTrue(installed.is_symlink())
                self.assertTrue(installed.samefile(outside))
                self.assertEqual(outside.read_bytes(), b"foreign")
                self.assertEqual(neighbor.read_bytes(), b"local neighbor")

    def fault_at_removal(self, phase, watched, *args):
        script = """
import errno
import os
import runpy
import sys
from pathlib import Path

phase, watched, *args = sys.argv[1:]
def intercept(operation):
    def remove(source, *op_args, **kwargs):
        matches = isinstance(source, (str, Path)) and Path(source) == Path(watched)
        if phase == "follow-stat" and not kwargs.get("follow_symlinks", True):
            matches = False
        if matches and phase in ("add-child", "occupy"):
            (Path(source) / "arrived").write_bytes(b"local child")
            result = operation(source, *op_args, **kwargs)
            if phase == "occupy":
                Path(source).mkdir()
            return result
        if matches and phase == "before":
            os._exit(73)
        if matches and phase != "after":
            raise PermissionError(errno.EACCES, "injected removal failure", str(source))
        result = operation(source, *op_args, **kwargs)
        if matches:
            os._exit(73)
        return result
    return remove

if phase == "metadata":
    os.lstat = intercept(os.lstat)
    Path.lstat = intercept(Path.lstat)
elif phase == "follow-stat":
    os.stat = intercept(os.stat)
elif phase == "rmdir":
    replace = os.replace
    def track_directory(source, destination, *op_args, **kwargs):
        global watched
        result = replace(source, destination, *op_args, **kwargs)
        if Path(source) == Path(watched):
            watched = destination
        return result
    os.replace = track_directory
    os.rmdir = intercept(os.rmdir)
else:
    os.unlink = intercept(os.unlink)
    os.replace = intercept(os.replace)
sys.argv = ["install.py", *args]
runpy.run_path("install.py", run_name="__main__")
"""
        return self.python("-c", script, phase, self.home / watched, *args)

    def test_interrupted_stale_removal_preserves_new_local_file(self):
        args = ("--profile", "pony", "--codex")
        self.cli(*args)
        self.git("rm", "-f", "--", "skills/two/tool.py")
        rel = Path(SKILLS["codex"]) / "two/tool.py"
        result = self.fault_at_removal("after", rel, *args)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        self.assertFalse(os.path.lexists(self.home / rel))
        write(self.home / rel, b"new local file")
        self.cli(*args)
        self.assertEqual((self.home / rel).read_bytes(), b"new local file")
        self.cli("--uninstall", "--codex")
        self.assertEqual((self.home / rel).read_bytes(), b"new local file")
        files = {path for path, value in snapshot((self.home / rel).parent).items()
                 if value[0] == "file"}
        self.assertEqual(files, {Path("tool.py")})

    def test_failed_full_uninstall_keeps_shared_instructions(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        result = self.fault_at_removal("deny", INSTRUCTIONS["claude"],
                                       "--uninstall", "--claude", "--codex")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("injected removal failure", result.stderr)
        for rel in (SHARED, INSTRUCTIONS["claude"]):
            self.assertEqual((self.home / rel).read_bytes(), self.profile("pony").read_bytes())
        self.cli("--uninstall", "--claude", "--codex")
        for rel in (SHARED, *INSTRUCTIONS.values()):
            self.assertFalse(os.path.lexists(self.home / rel), rel)

    def test_invalid_ownership_kind_is_reported_and_retained(self):
        self.cli("--profile", "pony", "--codex")
        database = self.home / ".agent-config-install.sqlite3"
        rel = INSTRUCTIONS["codex"]
        with closing(sqlite3.connect(database)) as db:
            db.execute("UPDATE files SET kind = 'unknown' WHERE path = ?", (rel,))
            db.commit()
        output = self.cli("--uninstall", "--codex", success=False)
        self.assertIn(str(Path(rel)), output)
        self.assertIn("unknown", output)
        self.assertEqual((self.home / rel).read_bytes(), self.profile("pony").read_bytes())
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("SELECT kind FROM files WHERE path = ?", (rel,)).fetchone(),
                             ("unknown",))

    def test_retry_uninstall_after_inaccessible_managed_file(self):
        self.cli("--profile", "pony", "--codex")
        rel = Path(SKILLS["codex"]) / "one/assets/nested.bin"
        result = self.fault_at_removal("metadata", rel, "--codex", "--uninstall")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("injected removal failure", result.stderr)
        self.assertEqual((self.home / rel).read_bytes(), bytes(range(256)))
        self.cli("--codex", "--uninstall")
        self.assertFalse(os.path.lexists(self.home / rel))

    def test_uninstall_ownership_survives_failed_following_stat(self):
        self.cli("--profile", "pony", "--codex")
        rel = Path(SKILLS["codex"]) / "one/assets/nested.bin"
        result = self.fault_at_removal("follow-stat", rel, "--codex", "--uninstall")
        self.assertTrue(result.returncode == 0 or "injected removal failure" in result.stderr,
                        result.stdout + result.stderr)
        self.cli("--codex", "--uninstall")
        self.assertFalse(os.path.lexists(self.home / rel))

    def prepare_directory_replacement(self, name, args):
        source = self.repo / "skills" / name / "assets"
        write(source / "child", b"old asset")
        self.git("add", "--", source.relative_to(self.repo))
        self.cli(*args)
        shutil.rmtree(source)
        write(source, b"new file")
        self.git("add", "-A", "--", source.relative_to(self.repo))
        return Path(SKILLS["codex"]) / name / "assets"

    def test_retry_directory_to_file_after_failed_rmdir(self):
        args = ("--profile", "pony", "--codex")
        rel = self.prepare_directory_replacement("rmdir", args)
        result = self.fault_at_removal("rmdir", rel, *args)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("injected removal failure", result.stderr)
        self.assertFalse((self.home / rel).is_file())
        self.cli(*args)
        self.assertEqual((self.home / rel).read_bytes(), b"new file")

    def test_retry_after_interrupted_directory_retirement(self):
        args = ("--profile", "pony", "--codex")
        cases = (("before", False), ("after", False), ("after", True))
        for phase, replace_with_local in cases:
            with self.subTest(phase=phase, replace_with_local=replace_with_local):
                name = f"{phase}-{replace_with_local}"
                self.fresh_home(name)
                rel = self.prepare_directory_replacement(name, args)
                installed = self.home / rel
                result = self.fault_at_removal(phase, rel, *args)
                self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
                if phase == "before":
                    self.assertTrue(installed.is_dir())
                else:
                    self.assertFalse(os.path.lexists(installed))
                if replace_with_local:
                    installed.mkdir()
                self.cli(*args)
                self.assertEqual(set(installed.parent.iterdir()), {installed})
                if replace_with_local:
                    self.assertTrue(installed.is_dir())
                    self.assertEqual(list(installed.iterdir()), [])
                    self.cli("--codex", "--uninstall")
                    self.assertTrue(installed.is_dir())
                    self.assertEqual(list(installed.iterdir()), [])
                else:
                    self.assertEqual(installed.read_bytes(), b"new file")

    def test_preserve_local_child_added_before_directory_removal(self):
        args = ("--profile", "pony", "--codex")
        for phase in ("add-child", "occupy"):
            with self.subTest(phase=phase):
                self.fresh_home(phase)
                rel = self.prepare_directory_replacement(phase, args)
                installed = self.home / rel
                result = self.fault_at_removal(phase, rel, *args)
                if phase == "occupy":
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertTrue(installed.is_dir())
                    self.assertEqual(list(installed.iterdir()), [])
                    retained = list(installed.parent.glob("*/arrived"))
                    self.assertEqual(len(retained), 1)
                    self.assertEqual(retained[0].read_bytes(), b"local child")
                    self.assertIn(str(retained[0].parent), result.stderr)
                    self.assertIn(str(installed), result.stderr)
                    before = snapshot(self.home)
                    conflict = self.cli(*args, "--dry-run", success=False)
                    self.assertIn(f"{retained[0].parent}: {installed} is occupied", conflict)
                    self.assertEqual(snapshot(self.home), before)
                    installed.rename(self.root / "occupant")
                    before = snapshot(self.home)
                    preview = self.cli(*args, "--dry-run")
                    self.assertIn(f"restore local files: {retained[0].parent} -> {installed}", preview)
                    self.assertIn(f"skip (existing path): {installed}", preview)
                    source = self.repo / "skills" / phase / "assets"
                    self.assertNotIn(f"copy: {source} -> {installed}", preview)
                    self.assertEqual(snapshot(self.home), before)
                    uninstall = self.cli("--uninstall", "--codex", "--dry-run")
                    self.assertIn(f"restore local files: {retained[0].parent} -> {installed}", uninstall)
                    self.assertNotIn(f"remove: {installed.parent}",
                                     [line.strip() for line in uninstall.splitlines()])
                    self.assertEqual(snapshot(self.home), before)
                    self.cli(*args)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((installed / "arrived").read_bytes(), b"local child")
                self.cli("--uninstall", "--codex")
                self.assertEqual((installed / "arrived").read_bytes(), b"local child")

    def test_reinstall_only_republishes_changed_files(self):
        args = ("--profile", "pony", "--codex")
        self.cli(*args)
        installed = self.home / SKILLS["codex"] / "two/tool.py"
        source = self.repo / "skills/two/tool.py"
        identity = installed.stat()
        self.cli(*args)
        self.assertTrue(os.path.samestat(identity, installed.stat()))
        installed.write_bytes(b"x" * len(source.read_bytes()))
        times = source.stat()
        os.utime(installed, ns=(times.st_atime_ns, times.st_mtime_ns))
        self.cli(*args)
        self.assertEqual(installed.read_bytes(), source.read_bytes())
        if os.name != "nt":
            expected = stat.S_IMODE(source.stat().st_mode)
            installed.chmod(expected & ~stat.S_IXUSR)
            self.cli(*args)
            self.assertEqual(stat.S_IMODE(installed.stat().st_mode), expected)

        alias = self.root / "other-name"
        os.link(installed, alias)
        self.cli(*args)
        self.assertFalse(installed.samefile(alias))
        installed.write_bytes(b"edited after reinstall")
        self.assertEqual(alias.read_bytes(), source.read_bytes())

    @unittest.skipIf(os.name == "nt", "POSIX file permissions")
    def test_restricted_source_has_private_staging_permissions(self):
        source = self.repo / "skills/private/SKILL.md"
        write(source, b"private fixture")
        source.chmod(0o600)
        self.git("add", "--", source.relative_to(self.repo))
        installed = self.home / SKILLS["codex"] / "private/SKILL.md"
        script = """
import os
import runpy
import stat
import sys
from pathlib import Path

directory = Path(sys.argv[1])
creating = None

def observe(event, args):
    global creating
    if creating is not None and creating.exists():
        mode = stat.S_IMODE(creating.stat().st_mode)
        creating = None
        print(f"initial mode: {mode:o}")
    if event == "open":
        name, mode, flags = args
        if isinstance(name, str) and flags & os.O_CREAT and Path(name).parent == directory:
            creating = Path(name)

os.umask(0)
sys.addaudithook(observe)
sys.argv = ["install.py", "--profile", "pony", "--codex"]
runpy.run_path("install.py", run_name="__main__")
"""
        result = self.python("-c", script, installed.parent)
        self.assertEqual(result.returncode, 0, result.stderr)
        modes = [line for line in result.stdout.splitlines() if line.startswith("initial mode: ")]
        self.assertEqual(modes, ["initial mode: 600"])
        self.assertEqual(stat.S_IMODE(installed.stat().st_mode), 0o600)
        self.assertEqual(installed.read_bytes(), source.read_bytes())

    @unittest.skipUnless(os.name == "nt", "Windows directory junction")
    def test_dry_run_follows_junction_to_migrated_shared_instructions(self):
        shared = self.home / SHARED
        link(shared, self.repo / "AGENTS.md")
        junction = self.root / "shared-alias"
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", junction.name,
                        str(shared.parent.relative_to(self.root))],
                       cwd=self.root, check=True, capture_output=True, timeout=30)
        self.assertEqual(junction.lstat().st_reparse_tag, stat.IO_REPARSE_TAG_MOUNT_POINT)
        codex = self.home / INSTRUCTIONS["codex"]
        link(codex, junction / shared.name)
        original = codex.readlink()
        args = ("--profile", "pony", "--codex")
        before = snapshot(self.home)
        preview = self.cli(*args, "--dry-run")
        self.assertEqual(snapshot(self.home), before)
        actual = self.cli(*args)
        self.assertEqual(codex.readlink(), original)
        self.assertEqual(codex.read_bytes(), self.profile("pony").read_bytes())
        self.assertIn(f"  skip (existing path): {codex}", actions(actual))
        self.assertEqual(actions(preview), actions(actual))

    @unittest.skipUnless(os.name == "nt", "Windows directory junction")
    def test_preserve_windows_junction(self):
        args = ("--profile", "pony", "--codex")
        self.cli(*args)
        junction = self.home / SKILLS["codex"] / "one/assets"
        outside = self.root / "external"
        junction.rename(outside)
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J",
                        str(junction.relative_to(self.root)), "external"],
                       cwd=self.root, check=True, capture_output=True, timeout=30)
        self.assertEqual(junction.lstat().st_reparse_tag, stat.IO_REPARSE_TAG_MOUNT_POINT)
        write(outside / "nested.bin", b"external file")
        write(outside / "personal", b"personal")
        before = snapshot(outside)
        for action in ("refresh", "stale", "uninstall"):
            with self.subTest(action=action):
                if action == "stale":
                    self.git("rm", "-f", "--", "skills/one/assets/nested.bin")
                if action == "uninstall":
                    self.cli("--uninstall", "--codex")
                else:
                    self.cli(*args)
                self.assertEqual(snapshot(outside), before)
                self.assertEqual(junction.lstat().st_reparse_tag,
                                 stat.IO_REPARSE_TAG_MOUNT_POINT)
                self.assertTrue(junction.samefile(outside))


class RepositoryLayoutTest(unittest.TestCase):
    def test_no_global_instructions_in_checkout_root(self):
        self.assertFalse(os.path.lexists(ROOT / "AGENTS.md"))
