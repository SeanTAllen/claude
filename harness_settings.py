"""Apply committed defaults to editable Claude and Codex settings."""

import json
import math
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from antigravity_settings import JSONLiteral, SettingsPublication, encode, file_version, invalid_constant

sys.path.insert(0, str(Path(__file__).resolve().parent / "vendor"))
import tomlkit

ABSENT = object()


def plain_path(path):
    if os.name == "nt":
        name = path.as_posix()
        if name[:8].upper() == "//?/UNC/":
            return Path("//" + name[8:])
        if name.startswith("//?/") and name[5:7] == ":/":
            return Path(name[4:])
    return path


def unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("duplicate key")
    return value


def parse(raw, scope, path):
    try:
        if scope == "codex":
            return tomlkit.parse(raw.decode("utf-8"))
        value = json.loads(raw, object_pairs_hook=unique_object, parse_int=JSONLiteral,
                           parse_float=JSONLiteral, parse_constant=invalid_constant)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError, tomlkit.exceptions.TOMLKitError):
        pass
    raise ValueError(f"Cannot merge invalid {scope} settings in {path}") from None


def same(left, right):
    pairs = [(left, right)]
    while pairs:
        left, right = pairs.pop()
        if isinstance(left, Mapping) and isinstance(right, Mapping):
            if left.keys() != right.keys():
                return False
            pairs.extend((left[k], right[k]) for k in left)
        elif isinstance(left, list) and isinstance(right, list):
            if len(left) != len(right):
                return False
            pairs.extend(zip(left, right))
        elif type(left) is not type(right):
            return False
        elif isinstance(left, float) and math.isnan(left) and math.isnan(right):
            continue
        elif left != right:
            return False
    return True


def merge(local, before, upstream):
    changed = False
    pending = [(local, key, before.get(key, ABSENT), upstream.get(key, ABSENT))
               for key in reversed(dict.fromkeys([*before, *upstream]))]
    cleanup = []
    while pending:
        parent, key, old, new = pending.pop()
        current = parent.get(key, ABSENT)
        if same(old, new) or same(current, new):
            continue
        if (isinstance(current, Mapping) and (old is ABSENT or isinstance(old, Mapping))
                and (new is ABSENT or isinstance(new, Mapping))):
            if new is ABSENT:
                cleanup.append((parent, key))
            old = {} if old is ABSENT else old
            new = {} if new is ABSENT else new
            pending.extend((current, child, old.get(child, ABSENT), new.get(child, ABSENT))
                           for child in reversed(dict.fromkeys([*old, *new])))
        elif same(current, old):
            if new is ABSENT:
                del parent[key]
            elif isinstance(parent, tomlkit.items.InlineTable) and isinstance(new, (Mapping, list)):
                parent[key] = new.unwrap()
            else:
                parent[key] = new
            changed = True
    for parent, key in reversed(cleanup):
        if not parent[key]:
            del parent[key]
            changed = True
    return changed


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
        self.skip = entry is not None and not (self.legacy or self.owned)
        if self.skip:
            return
        self.raw, self.identity = self.read()
        self.desired = None
        if not uninstall:
            relative = self.source.relative_to(installation.repo).as_posix()
            tree = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"],
                                  cwd=installation.repo, stdout=subprocess.DEVNULL, check=False)
            revision = "HEAD" if tree.returncode == 0 else ""
            self.desired = subprocess.check_output(["git", "show", f"{revision}:{relative}"],
                                                   cwd=installation.repo)
            self.upstream = parse(self.desired, scope, self.source)
        self.output = self.result()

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

    def result(self):
        if self.uninstall or self.raw is None:
            return self.desired
        if self.legacy or not self.owned:
            return self.raw
        before = self.owned["source"].encode("utf-8")
        if before == self.desired or self.raw == self.desired:
            return self.raw
        if self.raw == before:
            return self.desired
        local = parse(self.raw, self.scope, self.path)
        if not merge(local, parse(before, self.scope, self.source), self.upstream):
            return self.raw
        if self.scope == "codex":
            return tomlkit.dumps(local).encode("utf-8")
        fields = [json.dumps(key) + ": " + encode(value) for key, value in local.items()]
        return ("{\n  " + ",\n  ".join(fields) + "\n}\n" if fields else "{}\n").encode("utf-8")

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
            elif created and self.raw == self.owned["source"].encode("utf-8"):
                self.write("remove", None, None, False)
            self.save("owned", None)
            return
        state = {"source": self.desired.decode("utf-8"), "created": self.identity if created else None}
        if self.legacy or self.raw != self.output:
            operation = "replace" if self.identity is not None else "create"
            self.write(operation, self.output, state, created or self.raw is None)
        else:
            self.save("owned", state)

    def write(self, operation, data, state, created):
        print(f"  {operation} settings: {self.path}")
        if self.installation.dry_run:
            self.save("owned", state)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.publish_bytes(operation, data, state, created)
