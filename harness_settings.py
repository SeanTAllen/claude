"""Install committed Claude and Codex settings as independent files."""

import hashlib
import json
import os
import subprocess
import uuid
from pathlib import Path

from antigravity_settings import SettingsPublication, file_version


def plain_path(path):
    if os.name == "nt":
        name = path.as_posix()
        if name[:8].upper() == "//?/UNC/":
            return Path("//" + name[8:])
        if name.startswith("//?/") and name[5:7] == ":/":
            return Path(name[4:])
    return path


class HarnessSettings(SettingsPublication):
    def __init__(self, installation, scope, rel, uninstall):
        self.installation = installation
        self.db = installation.db
        self.scope = scope
        self.path = installation.home / rel
        self.source = installation.repo / scope / rel.name
        self.uninstall = uninstall
        self.db.execute("CREATE TABLE IF NOT EXISTS harness_settings "
                        "(scope TEXT, name TEXT, value TEXT NOT NULL, PRIMARY KEY(scope, name))")
        self.blocked = self.blocker()
        if self.blocked:
            if self.load("owned") or self.load("pending"):
                raise ValueError(f"Cannot update managed settings through {self.blocked}: {self.path}")
            return
        self.recover()
        self.owned = self.load("owned")
        entry = installation.view.entry(self.path)
        self.legacy = entry is not None and entry.kind == "link"
        self.shared_inode = entry and entry.kind == "file" and entry.metadata.st_nlink > 1
        self.skip = uninstall and not (self.legacy or self.owned)
        if self.skip:
            return
        self.raw, self.identity = self.read()
        self.desired = None
        if not uninstall:
            relative = self.source.relative_to(installation.repo).as_posix()
            self.desired = subprocess.check_output(["git", "cat-file", "blob", f"HEAD:{relative}"],
                                                   cwd=installation.repo)

    def legacy_target(self):
        entry = self.installation.view.entry(self.path)
        if entry and entry.kind == "link":
            raw_target = self.path.parent / self.path.readlink()
            target = plain_path(Path(os.path.normpath(raw_target)))
            if target in (self.source, self.installation.repo / self.path.name):
                try:
                    if plain_path(raw_target.parent.resolve(strict=True)) / raw_target.name == target:
                        return target
                except (OSError, RuntimeError):
                    pass
        return None

    def blocker(self):
        view = self.installation.view
        parent = view.blocked(self.path)
        if parent:
            return parent
        entry = view.entry(self.path)
        if entry and entry.kind != "file":
            target = self.legacy_target()
            if target is None:
                return self.path
            parent_entry = view.entry(target.parent)
            if parent_entry and parent_entry.kind != "dir":
                return self.path
            target_entry = view.entry(target)
            if target_entry and target_entry.kind != "file":
                return self.path
        return None

    def read(self):
        if self.blocker():
            raise ValueError(f"Blocked settings path: {self.path}")
        target = self.legacy_target()
        identity = file_version(self.path.lstat()) if target else None
        try:
            with (target or self.path).open("rb") as stream:
                version = file_version(os.fstat(stream.fileno()))
                return stream.read(), (identity, version) if target else version
        except FileNotFoundError:
            return None, identity

    def load(self, name):
        row = self.db.execute("SELECT value FROM harness_settings WHERE scope=? AND name=?",
                              (self.scope, name)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, name, value):
        if value is None:
            self.db.execute("DELETE FROM harness_settings WHERE scope=? AND name=?", (self.scope, name))
        else:
            self.db.execute("INSERT OR REPLACE INTO harness_settings VALUES (?, ?, ?)",
                            (self.scope, name, json.dumps(value)))

    def backup_path(self, token):
        return self.path.with_name(f"{self.path.name}.pre-install-{uuid.UUID(hex=token).hex}")

    def backup(self):
        previous = self.load("backup")
        if previous:
            backup = self.backup_path(previous["token"])
            entry = self.installation.view.entry(backup)
            if (entry and entry.kind == "file" and file_version(entry.metadata) == previous["version"]
                    and backup.read_bytes() == self.raw):
                print(f"  previous settings already saved: {backup}")
                return
        if self.installation.dry_run:
            print(f"  back up settings before installing: {self.path}")
            return
        token, stage = self.start_stage()
        backup = self.backup_path(token)
        try:
            fd = self.open_stage(stage)
            with os.fdopen(fd, "wb") as stream:
                stream.write(self.raw)
                stream.flush()
                os.fsync(stream.fileno())
            self.save("backup", {"token": token, "version": file_version(stage.stat())})
            os.link(stage, backup)
        finally:
            self.recover()
        print(f"  saved previous settings: {backup}")

    def apply(self):
        if self.blocked or self.skip:
            print(f"  skip (existing settings path): {self.path}")
            return
        if self.read() != (self.raw, self.identity):
            raise ValueError(f"Settings changed during installation. Retry: {self.path}")
        created = self.owned and self.identity and self.identity == self.owned["created"]
        if self.uninstall:
            if self.legacy:
                self.installation.remove(self.path)
            elif created and hashlib.sha256(self.raw).hexdigest() == self.owned.get("digest"):
                self.write("remove", None, None, False)
            self.save("owned", None)
            self.save("backup", None)
            return
        if (self.raw is not None and self.raw != self.desired
                and (not self.owned or "digest" not in self.owned)):
            self.backup()
        state = {"digest": hashlib.sha256(self.desired).hexdigest(), "created": self.identity if created else None}
        if self.legacy or self.shared_inode or self.raw != self.desired:
            operation = "replace" if self.identity is not None else "create"
            self.write(operation, self.desired, state, created or self.raw is None)
        else:
            self.save("owned", state)
        self.save("backup", None)

    def write(self, operation, data, state, created):
        print(f"  {operation} settings: {self.path}")
        if self.installation.dry_run:
            self.save("owned", state)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.publish_bytes(operation, data, state, created)
