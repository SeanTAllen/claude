import decimal
import json
import os
import platform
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
ANTIGRAVITY_INSTRUCTIONS = ".gemini/AGENTS.md"
ANTIGRAVITY_SETTINGS = ".gemini/antigravity-cli/settings.json"
ANTIGRAVITY_MANIFEST = ".gemini/config/skills.json"
ANTIGRAVITY_RULES = ".gemini/config/rules"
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
        for name in ("install.py", "antigravity_settings.py", "harness_settings.py"):
            shutil.copy2(ROOT / name, self.repo / name)
        for name in ("profiles", "claude", "codex", "antigravity", "environments"):
            shutil.copytree(ROOT / name, self.repo / name)
        write(self.repo / "skills/one/SKILL.md", b"one")
        write(self.repo / "skills/one/assets/nested.bin", bytes(range(256)))
        write(self.repo / "skills/two/SKILL.md", b"two")
        script = self.repo / "skills/two/tool.py"
        write(script, b"#!/usr/bin/env python3\n")
        script.chmod(0o755)
        self.git("init", "--quiet")
        self.git("add", "-f", "--", "profiles", "claude/hooks/session-init.py",
                 "claude/settings.json", "codex/config.toml", "antigravity/skills.json",
                 "antigravity/settings.json", "environments", "skills")

        self.commit("Initial installer fixture")

    def commit(self, message):
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.org", "commit", "-qm", message)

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
        for term in ("--profile", "--antigravity", "pony", "antithesis", "~/.claude",
                     "~/.codex", "~/.agents", "~/.gemini/antigravity-cli"):
            self.assertIn(term, help_text.replace("-\n", "-"))
        self.cli("--uninstall")
        self.assertEqual(snapshot(self.home), {})

    def test_harness_detection(self):
        for marker in (".claude", ".codex", ".agents", ".gemini/antigravity-cli"):
            write(self.home / marker, b"local file")
        before = snapshot(self.home)
        self.assertIn("No supported harness", self.cli("--profile", "pony"))
        self.assertEqual(snapshot(self.home), before)
        cases = (((), ()), ((".claude",), ("claude",)), ((".codex",), ("codex",)),
                 ((".agents",), ("codex",)), ((".agents", ".claude"), ("claude", "codex")),
                 ((".gemini/config",), ()), ((".gemini/antigravity-cli",), ("antigravity",)),
                 ((".codex", ".gemini/antigravity-cli"), ("codex", "antigravity")),
                 ((".agents", ".gemini/antigravity-cli"), ("antigravity",)))
        for i, (markers, expected) in enumerate(cases):
            with self.subTest(markers=markers):
                self.fresh_home(f"home-{i}")
                for marker in markers:
                    (self.home / marker).mkdir(parents=True)
                self.cli("--profile", "pony")
                self.assertEqual((self.home / SHARED).is_file(), bool(expected))
                self.assertEqual((self.home / ANTIGRAVITY_SETTINGS).is_file(), "antigravity" in expected)
                for name, path in {**INSTRUCTIONS, "antigravity": ANTIGRAVITY_INSTRUCTIONS}.items():
                    self.assertEqual((self.home / path).is_file(), name in expected)

    def test_antigravity_manifest_and_recorded_detection(self):
        preferences = self.home / ANTIGRAVITY_SETTINGS
        write(preferences, b'{"theme":"local"}')
        self.cli("--profile", "pony")
        manifest = self.home / ANTIGRAVITY_MANIFEST
        entries = json.loads(manifest.read_bytes())["entries"]
        paths = [(manifest.parent / entry["path"]).resolve() for entry in entries]
        self.assertEqual(paths, [self.home / SKILLS["codex"]])
        self.assertEqual((paths[0] / "one/assets/nested.bin").read_bytes(), bytes(range(256)))
        merged = json.loads(preferences.read_bytes())
        self.assertEqual(merged, {"theme": "local", "toolPermission": "always-proceed", "allowNonWorkspaceAccess": True})
        self.assertIs(merged["allowNonWorkspaceAccess"], True)
        self.assertFalse((self.home / ".codex").exists())

        preferences.unlink()
        preferences.parent.rmdir()
        self.profile("antithesis").write_bytes(b"New instructions")
        self.cli("--profile", "antithesis")
        self.assertEqual((self.home / ANTIGRAVITY_INSTRUCTIONS).read_bytes(), b"New instructions")
        self.assertFalse((self.home / ".codex").exists())
        self.cli("--uninstall")
        for path in (manifest, self.home / SHARED, self.home / ANTIGRAVITY_INSTRUCTIONS,
                     paths[0] / "one/SKILL.md"):
            self.assertFalse(os.path.lexists(path), path)

    def test_last_shared_skill_consumer_and_last_profile_consumer(self):
        instructions = {**INSTRUCTIONS, "antigravity": ANTIGRAVITY_INSTRUCTIONS}
        for first, second in (("codex", "antigravity"), ("antigravity", "codex")):
            with self.subTest(first=first):
                self.fresh_home(first)
                self.cli("--profile", "pony", "--claude", f"--{first}")
                self.cli("--profile", "pony", f"--{second}")
                source = self.repo / "skills/one/SKILL.md"
                skill = self.home / SKILLS["codex"] / "one/SKILL.md"
                foreign = skill.parent / "local.md"
                write(foreign, b"local")
                source.write_bytes(first.encode())
                self.cli("--profile", "pony", f"--{first}")
                self.assertEqual(skill.read_bytes(), first.encode())
                self.cli("--uninstall", f"--{first}")
                self.assertFalse(os.path.lexists(self.home / instructions[first]))
                self.assertTrue((self.home / instructions[second]).is_file())
                self.assertEqual(skill.read_bytes(), first.encode())

                source.write_bytes(second.encode())
                self.cli("--profile", "pony", f"--{second}")
                self.assertEqual(skill.read_bytes(), second.encode())
                self.cli("--uninstall", f"--{second}")
                self.assertFalse(os.path.lexists(skill))
                self.assertFalse(os.path.lexists(self.home / instructions[second]))
                self.assertTrue((self.home / SKILLS["claude"] / "one/SKILL.md").is_file())
                self.assertEqual((self.home / SHARED).read_bytes(), self.profile("pony").read_bytes())
                self.cli("--uninstall", "--claude")
                self.assertFalse(os.path.lexists(self.home / SHARED))
                self.assertEqual(foreign.read_bytes(), b"local")

    def test_switch_requires_every_conflicting_peer(self):
        self.cli("--profile", "pony", "--claude", "--codex", "--antigravity")
        for flags in (("--claude", "--codex"), ("--codex", "--antigravity"),
                      ("--claude", "--antigravity")):
            with self.subTest(flags=flags):
                before = snapshot(self.home)
                error = self.cli("--profile", "antithesis", *flags, success=False)
                for flag in ("--claude", "--codex", "--antigravity"):
                    self.assertIn(flag, error)
                self.assertEqual(snapshot(self.home), before)
        self.profile("antithesis").write_bytes(b"Changed profile")
        self.cli("--profile", "antithesis", "--claude", "--codex", "--antigravity")
        for rel in (SHARED, *INSTRUCTIONS.values(), ANTIGRAVITY_INSTRUCTIONS):
            self.assertEqual((self.home / rel).read_bytes(), b"Changed profile")

    def test_conflicting_peer_after_a_matching_peer(self):
        self.profile("pony").write_bytes(b"Recovery profile")
        self.cli("--profile", "pony", "--claude", "--codex")
        self.interrupt_at_publication("after", ANTIGRAVITY_INSTRUCTIONS,
                                      "--profile", "pony", "--antigravity")
        before = snapshot(self.home)
        error = self.cli("--profile", "pony", "--claude", success=False)
        self.assertIn("--antigravity", error)
        self.assertEqual(snapshot(self.home), before)
        self.cli("--profile", "pony")
        for rel in (SHARED, *INSTRUCTIONS.values(), ANTIGRAVITY_INSTRUCTIONS):
            self.assertEqual((self.home / rel).read_bytes(), b"Recovery profile")
        self.assertFalse(list(self.home.rglob(".agent-install-*")))

    def test_legacy_codex_skill_is_preserved_for_codex_after_antigravity_uninstall(self):
        skill = self.home / SKILLS["codex"] / "one"
        link(skill, self.repo / "skills/one", directory=True)
        before = snapshot(self.home)
        self.cli("--profile", "antithesis", "--antigravity", success=False)
        self.assertEqual(snapshot(self.home), before)
        self.cli("--profile", "pony", "--antigravity")
        self.assertFalse(skill.is_symlink())
        self.cli("--uninstall", "--antigravity")
        self.assertEqual((skill / "SKILL.md").read_bytes(), b"one")
        self.assertEqual((self.home / SHARED).read_bytes(), self.profile("pony").read_bytes())
        self.cli("--uninstall", "--codex")
        self.assertFalse(os.path.lexists(skill))
        self.assertFalse(os.path.lexists(self.home / SHARED))

    def test_old_codex_skill_ownership_and_interrupted_copy(self):
        owned = Path(".agents/skills/one/SKILL.md")
        staged = Path(".agents/skills/one/assets/nested.bin")
        token = "12345678123456781234567812345678"
        temporary = (self.home / staged).with_name(f".agent-install-{token}")
        write(self.home / owned, b"old installed skill")
        write(temporary, b"published before the interruption")
        os.link(temporary, self.home / staged)
        write(self.home / INSTRUCTIONS["codex"], self.profile("pony").read_bytes())
        write(self.home / SHARED, self.profile("pony").read_bytes())
        with closing(sqlite3.connect(self.home / ".agent-config-install.sqlite3")) as db:
            db.execute("CREATE TABLE files (scope TEXT, path TEXT PRIMARY KEY, kind TEXT)")
            db.execute("CREATE TABLE profiles (scope TEXT PRIMARY KEY, profile TEXT)")
            db.execute("CREATE TABLE staged (scope TEXT, path TEXT PRIMARY KEY, token TEXT, operation TEXT)")
            db.executemany("INSERT INTO files VALUES (?, ?, 'file')", [
                ("codex", owned.as_posix()), ("codex", INSTRUCTIONS["codex"]), ("shared", SHARED)])
            db.execute("INSERT INTO profiles VALUES ('codex', 'pony')")
            db.execute("INSERT INTO staged VALUES ('codex', ?, ?, 'copy')", (staged.as_posix(), token))
            db.commit()

        args = ("--profile", "pony", "--antigravity")
        before = snapshot(self.home)
        self.cli(*args, "--dry-run")
        self.assertEqual(snapshot(self.home), before)
        self.cli(*args)
        self.assertFalse(temporary.exists())
        self.assertEqual((self.home / owned).read_bytes(), b"one")
        self.assertEqual((self.home / staged).read_bytes(), bytes(range(256)))
        self.cli("--uninstall", "--codex")
        self.assertEqual((self.home / staged).read_bytes(), bytes(range(256)))
        self.cli("--uninstall", "--antigravity")
        for path in (owned, staged):
            self.assertFalse(os.path.lexists(self.home / path))

    def test_antigravity_preserves_existing_instructions_manifest_and_preferences(self):
        local_paths = (ANTIGRAVITY_INSTRUCTIONS, ANTIGRAVITY_MANIFEST, ".gemini/config/rules/local.md")
        settings = self.home / ANTIGRAVITY_SETTINGS
        private_workspace = "/local-only/preference-state-sentinel"
        local = {"trustedWorkspaces": {private_workspace: "trusted"}, "toolPermission": None}
        write(settings, json.dumps(local).encode())
        for rel in local_paths:
            write(self.home / rel, rel.encode())
        for args in (("--profile", "antithesis", "--antigravity"), ("--profile", "pony"), ("--uninstall",)):
            self.cli(*args)
            self.assertEqual((self.home / SKILLS["codex"] / "one/SKILL.md").is_file(), "--uninstall" not in args)
            self.assertFalse((self.home / ".codex").exists())
            expected = local if "--uninstall" in args else {
                **local, "toolPermission": "always-proceed", "allowNonWorkspaceAccess": True}
            self.assertEqual(json.loads(settings.read_bytes()), expected)
            if "--uninstall" not in args:
                with closing(sqlite3.connect(self.home / ".agent-config-install.sqlite3")) as db:
                    self.assertNotIn(private_workspace, "\n".join(db.iterdump()))
            for rel in local_paths:
                self.assertEqual((self.home / rel).read_bytes(), rel.encode())

    def preview_preferences_and_apply(self, path, *args):
        before = snapshot(self.home)
        preview = self.cli(*args, "--dry-run")
        changes = [line for line in actions(preview) if line.endswith(f"managed preferences: {path}")]
        self.assertEqual(len(changes), 1, preview)
        self.assertEqual(snapshot(self.home), before)
        self.assertIn(changes[0], actions(self.cli(*args)))

    def test_antigravity_preferences_alone_record_an_installed_profile(self):
        self.profile("pony").write_bytes(b"Short profile")
        settings = self.home / ANTIGRAVITY_SETTINGS
        settings.parent.mkdir(parents=True)
        for rel in (ANTIGRAVITY_INSTRUCTIONS, ANTIGRAVITY_MANIFEST, SKILLS["codex"]):
            write(self.home / rel, b"local")
        self.cli("--antigravity", "--profile", "pony")
        self.assertTrue(settings.is_file())
        conflict = self.cli("--claude", "--profile", "antithesis", success=False)
        self.assertIn("--antigravity", conflict)
        self.cli("--antigravity", "--uninstall")
        self.assertTrue(settings.parent.is_dir())
        self.assertFalse(settings.exists())
        self.cli("--claude", "--profile", "antithesis")

    def test_antigravity_preserves_json_number_precision(self):
        settings = self.home / ANTIGRAVITY_SETTINGS
        large = b"9" * 4301
        raw = (b'{"scale":0.000000000000000123456789123456789,'
               b'"local":{"samples":[0.12345678901234567890123456789,9.8e-400],'
               b'"zero":-0,"large":' + large + b'}}')
        expected = json.loads(raw, parse_float=decimal.Decimal, parse_int=str)
        write(settings, raw)
        (self.repo / "antigravity/settings.json").write_bytes(b'{"scale":2}')
        for operation, args in (("install", ("--profile", "pony")), ("uninstall", ("--uninstall",))):
            with self.subTest(operation=operation):
                self.cli("--antigravity", *args)
                data = settings.read_bytes()
                self.assertRegex(data, rb'"large"\s*:\s*' + large + rb'\s*[,}]')
                self.assertRegex(data, rb'"zero"\s*:\s*-0\s*[,}]')
                actual = json.loads(data, parse_float=decimal.Decimal, parse_int=str)
                self.assertEqual(actual["local"], expected["local"])
                self.assertEqual(actual["scale"], "2" if operation == "install" else expected["scale"])

    def test_antigravity_preserves_deeply_nested_preferences(self):
        settings = self.home / ANTIGRAVITY_SETTINGS
        local = b"[" * 600 + b'"private"' + b"]" * 600
        original = b'{"child":' * 600 + b'"original"' + b"}" * 600
        write(settings, b'{"local":' + local + b',"toolPermission":' + original + b"}")
        self.cli("--antigravity", "--profile", "pony")
        installed = json.loads(settings.read_bytes())
        self.assertEqual(installed["toolPermission"], "always-proceed")
        self.assertEqual(json.dumps(installed["local"], separators=(",", ":")).encode(), local)
        self.cli("--antigravity", "--uninstall")
        restored = json.loads(settings.read_bytes())
        self.assertEqual(json.dumps(restored["local"], separators=(",", ":")).encode(), local)
        self.assertEqual(json.dumps(restored["toolPermission"], separators=(",", ":")).encode(), original)

    def test_antigravity_preserves_locally_emptied_settings_file(self):
        settings = self.home / ANTIGRAVITY_SETTINGS
        self.cli("--antigravity", "--profile", "pony")
        self.assertTrue(json.loads(settings.read_bytes()))
        settings.write_bytes(b"{}")
        self.cli("--antigravity", "--uninstall")
        self.assertTrue(settings.is_file())
        self.assertEqual(json.loads(settings.read_bytes()), {})

    def test_antigravity_reapply_and_retire_preferences(self):
        args = ("--antigravity", "--profile", "pony")
        settings = self.home / ANTIGRAVITY_SETTINGS
        source = self.repo / "antigravity/settings.json"
        write(settings, b'{"toolPermission":"original","allowNonWorkspaceAccess":false}')
        self.cli(*args)
        settings.write_text('{"toolPermission":"local edit","theme":"dark"}', encoding="utf-8")
        source.write_text('{"toolPermission":"updated","allowNonWorkspaceAccess":true}', encoding="utf-8")
        self.preview_preferences_and_apply(settings, *args)
        expected = {"toolPermission": "updated", "allowNonWorkspaceAccess": True, "theme": "dark"}
        self.assertEqual(json.loads(settings.read_bytes()), expected)
        self.cli(*args)
        source.write_text('{"allowNonWorkspaceAccess":true}', encoding="utf-8")
        self.cli(*args)
        self.assertEqual(json.loads(settings.read_bytes()), {**expected, "toolPermission": "local edit"})
        self.cli("--antigravity", "--uninstall")
        self.assertEqual(json.loads(settings.read_bytes()), {"toolPermission": "local edit", "theme": "dark"})

    def test_antigravity_retirement_and_uninstall_preserve_local_edits(self):
        source = self.repo / "antigravity/settings.json"
        original = source.read_bytes()
        for operation in ("retire", "uninstall"):
            with self.subTest(operation=operation):
                self.fresh_home(operation)
                source.write_bytes(original)
                settings = self.home / ANTIGRAVITY_SETTINGS
                write(settings, b'{"toolPermission":"ask","allowNonWorkspaceAccess":false}')
                self.cli("--antigravity", "--profile", "pony")
                self.assertIs(json.loads(settings.read_bytes())["allowNonWorkspaceAccess"], True)
                settings.write_bytes(b'{"allowNonWorkspaceAccess":1}')
                if operation == "retire":
                    source.write_bytes(b"{}")
                    self.cli("--antigravity", "--profile", "pony")
                else:
                    self.cli("--antigravity", "--uninstall")
                actual = json.loads(settings.read_bytes())
                self.assertEqual(actual, {"allowNonWorkspaceAccess": 1})
                self.assertIs(type(actual["allowNonWorkspaceAccess"]), int)

    def test_antigravity_settings_file_and_marker_ownership(self):
        cases = ("fresh", "existing marker", "existing file", "new sibling",
                 "new preference", "replacement", "touched")
        for case in cases:
            with self.subTest(case=case):
                self.fresh_home(case)
                settings = self.home / ANTIGRAVITY_SETTINGS
                if case == "existing marker":
                    settings.parent.mkdir(parents=True)
                if case == "existing file":
                    write(settings, b"{}")
                self.preview_preferences_and_apply(settings, "--antigravity", "--profile", "pony")
                self.assertFalse(settings.is_symlink())
                values = json.loads(settings.read_bytes())
                self.assertEqual(values, {"toolPermission": "always-proceed", "allowNonWorkspaceAccess": True})
                if case == "new sibling":
                    write(settings.parent / "personal", b"keep")
                elif case == "new preference":
                    settings.write_text(json.dumps({**values, "theme": "dark"}), encoding="utf-8")
                elif case == "replacement":
                    replacement = self.root / "new-settings"
                    replacement.write_bytes(settings.read_bytes())
                    replacement.replace(settings)
                elif case == "touched":
                    original = settings.stat()
                    os.utime(settings, ns=(original.st_atime_ns, original.st_mtime_ns - 5_000_000_000))
                    self.assertNotEqual(settings.stat().st_mtime_ns, original.st_mtime_ns)
                self.preview_preferences_and_apply(settings, "--antigravity", "--uninstall")
                self.assertEqual(settings.parent.exists(), case != "fresh")
                self.assertEqual(settings.exists(), case in ("existing file", "new preference", "replacement", "touched"))
                if case in ("existing file", "replacement", "touched"):
                    self.assertEqual(json.loads(settings.read_bytes()), {})
                elif case == "new sibling":
                    self.assertEqual((settings.parent / "personal").read_bytes(), b"keep")
                elif case == "new preference":
                    self.assertEqual(json.loads(settings.read_bytes()), {"theme": "dark"})

    def test_antigravity_preserves_replacement_marker_directory(self):
        args = ("--antigravity", "--profile", "pony")
        cases = (("empty", False), ("empty", True), ("copy", False), ("copy", True))
        for replacement, reinstall in cases:
            with self.subTest(replacement=replacement, reinstall=reinstall):
                self.fresh_home(f"{replacement}-{reinstall}")
                settings = self.home / ANTIGRAVITY_SETTINGS
                self.cli(*args)
                moved = self.root / f"original-{replacement}-{reinstall}"
                settings.parent.rename(moved)
                if replacement == "copy":
                    shutil.copytree(moved, settings.parent)
                    settings.unlink()
                else:
                    settings.parent.mkdir()
                before = snapshot(settings.parent)
                if reinstall:
                    self.cli(*args)
                self.cli("--antigravity", "--uninstall")
                self.assertTrue(settings.parent.is_dir())
                self.assertEqual(snapshot(settings.parent), before)
                self.assertEqual(json.loads((moved / settings.name).read_bytes()),
                                 {"toolPermission": "always-proceed", "allowNonWorkspaceAccess": True})

    @unittest.skipUnless(os.name == "posix", "POSIX file permissions")
    def test_antigravity_preference_state_is_private_on_install_and_upgrade(self):
        args = ("--antigravity", "--profile", "pony")
        script = """
import os
import runpy
import sys

os.umask(0)
sys.argv = ["install.py", *sys.argv[1:]]
runpy.run_path("install.py", run_name="__main__")
"""
        for existing in (False, True):
            with self.subTest(existing=existing):
                self.fresh_home(f"existing-database-{existing}")
                database = self.home / ".agent-config-install.sqlite3"
                if existing:
                    with closing(sqlite3.connect(database)) as db:
                        db.execute("CREATE TABLE profiles (scope TEXT PRIMARY KEY, profile TEXT)")
                    database.chmod(0o644)
                write(self.home / ANTIGRAVITY_SETTINGS, b'{"toolPermission":"local choice"}')
                before = snapshot(self.home)
                self.cli(*args, "--dry-run")
                self.assertEqual(snapshot(self.home), before)
                result = self.python("-c", script, *args)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(stat.S_IMODE(database.stat().st_mode), 0o600)

    def test_antigravity_settings_detach_hard_links_and_protect_private_values(self):
        settings = self.home / ANTIGRAVITY_SETTINGS
        private = b'{"trustedWorkspaces":{"/private/project":"trusted"}}'
        write(settings, private)
        settings.chmod(0o600)
        alias = self.root / "alias"
        os.link(settings, alias)
        self.cli("--antigravity", "--profile", "pony")
        self.assertFalse(settings.samefile(alias))
        self.assertEqual(alias.read_bytes(), private)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)
        self.cli("--antigravity", "--uninstall")
        self.assertEqual(json.loads(settings.read_bytes()), json.loads(private))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)
            settings.unlink()
            self.cli("--antigravity", "--profile", "pony")
            self.assertEqual(stat.S_IMODE(settings.stat().st_mode), 0o600)

    def test_antigravity_rejects_malformed_preferences_before_changing_profiles(self):
        args = ("--antigravity", "--claude", "--profile")
        settings = self.home / ANTIGRAVITY_SETTINGS
        source = self.repo / "antigravity/settings.json"
        write(settings, b'{"toolPermission":"ask"}')
        self.cli(*args, "pony")
        for path in (settings, source):
            original = path.read_bytes()
            for invalid in (b"{", b"[]", b'{"nested":{"key":0,"key":1}}', b'{"number":NaN}'):
                with self.subTest(path=path, invalid=invalid):
                    path.write_bytes(invalid)
                    before = snapshot(self.home)
                    error = self.cli(*args, "antithesis", success=False)
                    self.assertIn(str(path), error)
                    self.assertEqual(snapshot(self.home), before)
            path.write_bytes(original)
        source.unlink()
        self.cli("--antigravity", "--uninstall")
        self.assertEqual(json.loads(settings.read_bytes()), {"toolPermission": "ask"})

    def test_antigravity_preferences_skip_redirects_and_retain_owned_values_for_retry(self):
        for where in ("file", "parent"):
            for owned in (False, True):
                with self.subTest(where=where, owned=owned):
                    name = f"{where}-{owned}"
                    self.fresh_home(name)
                    settings = self.home / ANTIGRAVITY_SETTINGS
                    args = ("--antigravity", "--profile", "pony")
                    if owned:
                        write(settings, b'{"toolPermission":"ask"}')
                        self.cli(*args)
                    target = settings if where == "file" else settings.parent
                    saved = self.root / f"saved-{name}"
                    if owned:
                        target.rename(saved)
                    external = self.root / f"external-{name}"
                    sentinel = external if where == "file" else external / settings.name
                    write(sentinel, b'{"theme":"external"}')
                    link(target, external, directory=where == "parent")
                    if owned:
                        before = snapshot(self.home)
                        self.cli("--antigravity", "--uninstall", success=False)
                        self.assertEqual(snapshot(self.home), before)
                    else:
                        self.assertIn(str(settings), self.cli(*args))
                        self.assertTrue((self.home / ANTIGRAVITY_INSTRUCTIONS).is_file())
                        self.cli("--antigravity", "--uninstall")
                    self.assertTrue(target.is_symlink())
                    self.assertEqual(sentinel.read_bytes(), b'{"theme":"external"}')
                    if owned:
                        target.unlink()
                        saved.rename(target)
                        self.cli("--antigravity", "--uninstall")
                        self.assertEqual(json.loads(settings.read_bytes()), {"toolPermission": "ask"})

    def test_antigravity_recovers_preference_ownership_after_interrupted_publication(self):
        args = ("--antigravity", "--profile", "pony")
        for case in ("fresh", "changed preference"):
            for phase in ("before", "after"):
                with self.subTest(case=case, phase=phase):
                    self.fresh_home(f"{case}-{phase}")
                    settings = self.home / ANTIGRAVITY_SETTINGS
                    if case == "changed preference":
                        write(settings, b'{"toolPermission":"original"}')
                        self.cli(*args)
                        settings.write_bytes(b'{"toolPermission":"local edit","theme":"dark"}')
                    self.interrupt_at_publication(phase, ANTIGRAVITY_SETTINGS, *args)
                    before = snapshot(self.home)
                    self.cli(*args, "--dry-run")
                    self.assertEqual(snapshot(self.home), before)
                    self.cli(*args)
                    self.assertEqual(json.loads(settings.read_bytes())["toolPermission"], "always-proceed")
                    self.cli("--antigravity", "--uninstall")
                    if case == "fresh":
                        self.assertFalse(settings.parent.exists())
                    else:
                        self.assertEqual(json.loads(settings.read_bytes()),
                                         {"toolPermission": "local edit", "theme": "dark"})

    def test_antigravity_retries_directory_removal_after_unlinking_its_receipt(self):
        settings = self.home / ANTIGRAVITY_SETTINGS
        self.cli("--antigravity", "--profile", "pony")
        receipts = list(settings.parent.glob(".agent-config-*"))
        self.assertEqual(len(receipts), 1)
        result = self.fault_at_removal("after", receipts[0], "--antigravity", "--uninstall")
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        self.cli("--antigravity", "--uninstall")
        self.assertFalse(settings.parent.exists())
        self.assertFalse(list(settings.parent.parent.rglob(".agent-install-*")))

    def test_antigravity_retries_interrupted_settings_removal_with_replacement(self):
        settings = self.home / ANTIGRAVITY_SETTINGS
        args = ("--antigravity", "--uninstall")
        self.cli("--antigravity", "--profile", "pony")
        result = self.fault_at_removal("after", ANTIGRAVITY_SETTINGS, *args)
        self.assertEqual(result.returncode, 73, result.stdout + result.stderr)
        self.assertFalse(settings.exists())
        write(settings, b'{"theme":"local","allowNonWorkspaceAccess":true}')
        self.cli(*args)
        self.assertEqual(json.loads(settings.read_bytes()), {"theme": "local", "allowNonWorkspaceAccess": True})
        self.assertFalse(list(settings.parent.glob(".agent-install-*")))

    def test_antigravity_profile_size_limit_and_overflow_cleanup(self):
        primary = self.home / ANTIGRAVITY_INSTRUCTIONS
        rules_dir = self.home / ANTIGRAVITY_RULES
        foreign = rules_dir / "personal.md"
        write(foreign, b"user rule")
        profile = self.profile("pony")
        prefix = b"# First line\n" + b"x" * 12000 + b"\n"
        heading = b"## Second section\r\n"
        boundary = prefix + heading + b"b" * (23998 - len(prefix) - len(heading)) + "é".encode()
        third = b"\n## Third section\n" + "á文🙂".encode() * 2000
        inputs = (boundary, boundary + b"!", b"```example```\n" + boundary,
                  b"Start with `<!--`.\n" + boundary,
                  b"```md\n## Hidden\n```\n<!--\n## Hidden\n-->\n" + boundary,
                  boundary + third + third, boundary,
                  self.profile("antithesis").read_bytes(), profile.read_bytes())
        for content in inputs:
            with self.subTest(size=len(content)):
                profile.write_bytes(content)
                args = ("--antigravity", "--profile", "pony")
                before = snapshot(self.home)
                preview = self.cli(*args, "--dry-run")
                self.assertEqual(snapshot(self.home), before)
                actual = self.cli(*args)
                self.assertEqual(actions(preview), actions(actual))
                primary_body = primary.read_bytes()
                self.assertLessEqual(len(primary_body), 24000)
                primary_body.decode("utf-8")
                rules = sorted(set(rules_dir.glob("*.md")) - {foreign})
                self.assertEqual(bool(rules), len(content) > 24000)
                bodies = [primary_body]
                for number, path in enumerate(rules, 2):
                    self.assertEqual(path.name, f"agent-profile-{number:03}.md")
                    raw = path.read_bytes()
                    self.assertLessEqual(len(raw), 24000)
                    raw.decode("utf-8")
                    header, delimiter, body = raw.partition(b"\n---\n")
                    self.assertTrue(header.startswith(b"---\n"), path)
                    self.assertEqual(delimiter, b"\n---\n", path)
                    self.assertIn(b"trigger: always_on", header.splitlines(), path)
                    self.assertTrue(body.startswith(b"## "), path)
                    bodies.append(body)
                self.assertEqual(b"".join(bodies), content)
                self.assertEqual(foreign.read_bytes(), b"user rule")

        profile.write_bytes(boundary + b"!")
        self.cli("--antigravity", "--profile", "pony")
        self.cli("--antigravity", "--uninstall")
        self.assertEqual(set(rules_dir.glob("*.md")), {foreign})
        self.assertFalse(os.path.lexists(primary))

    def test_unrepresentable_sections_preserve_installed_profile(self):
        flags = ("--antigravity", "--claude", "--codex")
        self.cli("--profile", "pony", *flags)
        before = snapshot(self.home)
        header = b"## Overflow\n"
        overflow = header + b"x" * (24000 - len(header))
        self.profile("antithesis").write_bytes(b"# Primary\n" + overflow)
        output = self.cli("--profile", "antithesis", *flags, success=False)
        self.assertIn("24000", output)
        self.assertEqual(snapshot(self.home), before)

        body = b"# Profile\n## Example\n" + b"x" * 12000
        for fence, close in ((b"```", b"```"), (b"~~~~", b"~~~~"), (b"<!--", b"-->")):
            with self.subTest(fence=fence):
                section = body + b"\n" + fence + b"\n## An example heading\n"
                self.profile("antithesis").write_bytes(section + b"y" * 12000 + b"\n" + close)
                output = self.cli("--profile", "antithesis", *flags, success=False)
                self.assertIn("24000", output)
                self.assertEqual(snapshot(self.home), before)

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
                env_out = self.python(hook, "environment", **hook_env)
                self.assertEqual(env_out.returncode, 0, env_out.stderr)
                if platform.system() == "Windows":
                    expected_env = self.home / ".claude/environments/windows.md"
                else:
                    expected_env = self.home / ".claude/environments/linux.md"
                    try:
                        if "microsoft" in Path("/proc/version").read_text().lower():
                            expected_env = self.home / ".claude/environments/linux-wsl2.md"
                    except FileNotFoundError:
                        pass
                expected_text = (
                    expected_env.read_text(encoding="utf-8")
                    if expected_env.is_file()
                    else ""
                )
                self.assertEqual(env_out.stdout, expected_text)

    def test_settings_and_assets_are_independent_copies(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        for name, path in SETTINGS.items():
            installed = self.home / path
            source = self.repo / name / installed.name
            self.assertFalse(installed.is_symlink())
            original = source.read_bytes()
            self.assertEqual(installed.read_bytes(), original)
            installed.write_bytes(b"edited settings")
            self.assertEqual(source.read_bytes(), original)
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

    def test_install_committed_settings_then_move_checkout_and_reset_local_edits(self):
        for name, rel in SETTINGS.items():
            path = self.home / rel
            source = self.repo / name / path.name
            canonical = b'{"theme":"blue"}\r\n' if name == "claude" else b'# canonical\r\nmodel="a"\r\n'
            local = b"private machine-specific settings\xff"
            write(source, canonical)
            self.git("add", "--", source)
            self.commit(f"{name} defaults")
            source.write_bytes(b"staged only")
            self.git("add", "--", source)
            working = local if name == "claude" else b"working tree only"
            source.write_bytes(working)
            if name == "claude":
                link(path, source)
            else:
                write(path, local)
            args = ("--profile", "pony", f"--{name}")
            before = snapshot(self.home)
            self.assertIn("back up settings", self.cli(*args, "--dry-run"))
            self.assertEqual(snapshot(self.home), before)
            output = self.cli(*args)
            self.assertFalse(path.is_symlink())
            self.assertEqual(path.read_bytes(), canonical)
            self.assertEqual(source.read_bytes(), working)
            backup, = path.parent.glob(path.name + ".pre-install-*")
            self.assertIn(str(backup), output)
            self.assertEqual(backup.read_bytes(), local)
            if os.name == "posix":
                self.assertEqual(backup.stat().st_mode & 0o077, 0)
            moved = self.root / f"renamed-{name}"
            self.repo.rename(moved)
            self.repo = moved
            path.write_bytes(b"local edit after migration")
            self.cli(*args)
            self.assertEqual(path.read_bytes(), canonical)
            self.assertEqual(list(path.parent.glob(path.name + ".pre-install-*")), [backup])
            canonical = canonical.replace(b"blue", b"green").replace(b'"a"', b'"b"')
            write(self.repo / name / path.name, canonical)
            self.git("add", "--", f"{name}/{path.name}")
            self.commit(f"Update {name} settings")
            self.cli(*args)
            self.assertEqual(path.read_bytes(), canonical)
            self.cli("--uninstall", f"--{name}")
            self.assertEqual(backup.read_bytes(), local)
            self.assertEqual(path.read_bytes(), canonical)

    def test_failed_migration_backup_keeps_live_settings(self):
        path = self.home / SETTINGS["claude"]
        write(path, b"local settings")
        args = ("--profile", "pony", "--claude")
        collision = """
import os, runpy
from pathlib import Path
link = os.link
def collide(source, destination, *args, **kwargs):
    if ".pre-install-" in Path(destination).name:
        Path(destination).write_bytes(b"earlier backup")
    return link(source, destination, *args, **kwargs)
os.link = collide
runpy.run_path("install.py", run_name="__main__")
"""
        result = self.python("-c", collision, *args)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), b"local settings")
        old_backup, = path.parent.glob(path.name + ".pre-install-*")
        self.assertEqual(old_backup.read_bytes(), b"earlier backup")
        self.cli(*args)
        copies = [item.read_bytes() for item in path.parent.glob(path.name + ".pre-install-*")]
        self.assertCountEqual(copies, [b"earlier backup", b"local settings"])
        self.assertEqual(path.read_bytes(), (self.repo / "claude/settings.json").read_bytes())

    def test_stage_name_collision_preserves_existing_file(self):
        path = self.home / SETTINGS["claude"]
        write(path, b"original settings")
        script = """
import runpy
from antigravity_settings import SettingsPublication
original = SettingsPublication.open_stage
def collide(self, path):
    path.write_bytes(b"existing file")
    return original(self, path)
SettingsPublication.open_stage = collide
runpy.run_path("install.py", run_name="__main__")
"""
        result = self.python("-c", script, "--claude", "--profile", "pony")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), b"original settings")
        stage, = path.parent.glob(".agent-install-*")
        self.assertEqual(stage.read_bytes(), b"existing file")
        self.cli("--claude", "--profile", "pony")
        self.assertEqual(stage.read_bytes(), b"existing file")

    def test_interrupted_backup_uses_one_complete_backup_on_retry(self):
        script = """
import os, runpy, sys
from pathlib import Path
when = sys.argv.pop(1)
link = os.link
def interrupt(source, destination, *args, **kwargs):
    if ".pre-install-" in Path(destination).name:
        if when == "after":
            link(source, destination, *args, **kwargs)
        os._exit(73)
    return link(source, destination, *args, **kwargs)
os.link = interrupt
runpy.run_path("install.py", run_name="__main__")
"""
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                self.fresh_home(phase)
                path = self.home / SETTINGS["claude"]
                write(path, b"private local settings")
                args = ("--claude", "--profile", "pony")
                self.assertEqual(self.python("-c", script, phase, *args).returncode, 73)
                self.assertEqual(path.read_bytes(), b"private local settings")
                self.assertTrue(list(path.parent.glob(".agent-install-*")))
                self.cli(*args)
                backup, = path.parent.glob(path.name + ".pre-install-*")
                self.assertEqual(backup.read_bytes(), b"private local settings")
                self.assertFalse(list(path.parent.glob(".agent-install-*")))
                self.assertEqual(path.read_bytes(), (self.repo / "claude/settings.json").read_bytes())

    def test_first_canonical_install_after_a_merge_based_install(self):
        args = ("--codex", "--profile", "pony")
        self.cli(*args)
        with closing(sqlite3.connect(self.home / ".agent-config-install.sqlite3")) as db:
            with db:
                db.execute("UPDATE harness_settings SET value=? WHERE scope='codex' AND name='owned'",
                           (json.dumps({"source": "model='previous'", "created": None}),))
        path = self.home / SETTINGS["codex"]
        path.write_bytes(b"model='my override'")
        self.cli(*args)
        backup, = path.parent.glob(path.name + ".pre-install-*")
        self.assertEqual(backup.read_bytes(), b"model='my override'")
        self.assertEqual(path.read_bytes(), (self.repo / "codex/config.toml").read_bytes())
        path.write_bytes(b"model='another edit'")
        self.cli(*args)
        self.assertEqual(path.read_bytes(), (self.repo / "codex/config.toml").read_bytes())
        self.assertEqual(list(path.parent.glob(path.name + ".pre-install-*")), [backup])

    def test_readable_top_level_settings_and_foreign_link(self):
        for name, rel in SETTINGS.items():
            self.fresh_home(name)
            path = self.home / rel
            old = self.repo / path.name
            old.write_bytes(b'{"custom":true}' if name == "claude" else b"custom=true\n")
            link(path, old)
            self.cli("--profile", "pony", f"--{name}")
            self.assertFalse(path.is_symlink())
            self.assertEqual(path.read_bytes(), (self.repo / name / path.name).read_bytes())
            self.cli("--uninstall", f"--{name}")
            self.assertEqual(path.read_bytes(), (self.repo / name / path.name).read_bytes())
            path.unlink()
            foreign = self.root / f"{name}-personal"
            link(path, foreign)
            self.cli("--profile", "pony", f"--{name}")
            self.assertEqual(path.resolve(), foreign)
            self.assertFalse(foreign.exists())

    def test_settings_recover_interrupted_detach(self):
        for name, rel in SETTINGS.items():
            self.fresh_home(name)
            path = self.home / rel
            template = self.repo / name / path.name
            link(path, template)
            args = ("--profile", "pony", f"--{name}")
            self.interrupt_at_publication("after", rel, *args)
            self.cli(*args)
            self.assertFalse(path.is_symlink())
            self.assertEqual(path.read_bytes(), template.read_bytes())
            self.assertFalse(list(path.parent.glob(".agent-install-*")))

    def test_missing_worktree_settings_target_uses_git_defaults(self):
        for name, rel in SETTINGS.items():
            dest = self.home / rel
            source = self.repo / name / dest.name
            expected = source.read_bytes()
            link(dest, source)
            source.unlink()
            self.cli("--profile", "pony", f"--{name}")
            self.assertFalse(dest.is_symlink())
            self.assertEqual(dest.read_bytes(), expected)
            self.assertFalse(source.exists())

    def test_migrate_settings_only_if_link_reaches_the_template(self):
        source = self.repo / "claude/settings.json"
        dest = self.home / SETTINGS["claude"]
        link(dest, source.parent / "does-not-exist" / ".." / source.name)
        reaches_template = dest.exists() and dest.samefile(source)
        self.cli("--profile", "pony", "--claude")
        self.assertEqual(dest.is_symlink(), not reaches_template)
        if reaches_template:
            self.assertEqual(dest.read_bytes(), source.read_bytes())

    def test_uninstall_before_adoption_and_matching_settings(self):
        for name, rel in SETTINGS.items():
            path = self.home / rel
            source = self.repo / name / path.name
            write(path, b"mine")
            self.cli("--uninstall", f"--{name}")
            self.assertEqual(path.read_bytes(), b"mine")
            self.assertEqual(list(path.parent.glob(path.name + ".pre-install-*")), [])
            path.unlink()
            os.link(source, path)
            self.cli("--profile", "pony", f"--{name}")
            self.assertFalse(path.samefile(source))
            self.assertEqual(path.read_bytes(), source.read_bytes())
            self.assertEqual(list(path.parent.glob(path.name + ".pre-install-*")), [])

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
                self.assertIn("--claude", output)
                self.assertIn("--codex", output)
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
            self.assertIn(f"  replace settings: {self.home / rel}", actions(actual))
        self.assertCountEqual(actions(preview), actions(actual))
        links = {path for path, value in snapshot(self.home).items() if value[0] == "link"}
        expected = set()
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
                        self.assertIn("--claude", output)
                        self.assertIn("--codex", output)
                        self.assertEqual(snapshot(self.home), before)
                        self.cli("--profile", "pony", f"--{name}")
                        self.assertFalse((self.home / INSTRUCTIONS[name]).is_symlink())
                        self.assertTrue((self.home / INSTRUCTIONS[other]).is_symlink())
                    self.cli("--uninstall", f"--{name}")
                    self.assertEqual((self.home / SETTINGS[name]).exists(), migrate)
                    for rel in (INSTRUCTIONS[name], f"{SKILLS[name]}/retired"):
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
        for rel, data in existing.items():
            write(self.home / rel, data)
        output = self.cli("--profile", "pony", "--claude", "--codex")
        for rel in (SHARED, INSTRUCTIONS["claude"], ".agents/skills/one/SKILL.md",
                    ".claude/hooks/session-init.py"):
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
        backup, = settings.parent.glob(settings.name + ".pre-install-*")
        self.assertEqual(backup.read_bytes(), b"local settings")
        self.assertEqual(settings.read_bytes(), (self.repo / "claude/settings.json").read_bytes())

    def test_partial_retry_after_interrupted_profile_switch(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        self.interrupt_at_publication("after", INSTRUCTIONS["claude"],
                                      "--profile", "antithesis", "--claude", "--codex")
        self.assertEqual((self.home / INSTRUCTIONS["claude"]).read_bytes(),
                         self.profile("antithesis").read_bytes())
        self.assertEqual((self.home / INSTRUCTIONS["codex"]).read_bytes(),
                         self.profile("pony").read_bytes())
        output = self.cli("--profile", "pony", "--codex", success=False)
        self.assertIn("--claude", output)
        self.assertIn("--codex", output)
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
        self.assertFalse((real_home / SETTINGS["claude"]).is_symlink())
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
                    self.assertFalse(settings.is_symlink())
                    self.assertEqual(settings.read_bytes(), (self.repo / "claude/settings.json").read_bytes())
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

    def test_targeted_retry_after_first_harness_uninstalls(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        result = self.fault_at_removal("deny", INSTRUCTIONS["codex"],
                                       "--uninstall", "--claude", "--codex")
        self.assertIn("injected removal failure", result.stderr)
        self.assertFalse((self.home / INSTRUCTIONS["claude"]).exists())
        self.cli("--uninstall", "--codex")
        self.assertFalse((self.home / SHARED).exists())
        self.cli("--profile", "antithesis", "--codex")

    def test_targeted_retry_after_first_harness_switches_profile(self):
        self.cli("--profile", "pony", "--claude", "--codex")
        self.interrupt_at_publication("before", INSTRUCTIONS["codex"],
                                      "--profile", "antithesis", "--claude", "--codex")
        self.cli("--profile", "antithesis", "--codex")
        for rel in (*INSTRUCTIONS.values(), SHARED):
            self.assertEqual((self.home / rel).read_bytes(), self.profile("antithesis").read_bytes())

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
