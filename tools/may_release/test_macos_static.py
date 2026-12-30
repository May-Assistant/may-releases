from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import static_check

ROOT = Path(__file__).resolve().parents[2]
TESTS = "macos-app-pr.yml"
BUILD = "macos-test-build.yml"
CHECKERS = {
    TESTS: static_check.macos_app_pr_workflow_problems,
    BUILD: static_check.macos_test_build_workflow_problems,
}


def workflow(name):
    return (ROOT / ".github/workflows" / name).read_text()


def expr(value):
    return "$" + "{{ " + value + " }}"


class MacosStaticTests(unittest.TestCase):
    def refused(self, name, old, new, message):
        text = workflow(name)
        self.assertIn(old, text)
        changed = text.replace(old, new, 1)
        found = CHECKERS[name](changed)
        self.assertTrue(any(message in problem for problem in found), (name, message, found))

    def each(self, old, new, message):
        for name in CHECKERS:
            with self.subTest(workflow=name, message=message):
                self.refused(name, old, new, message)

    def test_committed_workflows_pass(self):
        for name, check in CHECKERS.items():
            self.assertEqual(check(workflow(name)), [])
        self.assertFalse(any(p.startswith("macos-") for p in static_check.macos_control_problems(ROOT)))

    def test_dispatch_permissions_and_concurrency(self):
        message = "is not exactly the read-only manual dispatch"
        self.each("  workflow_dispatch:\n", "  pull_request:\n", message)
        self.each("\npermissions:\n  contents: read\n", "\npermissions:\n  contents: write\n", message)
        self.each("          - macos-26\n", "          - self-hosted\n", message)
        self.each("  cancel-in-progress: false", "  cancel-in-progress: true", message)

    def test_only_expected_jobs(self):
        self.each("\njobs:\n", "\njobs:\n  extra:\n    runs-on: ubuntu-24.04\n", "jobs are not exactly")

    def test_job_settings(self):
        message = "a job's runner, dependencies"
        self.each("    needs: [admission, pull]\n", "    needs: admission\n", message)
        self.each("    environment: " + expr("needs.admission.outputs.environment") + "\n", "", message)
        self.each("    timeout-minutes: 55\n", "    timeout-minutes: 120\n", message)
        self.each("    runs-on: " + expr("inputs.runner") + "\n", "    runs-on: self-hosted\n", message)

    def test_pinned_actions(self):
        self.each(static_check.CHECKOUT, "actions/checkout@v4", "actions are not exactly the pinned")

    def test_admission(self):
        text = workflow(TESTS)
        gate = 'gate.py --action compile-pr --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"\n'
        self.assertIn(gate, text)
        self.each(gate, gate.replace("compile-pr", "compile"), "admission does not run exactly")

    def test_pull_request_check_and_passphrase_precheck(self):
        message = "pull does not check exactly"
        self.each(" --check-pull", "", message)
        self.refused(BUILD, "macos_app.py check-passphrase", "macos_app.py test", message)

    def test_native_build_and_cleanup(self):
        message = "native does not exactly install"
        self.each("prepare.py --platform ios", "prepare.py --platform android", message)
        self.each("tools/may_release/toolchain.py age", "tools/may_release/toolchain.py node", message)
        self.refused(TESTS, "macos_app.py test", "macos_app.py archive", message)
        self.refused(BUILD, "macos_app.py encrypt", "macos_app.py archive", message)
        self.each("        if: always()\n", "        if: success()\n", message)

    def test_only_encrypted_artifacts(self):
        message = "does not transfer exactly the encrypted files"
        self.refused(BUILD, "/may-macos-app/May-mac-staging.zip.enc", "/may-private/May-mac-staging.zip", message)
        self.refused(BUILD, "retention-days: 3", "retention-days: 7", message)
        self.refused(BUILD, "steps.encrypt.outcome == 'success'", "true", message)
        self.each("/may-macos-errors-sealed/macos-errors.age", "/may-private/macos-app.log", message)
        self.each("steps.seal-errors.outcome == 'success'", "true", message)

    def test_step_order(self):
        for name in CHECKERS:
            text = workflow(name)
            start = text.index("      - name: Seal the errors")
            upload = text.index("      - name: Upload only the encrypted errors")
            end = text.index("      - name: Remove private source")
            changed = text[:start] + text[upload:end] + text[start:upload] + text[end:]
            # Each filtered list keeps its own order, but the upload now happens before sealing.
            with self.subTest(workflow=name):
                found = CHECKERS[name](changed)
                self.assertTrue(any("steps are out of order" in p for p in found), found)

    def test_post_job_is_separate(self):
        self.each("macos_errors.py post", "macos_app.py test", "post is not exactly the separate job")
        self.each("      - name: Remove the decrypted record\n",
                  "      - name: Remove the decrypted record\n        continue-on-error: true\n",
                  "post is not exactly the separate job")

    def test_secrets_stay_in_their_steps(self):
        for name in CHECKERS:
            text = workflow(name)
            mode = "test" if name == TESTS else "archive"
            build = "        run: python3 -I -S -B tools/may_release/macos_app.py " + mode + "\n"
            self.assertIn(build, text)
            added = "        env:\n          MAY_APP_READ_KEY: " + expr("secrets.MAY_APP_READ_KEY") + "\n"
            with self.subTest(workflow=name):
                found = CHECKERS[name](text.replace(build, added + build, 1))
                self.assertTrue(any("secrets or environment entries differ" in p for p in found), found)

    def test_commands(self):
        for name in CHECKERS:
            text = workflow(name)
            with self.subTest(workflow=name):
                changed = text + "      - name: Extra\n        run: echo unexpected\n"
                found = CHECKERS[name](changed)
                self.assertTrue(any("commands differ" in p for p in found), found)

    def test_no_summaries_or_carried_values(self):
        for name in CHECKERS:
            for token in ("GITHUB_STEP_SUMMARY", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT"):
                with self.subTest(workflow=name, token=token):
                    text = workflow(name)
                    found = CHECKERS[name](text + "      - name: " + token + "\n")
                    self.assertTrue(any("writes a step summary" in p for p in found), found)

    def test_no_content_outside_steps(self):
        for name in CHECKERS:
            with self.subTest(workflow=name):
                found = CHECKERS[name](workflow(name).replace("\njobs:\n", "\njobs:\n    stray: value\n", 1))
                self.assertTrue(any("has content outside" in p for p in found), found)

    def test_tokens(self):
        for name, check in CHECKERS.items():
            with self.subTest(workflow=name):
                text = workflow(name)
                found = check(text.replace("permission-pull-requests: write", "permission-contents: write"))
                self.assertTrue(found)
                self.assertEqual(static_check.WORKFLOW_MINTS[name],
                                 {"pull": ("ci-read",), "post": ("ci-comment",)})

    def test_repository_check_includes_both_workflows_and_missing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".github/workflows").mkdir(parents=True)
            for name in CHECKERS:
                (root / ".github/workflows" / name).write_text(workflow(name))
            self.assertEqual(static_check.macos_control_problems(root), [])
            for name in CHECKERS:
                path = root / ".github/workflows" / name
                path.write_text(workflow(name).replace("  workflow_dispatch:\n", "  push:\n"))
                self.assertTrue(static_check.macos_control_problems(root))
                path.unlink()
                self.assertIn(name + ": workflow is missing", static_check.macos_control_problems(root))
                path.write_text(workflow(name))
        with patch.object(static_check, "macos_control_problems", return_value=["Mac checker was called"]):
            # The existing repository check reports the Mac checker results too.
            self.assertIn("Mac checker was called", static_check.control_problems(ROOT))


if __name__ == "__main__":
    unittest.main()
