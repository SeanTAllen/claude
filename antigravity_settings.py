"""Merge the personal Antigravity CLI preferences into its local settings file."""

import errno
import json
import os
import uuid
from pathlib import Path


DESTINATION = Path(".gemini/antigravity-cli/settings.json")
ABSENT = object()


class JSONLiteral(str):
    """Keep serialized JSON tokens distinct from JSON string values."""


def encode(value):
    parts = []
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, JSONLiteral):
            parts.append(str(item))
        elif isinstance(item, dict):
            parts.append("{")
            pending.append(JSONLiteral("}"))
            for index, key in reversed(list(enumerate(sorted(item)))):
                pending.append(item[key])
                prefix = ", " if index else ""
                pending.append(JSONLiteral(prefix + json.dumps(key) + ": "))
        elif isinstance(item, list):
            parts.append("[")
            pending.append(JSONLiteral("]"))
            for index in reversed(range(len(item))):
                pending.append(item[index])
                if index:
                    pending.append(JSONLiteral(", "))
        else:
            parts.append(json.dumps(item, allow_nan=False))
    return "".join(parts)


def file_id(stat):
    return f"{stat.st_dev}:{stat.st_ino}"


def file_version(stat):
    return f"{file_id(stat)}:{stat.st_mtime_ns}"


def invalid_constant(token):
    raise ValueError(f"invalid JSON number {token}")


def read_object(raw, path):
    def unique(pairs):
        result = dict(pairs)
        if len(pairs) != len(result):
            raise ValueError("duplicate JSON key")
        return result

    try:
        result = json.loads(raw, object_pairs_hook=unique, parse_int=JSONLiteral, parse_float=JSONLiteral, parse_constant=invalid_constant)
        if not isinstance(result, dict):
            raise ValueError("expected a JSON object")
    except (ValueError, UnicodeError, RecursionError) as error:
        raise ValueError(f"Invalid settings in {path}: {error}") from error
    return {key: encode(value) for key, value in result.items()}


def put(values, key, value):
    if value is ABSENT:
        values.pop(key, None)
    else:
        values[key] = value


def reconcile(current, desired, ownership):
    original = ownership["original"].copy()
    applied = ownership["applied"]
    result = current.copy()
    for key in applied.keys() | desired.keys():
        local = current.get(key, ABSENT)
        if key in desired:
            if key not in applied or local != applied[key]:
                put(original, key, local)
            result[key] = desired[key]
        else:
            if local == applied[key]:
                put(result, key, original.get(key, ABSENT))
            original.pop(key, None)
    return result, {"original": original, "applied": desired, "created": ownership["created"]}


class SettingsPublication:
    def start_stage(self):
        token = uuid.uuid4().hex
        stage = self.path.with_name(f".agent-install-{token}")
        if self.installation.view.entry(stage):
            raise FileExistsError(stage)
        self.save("pending", {"token": token, "operation": "cleanup"})
        return token, stage

    def open_stage(self, stage):
        try:
            return os.open(stage, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            self.save("pending", None)
            raise

    def recover(self):
        pending = self.load("pending")
        if not pending:
            return
        token = pending["token"]
        if uuid.UUID(hex=token).hex != token:
            raise ValueError(f"Invalid staged settings path for {self.path}")
        stage = self.path.with_name(f".agent-install-{token}")
        view = self.installation.view
        staged = view.entry(stage)
        operation = pending["operation"]
        if operation != "cleanup":
            if operation == "remove":
                published = staged is not None
            elif operation == "replace":
                published = staged is None
            elif operation == "create":
                dest = view.entry(self.path)
                published = (staged and dest and staged.metadata and dest.metadata
                             and os.path.samestat(staged.metadata, dest.metadata))
            else:
                raise ValueError(f"Invalid staged preferences operation: {operation}")
            with self.db:
                self.db.execute("BEGIN")
                if published:
                    self.save("owned", pending["next"])
                self.save("pending", {"token": token, "operation": "cleanup"})
        if staged:
            if staged.kind != "file":
                raise ValueError(f"Unexpected staged settings entry: {stage}")
            self.installation.remove(stage, report=False)
        self.save("pending", None)

    def publish_bytes(self, operation, data, next_state, created):
        token, stage = self.start_stage()
        try:
            if operation != "remove":
                fd = self.open_stage(stage)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                if next_state and (created or operation == "create"):
                    stat = stage.stat()
                    next_state["created"] = file_version(stat)
            if self.read() != (self.raw, self.identity):
                raise ValueError(f"Settings changed during installation. Retry: {self.path}")
            self.save("pending", {"token": token, "operation": operation, "next": next_state})
            if operation == "create":
                os.link(stage, self.path)
            elif operation == "replace":
                os.replace(stage, self.path)
            else:
                os.replace(self.path, stage)
        finally:
            self.recover()


class Preferences(SettingsPublication):
    def __init__(self, installation, uninstall):
        self.installation = installation
        self.path = installation.home / DESTINATION
        self.db = installation.db
        self.preview = installation.dry_run
        self.db.execute("CREATE TABLE IF NOT EXISTS antigravity_preferences "
                        "(name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        self.desired = {}
        if not uninstall:
            source = installation.repo / "antigravity/settings.json"
            self.desired = read_object(source.read_bytes(), source)

        self.active = bool(self.desired or self.load("owned") or self.load("pending") or self.load("directory"))
        if not self.active:
            return
        self.blocked = self.blocker()
        if self.blocked:
            if self.load("owned") or self.load("pending") or self.load("directory"):
                raise ValueError(f"Cannot update managed preferences through {self.blocked}: {self.path}")
            return
        self.recover()
        self.raw, self.identity = self.read()
        self.current = {} if self.raw is None else read_object(self.raw, self.path)

    def blocker(self):
        view = self.installation.view
        blocker = view.blocked(self.path)
        if blocker:
            return blocker
        entry = view.entry(self.path)
        if entry and entry.kind != "file":
            return self.path
        return None

    def read(self):
        if self.blocker():
            raise ValueError(f"Blocked settings path: {self.path}")
        try:
            with self.path.open("rb") as stream:
                stat = os.fstat(stream.fileno())
                return stream.read(), file_version(stat)
        except FileNotFoundError:
            return None, None

    def load(self, name):
        row = self.db.execute("SELECT value FROM antigravity_preferences WHERE name=?", (name,)).fetchone()
        return json.loads(row[0]) if row else None

    def save(self, name, value):
        if value is None:
            self.db.execute("DELETE FROM antigravity_preferences WHERE name=?", (name,))
        else:
            self.db.execute("INSERT OR REPLACE INTO antigravity_preferences VALUES (?, ?)",
                            (name, json.dumps(value)))

    def prepare_directory(self):
        marker = self.path.parent
        recorded = self.load("directory")
        view = self.installation.view
        entry = view.entry(marker)
        if recorded:
            receipt = view.entry(marker / self.receipt_name(recorded))
            if not entry or not entry.metadata or file_id(entry.metadata) != recorded["id"]:
                self.save("directory", None)
            elif recorded.get("retiring"):
                self.finish_directory_removal(recorded)
                entry = view.entry(marker)
            elif not receipt or receipt.kind != "file" or receipt.metadata.st_size:
                self.save("directory", None)
        if self.desired and not entry:
            print(f"  mkdir: {marker}")
            if not self.preview:
                marker.parent.mkdir(parents=True, exist_ok=True)
                try:
                    marker.mkdir(mode=0o700)
                except FileExistsError:
                    if self.blocker():
                        raise
                else:
                    record = {"token": uuid.uuid4().hex, "id": file_id(marker.stat())}
                    self.save("directory", record)
                    (marker / self.receipt_name(record)).touch(mode=0o600, exist_ok=False)

    @staticmethod
    def receipt_name(record):
        return ".agent-config-" + uuid.UUID(hex=record["token"]).hex

    def retire_directory(self):
        record = self.load("directory")
        if self.desired or not record:
            return
        record["retiring"] = True
        self.save("directory", record)
        self.finish_directory_removal(record)

    def finish_directory_removal(self, record):
        marker = self.path.parent
        receipt = marker / self.receipt_name(record)
        if self.installation.view.entry(receipt):
            self.installation.remove(receipt, report=False)
        if not any(self.installation.view.children(marker)):
            try:
                self.installation.remove(marker, directory=True)
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    raise
        self.save("directory", None)

    def apply(self):
        if not self.active:
            return
        if self.blocked:
            print(f"  skip (blocked settings path): {self.path}")
            return
        self.prepare_directory()
        owned = self.load("owned") or {"original": {}, "applied": {}, "created": None}
        result, next_state = reconcile(self.current, self.desired, owned)
        created = self.identity is not None and self.identity == owned["created"]
        changed = result != self.current
        remove = created and changed and not result
        operation = "remove" if remove else "replace" if self.raw is not None else "create"
        if not created:
            next_state["created"] = None
        if not self.desired:
            next_state = None
        if self.read() != (self.raw, self.identity):
            raise ValueError(f"Settings changed during installation. Retry: {self.path}")
        if not changed:
            self.save("owned", next_state)
            self.retire_directory()
            return
        print(f"  {operation} managed preferences: {self.path}")
        if self.preview:
            if remove:
                self.installation.view.replace(self.path, None)
            self.save("owned", next_state)
        else:
            self.publish(operation, result, next_state, created)
        self.retire_directory()

    def publish(self, operation, result, next_state, created):
        fields = (json.dumps(key) + ": " + value for key, value in result.items())
        data = "{\n  " + ",\n  ".join(fields) + "\n}\n" if result else "{}\n"
        self.publish_bytes(operation, data.encode("utf-8"), next_state, created)
