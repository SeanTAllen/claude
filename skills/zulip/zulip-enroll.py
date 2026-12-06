#!/usr/bin/env python3
import argparse
import base64
import configparser
import contextlib
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


def write_private(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        scratch = Path(tmp.name)
        try:
            tmp.write(text.encode("utf-8"))
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            scratch.unlink()
            raise
    try:
        os.replace(scratch, path)
        if os.name != "nt":
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        scratch.unlink(missing_ok=True)


@contextlib.contextmanager
def locked(path):
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            while True:
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as exc:
                    if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise
                    time.sleep(0.1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def output(args, data=None, timeout=60):
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True, timeout=timeout).stdout


def dns_name(name):
    return isinstance(name, str) and len(name) <= 253 and all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in name.split("."))


def site_domain(site):
    parts = urlsplit(site)
    if not dns_name(parts.hostname) or site != "https://" + parts.hostname:
        raise ValueError("Expected an HTTPS organization hostname.")
    return parts.hostname


def validate_route(route):
    if not dns_name(route["host"]):
        raise ValueError("Invalid SSH hostname.")
    fields = route["host_key"].split()
    if len(fields) != 2 or fields[0] != "ssh-ed25519":
        raise ValueError("Invalid SSH host key.")
    blob = base64.b64decode(fields[1], validate=True)
    if len(blob) != 51 or not blob.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise ValueError("Invalid Ed25519 host key.")
    if not re.fullmatch(r"(?:wsl|[0-9a-f]{64})", route["environment"]):
        raise ValueError("Invalid environment identifier.")


def broker(prefix, route, request):
    pin = "pin-" + hashlib.sha256(route["host_key"].encode()).hexdigest()
    entry = f"pony-zulip-enrollment {route['host_key']}\n"
    if not (prefix / pin).is_file() or (prefix / pin).read_text() != entry:
        write_private(prefix / pin, entry)
    args = ["ssh", "-F", "none", "-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
            "-o", "IdentityAgent=none", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=8",
            "-o", "GlobalKnownHostsFile=none", "-o", "HostKeyAlias=pony-zulip-enrollment",
            "-o", "HostKeyAlgorithms=ssh-ed25519", "-o", f"UserKnownHostsFile=~/.config/pony-zulip/{pin}",
            "-o", "IdentityFile=~/.config/pony-zulip/enrollment-key", "zulip-enroll@" + route["host"]]
    return json.loads(output(args, json.dumps(request).encode()))


def public_key(prefix):
    key = prefix / "enrollment-key"
    if not key.exists():
        if key.with_suffix(".pub").exists() or (prefix / "endpoint.json").exists() or (prefix / "sessions").exists():
            raise ValueError("Missing private key for an existing environment. Restore enrollment-key.")
        with tempfile.TemporaryDirectory(dir=prefix) as tmp:
            generated = Path(tmp) / "key"
            output(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(generated)])
            os.replace(generated, key)
    public = output(["ssh-keygen", "-y", "-P", "", "-f", str(key)]).decode().split()
    if len(public) < 2 or public[0] != "ssh-ed25519":
        raise ValueError("Expected an Ed25519 enrollment key.")
    line = " ".join(public[:2]) + "\n"
    saved = key.with_suffix(".pub")
    if saved.exists() and saved.read_text().split()[:2] != public[:2]:
        raise ValueError("Public and private enrollment keys differ. Restore the original pair.")
    return line


def setup(prefix, destination):
    alias = destination[5:] if destination.startswith("sean@") else destination
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", alias):
        raise ValueError("Use an SSH host or alias, optionally prefixed with sean@.")
    with locked(prefix / "setup.lock"):
        path = prefix / "endpoint.json"
        previous = json.loads(path.read_bytes()) if path.exists() else None
        key = public_key(prefix)
        if previous is not None and previous["enrollment_key"] != key.strip():
            raise ValueError("The environment identity changed. Restore the original enrollment-key.")
        args = ["ssh", "-T", "-S", "none", "-o", "StrictHostKeyChecking=yes",
                "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=10",
                "-l", "sean", alias, "pony-zulip-register-environment"]
        route = json.loads(output(args, key.encode(), timeout=120))
        validate_route(route)
        check = broker(prefix, route, {"operation": "check"})
        if check["service"] != "zulip-enrollment" or check["environment"] != route["environment"]:
            raise ValueError("The restricted SSH connection reached a different enrollment identity.")
        site_domain(check["site"])
        route["site"] = check["site"]
        route["enrollment_key"] = key.strip()
        if previous is not None:
            if previous["site"] != route["site"]:
                raise ValueError("This environment is already configured for another organization.")
            if previous["environment"] != route["environment"]:
                raise ValueError("The environment identity changed. Restore the original enrollment-key.")
        write_private(prefix / "enrollment-key.pub", key)
        write_private(path, json.dumps(route) + "\n")
        print(f"Environment {route['environment']} is ready for {route['site']}.")


def enroll(prefix, name, session_id):
    endpoint = prefix / "endpoint.json"
    if not endpoint.exists():
        raise ValueError("Run setup sean@pony-services first.")
    route = json.loads(endpoint.read_bytes())
    validate_route(route)
    domain = site_domain(route["site"])
    if session_id:
        session = "explicit:" + session_id
    elif os.environ.get("CODEX_THREAD_ID"):
        session = "codex:" + os.environ["CODEX_THREAD_ID"]
    elif os.environ.get("CLAUDE_CODE_SESSION_ID"):
        session = "claude:" + os.environ["CLAUDE_CODE_SESSION_ID"]
    else:
        raise ValueError("Pass --session with an identifier you can reuse on resume.")
    state = prefix / "sessions" / hashlib.sha256(session.encode()).hexdigest()
    state.mkdir(parents=True, mode=0o700, exist_ok=True)
    with locked(state / "lock"):
        capfile = state / "capability"
        profile = state / "zuliprc"
        if not capfile.exists():
            if profile.exists():
                raise ValueError("Missing capability for this bot. Restore the original session capability.")
            write_private(capfile, secrets.token_hex(32))
        cap = capfile.read_text()
        if not re.fullmatch("[0-9a-f]{64}", cap):
            raise ValueError("Invalid saved capability. Restore the original session file.")
        target = {k: route[k] for k in ("environment", "site")}
        request = {"name": name, "capability": cap, "target": target}
        config = configparser.ConfigParser(interpolation=None)
        email_pattern = r"agent-[0-9a-f]{40}-bot@" + re.escape(domain)
        if profile.exists():
            try:
                with profile.open(encoding="utf-8") as saved:
                    config.read_file(saved)
                saved_site = config["api"]["site"]
                saved_email = config["api"]["email"]
            except (configparser.Error, KeyError, UnicodeError):
                raise ValueError("Invalid saved bot profile. Restore the original zuliprc.") from None
            if saved_site != route["site"] or not re.fullmatch(email_pattern, saved_email):
                raise ValueError("Invalid saved bot profile. Restore the original zuliprc.")
            request["expected_email"] = saved_email
        data = broker(prefix, route, request)
        if (data["site"] != route["site"] or not re.fullmatch(email_pattern, data["email"])
                or not re.fullmatch(r"[a-zA-Z0-9]{32}", data["key"])
                or data["email"] != request.get("expected_email", data["email"])):
            raise ValueError("Invalid bot profile.")
        config = configparser.ConfigParser(interpolation=None)
        config["api"] = {field: data[field] for field in ("site", "email", "key")}
        out = io.StringIO()
        config.write(out, space_around_delimiters=False)
        write_private(profile, out.getvalue())
        print(profile)


def packaged_client():
    suffix = ".exe" if os.name == "nt" else ""
    name = "zulip-enroll" + suffix
    entries = [Path(entry.strip('"') if os.name == "nt" else entry) for entry in os.get_exec_path()]
    directories = [path for path in entries if path.is_absolute()]
    if sys.platform == "darwin":
        directories.append(Path.home() / ".local/opt/zulip-mention-listener/bin")
    elif sys.platform.startswith("linux"):
        directories.append(Path.home() / ".local/share/zulip-mention-listener/current/bin")
    for directory in directories:
        executable = directory / name
        listener = directory / ("zulip-mention-listener" + suffix)
        if executable.is_file() and listener.is_file():
            return executable
    return None


def main(argv):
    executable = packaged_client()
    if executable is not None:
        if os.name == "nt":
            raise SystemExit(subprocess.run([str(executable), *argv]).returncode)
        os.execv(str(executable), [str(executable), *argv])

    parser = argparse.ArgumentParser(description="Set up an environment or enroll an agent session in Zulip.",
                                     usage='%(prog)s setup [sean@host] | [--session ID] "Display name"')
    parser.add_argument("name", help="bot display name, or setup")
    parser.add_argument("destination", nargs="?", help="existing SSH host or alias for setup")
    parser.add_argument("--session", help="stable identifier when running outside Codex or Claude Code")
    args = parser.parse_args(argv)
    os.umask(0o077)
    prefix = Path.home() / ".config/pony-zulip"
    prefix.mkdir(mode=0o700, parents=True, exist_ok=True)
    if args.name == "setup":
        if args.session is not None:
            parser.error("--session applies to bot enrollment only.")
        setup(prefix, args.destination or "sean@pony-services")
    elif args.destination:
        parser.error("Quote the bot display name as one argument.")
    else:
        enroll(prefix, args.name, args.session)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Enrollment failed: {exc}")
