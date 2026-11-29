#!/usr/bin/env python3
"""Install personal agent instructions, skills and settings for Claude and Codex."""

import argparse
import errno
import filecmp
import os
import shutil
import sqlite3
import stat
import subprocess
import sys
import uuid
from collections import Counter
from pathlib import Path

PROFILES = ("pony", "antithesis")
INSTRUCTIONS = {
    "shared": Path(".agents/AGENTS.md"),
    "claude": Path(".claude/CLAUDE.md"),
    "codex": Path(".codex/AGENTS.md"),
}
SETTINGS = {
    "claude": Path(".claude/settings.json"),
    "codex": Path(".codex/config.toml"),
}
SKILLS = {"claude": Path(".claude/skills"), "codex": Path(".agents/skills")}
STATE_NAME = ".agent-config-install.sqlite3"


def arguments():
    parser = argparse.ArgumentParser(
        description=__doc__, allow_abbrev=False,
        epilog="Without --claude or --codex, select Claude if ~/.claude is a directory "
               "and Codex if either ~/.codex or ~/.agents is a directory.",
    )
    parser.add_argument("--profile", choices=PROFILES,
                        help="instruction profile (required for installation)")
    for name in SETTINGS:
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


def link_target(path):
    if path.is_symlink():
        return Path(os.path.realpath(path))
    return None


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


def roots(scope):
    if scope == "shared":
        return [INSTRUCTIONS[scope]]
    result = [INSTRUCTIONS[scope], SKILLS[scope]]
    if scope == "claude":
        result.extend((Path(".claude/hooks"), Path(".claude/environments")))
    return result


def check_record(scope, path):
    if (scope not in INSTRUCTIONS or path.is_absolute() or path.drive
            or ".." in path.parts or not any(under(path, root) for root in roots(scope))
            or path in SKILLS.values()):
        raise ValueError(f"Invalid installed path in {STATE_NAME}: {path}")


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


def desired_files(repo, profile, scope, assets):
    files = {INSTRUCTIONS[scope]: repo / "profiles" / profile / "AGENTS.md"}
    if scope == "shared":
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
        db = sqlite3.connect(path, isolation_level=None, timeout=30)
    db.execute("CREATE TABLE IF NOT EXISTS files "
               "(scope TEXT, path TEXT PRIMARY KEY, kind TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS profiles "
               "(scope TEXT PRIMARY KEY, profile TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS staged "
               "(scope TEXT, path TEXT PRIMARY KEY, token TEXT, operation TEXT)")
    db.commit()
    return db


class Installation:
    def __init__(self, repo, home, db, dry_run):
        self.repo = repo
        self.home = home
        self.db = db
        self.dry_run = dry_run
        self.removed = set()
        self.created_dirs = set()
        self.restored = {}
        self.unlinked = Counter()

    def physical_path(self, path):
        if self.restored:
            for ancestor in (path, *path.parents):
                if ancestor in self.restored:
                    return self.restored[ancestor] / path.relative_to(ancestor)
        return path

    def info(self, path):
        if self.removed and (path in self.removed or any(p in self.removed for p in path.parents)):
            return None
        return entry_info(self.physical_path(path))

    def exists(self, path):
        return self.info(path) is not None

    def nonempty(self, path):
        if any(child.parent == path for child in self.restored):
            return True
        return any(self.exists(path / child.name) for child in self.physical_path(path).iterdir())

    def note_unlink(self, info):
        if info and stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            self.unlinked[info.st_dev, info.st_ino] += 1

    def blocked(self, path):
        for parent in reversed(path.relative_to(self.home).parents):
            ancestor = self.home / parent
            if ancestor in self.created_dirs:
                continue
            info = self.info(ancestor)
            if info and (is_redirect(info) or not stat.S_ISDIR(info.st_mode)):
                return ancestor
        return None

    def legacy_sources(self, scope, uninstall=False):
        items = {INSTRUCTIONS[scope]: [self.repo / "AGENTS.md", self.repo / "CLAUDE.md"]}
        if scope == "claude":
            items[Path(".claude/hooks")] = [self.repo / "claude/hooks", self.repo / "hooks"]
            items[Path(".claude/environments")] = [self.repo / "environments"]
        if scope in SKILLS:
            root = self.home / SKILLS[scope]
            if not self.blocked(root) and not redirected(root) and root.is_dir():
                for entry in root.iterdir():
                    target = link_target(entry)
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
            self.note_unlink(self.info(path))
            self.removed.add(path)
        elif directory:
            path.rmdir()
        else:
            path.unlink()

    def drop_legacy_links(self, scope, uninstall):
        for rel, sources in self.legacy_sources(scope, uninstall).items():
            dest = self.home / rel
            if not self.blocked(dest) and link_target(dest) in sources:
                self.remove(dest)

    def remove_obsolete(self, scope, desired):
        previous = installed_paths(self.db, scope)
        for rel in sorted(previous, key=lambda p: (-len(p.parts), p)):
            kind = previous[rel]
            if rel in desired and kind == ("dir" if desired[rel].is_dir() else "file"):
                continue
            dest = self.home / rel
            info = None if self.blocked(dest) else self.info(dest)
            if info and not is_redirect(info):
                file = kind == "file" and stat.S_ISREG(info.st_mode)
                directory = kind == "dir" and stat.S_ISDIR(info.st_mode)
                if file or (directory and not self.nonempty(dest)):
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
        if self.exists(dest):
            raise ValueError(f"Cannot restore nonempty {temporary}: {dest} is occupied")
        print(f"  restore local files: {temporary} -> {dest}")
        if self.dry_run:
            self.restored[dest] = temporary
            self.removed.add(temporary)
        else:
            temporary.rename(dest)

    def finish_staged(self, scope, rel, token, operation):
        check_record(scope, rel)
        if uuid.UUID(hex=token).hex != token or operation not in ("copy", "remove"):
            raise ValueError(f"Invalid staged copy in {STATE_NAME}: {rel}")
        dest = self.home / rel
        temporary = dest.parent / f".agent-install-{token}"
        staged = None if self.blocked(dest) else self.info(temporary)
        if staged:
            if operation == "remove":
                # The old entry is at the temporary name. Any replacement at
                # the installed name belongs to whoever created it.
                self.db.execute("DELETE FROM files WHERE path = ?", (rel.as_posix(),))
            else:
                published = self.info(dest)
                if (stat.S_ISREG(staged.st_mode) and published and not is_redirect(published)
                        and os.path.samestat(staged, published)):
                    self.remember(scope, rel, "file")
            if operation == "remove" and stat.S_ISDIR(staged.st_mode) and not is_redirect(staged):
                if self.dry_run and self.nonempty(temporary):
                    self.restore_directory(temporary, dest)
                else:
                    try:
                        self.remove(temporary, directory=True, report=False)
                    except OSError as error:
                        if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                            raise
                        self.restore_directory(temporary, dest)
            elif stat.S_ISLNK(staged.st_mode) or stat.S_ISREG(staged.st_mode):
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

    def copy(self, scope, desired):
        owned = installed_paths(self.db, scope)
        for rel, source in desired.items():
            dest = self.home / rel
            blocker = self.blocked(dest)
            if blocker:
                print(f"  skip (blocked by {blocker}): {dest}")
                continue
            info = self.info(dest)
            if source.is_dir():
                if info and (is_redirect(info) or not stat.S_ISDIR(info.st_mode)):
                    print(f"  skip (existing path): {dest}")
                elif info is None:
                    print(f"  mkdir: {dest}")
                    if self.dry_run:
                        self.created_dirs.add(dest)
                    else:
                        try:
                            dest.mkdir(parents=True)
                        except FileExistsError:
                            print(f"  skip (existing path): {dest}")
                        else:
                            self.remember(scope, rel, "dir")
                continue
            if info and (rel not in owned or is_redirect(info) or not stat.S_ISREG(info.st_mode)):
                print(f"  skip (existing path): {dest}")
                continue
            if info:
                same_mode = os.name == "nt" or info.st_mode == source.stat().st_mode
                links = info.st_nlink - self.unlinked[info.st_dev, info.st_ino]
                if same_mode and links == 1 and filecmp.cmp(source, self.physical_path(dest), shallow=False):
                    print(f"  up to date: {dest}")
                    continue
            print(f"  copy: {source} -> {dest}")
            if self.dry_run:
                self.note_unlink(info)
            else:
                self.publish(scope, rel, source, rel in owned)

    def settings(self, name, uninstall):
        rel = SETTINGS[name]
        dest = self.home / rel
        source = self.repo / name / rel.name
        if self.blocked(dest):
            print(f"  skip (blocked settings path): {dest}")
            return
        target = link_target(dest)
        if uninstall:
            if target in {source, self.repo / rel.name}:
                self.remove(dest)
        elif target == source:
            print(f"  already linked: {dest}")
        elif not target and self.exists(dest):
            print(f"  skip (existing path): {dest}")
        else:
            print(f"  link: {dest} -> {source}")
            if not self.dry_run:
                dest.parent.mkdir(parents=True, exist_ok=True)
                if target:
                    dest.unlink()
                dest.symlink_to(source)

    def legacy_install(self, name):
        sources = self.legacy_sources(name)
        settings = SETTINGS[name]
        sources[settings] = [self.repo / name / settings.name, self.repo / settings.name]
        for rel, targets in sources.items():
            dest = self.home / rel
            if not self.blocked(dest) and link_target(dest) in targets:
                return True
        return False

    def check_selection(self, names, args):
        for name in SETTINGS:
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
                raise ValueError("To switch or recover profiles, select both installed harnesses "
                                 "with --claude --codex.")
            return True
        return False

    def run(self, names, args):
        has_peer = self.check_selection(names, args)
        scopes = list(names)
        if not args.uninstall:
            scopes.insert(0, "shared")
        elif not has_peer:
            scopes.append("shared")
        assets = [] if args.uninstall else tracked_assets(self.repo, names)
        layouts = {}
        for scope in scopes:
            desired = {} if args.uninstall else desired_files(self.repo, args.profile, scope, assets)
            if desired and not desired[INSTRUCTIONS[scope]].is_file():
                raise ValueError(f"Missing instruction file: {desired[INSTRUCTIONS[scope]]}")
            if desired and scope in SETTINGS:
                settings = self.repo / scope / SETTINGS[scope].name
                if not settings.is_file():
                    raise ValueError(f"Missing settings file: {settings}")
            layouts[scope] = desired
        if not args.uninstall:
            # A crash can leave the three instruction copies on different
            # profiles. A targeted retry must include any unfinished peer.
            with self.db:
                self.db.execute("BEGIN")
                self.db.executemany(
                    "INSERT INTO profiles VALUES (?, NULL) "
                    "ON CONFLICT(scope) DO UPDATE SET profile = NULL WHERE profile IS NOT ?",
                    [(name, args.profile) for name in names],
                )
        for scope, desired in layouts.items():
            staged = self.db.execute(
                "SELECT path, token, operation FROM staged WHERE scope = ?", (scope,)
            ).fetchall()
            for path, token, operation in staged:
                self.finish_staged(scope, Path(path), token, operation)
            print(f"{scope}:")
            self.drop_legacy_links(scope, args.uninstall)
            self.remove_obsolete(scope, desired)
            if not args.uninstall:
                self.copy(scope, desired)
            if scope in SETTINGS:
                self.settings(scope, args.uninstall)
                settings = self.home / SETTINGS[scope]
                linked = not self.blocked(settings) and link_target(settings) == (
                    self.repo / scope / settings.name
                )
                if args.uninstall or not (linked or installed_paths(self.db, scope)):
                    self.db.execute("DELETE FROM profiles WHERE scope = ?", (scope,))
                else:
                    self.db.execute("INSERT OR REPLACE INTO profiles VALUES (?, ?)",
                                    (scope, args.profile))


def main():
    args = arguments()
    home = Path.home().resolve()
    repo = Path(__file__).resolve().parent
    names = [name for name in SETTINGS if getattr(args, name)]
    if not names:
        names = [name for name in SETTINGS if (home / f".{name}").is_dir()
                 or (name == "codex" and (home / ".agents").is_dir())]
    if not names:
        print("No supported harness detected. Pass --claude and/or --codex to select one.")
        return
    if args.dry_run:
        print("DRY RUN (no changes will be made)")
    path = home / STATE_NAME
    # Rejecting a profile switch must leave a legacy-only install untouched.
    if not path.exists() and not args.dry_run:
        preview = open_database(path, preview=True)
        try:
            current = Installation(repo, home, preview, True)
            current.check_selection(names, args)
        finally:
            preview.close()
    db = open_database(path, args.dry_run)
    try:
        Installation(repo, home, db, args.dry_run).run(names, args)
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
