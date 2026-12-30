import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import compile_pr_errors
import macos_app
import macos_errors
import static_check
from store import StoreError

ROOT = Path(__file__).resolve().parents[2]
SHA = "a" * 40
TOKEN = "test-only-comment-token-5841"


def tool(relative):
    for candidate in (Path(os.environ.get("RUNNER_TEMP", "")) / "may-tools/age").glob("*/" + relative):
        return str(candidate)
    found = shutil.which(relative)
    if found:
        return found
    raise StoreError("Test encryption tool is unavailable")


class MacosAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.age, cls.keygen = tool("age"), tool("age-keygen")
        cls.identity = subprocess.run([cls.keygen], capture_output=True, text=True, check=True).stdout
        cls.recipient = subprocess.run([cls.keygen, "-y"], input=cls.identity, capture_output=True,
                                       text=True, check=True).stdout.strip()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source, self.private = self.root / "may-source", self.root / "may-private"
        (self.source / "macos").mkdir(parents=True)
        self.private.mkdir()
        self.developer = self.root / "Developer"
        self.developer.mkdir()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("xcodegen/bin/xcodegen", "generator")
        self.generator = archive.getvalue()
        self.failure_stage, self.calls = None, []
        self.version = b"Xcode 26.3\n"
        self.generate_project = True
        self.real_run = subprocess.run
        self.output = io.StringIO()
        self.sha = SHA
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {"PATH": os.environ.get("PATH", ""),
                                                    "RUNNER_TEMP": str(self.root)}, clear=True))
        stack.enter_context(patch.object(macos_app, "DEVELOPER", self.developer))
        self.recipient_file = self.root / "test-recipient.age.pub"
        self.recipient_file.write_text(self.recipient + chr(10))
        stack.enter_context(patch.object(macos_app, "RECIPIENT_FILE", self.recipient_file))
        stack.enter_context(patch.object(macos_app.native, "XCODEGEN_SHA256",
                                         hashlib.sha256(self.generator).hexdigest()))
        stack.enter_context(patch("subprocess.run", side_effect=self.command))
        stack.enter_context(patch("macos_errors.head_revision", side_effect=lambda _: self.sha))
        stack.enter_context(patch("toolchain.tool_path",
                                  side_effect=lambda n, r: self.age if r == "age" else self.keygen))
        stack.enter_context(contextlib.redirect_stdout(self.output))

    def command(self, cmd, **kw):
        self.calls.append((list(cmd), dict(kw.get("env") or {})))
        done = lambda code=0: subprocess.CompletedProcess(cmd, code, b"", b"")
        if cmd == ["xcodebuild", "-version"]:
            return subprocess.CompletedProcess(cmd, 0, self.version, b"")
        stage = None
        if cmd[0] == "curl":
            stage = "install"
        elif Path(cmd[0]).name == "xcodegen":
            stage = "generate"
        elif cmd[0] == "xcodebuild":
            stage = cmd[-1]
        elif cmd[0] == "ditto":
            stage = "package"
        elif cmd[0] == self.age and "-r" in cmd and self.failure_stage == "encrypt":
            Path(cmd[cmd.index("-o") + 1]).write_bytes(macos_app.AGE_HEADER + b"partial encrypted data")
            return done(1)
        if stage and self.failure_stage == stage:
            log = kw.get("stdout")
            if hasattr(log, "write"):
                log.write((f"{self.source}/macos/MayMac/App.swift:12:4: error: cannot find 'Missing' in scope\n"
                           "    let privateSource = 1\n"
                           f"{self.source}/macos/MayMacTests/T.swift:8: error: XCTAssertTrue failed\n"
                           f"{self.source}/android/build-deps/may-design-system/D.swift:2:3: error: design detail\n"
                           ).encode())
            if stage == "package":
                with zipfile.ZipFile(cmd[-1], "w") as z:
                    z.writestr("partial", "partial")
            return done(1)
        if stage == "install":
            Path(cmd[cmd.index("-o") + 1]).write_bytes(self.generator)
        elif stage == "generate":
            if self.generate_project:
                (self.source / "macos/MayMac.xcodeproj").mkdir(exist_ok=True)
        elif stage in ("build", "test"):
            (self.root / "may-derived/Build/Products/Release/May.app").mkdir(parents=True, exist_ok=True)
        elif stage == "package":
            with zipfile.ZipFile(cmd[-1], "w") as z:
                z.writestr("May.app/Contents/MacOS/May", "private application binary")
        else:
            return self.real_run(cmd, **kw)
        return done()

    def reset_generator(self):
        shutil.rmtree(self.private / "xcodegen", ignore_errors=True)
        shutil.rmtree(self.source / "macos/MayMac.xcodeproj", ignore_errors=True)

    def packaged(self):
        self.reset_generator()
        self.assertEqual(macos_app.execute("archive"), 0, self.output.getvalue())

    def encrypt(self):
        return macos_app.encrypt_archive()

    def assert_no_app(self):
        out = self.root / "may-macos-app"
        self.assertEqual(list(out.iterdir()) if out.exists() else [], [])
        self.assertFalse((self.private / macos_app.ARCHIVE).exists())
        self.assertFalse((self.private / (macos_app.ENCRYPTED + ".part")).exists())

    def test_installs_pinned_generator_before_build_and_tests(self):
        self.assertEqual(macos_app.execute("test"), 0)
        commands = [c for c, _ in self.calls]
        self.assertEqual(commands[1][0], "curl")
        self.assertEqual(commands[1][-1], macos_app.native.XCODEGEN_URL)
        self.assertEqual(macos_app.native.XCODEGEN_URL,
                         "https://github.com/yonaskolb/XcodeGen/releases/download/2.46.0/xcodegen.zip")
        generator = self.private / "xcodegen/xcodegen/bin/xcodegen"
        self.assertEqual(commands[2], [str(generator), "generate"])
        self.assertEqual([c[-1] for c in commands[3:]], ["build", "test"])
        for cmd, env in self.calls[3:]:
            self.assertEqual(cmd[cmd.index("-project") + 1], str(self.source / "macos/MayMac.xcodeproj"))
            self.assertEqual(env["DEVELOPER_DIR"], str(self.developer))
        self.assertEqual(self.output.getvalue(), "macos-app: pass\n")

    def test_refuses_wrong_generator_checksum(self):
        with patch.object(macos_app.native, "XCODEGEN_SHA256", "0" * 64):
            self.assertEqual(macos_app.execute("test"), 1)
        self.assertEqual(len(self.calls), 2)

    def test_uses_only_pinned_xcode(self):
        self.version = b"Xcode 15.0\n"
        self.assertEqual(macos_app.execute("test"), 1)
        self.assertEqual(len(self.calls), 1)

    def test_refuses_leftover_credentials(self):
        (self.private / "app.key").write_text("key")
        self.assertEqual(macos_app.execute("test"), 1)
        self.assertEqual(self.calls, [])

    def test_requires_generated_project(self):
        self.generate_project = False
        self.assertEqual(macos_app.execute("test"), 1)
        self.assertFalse(any(c[0] == "xcodebuild" and c[-1] == "build" for c, _ in self.calls))

    def test_build_failures_stop_and_record_stage(self):
        for stage in ("install", "generate", "build", "test", "package"):
            with self.subTest(stage=stage):
                self.reset_generator()
                self.calls.clear()
                self.failure_stage = stage
                mode = "archive" if stage == "package" else "test"
                self.assertEqual(macos_app.execute(mode), 1)
                self.assertEqual(json.loads((self.private / macos_app.OUTCOME).read_text()),
                                 {"ok": False, "mode": mode, "stage": stage})
                self.assert_no_app()
                if stage in ("install", "generate", "build"):
                    self.assertFalse(any(c[0] == "xcodebuild" and c[-1] == "test" for c, _ in self.calls))

    def test_archive_is_encrypted_and_round_trips(self):
        self.packaged()
        original = (self.private / macos_app.ARCHIVE).read_bytes()
        self.assertFalse((self.root / "may-macos-app").exists())
        self.assertEqual(self.encrypt(), 0)
        out = self.root / "may-macos-app"
        self.assertEqual([p.name for p in out.iterdir()], [macos_app.ENCRYPTED])
        encrypted = out / macos_app.ENCRYPTED
        self.assertTrue(encrypted.read_bytes().startswith(macos_app.AGE_HEADER))
        self.assertNotIn(b"May.app", encrypted.read_bytes())
        self.assertFalse((self.private / macos_app.ARCHIVE).exists())
        identity = self.root / "identity.txt"
        identity.write_text(self.identity)
        identity.chmod(0o600)
        result = self.real_run([self.age, "-d", "-i", str(identity), str(encrypted)],
                               capture_output=True, check=True)
        self.assertEqual(result.stdout, original)

        other = self.real_run([self.keygen], capture_output=True, text=True, check=True).stdout
        identity.write_text(other)
        refused = self.real_run([self.age, "-d", "-i", str(identity), str(encrypted)], capture_output=True)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, b"")
        encryption = [(cmd, env) for cmd, env in self.calls if cmd[0] == self.age]
        self.assertEqual(len(encryption), 1)
        cmd, env = encryption[0]
        self.assertEqual(cmd[1:3], ["-r", self.recipient])
        import store
        self.assertFalse(set(env) & set(store.SECRET_NAMES))

    def test_missing_or_invalid_public_key_fails_loudly_and_removes_package(self):
        for value in (None, b"", b"   ", b"not-a-public-key", b"\xff", b"age1short"):
            with self.subTest(value=value):
                self.recipient_file.write_text(self.recipient)
                self.packaged()
                out = self.root / "may-macos-app"
                out.mkdir(exist_ok=True)
                (out / "old").write_text("old")
                if value is None:
                    self.recipient_file.unlink()
                else:
                    self.recipient_file.write_bytes(value)
                errors = io.StringIO()
                with contextlib.redirect_stdout(errors):
                    self.assertEqual(self.encrypt(), 1)
                self.assertIn("::error::The Mac test build public key", errors.getvalue())
                self.assert_no_app()
        self.recipient_file.write_text(self.recipient)
        macos_app.check_recipient()

    def test_linked_public_key_is_refused(self):
        self.packaged()
        other = self.root / "other.pub"
        self.recipient_file.replace(other)
        self.recipient_file.symlink_to(other)
        self.assertEqual(self.encrypt(), 1)
        self.assert_no_app()

    def test_invalid_public_key_stops_before_building(self):
        self.packaged()
        self.assertEqual(self.encrypt(), 0)
        self.reset_generator()
        self.calls.clear()
        self.recipient_file.unlink()
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(macos_app.execute("archive"), 1)
        self.assertEqual(self.calls, [])
        self.assertIn("public key is missing", errors.getvalue())
        self.assert_no_app()

    def test_build_and_encryption_refuse_secrets_in_environment(self):
        for name in ("MAY_APP_READ_KEY", "MAY_DS_READ_KEY", "MAY_RENDERS_DECRYPT_KEY"):
            for mode in ("test", "archive", "encrypt"):
                with self.subTest(secret=name, mode=mode):
                    if mode == "encrypt":
                        self.packaged()
                    self.calls.clear()
                    errors = io.StringIO()
                    with patch.dict(os.environ, {name: "test-only-secret"}), \
                            contextlib.redirect_stdout(errors), contextlib.redirect_stderr(errors):
                        result = self.encrypt() if mode == "encrypt" else macos_app.execute(mode)
                    self.assertEqual(result, 1)
                    self.assertEqual(self.calls, [])
                    self.assertIn("secret for another release step", errors.getvalue())
                    self.assertNotIn("test-only-secret", errors.getvalue())
                    self.reset_generator()

    def test_public_key_precheck_command(self):
        cli = self.real_run([sys.executable, "-I", "-S", "-B",
                             str(ROOT / "tools/may_release/macos_app.py"), "check-recipient"],
                            env=dict(os.environ), capture_output=True, text=True)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertIn("encryption public key is set", cli.stdout)

        # Run the same command from a separate copy whose public key is absent.
        copy = self.root / "copy"
        shutil.copytree(ROOT / "tools/may_release", copy, ignore=shutil.ignore_patterns("__pycache__"))
        (copy / "artifact_keys/may-mac-test.age.pub").unlink()
        cli = self.real_run([sys.executable, "-I", "-S", "-B", str(copy / "macos_app.py"), "check-recipient"],
                            env=dict(os.environ), capture_output=True, text=True)
        self.assertNotEqual(cli.returncode, 0)
        self.assertIn("::error::The Mac test build public key is missing", cli.stderr)

    def test_encryption_failure_leaves_nothing(self):
        self.packaged()
        self.failure_stage = "encrypt"
        self.assertEqual(self.encrypt(), 1)
        self.assert_no_app()

    def test_invalid_encrypted_output_is_refused(self):
        self.packaged()
        def fake(cmd, **kw):
            Path(cmd[cmd.index("-o") + 1]).write_bytes(b"not encrypted content")
            return subprocess.CompletedProcess(cmd, 0)
        with patch("subprocess.run", side_effect=fake):
            self.assertEqual(self.encrypt(), 1)
        self.assert_no_app()

    def test_encrypt_refuses_failed_wrong_or_linked_package(self):
        for outcome in ({"ok": False, "mode": "archive", "stage": "package"},
                        {"ok": True, "mode": "test", "stage": "test"}):
            (self.private / macos_app.ARCHIVE).write_bytes(b"zip")
            (self.private / macos_app.OUTCOME).write_text(json.dumps(outcome))
            self.assertEqual(self.encrypt(), 1)
            self.assert_no_app()
        self.packaged()
        plain = self.private / macos_app.ARCHIVE
        other = self.root / "other.zip"
        plain.replace(other)
        plain.symlink_to(other)
        self.assertEqual(self.encrypt(), 1)
        self.assert_no_app()
        self.assertTrue(other.exists())

    def test_repeated_failed_archive_removes_previous_output(self):
        self.packaged()
        self.assertEqual(self.encrypt(), 0)
        self.reset_generator()
        self.failure_stage = "build"
        self.assertEqual(macos_app.execute("archive"), 1)
        self.assert_no_app()

    def failed_build(self, mode="test"):
        self.reset_generator()
        self.failure_stage = "build"
        self.assertEqual(macos_app.execute(mode), 1)
        os.environ[compile_pr_errors.RECIPIENT] = self.recipient

    def download(self, sha=SHA, mode="test", key=None):
        shutil.rmtree(self.root / macos_errors.DOWNLOAD, ignore_errors=True)
        shutil.copytree(self.root / macos_errors.SEALED, self.root / macos_errors.DOWNLOAD)
        os.environ[compile_pr_errors.DECRYPT_KEY] = key or self.identity
        macos_errors.open_record(sha, mode)

    def api(self, private=True, sha=SHA, state="open"):
        posts = []
        def call(method, path, payload, token):
            if method == "GET" and "/pulls/" in path:
                repo = {"full_name": "May-Assistant/may-app", "private": private}
                return 200, {"number": 2870, "state": state, "base": {"ref": "main", "repo": repo},
                             "head": {"ref": "mac", "sha": sha, "repo": repo}}
            if method == "GET":
                return 200, []
            if method == "POST":
                posts.append(payload["body"])
                return 201, {}
            raise AssertionError(method)
        return call, posts

    def post(self, call, mode="test", token=TOKEN):
        os.environ[compile_pr_errors.COMMENT_TOKEN] = token
        return macos_errors.post(SHA, "2870", mode, call)

    def test_errors_round_trip_encrypted_to_private_pull_request(self):
        for mode in ("test", "archive"):
            with self.subTest(mode=mode):
                self.failed_build(mode)
                macos_errors.seal(SHA, mode)
                encrypted = (self.root / macos_errors.SEALED / macos_errors.NAME).read_bytes()
                self.assertTrue(encrypted.startswith(b"age-encryption.org/v1"))
                self.assertNotIn(b"cannot find", encrypted)
                self.download(mode=mode)
                call, posts = self.api()
                self.assertEqual(self.post(call, mode), 0)
                self.assertEqual(len(posts), 1)
                self.assertIn("macos/MayMac/App.swift:12:4: error: cannot find 'Missing' in scope", posts[0])
                self.assertIn("macos/MayMacTests/T.swift:8:1: error: XCTAssertTrue failed", posts[0])
                self.assertIn("may-macos-" + mode, posts[0])
                for hidden in ("privateSource", "design detail", str(self.source), TOKEN):
                    self.assertNotIn(hidden, posts[0])
                self.assertEqual([p.name for p in (self.root / macos_errors.SEALED).iterdir()],
                                 [macos_errors.NAME])
                for name in ("macos-errors-plain.json", "macos-errors.key", "macos-errors.part"):
                    self.assertFalse((self.private / name).exists())
        self.assertNotIn("cannot find", self.output.getvalue())

    def test_missing_error_recipient_saves_nothing(self):
        self.failed_build()
        macos_errors.seal(SHA, "test")
        os.environ.pop(compile_pr_errors.RECIPIENT)
        with self.assertRaisesRegex(macos_errors.MacErrors, "MAY_RENDERS_RECIPIENT"):
            macos_errors.seal(SHA, "test")
        self.assertFalse((self.root / macos_errors.SEALED).exists())

    def test_error_encryption_failure_saves_nothing(self):
        self.failed_build()
        with patch("toolchain.tool_path", return_value="/bin/false"):
            with self.assertRaises(macos_errors.MacErrors):
                macos_errors.seal(SHA, "test")
        self.assertFalse((self.root / macos_errors.SEALED).exists())
        self.assertFalse((self.private / "macos-errors-plain.json").exists())

    def test_errors_refuse_changed_checkout(self):
        self.failed_build()
        self.sha = "b" * 40
        with self.assertRaisesRegex(macos_errors.MacErrors, "not the dispatched commit"):
            macos_errors.seal(SHA, "test")
        self.assertFalse((self.root / macos_errors.SEALED).exists())

    def test_linked_log_is_not_read(self):
        self.failed_build()
        log, other = self.private / macos_app.LOG, self.root / "other.log"
        log.replace(other)
        log.symlink_to(self.root / "missing.log")
        macos_errors.seal(SHA, "test")
        shutil.rmtree(self.root / macos_errors.SEALED)
        log.unlink()
        log.symlink_to(other)
        shutil.rmtree(self.root / macos_errors.DOWNLOAD, ignore_errors=True)
        # The outer check skips links before opening them.
        real_open = os.open
        def checked_open(path, *args, **kwargs):
            if Path(path) == log:
                raise AssertionError("linked log was opened")
            return real_open(path, *args, **kwargs)
        with patch("macos_errors.os.open", side_effect=checked_open):
            macos_errors.seal(SHA, "test")
        self.download()
        call, posts = self.api()
        self.post(call)
        self.assertNotIn("cannot find", posts[0])

    def test_failure_before_build_and_missing_record_are_reported(self):
        os.environ[compile_pr_errors.RECIPIENT] = self.recipient
        macos_errors.open_record(SHA, "test")
        call, posts = self.api()
        self.post(call)
        self.assertIn("No encrypted error details", posts[0])
        macos_errors.seal(SHA, "test")
        self.download()
        self.post(call)
        self.assertIn("Stage: prepare.", posts[1])

    def test_open_refuses_another_commit_workflow_key_or_tampering(self):
        self.failed_build()
        macos_errors.seal(SHA, "test")
        other = self.real_run([self.keygen], capture_output=True, text=True, check=True).stdout
        for args in ({"sha": "b" * 40}, {"mode": "archive"}, {"key": other}):
            expected = "does not match" if "key" in args else "malformed or for another run"
            with self.subTest(args=list(args)):
                with self.assertRaisesRegex(macos_errors.MacErrors, expected):
                    self.download(**args)
                self.assertFalse((self.private / macos_errors.OPENED).exists())
                self.assertFalse((self.private / "macos-errors.key").exists())
        path = self.root / macos_errors.SEALED / macos_errors.NAME
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(data)
        with self.assertRaises(macos_errors.MacErrors):
            self.download()
        self.assertFalse((self.private / macos_errors.OPENED).exists())

    def test_post_destination_and_secret_checks(self):
        self.failed_build()
        macos_errors.seal(SHA, "test")
        self.download()
        for options in ({"private": False}, {"state": "closed"}):
            call, posts = self.api(**options)
            with self.assertRaises(macos_errors.MacErrors):
                self.post(call)
            self.assertEqual(posts, [])
        called = []
        call, posts = self.api()
        def tracked(*args):
            called.append(args)
            return call(*args)
        with self.assertRaisesRegex(macos_errors.MacErrors, "MAY_APP_PR_COMMENT_TOKEN"):
            self.post(tracked, token="")
        self.assertEqual(called, [])
        self.assertEqual(posts, [])
        call, posts = self.api(sha="b" * 40)
        self.post(call)
        self.assertIn("has since moved", posts[0])
        path = self.private / macos_errors.OPENED
        record = json.loads(path.read_text())
        record["errors"] = [TOKEN]
        path.write_text(json.dumps(record))
        call, posts = self.api()
        with self.assertRaisesRegex(macos_errors.MacErrors, "holds a credential"):
            self.post(call)
        self.assertEqual(posts, [])

    def test_workflows_upload_only_encrypted_files_in_order(self):
        for filename, mode in (("macos-app-pr.yml", "test"), ("macos-test-build.yml", "archive")):
            with self.subTest(workflow=filename):
                text = (ROOT / ".github/workflows" / filename).read_text()
                self.assertEqual(static_check.unminted(filename, text)[1], [])
                jobs = {name: text[slice(*static_check.job_span(text, name))]
                        for name in ("admission", "pull", "native", "post")}
                split = lambda s: re.split(r"(?m)^      - ", s)[1:]
                steps = split(jobs["native"])
                uploads = [s for s in split(text) if "uses: actions/upload-artifact@" in s]
                paths = [line.split("path: ", 1)[1].strip().split("/")[-1]
                         for s in uploads for line in s.splitlines() if line.strip().startswith("path: ")]
                expected = ["macos-errors.age"]
                if mode == "archive":
                    expected.insert(0, "May-mac-staging.zip.age")
                self.assertEqual(paths, expected)
                self.assertLess(text.index("toolchain.py age"), text.index("prepare.py"))
                seal = next(s for s in steps if "macos_errors.py seal" in s)
                self.assertIn("if: " + "$" + "{{ failure() }}", seal)
                self.assertIn("--mode " + mode, seal)
                self.assertIn("steps.seal-errors.outcome == 'success'", uploads[-1])
                self.assertIn("retention-days: 1", uploads[-1])
                for name in ("admission", "pull", "native"):
                    self.assertNotIn("MAY_RENDERS_DECRYPT_KEY", jobs[name])
                    self.assertNotIn("MAY_APP_PR_COMMENT_TOKEN", jobs[name])
                self.assertIn("needs.native.result == 'failure'", jobs["post"])
                self.assertIn("if: always()", steps[-1])
                self.assertNotIn("PASSPHRASE", text)
                encryption = [s for s in steps if "macos_app.py encrypt" in s or "toolchain.py age" in s
                              or "macos_errors.py seal" in s or "tools/may_release/macos_app.py " in s]
                for step in encryption:
                    self.assertNotIn("secrets", step)
                if mode == "archive":
                    self.assertIn("macos_app.py check-recipient", jobs["pull"])
                    self.assertIn("retention-days: 3", uploads[0])
                    self.assertIn("steps.encrypt.outcome == 'success'", uploads[0])
                    self.assertLess(text.index("macos_app.py encrypt"), text.index(uploads[0]))


if __name__ == "__main__":
    unittest.main()
