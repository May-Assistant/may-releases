"""computer_image.py (computer-image.yml): what each step holds, builds, pushes and prints."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

import computer_image
import static_check
from computer_image import ImageError, built_tag, registry_password, repository
from store import SECRET_NAMES, StoreError

ROOT = static_check.ROOT
WORKFLOW = ".github/workflows/computer-image.yml"
REPO = "registry.fly.io/example-app"
KEY = "fm2_abc+/=,fm2_def="
DIGEST = "sha256:" + "a" * 64
# Records each call's arguments, its Docker config folder and stdin, and answers `image inspect`.
DOCKER = """#!/bin/sh
{ echo "$@"; echo "config=$DOCKER_CONFIG"; echo "stdin=$(cat)"; echo "key=${MAY_FLY_COMPUTER_STAGING_TOKEN:-none}"; } >> "$FAKE/calls"
echo "private docker output"
case "$1" in
  login) [ ! -e "$FAKE/refuse" ] ;;
  push) [ ! -e "$FAKE/fail" ] ;;
  image) : > /dev/null ;;
esac
"""


class ComputerImageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.source, self.private = self.root / "may-source", self.root / "may-private"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        event = self.root / "event.json"
        event.write_text(json.dumps({"inputs": {"repository_name": "example-app"}}))
        env = {k: v for k, v in os.environ.items() if k not in SECRET_NAMES}
        env.update(RUNNER_TEMP=str(self.root), GITHUB_EVENT_PATH=str(event),
                   PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}")
        patched = mock.patch.dict(os.environ, env, clear=True)
        patched.start()
        self.addCleanup(patched.stop)

    def checkout(self, script="echo private build line\necho \"Built $MAY_COMPUTER_IMAGE_REPO:0.6.0-$(git rev-parse --short HEAD)\"\n"):
        (self.source / "computer-vm").mkdir(parents=True)
        self.private.mkdir()
        (self.source / "computer-vm/build.sh").write_text("#!/bin/sh\nset -eu\n" + script)
        git = ["git", "-C", str(self.source), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        for argv in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
            subprocess.run(git + argv, check=True, capture_output=True)
        return subprocess.run(git + ["rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def docker(self):
        """A fake docker, on the PATH the tool hands its children, that keeps what it was called with."""
        inspect = f"  image) echo '[\"{REPO}@{DIGEST}\"]'; exit 0 ;;\n"
        script = DOCKER.replace("  image) : > /dev/null ;;\n", inspect).replace(
            'echo "private docker output"\n', '[ "$1" = image ] || echo "private docker output"\n').replace("$FAKE", str(self.root))
        (self.bin / "docker").write_text(script)
        (self.bin / "docker").chmod(0o755)

    def run_quietly(self, function, *args):
        """What the public log would show, from both streams of this process."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            function(*args)
        return out.getvalue()

    def built(self):
        self.private.mkdir(exist_ok=True)
        self.source.mkdir(exist_ok=True)
        (self.private / computer_image.RECORD).write_text(json.dumps({"repository": REPO, "tag": "0.6.0-abc1234"}))

    def test_build_prints_the_tag_alone_and_never_pushes(self):
        sha = self.checkout()
        shown = self.run_quietly(computer_image.build, sha)
        record = json.loads((self.private / computer_image.RECORD).read_text())
        self.assertEqual(record["repository"], REPO)
        self.assertTrue(sha.startswith(record["tag"].partition("-")[2]))
        self.assertEqual(shown, f"Computer image built: {record['tag']}\n")
        self.assertIn("private build line", (self.private / "computer-image-build.log").read_text())

    def test_a_failed_build_shows_nothing_of_it(self):
        sha = self.checkout("echo private failure\nexit 1\n")
        with self.assertRaises(ImageError) as raised:
            self.run_quietly(computer_image.build, sha)
        self.assertEqual(raised.exception.args[0], "The computer image did not build; nothing was pushed")
        self.assertFalse((self.private / computer_image.RECORD).exists())

    def test_build_refuses_a_checkout_that_is_not_the_exact_commit(self):
        sha = self.checkout()
        with self.assertRaises(ImageError):
            computer_image.build("0" * 40)
        (self.source / "computer-vm/build.sh").write_text("echo changed\n")
        with self.assertRaises(ImageError):
            computer_image.build(sha)

    def test_the_built_tag_is_one_clean_image_of_this_commit(self):
        sha = "abc1234" + "0" * 33
        self.assertEqual(built_tag(f"noise\nBuilt {REPO}:0.6.0-abc1234\n", REPO, sha), "0.6.0-abc1234")
        for output in ("", f"Built {REPO}:0.6.0-abc1234-dirty\n", f"Built {REPO}:0.6.0-def5678\n",
                       "Built registry.fly.io/other:0.6.0-abc1234\n", f"Built {REPO}:0.6.0-abc1234\n" * 2):
            with self.subTest(output=output), self.assertRaises(ImageError):
                built_tag(output, REPO, sha)

    def test_push_hands_docker_the_key_on_stdin_and_removes_the_login(self):
        self.built()
        self.docker()
        os.environ[computer_image.REGISTRY_TOKEN] = "FlyV1 " + KEY + "\n"
        shown = self.run_quietly(computer_image.push)
        self.assertEqual(shown, f"Computer image pushed: 0.6.0-abc1234 ({DIGEST})\n")
        calls = (self.root / "calls").read_text()
        self.assertIn(f"login registry.fly.io --username x --password-stdin\nconfig={self.private}/docker-config\nstdin={KEY}\nkey=none\n", calls)
        self.assertIn(f"push {REPO}:0.6.0-abc1234\nconfig={self.private}/docker-config\nstdin=\nkey=none\n", calls)
        self.assertEqual(calls.count(KEY), 1)
        self.assertFalse((self.private / "docker-config").exists())

    def test_a_refused_key_or_push_fails_and_removes_the_login(self):
        for flag, message, pushed in (("refuse", "The registry refused the key; nothing was pushed", False),
                                      ("fail", "The registry did not accept the image", True)):
            with self.subTest(flag):
                self.built()
                self.docker()
                (self.root / "calls").unlink(missing_ok=True)
                (self.root / flag).touch()
                os.environ[computer_image.REGISTRY_TOKEN] = KEY
                with self.assertRaises(ImageError) as raised:
                    self.run_quietly(computer_image.push)
                self.assertEqual(raised.exception.args[0], message)
                self.assertEqual("push " in (self.root / "calls").read_text(), pushed)
                self.assertFalse((self.private / "docker-config").exists())
                (self.root / flag).unlink()

    def test_push_refuses_an_image_built_for_another_repository(self):
        self.built()
        self.docker()
        (self.private / computer_image.RECORD).write_text(json.dumps({"repository": "registry.fly.io/other", "tag": "0.6.0-abc1234"}))
        os.environ[computer_image.REGISTRY_TOKEN] = KEY
        with self.assertRaises(ImageError):
            computer_image.push()
        self.assertFalse((self.root / "calls").exists())

    def test_the_key_is_accepted_with_or_without_its_scheme_and_nothing_else(self):
        for value in (KEY, "FlyV1 " + KEY, "  FlyV1  " + KEY + "\n"):
            self.assertEqual(registry_password(value), KEY)
        for value in ("", "FlyV1", "hello", "Bearer " + KEY, KEY + " extra", "FlyV1 fm2_a\nfm2_b"):
            with self.subTest(value=value), self.assertRaises(ImageError):
                registry_password(value)

    def test_the_repository_comes_from_the_event_file_and_is_one_name(self):
        self.assertEqual(repository(), REPO)
        for inputs in ({}, {"repository_name": "a/b"}, {"repository_name": "a:b"}, {"repository_name": "-a"},
                       {"repository_name": "A"}, {"repository_name": "a\nb"}, {"repository_name": 1}):
            Path(os.environ["GITHUB_EVENT_PATH"]).write_text(json.dumps({"inputs": inputs}))
            with self.subTest(inputs=inputs), self.assertRaises(ImageError):
                repository()
        del os.environ["GITHUB_EVENT_PATH"]
        with self.assertRaises(ImageError):
            repository()

    def test_each_step_refuses_another_steps_secret(self):
        self.assertIn(computer_image.REGISTRY_TOKEN, SECRET_NAMES)
        self.built()
        for function, args, secret in ((computer_image.fetch, ("0" * 40,), computer_image.REGISTRY_TOKEN),
                                       (computer_image.build, ("0" * 40,), computer_image.REGISTRY_TOKEN),
                                       (computer_image.build, ("0" * 40,), "MAY_APP_READ_KEY"),
                                       (computer_image.push, (), "MAY_APP_READ_KEY")):
            with self.subTest(step=function.__name__, secret=secret), mock.patch.dict(os.environ, {secret: "x"}), \
                    self.assertRaisesRegex(StoreError, "another release step"):
                function(*args)

    def test_fetch_takes_an_exact_main_commit_with_the_read_key(self):
        os.environ["MAY_APP_READ_KEY"] = "key"
        with mock.patch.object(computer_image.prepare, "fetch") as fetched:
            self.run_quietly(computer_image.fetch, "1" * 40)
        fetched.assert_called_once_with(self.source, computer_image.prepare.APP, "1" * 40, "key", self.private, "app",
                                        main_history=True)


class ComputerImageWorkflowTests(unittest.TestCase):
    def problems(self, old=None, new=None):
        text = (ROOT / WORKFLOW).read_text()
        if old is not None:
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        return static_check.computer_image_workflow_problems(text)

    def test_the_committed_workflow_passes(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(static_check.computer_image_key_problems(ROOT), [])
        self.assertEqual(static_check.computer_image_print_problems(ROOT), [])

    def test_every_change_to_it_is_flagged(self):
        build = "      - name: Build the image with no credential\n        env:\n"
        cleanup = "      - name: Remove private source, logs and the registry login\n"
        cases = {
            "the registry key in the build step": (build, build + "          MAY_FLY_COMPUTER_STAGING_TOKEN: ${{ secrets.MAY_FLY_COMPUTER_STAGING_TOKEN }}\n"),
            "a push trigger": ("on:\n", "on:\n  push:\n    branches: [main]\n"),
            "a write permission": ("permissions:\n  contents: read\n", "permissions:\n  contents: write\n"),
            "another environment": ("    environment: ${{ needs.admission.outputs.environment }}\n", "    environment: other\n"),
            "no recheck": ("        run: python3 -I -S -B tools/may_release/gate.py --action computer-image --source-sha \"$MAY_SOURCE_SHA\"\n      - name: Fetch",
                           "        run: 'true'\n      - name: Fetch"),
            # may-native-compile may have no reviewer (internal builds, 31 Dec); the registry key never goes there.
            "admitted as the shared build": ("gate.py --action computer-image --source-sha \"$MAY_SOURCE_SHA\"\n  image:",
                                             "gate.py --action compile --source-sha \"$MAY_SOURCE_SHA\"\n  image:"),
            "rechecked as the shared build": ("gate.py --action computer-image --source-sha \"$MAY_SOURCE_SHA\"\n      - name: Fetch",
                                              "gate.py --action compile --source-sha \"$MAY_SOURCE_SHA\"\n      - name: Fetch"),
            "admission skipped": ("        run: python3 -I -S -B tools/may_release/gate.py", "        run: true || python3 tools/may_release/gate.py"),
            "a step that shows the log": (cleanup, "      - run: cat \"$RUNNER_TEMP/may-private/computer-image-build.log\"\n" + cleanup),
            "a kept artifact": (cleanup, "      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4\n" + cleanup),
            "a cleanup that can be skipped": ("        if: always()\n", "        if: success()\n"),
            "a job env": ("    timeout-minutes: 45\n", "    timeout-minutes: 45\n    env:\n      CI: '1'\n"),
            "the repository in an env entry": (build, build + "          NAME: ${{ inputs.repository_name }}\n"),
            "a step that goes on after an error": (build, "      - name: Build the image with no credential\n        continue-on-error: true\n        env:\n"),
        }
        for name, (old, new) in cases.items():
            with self.subTest(change=name):
                self.assertTrue(self.problems(old, new))

    def test_no_other_workflow_may_hold_the_registry_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copytree(ROOT / ".github", root / ".github")
            other = root / ".github/workflows/native-compile-draft.yml"
            other.write_text(other.read_text() + "# ${{ secrets.MAY_FLY_COMPUTER_STAGING_TOKEN }}\n")
            self.assertEqual(len(static_check.computer_image_key_problems(root)), 1)


if __name__ == "__main__":
    unittest.main()
