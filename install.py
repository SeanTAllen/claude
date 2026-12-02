#!/usr/bin/env python3
"""Install personal instructions, skills and settings for Claude Code, Codex CLI and Antigravity CLI."""

from __future__ import annotations

import argparse
import errno
import filecmp
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import uuid
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

# Previewing an installation must leave the checkout untouched.
sys.dont_write_bytecode = True
import antigravity_settings

PROFILES = ("pony", "antithesis")
INSTRUCTIONS = {
    "shared": Path(".agents/AGENTS.md"),
    "claude": Path(".claude/CLAUDE.md"),
    "codex": Path(".codex/AGENTS.md"),
    "antigravity": Path(".gemini/AGENTS.md"),
}
SETTINGS = {
    "claude": Path(".claude/settings.json"),
    "codex": Path(".codex/config.toml"),
}
HARNESSES = ("claude", "codex", "antigravity")
SHARED_SKILL_USERS = {"codex", "antigravity"}
SKILLS = {"claude": Path(".claude/skills"), "agent-skills": Path(".agents/skills")}
MANIFEST = Path(".gemini/config/skills.json")
RULES = Path(".gemini/config/rules")
RULE_LIMIT = 24_000
RULE_HEADER = b"---\ntrigger: always_on\n---\n"
STATE_NAME = ".agent-config-install.sqlite3"


def arguments():
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Detect ~/.gemini/antigravity-cli, ~/.claude and ~/.codex by default. "
               "Also recognize ~/.agents as Codex when Antigravity is absent.",
    )
    parser.add_argument("--profile", choices=PROFILES,
                        help="instruction profile (required for installation)")
    for name in HARNESSES:
        parser.add_argument(f"--{name}", action="store_true",
                            help=f"select {name} explicitly")
    parser.add_argument("--dry-run", action="store_true", help="preview changes")
    parser.add_argument("--uninstall", action="store_true",
                        help="remove installed files and settings links")
    args = parser.parse_args()
    if args.uninstall and args.profile:
        parser.error("--uninstall does not take a --profile")
    if not args.uninstall and args.profile is None:
        parser.error("installation requires --profile pony or --profile antithesis")
    return args


def entry_info(path):
    try:
        return path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def is_redirect(info):
    return info is not None and (
        stat.S_ISLNK(info.st_mode) or
        bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def redirected(path):
    return is_redirect(entry_info(path))


def under(path, parent):
    return path == parent or parent in path.parents


def check_record(scope, path):
    if scope == "agent-skills":
        valid = SKILLS[scope] in path.parents
    elif scope == "antigravity":
        valid = (path in (INSTRUCTIONS[scope], MANIFEST)
                 or (path.parent == RULES and re.fullmatch(r"agent-profile-[0-9]{3,}\.md", path.name)))
    else:
        valid = path == INSTRUCTIONS.get(scope)
        if scope == "claude":
            valid = (valid or SKILLS[scope] in path.parents or
                     any(under(path, root) for root in (Path(".claude/hooks"), Path(".claude/environments"))))
    if not valid or path.is_absolute() or path.drive or ".." in path.parts:
        raise ValueError(f"Invalid installed path in {STATE_NAME}: {path}")


def antigravity_rules(source, temporary):
    data = source.read_bytes()
    primary = INSTRUCTIONS["antigravity"]
    if len(data) <= RULE_LIMIT:
        return {primary: source}

    sections = []
    section = bytearray()
    fence = b""
    comment = False
    for line in data.splitlines(keepends=True):
        if not fence and not comment and line.startswith(b"## "):
            sections.append(section)
            section = bytearray()
        section.extend(line)
        marker = re.match(rb"^ {0,3}(`{3,}|~{3,})(.*)", line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = b""
        elif marker and not comment and (marker[1].startswith(b"~") or b"`" not in marker[2]):
            fence = marker[1]
        elif comment or re.match(rb"^ {0,3}<!--", line):
            comment = b"-->" not in line
    sections.append(section)

    chunks = [bytearray()]
    for section in sections:
        if len(chunks[-1]) + len(section) > RULE_LIMIT:
            if not chunks[-1] or len(section) + len(RULE_HEADER) > RULE_LIMIT:
                raise ValueError(f"Profile section exceeds Antigravity's {RULE_LIMIT}-byte limit: {source}")
            chunks.append(bytearray(RULE_HEADER))
        chunks[-1].extend(section)

    result = {}
    for number, content in enumerate(chunks, 1):
        rel = primary if number == 1 else RULES / f"agent-profile-{number:03}.md"
        part = temporary / rel.name
        part.write_bytes(content)
        part.chmod(stat.S_IMODE(source.stat().st_mode))
        result[rel] = part
    return result


def tracked_assets(repo, names):
    trees = ["skills"]
    if "claude" in names:
        trees.extend(("claude/hooks", "environments"))
    paths = subprocess.check_output(["git", "-C", repo, "ls-files", "-z", "--", *trees])
    assets = []
    for name in paths.split(b"\0"):
        if not name:
            continue
        rel = Path(os.fsdecode(name))
        source = repo / rel
        if source.resolve() != source:
            raise ValueError(f"Unexpected redirect in install source: {source}")
        info = entry_info(source)
        if info is not None and stat.S_ISREG(info.st_mode):
            assets.append(rel)
    return assets


def desired_files(repo, profile, scope, assets, temporary):
    profile_file = repo / "profiles" / profile / "AGENTS.md"
    files = {}
    if scope == "antigravity":
        files = antigravity_rules(profile_file, temporary)
        files[MANIFEST] = repo / "antigravity/skills.json"
        return files
    if scope in INSTRUCTIONS:
        files[INSTRUCTIONS[scope]] = profile_file
    if scope not in SKILLS:
        return files
    sources = {Path("skills"): SKILLS[scope]}
    if scope == "claude":
        sources.update({Path("claude/hooks"): Path(".claude/hooks"),
                        Path("environments"): Path(".claude/environments")})
    for source, root in sources.items():
        for asset in assets:
            if source not in asset.parents:
                continue
            relative = asset.relative_to(source)
            if source == Path("skills") and len(relative.parts) < 2:
                continue
            for directory in reversed(relative.parents):
                if directory.parts or source != Path("skills"):
                    files[root / directory] = repo / source / directory
            files[root / relative] = repo / asset
    return files


def installed_paths(db, scope):
    result = {}
    for name, kind in db.execute("SELECT path, kind FROM files WHERE scope = ?", (scope,)):
        path = Path(name)
        check_record(scope, path)
        if kind not in ("file", "dir"):
            raise ValueError(f"Invalid kind for {path} in {STATE_NAME}: {kind}")
        result[path] = kind
    return result


def open_database(path, preview):
    if redirected(path):
        raise ValueError(f"Cannot use redirected installer database: {path}")
    if preview:
        db = sqlite3.connect(":memory:", isolation_level=None)
        if path.exists():
            src = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            try:
                src.backup(db)
            finally:
                src.close()
    else:
        if os.name == "posix":
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                mode = stat.S_IMODE(os.fstat(fd).st_mode)
                if mode & ~0o600:
                    os.fchmod(fd, mode & 0o600)
            finally:
                os.close(fd)
        db = sqlite3.connect(path, isolation_level=None, timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS files "
               "(scope TEXT, path TEXT PRIMARY KEY, kind TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS profiles "
               "(scope TEXT PRIMARY KEY, profile TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS staged "
               "(scope TEXT, path TEXT PRIMARY KEY, token TEXT, operation TEXT)")
    db.commit()
    return db


@dataclass(frozen=True)
class Entry:
    kind: str
    backing: Path | None = None
    metadata: os.stat_result | None = None
    target: Path | None = None

    @classmethod
    def read(cls, path):
        info = entry_info(path)
        if info is None:
            return None
        if stat.S_ISLNK(info.st_mode):
            kind = "link"
        elif os.name == "nt" and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT:
            kind = "junction"
        elif is_redirect(info):
            kind = "redirect"
        elif stat.S_ISDIR(info.st_mode):
            kind = "dir"
        elif stat.S_ISREG(info.st_mode):
            kind = "file"
        else:
            kind = "other"
        return cls(kind, path, info)


def directory_ignores_case(directory):
    for parent in (directory, *directory.parents):
        try:
            names = set(os.listdir(parent))
        except (FileNotFoundError, NotADirectoryError):
            continue
        for name in names:
            alternate = name.swapcase()
            if alternate != name:
                return alternate not in names and entry_info(parent / alternate) is not None
    return False


def same_path_spelling(path, candidate):
    if path == candidate:
        return True
    if str(path).casefold() != str(candidate).casefold():
        return False
    for left, right in zip((path, *path.parents), (candidate, *candidate.parents)):
        if left.name == right.name:
            continue
        left_info = entry_info(left)
        right_info = entry_info(right)
        if left_info is None and right_info is None:
            if not directory_ignores_case(left.parent):
                return False
        elif not (left_info and right_info and os.path.samestat(left_info, right_info)):
            return False
        elif not stat.S_ISDIR(left_info.st_mode) and left_info.st_nlink > 1:
            names = os.listdir(left.parent)
            if left.name in names and right.name in names:
                return False
    return True


class DestinationView:
    def __init__(self, home):
        self.home = home
        self.changes = {}
        self.spellings = {}
        self.unlinked = Counter()

    def changed_path(self, path):
        if path in self.changes:
            return path
        for candidate in self.spellings.get(str(path).casefold(), ()):
            if same_path_spelling(path, candidate):
                return candidate
        return None

    def record(self, path, entry):
        key = self.changed_path(path)
        if key is None:
            key = path
            self.spellings.setdefault(str(path).casefold(), []).append(path)
        self.changes[key] = entry

    def entry(self, path):
        if self.changes:
            for ancestor in (path, *path.parents):
                key = self.changed_path(ancestor)
                if key is not None:
                    entry = self.changes[key]
                    if ancestor == path:
                        return entry
                    if entry and entry.kind == "dir" and entry.backing:
                        return Entry.read(entry.backing / path.relative_to(ancestor))
                    return None
        return Entry.read(path)

    def children(self, path):
        directory = self.entry(path)
        if not directory or directory.kind != "dir":
            return
        if directory.backing:
            for child in directory.backing.iterdir():
                logical = path / child.name
                if self.changed_path(logical) is None:
                    yield logical
        for child, entry in self.changes.items():
            if entry is not None and same_path_spelling(child.parent, path):
                yield path / child.name

    def blocked(self, path):
        for parent in reversed(path.relative_to(self.home).parents):
            ancestor = self.home / parent
            entry = self.entry(ancestor)
            if entry and entry.kind != "dir":
                return ancestor
        return None

    def link_target(self, path):
        entry = self.entry(path)
        if not entry or entry.kind != "link":
            return None
        if self.changes:
            target, changed = self.resolve(path, set())
            if changed:
                return target
        return Path(os.path.realpath(path))

    def resolve(self, path, active):
        if os.name == "nt":
            name = path.as_posix()
            if name[:8].upper() == "//?/UNC/":
                path = Path("//" + name[8:])
            elif name.startswith("//?/") and name[5:7] == ":/":
                path = Path(name[4:])
        current = Path(os.path.realpath(path.anchor))
        changed = False
        for part in path.parts[1:]:
            if part == "..":
                current = current.parent
                continue
            current /= part
            try:
                changed |= self.changed_path(current) is not None
                entry = self.entry(current)
                if entry and entry.kind in ("link", "junction") and current not in active:
                    target = entry.target if entry.target is not None else entry.backing.readlink()
                    current, target_changed = self.resolve(current.parent / target, active | {current})
                    changed |= target_changed
                elif entry and entry.kind == "redirect":
                    current = Path(os.path.realpath(entry.backing))
            except OSError:
                continue
        return current, changed

    def matches(self, entry, source):
        info = entry.metadata
        if info:
            links = info.st_nlink - self.unlinked[info.st_dev, info.st_ino]
            if links != 1:
                return False
        mode = info.st_mode if info else entry.backing.stat().st_mode
        return ((os.name == "nt" or mode == source.stat().st_mode)
                and filecmp.cmp(source, entry.backing, shallow=False))

    def replace(self, path, entry):
        previous = self.entry(path)
        if previous and previous.kind == "file" and previous.metadata:
            info = previous.metadata
            if info.st_nlink > 1:
                self.unlinked[info.st_dev, info.st_ino] += 1
        if entry is not None:
            missing = []
            for parent in path.parents:
                if self.entry(parent) is not None:
                    break
                missing.append(parent)
            for parent in reversed(missing):
                self.record(parent, Entry("dir"))
        self.record(path, entry)


class Installation:
    def __init__(self, repo, home, db, dry_run):
        self.repo = repo
        self.home = home
        self.db = db
        self.dry_run = dry_run
        self.view = DestinationView(home)

    def legacy_sources(self, scope, uninstall=False):
        items = {}
        if scope in ("shared", "claude", "codex"):
            items[INSTRUCTIONS[scope]] = [self.repo / "AGENTS.md", self.repo / "CLAUDE.md"]
        if scope == "claude":
            items[Path(".claude/hooks")] = [self.repo / "claude/hooks", self.repo / "hooks"]
            items[Path(".claude/environments")] = [self.repo / "environments"]
        if scope in SKILLS:
            root = self.home / SKILLS[scope]
            if not self.view.blocked(root):
                for entry in self.view.children(root):
                    target = self.view.link_target(entry)
                    source = self.repo / "skills"
                    if target and under(target, source) and (
                        target == source / entry.name or uninstall or not target.exists()
                    ):
                        items[SKILLS[scope] / entry.name] = [target]
        return items

    def remove(self, path, directory=False, report=True):
        if report:
            print(f"  remove: {path}")
        if self.dry_run:
            self.view.replace(path, None)
        elif directory:
            path.rmdir()
        else:
            path.unlink()

    def drop_legacy_links(self, scope, uninstall):
        for rel, sources in self.legacy_sources(scope, uninstall).items():
            dest = self.home / rel
            if not self.view.blocked(dest) and self.view.link_target(dest) in sources:
                self.remove(dest)

    def remove_obsolete(self, scope, desired):
        previous = installed_paths(self.db, scope)
        for rel in sorted(previous, key=lambda p: (-len(p.parts), p)):
            kind = previous[rel]
            if rel in desired and kind == ("dir" if desired[rel].is_dir() else "file"):
                continue
            dest = self.home / rel
            info = None if self.view.blocked(dest) else self.view.entry(dest)
            if info and info.kind == kind:
                directory = kind == "dir"
                if not directory or not any(self.view.children(dest)):
                    if self.dry_run:
                        self.remove(dest, directory=directory)
                        self.db.execute("DELETE FROM files WHERE path = ?", (rel.as_posix(),))
                    else:
                        print(f"  remove: {dest}")
                        token, temporary = self.start_staged(scope, rel, "remove")
                        dest.replace(temporary)
                        self.finish_staged(scope, rel, token, "remove")
                    continue
            self.db.execute("DELETE FROM files WHERE path = ?", (rel.as_posix(),))

    def remember(self, scope, rel, kind):
        self.db.execute("INSERT OR REPLACE INTO files (scope, path, kind) VALUES (?, ?, ?)",
                        (scope, rel.as_posix(), kind))

    def start_staged(self, scope, rel, operation):
        token = uuid.uuid4().hex
        self.db.execute("INSERT INTO staged VALUES (?, ?, ?, ?)",
                        (scope, rel.as_posix(), token, operation))
        return token, (self.home / rel).parent / f".agent-install-{token}"

    def restore_directory(self, temporary, dest):
        if self.view.entry(dest):
            raise ValueError(f"Cannot restore nonempty {temporary}: {dest} is occupied")
        print(f"  restore local files: {temporary} -> {dest}")
        if self.dry_run:
            self.view.replace(dest, self.view.entry(temporary))
            self.view.replace(temporary, None)
        else:
            temporary.rename(dest)

    def finish_staged(self, scope, rel, token, operation):
        check_record(scope, rel)
        if uuid.UUID(hex=token).hex != token or operation not in ("copy", "remove"):
            raise ValueError(f"Invalid staged copy in {STATE_NAME}: {rel}")
        dest = self.home / rel
        temporary = dest.parent / f".agent-install-{token}"
        staged = None if self.view.blocked(dest) else self.view.entry(temporary)
        if staged:
            if operation == "remove":
                # The old entry is at the temporary name. Any replacement at
                # the installed name belongs to whoever created it.
                self.db.execute("DELETE FROM files WHERE path = ?", (rel.as_posix(),))
            else:
                published = self.view.entry(dest)
                if (staged.kind == "file" and published and published.metadata
                        and os.path.samestat(staged.metadata, published.metadata)):
                    self.remember(scope, rel, "file")
            if operation == "remove" and staged.kind == "dir":
                if self.dry_run and any(self.view.children(temporary)):
                    self.restore_directory(temporary, dest)
                else:
                    try:
                        self.remove(temporary, directory=True, report=False)
                    except OSError as error:
                        if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                            raise
                        self.restore_directory(temporary, dest)
            elif staged.kind in ("link", "file"):
                self.remove(temporary, report=False)
        self.db.execute("DELETE FROM staged WHERE path = ?", (rel.as_posix(),))

    def publish(self, scope, rel, source, owned):
        dest = self.home / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        token, temporary = self.start_staged(scope, rel, "copy")
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as output, source.open("rb") as original:
            shutil.copyfileobj(original, output)
            if os.name != "nt":
                os.fchmod(output.fileno(), stat.S_IMODE(os.fstat(original.fileno()).st_mode))
        if owned:
            temporary.replace(dest)
        else:
            # Until ownership is recorded, the two names let a retry distinguish
            # the published copy from a file another program created there.
            try:
                os.link(temporary, dest)
            except FileExistsError:
                print(f"  skip (existing path): {dest}")
        self.finish_staged(scope, rel, token, "copy")

    def copy(self, scope, desired, profile):
        owned = installed_paths(self.db, scope)
        for rel, source in desired.items():
            dest = self.home / rel
            blocker = self.view.blocked(dest)
            if blocker:
                print(f"  skip (blocked by {blocker}): {dest}")
                continue
            info = self.view.entry(dest)
            if source.is_dir():
                if info and info.kind != "dir":
                    print(f"  skip (existing path): {dest}")
                elif info is None:
                    print(f"  mkdir: {dest}")
                    if self.dry_run:
                        self.view.replace(dest, Entry("dir"))
                        self.remember(scope, rel, "dir")
                    else:
                        try:
                            dest.mkdir(parents=True)
                        except FileExistsError:
                            print(f"  skip (existing path): {dest}")
                        else:
                            self.remember(scope, rel, "dir")
                continue
            if info and (rel not in owned or info.kind != "file"):
                print(f"  skip (existing path): {dest}")
                continue
            if info and self.view.matches(info, source):
                print(f"  up to date: {dest}")
                continue
            label = source
            if scope == "antigravity" and rel != MANIFEST:
                label = self.repo / "profiles" / profile / "AGENTS.md"
            print(f"  copy: {label} -> {dest}")
            if self.dry_run:
                self.view.replace(dest, Entry("file", source))
                self.remember(scope, rel, "file")
            else:
                self.publish(scope, rel, source, rel in owned)

    def settings(self, name, uninstall):
        rel = SETTINGS[name]
        dest = self.home / rel
        source = self.repo / name / rel.name
        if self.view.blocked(dest):
            print(f"  skip (blocked settings path): {dest}")
            return
        target = self.view.link_target(dest)
        if uninstall:
            if target in {source, self.repo / rel.name}:
                self.remove(dest)
        elif target == source:
            print(f"  already linked: {dest}")
        elif not target and self.view.entry(dest):
            print(f"  skip (existing path): {dest}")
        else:
            print(f"  link: {dest} -> {source}")
            if self.dry_run:
                self.view.replace(dest, Entry("link", target=source))
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if target:
                    dest.unlink()
                dest.symlink_to(source)

    def legacy_install(self, name):
        sources = self.legacy_sources(name)
        if name in SETTINGS:
            settings = SETTINGS[name]
            sources[settings] = [self.repo / name / settings.name, self.repo / settings.name]
        if name == "codex":
            sources.update(self.legacy_sources("agent-skills"))
        for rel, targets in sources.items():
            dest = self.home / rel
            if not self.view.blocked(dest) and self.view.link_target(dest) in targets:
                return True
        return False

    def detect(self):
        recorded = {name for name, in self.db.execute("SELECT scope FROM profiles")}
        agy = "antigravity" in recorded or (self.home / ".gemini/antigravity-cli").is_dir()
        names = []
        if (self.home / ".claude").is_dir() or "claude" in recorded:
            names.append("claude")
        if ("codex" in recorded or (self.home / ".codex").is_dir()
                or ((self.home / ".agents").is_dir() and (not agy or self.legacy_install("codex")))):
            names.append("codex")
        if agy:
            names.append("antigravity")
        return names

    def check_selection(self, names, args):
        peers = set()
        conflict = False
        for name in HARNESSES:
            if name in names:
                continue
            row = self.db.execute("SELECT profile FROM profiles WHERE scope = ?", (name,)).fetchone()
            if row:
                profile = row[0]
                if profile is not None and profile not in PROFILES:
                    raise ValueError(f"Invalid installed profile in {STATE_NAME}: {profile}")
            elif self.legacy_install(name):
                profile = "pony"
            else:
                continue
            if not args.uninstall and profile != args.profile:
                conflict = True
            peers.add(name)
        if conflict:
            flags = " ".join(f"--{name}" for name in HARNESSES if name in names or name in peers)
            raise ValueError(f"To switch or recover profiles, select the installed harnesses with {flags}.")
        return peers

    def run(self, names, args, temporary):
        peers = self.check_selection(names, args)
        batches = {name: [name] for name in names}
        consumers = [name for name in names if name in SHARED_SKILL_USERS]
        if args.uninstall:
            if consumers and not SHARED_SKILL_USERS.intersection(peers):
                batches[consumers[-1]].append("agent-skills")
            if not peers:
                batches[names[-1]].append("shared")
        else:
            if consumers:
                batches[consumers[0]].insert(0, "agent-skills")
            batches[names[0]].insert(0, "shared")
        preferences = None
        if "antigravity" in names:
            preferences = antigravity_settings.Preferences(self, args.uninstall)
        assets = [] if args.uninstall else tracked_assets(self.repo, names)
        layouts = {}
        for scope in (scope for batch in batches.values() for scope in batch):
            desired = {} if args.uninstall else desired_files(self.repo, args.profile, scope, assets, temporary)
            if not args.uninstall and scope in INSTRUCTIONS and not desired[INSTRUCTIONS[scope]].is_file():
                raise ValueError(f"Missing instruction file: {desired[INSTRUCTIONS[scope]]}")
            if not args.uninstall and scope == "antigravity" and not desired[MANIFEST].is_file():
                raise ValueError(f"Missing manifest: {desired[MANIFEST]}")
            if not args.uninstall and scope in SETTINGS:
                settings = self.repo / scope / SETTINGS[scope].name
                if not settings.is_file():
                    raise ValueError(f"Missing settings file: {settings}")
            layouts[scope] = desired
        with self.db:
            self.db.execute("BEGIN")
            if "codex" in peers and "agent-skills" in layouts:
                self.db.execute("INSERT OR IGNORE INTO profiles VALUES ('codex', 'pony')")
            for table in ("files", "staged"):
                self.db.execute(f"UPDATE {table} SET scope = 'agent-skills' "
                                "WHERE scope = 'codex' AND path GLOB '.agents/skills/*'")
        if not args.uninstall:
            # A crash can leave the instruction copies on different
            # profiles. A targeted retry must include any unfinished peer.
            with self.db:
                self.db.execute("BEGIN")
                self.db.executemany(
                    "INSERT INTO profiles VALUES (?, NULL) "
                    "ON CONFLICT(scope) DO UPDATE SET profile = NULL WHERE profile IS NOT ?",
                    [(name, args.profile) for name in names],
                )
        for name, scopes in batches.items():
            for scope in scopes:
                self.apply_scope(scope, layouts[scope], args, preferences)
            self.record_profile(name, args, preferences)

    def apply_scope(self, scope, desired, args, preferences):
        staged = self.db.execute(
            "SELECT path, token, operation FROM staged WHERE scope = ?", (scope,)
        ).fetchall()
        for path, token, operation in staged:
            self.finish_staged(scope, Path(path), token, operation)
        print(f"{scope}:")
        self.drop_legacy_links(scope, args.uninstall)
        self.remove_obsolete(scope, desired)
        if not args.uninstall:
            self.copy(scope, desired, args.profile)
        if scope == "antigravity":
            preferences.apply()
        if scope in SETTINGS:
            self.settings(scope, args.uninstall)

    def record_profile(self, scope, args, preferences):
        linked = False
        if scope in SETTINGS:
            settings = self.home / SETTINGS[scope]
            linked = not self.view.blocked(settings) and self.view.link_target(settings) == (
                self.repo / scope / settings.name
            )
        owns_skills = scope in SHARED_SKILL_USERS and installed_paths(self.db, "agent-skills")
        owns_preferences = scope == "antigravity" and preferences.load("owned")
        if args.uninstall or not (linked or owns_skills or owns_preferences or installed_paths(self.db, scope)):
            self.db.execute("DELETE FROM profiles WHERE scope = ?", (scope,))
        else:
            self.db.execute("INSERT OR REPLACE INTO profiles VALUES (?, ?)", (scope, args.profile))


def main():
    args = arguments()
    home = Path.home().resolve()
    repo = Path(__file__).resolve().parent
    names = [name for name in HARNESSES if getattr(args, name)]
    path = home / STATE_NAME
    if not names or not path.exists():
        preview = open_database(path, preview=True)
        try:
            current = Installation(repo, home, preview, True)
            names = names or current.detect()
            if not names:
                print("No supported harness detected. Pass --claude, --codex or --antigravity.")
                return
            current.check_selection(names, args)
        finally:
            preview.close()
    if args.dry_run:
        print("DRY RUN (no changes will be made)")
    db = open_database(path, args.dry_run)
    try:
        with tempfile.TemporaryDirectory() as temporary:
            Installation(repo, home, db, args.dry_run).run(names, args, Path(temporary))
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
