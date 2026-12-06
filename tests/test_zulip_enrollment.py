import base64
import concurrent.futures
import configparser
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "skills/zulip/zulip-enroll.py"
spec = importlib.util.spec_from_file_location("zulip_enroll", SCRIPT)
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)
REAL_OUTPUT = client.output
SITE = "https://chat.example.invalid"


class Enrollment(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.prefix = Path(self.tmp.name) / "home with space" / ".config/pony-zulip"
        self.prefix.mkdir(parents=True, mode=0o700)
        self.capabilities = []
        self.identity = None
        self.fail_request = False
        self.fail_probe = False
        self.profile_site = SITE
        self.registrations = []
        self.host_key = "ssh-ed25519 " + base64.b64encode(
            b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))).decode()
        mock = patch.object(client, "output", side_effect=self.transport)
        mock.start()
        self.addCleanup(mock.stop)

    def test_packaged_client_takes_precedence_over_legacy_helper(self):
        root = Path(self.tmp.name)
        shim = root / "shim"
        packaged = root / "listener bin"
        name = "zulip-enroll.exe" if os.name == "nt" else "zulip-enroll"
        for directory in (shim, packaged):
            directory.mkdir()
            (directory / name).touch(mode=0o700)
        (packaged / name.replace("enroll", "mention-listener")).touch()
        args = ["--session", "one", "Agent Name"]
        with patch.dict(os.environ, PATH=os.pathsep.join(map(str, (shim, packaged)))):
            self.assertEqual(client.packaged_client(), packaged / name)
            operation = patch.object(subprocess, "run") if os.name == "nt" else patch.object(os, "execv")
            with operation as launch:
                launch.side_effect = OSError("native launch failed")
                with self.assertRaisesRegex(OSError, "native launch failed"):
                    client.main(args)
                selected = str(packaged / name)
                if os.name == "nt":
                    launch.assert_called_once_with([selected, *args])
                else:
                    launch.assert_called_once_with(selected, [selected, *args])

    @unittest.skipUnless(os.name == "nt", "Windows executable argument handling")
    def test_windows_dispatch_preserves_arguments_and_status(self):
        directory = Path(self.tmp.name) / "listener bin"
        directory.mkdir()
        shutil.copy2(sys.executable, directory / "zulip-enroll.exe")
        (directory / "zulip-mention-listener.exe").touch()
        args = ["-c", "import json, sys; print(json.dumps(sys.argv[1:])); sys.exit(7)", "Name With Spaces"]
        env = {**os.environ, "PATH": str(directory) + os.pathsep + os.environ["PATH"],
               "PYTHONHOME": sys.base_prefix}
        result = subprocess.run([sys.executable, SCRIPT, *args], env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 7, result.stderr)
        self.assertEqual(json.loads(result.stdout), args[2:])

    def transport(self, args, data=None, timeout=60):
        if args[0] == "ssh-keygen":
            return REAL_OUTPUT(args, data, timeout)
        self.assertIn("StrictHostKeyChecking=yes", args)
        if args[-1] == "pony-zulip-register-environment":
            self.assertEqual(args[-4:], ["-l", "sean", "office", "pony-zulip-register-environment"])
            self.assertNotIn("IdentityAgent=none", args)
            fields = data.decode().split()
            self.assertEqual(len(fields), 2)
            self.assertEqual(fields[0], "ssh-ed25519")
            self.registrations.append(data)
            digest = hashlib.sha256(base64.b64decode(fields[1])).hexdigest()
            return json.dumps({"environment": self.identity or digest, "host": "node.example.invalid",
                               "host_key": self.host_key}).encode()
        self.assertEqual(args[-1], "zulip-enroll@node.example.invalid")
        for flag in ["IdentityAgent=none", "IdentitiesOnly=yes", "BatchMode=yes", "GlobalKnownHostsFile=none",
                     "IdentityFile=~/.config/pony-zulip/enrollment-key", "HostKeyAlias=pony-zulip-enrollment"]:
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("-F") + 1], "none")
        pin, = [s for s in args if s.startswith("UserKnownHostsFile=")]
        self.assertEqual((self.prefix / pin.split("/")[-1]).read_text().strip(),
                         "pony-zulip-enrollment " + self.host_key)
        request = json.loads(data)
        if request == {"operation": "check"}:
            if self.fail_probe:
                raise ValueError("Test lost probe")
            blob = base64.b64decode(self.registrations[-1].split()[1])
            return json.dumps({"environment": self.identity or hashlib.sha256(blob).hexdigest(),
                               "site": SITE, "service": "zulip-enrollment"}).encode()
        self.assertEqual(request["name"], "Fixture")
        expected = json.loads((self.prefix / "endpoint.json").read_bytes())
        self.assertEqual(request["target"], {k: expected[k] for k in ("environment", "site")})
        if self.identity is not None and request["target"]["environment"] != self.identity:
            raise ValueError("The SSH key or site does not match the saved enrollment environment.")
        cap = request["capability"]
        self.capabilities.append(cap)
        if self.fail_request:
            raise ValueError("Test lost reply")
        email = "agent-" + hashlib.sha256(cap.encode()).hexdigest()[:40] + "-bot@chat.example.invalid"
        if request.get("expected_email", email) != email:
            raise ValueError("The saved session capability belongs to a different bot.")
        return json.dumps({"site": self.profile_site, "email": email, "key": "a" * 32}).encode()

    def setup_client(self):
        with contextlib.redirect_stdout(io.StringIO()):
            client.setup(self.prefix, "sean@office")

    def enroll(self, session):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            client.enroll(self.prefix, "Fixture", session)
        path = Path(out.getvalue().strip())
        conf = configparser.ConfigParser()
        conf.read(path)
        self.assertEqual(conf["api"]["site"], SITE)
        digest = hashlib.sha256(self.capabilities[-1].encode()).hexdigest()[:40]
        self.assertEqual(conf["api"]["email"], f"agent-{digest}-bot@chat.example.invalid")
        self.assertEqual(conf["api"]["key"], "a" * 32)
        self.assertNotIn(conf["api"]["key"], out.getvalue())
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        return path

    def test_setup_and_recovery(self):
        self.fail_probe = True
        with self.assertRaises(ValueError):
            self.setup_client()
        self.assertFalse((self.prefix / "endpoint.json").exists())
        self.fail_probe = False
        self.setup_client()
        self.assertEqual(len(set(self.registrations)), 1)
        self.fail_request = True
        with self.assertRaises(ValueError):
            self.enroll("session-1")
        self.fail_request = False
        first = self.enroll("session-1")
        self.assertEqual(first, self.enroll("session-1"))
        self.assertEqual(len(set(self.capabilities)), 1)
        self.assertNotEqual(first, self.enroll("session-2"))
        self.assertNotEqual(self.capabilities[0], self.capabilities[-1])
        previous = first.read_bytes()
        self.profile_site = "https://another.example.invalid"
        with self.assertRaisesRegex(ValueError, "Invalid bot profile"):
            self.enroll("session-1")
        self.assertEqual(first.read_bytes(), previous)

    def test_partial_restore(self):
        self.setup_client()
        path = self.enroll("session-1")
        saved = path.read_bytes()
        endpoint = self.prefix / "endpoint.json"
        metadata = endpoint.read_bytes()
        self.identity = "2" * 64
        with self.assertRaisesRegex(ValueError, "environment identity changed"):
            self.setup_client()
        self.assertEqual(endpoint.read_bytes(), metadata)
        original_key = self.prefix / "enrollment-key"
        other_key = self.prefix / "other-key"
        REAL_OUTPUT(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(other_key)])
        os.replace(other_key, original_key)
        (self.prefix / "enrollment-key.pub").unlink()
        registrations = len(self.registrations)
        with self.assertRaisesRegex(ValueError, "environment identity changed"):
            self.setup_client()
        self.assertEqual(len(self.registrations), registrations)
        self.assertFalse((self.prefix / "enrollment-key.pub").exists())
        with self.assertRaisesRegex(ValueError, "saved enrollment environment"):
            self.enroll("unclaimed-session")
        self.assertEqual(len(self.capabilities), 1)
        self.identity = None
        self.assertEqual(endpoint.read_bytes(), metadata)
        path.write_text("key=fixture-private-value\n")
        requests = len(self.capabilities)
        with self.assertRaisesRegex(ValueError, "Invalid saved bot profile") as error:
            self.enroll("session-1")
        self.assertNotIn("fixture-private-value", str(error.exception))
        self.assertEqual(len(self.capabilities), requests)
        path.write_bytes(saved)
        cap = path.parent / "capability"
        cap.write_text("c" * 64)
        with self.assertRaisesRegex(ValueError, "different bot"):
            self.enroll("session-1")
        self.assertEqual(path.read_bytes(), saved)
        cap.unlink()
        requests = len(self.capabilities)
        with self.assertRaisesRegex(ValueError, "Missing capability"):
            self.enroll("session-1")
        self.assertEqual(len(self.capabilities), requests)
        self.assertFalse(cap.exists())
        self.assertEqual(path.read_bytes(), saved)
        for remaining in ("enrollment-key.pub", "endpoint.json", "sessions"):
            with self.subTest(remaining=remaining), tempfile.TemporaryDirectory() as tmp:
                partial = Path(tmp)
                if remaining == "sessions":
                    (partial / remaining).mkdir()
                else:
                    (partial / remaining).touch()
                with self.assertRaisesRegex(ValueError, "Missing private key"):
                    client.public_key(partial)
                self.assertFalse((partial / "enrollment-key").exists())

    def test_cli(self):
        home = self.prefix.parents[1]
        with patch.object(Path, "home", return_value=home), contextlib.redirect_stdout(io.StringIO()) as stdout:
            client.main(["setup", "sean@office"])
            client.main(["--session", "cli-session", "Fixture"])
            profile = Path(stdout.getvalue().splitlines()[-1])
            self.assertTrue(profile.is_file())
            self.assertEqual(profile.parent.name, hashlib.sha256(b"explicit:cli-session").hexdigest())
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                client.main(["setup", "--session", "cli-session"])
            self.assertEqual(len(self.capabilities), 1)

    def test_legacy_wsl_session(self):
        self.identity = "wsl"
        key = self.prefix / "enrollment-key"
        REAL_OUTPUT(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)])
        before = key.read_bytes()
        state = self.prefix / "sessions" / hashlib.sha256(b"codex:old").hexdigest()
        state.mkdir(parents=True)
        if os.name != "nt":
            state.chmod(0o700)
        (state / "capability").write_text("b" * 64)
        self.setup_client()
        self.assertEqual(before, key.read_bytes())
        with patch.dict(os.environ, {"CODEX_THREAD_ID": "old"}):
            self.assertEqual(self.enroll(None), state / "zuliprc")
        self.assertEqual(self.capabilities, ["b" * 64])

    def test_concurrent_key_creation(self):
        def generate():
            return subprocess.check_output([sys.executable, "-B", __file__, str(self.prefix)])

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(generate) for _ in range(3)]
            keys = [f.result() for f in futures]
        self.assertTrue(keys[0].startswith(b"ssh-ed25519 "))
        self.assertEqual(len(list(self.prefix.glob("generated-*"))), 1)
        self.assertEqual(len(set(keys)), 1)


    def test_concurrent_first_enrollment(self):
        self.setup_client()
        def enroll():
            return subprocess.check_output([sys.executable, "-B", __file__, str(self.prefix), "enroll"])

        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(enroll) for _ in range(3)]
            replies = [f.result().decode().splitlines() for f in futures]
        self.assertEqual(len(set(reply[0] for reply in replies)), 1)
        profile = Path(replies[0][1])
        self.assertEqual(replies[0][0], (profile.parent / "capability").read_text())
        self.assertTrue(profile.is_file())


def run_enroll_contender(prefix):
    write = client.write_private
    def delayed_write(path, text):
        if path.name == "capability":
            time.sleep(0.4)
        write(path, text)

    def broker(prefix, route, request):
        cap = request["capability"]
        print(cap)
        email = "agent-" + hashlib.sha256(cap.encode()).hexdigest()[:40] + "-bot@chat.example.invalid"
        return {"site": SITE, "email": email, "key": "a" * 32}

    with patch.object(client, "broker", broker), patch.object(client, "write_private", delayed_write):
        client.enroll(prefix, "Fixture", "contended-session")


def run_setup_contender(prefix):
    def transport(args, data=None, timeout=60):
        if args[0] == "ssh-keygen":
            if "-q" in args:
                (prefix / f"generated-{os.getpid()}").touch()
                time.sleep(0.4)
            return REAL_OUTPUT(args, data, timeout)
        print(data.decode().strip())
        return json.dumps({"host": "node.example.invalid", "host_key": data.decode().strip(),
                           "environment": "1" * 64}).encode()

    check = {"site": SITE, "service": "zulip-enrollment", "environment": "1" * 64}
    with patch.object(client, "output", side_effect=transport), patch.object(client, "broker", return_value=check):
        client.setup(prefix, "office")


if __name__ == "__main__":
    if sys.argv[2:] == ["enroll"]:
        run_enroll_contender(Path(sys.argv[1]))
    else:
        run_setup_contender(Path(sys.argv[1]))
