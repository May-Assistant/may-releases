"""Backend failures, posted on the may-app pull request only (backend_unit.py --record-outcome, backend_unit_post.py,
backend-unit-pr.yml)."""

import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import backend_unit
import backend_unit_post as tool
from backend_unit_post import BackendPostError, comment_body
import static_check
from store import StoreError

SHA, OTHER = "a" * 40, "b" * 40
TOKEN = "github_pat_" + "D" * 50
WORKFLOW = ".github/workflows/backend-unit-pr.yml"
PULLS = "/repos/May-Assistant/may-app/pulls/42"
COMMENTS = "/repos/May-Assistant/may-app/issues/42/comments"
EDITS = "/repos/May-Assistant/may-app/issues/comments/"
BOT = {"type": "Bot", "login": "may-ci[bot]"}
PRIVATE = "PRIVATE-BACKEND-TEST-NAME-4b1d"
SECRET_TEXT = "PRIVATE-ASSERTION-TEXT-91f3"
STAGES_PASSED = dict.fromkeys(backend_unit.STAGES, "passed")


def recorded(result="failed", failures=None, total=None, stages=None, typecheck=None, tails=None, tests=None):
    entries = failures if failures is not None else [
        {"test": PRIVATE, "message": SECRET_TEXT, "at": "backend/test/private.test.ts:12:3"}]
    errors = typecheck if typecheck is not None else []
    outcome = {"result": result,
               "stages": stages or dict(STAGES_PASSED, tests="failed" if result == "failed" else "passed"),
               "tests": tests if tests is not None else [3, 2 if result == "failed" else 3, 1 if result == "failed" else 0, 0],
               "migrations": [2, 2], "shard": None}
    return outcome, {"failures": entries, "total": len(entries) if total is None else total, "typecheck": errors,
                     "typecheck_total": len(errors), "tails": tails or {}}


def pull(**changes):
    value = {"number": 42, "state": "open", "user": {"login": "lane-bot"},
             "base": {"ref": "main", "repo": {"full_name": "May-Assistant/may-app"}},
             "head": {"sha": SHA, "ref": "feature", "repo": {"full_name": "May-Assistant/may-app"}}}
    value.update(changes)
    return value


class CommentTests(unittest.TestCase):
    def test_a_failing_run_lists_each_failing_test_in_a_fence_with_the_marker(self):
        body = comment_body(SHA, "https://github.com/May-Assistant/may-releases/actions/runs/9", *recorded())
        self.assertIn("### May backend checks: failed", body)
        self.assertIn("| Test suite (`npm test`) | failed |", body)
        self.assertIn("| Migrations from scratch, twice | passed |", body)
        self.assertIn("Tests: 3 tests, 2 passed, 1 failed, 0 skipped.", body)
        self.assertIn("Migrations: 2 applied of 2 file(s).", body)
        self.assertIn("**1 failing test**", body)
        self.assertIn(f"{PRIVATE}\n    {SECRET_TEXT}\n    at backend/test/private.test.ts:12:3", body)
        self.assertIn(f"<!-- may-backend-unit-pr head={SHA} -->", body)
        self.assertIn("Run: https://github.com/May-Assistant/may-releases/actions/runs/9", body)
        self.assertTrue(body.endswith(tool.FOOTER))

    def test_type_errors_and_log_tails_are_fenced(self):
        outcome, failed = recorded(failures=[], typecheck=[{"at": "backend/src/x.ts:1:2", "code": "TS2322", "message": "``` no"}],
                                   tails={"install": ["npm ERR! one", "npm ERR! two"]})
        body = comment_body(SHA, None, outcome, failed)
        self.assertIn("**1 type error**.", body)
        self.assertIn("````text\nbackend/src/x.ts:1:2: TS2322: ``` no\n````", body)
        self.assertIn("Last lines of the install log:\n\n```text\nnpm ERR! one\nnpm ERR! two\n```", body)

    def test_a_pass_and_a_failure_with_no_detail(self):
        self.assertIn("### May backend checks: passed", comment_body(SHA, None, *recorded("passed", [])))
        body = comment_body(SHA, None, *recorded("failed", [], tests=None))
        self.assertIn("No detail was recorded for the failure", body)

    def test_more_failures_than_shown_and_a_body_cut_to_fit(self):
        outcome, failed = recorded(total=250)
        self.assertIn("Showing the first 1; 249 more not shown.", comment_body(SHA, None, outcome, failed))
        many = [{"test": "T " + "x" * 190, "message": "y" * 240, "at": None}] * 100
        tails = {stage: ["z" * 240] * 40 for stage in ("install", "typecheck", "migrations", "tests")}
        body = comment_body(SHA, None, *recorded(failures=many, tails=tails))
        self.assertLessEqual(len(body), tool.MAX_BODY)
        self.assertIn("more not shown", body)

    def test_a_shards_comment_says_which_shard_under_its_own_marker(self):
        outcome, failed = recorded("passed", [])
        outcome.update(shard=2, stages=dict(STAGES_PASSED, typecheck="elsewhere", migrations="elsewhere"))
        body = comment_body(SHA, None, outcome, failed, shard=2)
        self.assertIn(f"### May backend checks, shard 2 of {backend_unit.SHARDS}: passed", body)
        self.assertIn("| Typecheck (`npm run typecheck`) | runs in shard 1 |", body)
        self.assertIn(f"<!-- may-backend-unit-pr-shard-2-of-{backend_unit.SHARDS} head={SHA} -->", body)
        self.assertNotIn(f"<!-- may-backend-unit-pr head={SHA} -->", body)

    def test_an_inexact_sha_is_refused(self):
        with self.assertRaises(BackendPostError):
            comment_body("main", None, *recorded())


class PostTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name).resolve()
        (self.root / "may-private").mkdir()
        (self.root / "may-source").mkdir()
        self.write(*recorded())
        self.calls = []

    def tearDown(self):
        self.directory.cleanup()

    def write(self, outcome, failed):
        (self.root / "may-private" / backend_unit.OUTCOME).write_text(json.dumps(outcome))
        (self.root / "may-private" / backend_unit.FAILURES).write_text(json.dumps(failed))

    def api(self, pull_answer=None, comments=()):
        def call(method, path, payload, token):
            self.calls.append((method, path, payload))
            if method == "GET" and path == PULLS:
                return 200, pull_answer if pull_answer is not None else pull()
            if method == "GET" and path.startswith(COMMENTS):
                return 200, list(comments)
            if method == "POST" and path == COMMENTS:
                return 201, {}
            if method == "PATCH" and path.startswith(EDITS):
                return 200, {}
            raise AssertionError("unexpected call " + method + " " + path)
        return call

    def test_each_shard_posts_once_under_its_own_marker(self):
        outcome, failed = recorded("passed", [])
        outcome.update(shard=2, stages=dict(STAGES_PASSED, typecheck="elsewhere", migrations="elsewhere"))
        self.write(outcome, failed)
        other = {"body": f"<!-- may-backend-unit-pr-shard-1-of-{backend_unit.SHARDS} head={SHA} -->"}
        code, out = self.post(self.api(comments=[other]), shard=2)
        self.assertEqual(code, 0)
        self.assertEqual(out, "May backend checks passed; result posted to may-app #42\n")
        posted = [payload["body"] for method, _, payload in self.calls if method == "POST"]
        self.assertEqual(len(posted), 1)
        self.assertIn(f"may-backend-unit-pr-shard-2-of-{backend_unit.SHARDS} head={SHA}", posted[0])
        self.calls = []
        mine = {"id": 7, "body": f"<!-- may-backend-unit-pr-shard-2-of-{backend_unit.SHARDS} head={SHA} -->", "user": BOT}
        code, out = self.post(self.api(comments=[other, mine]), shard=2)
        self.assertFalse([c for c in self.calls if c[0] == "POST"])
        self.assertEqual([p for m, p, _ in self.calls if m == "PATCH"], [EDITS + "7"], "only its own shard's comment")

    def test_a_record_from_another_shard_or_with_misplaced_stages_is_refused(self):
        outcome, failed = recorded("passed", [])
        cases = {"another shard": dict(shard=3), "the whole suite": dict(shard=None),
                 "elsewhere in shard 1": dict(shard=1, stages=dict(STAGES_PASSED, typecheck="elsewhere")),
                 "tests elsewhere": dict(shard=2, stages=dict(STAGES_PASSED, tests="elsewhere"))}
        for case, changes in cases.items():
            with self.subTest(case=case):
                self.write(dict(outcome, **changes), failed)
                shard = 1 if case == "elsewhere in shard 1" else 2
                with self.assertRaises(BackendPostError):
                    self.post(self.api(), shard=shard)
                self.assertFalse([c for c in self.calls if c[0] == "POST"])

    def post(self, call, token=TOKEN, extra=None, shard=None):
        environ = {"RUNNER_TEMP": str(self.root), "PATH": os.environ.get("PATH", ""), "GITHUB_RUN_ID": "9",
                   "MAY_CI_APP_SLUG": "may-ci"}
        if token is not None:
            environ["MAY_APP_PR_COMMENT_TOKEN"] = token
        environ.update(extra or {})
        out = io.StringIO()
        with patch.dict(os.environ, environ, clear=True), patch("sys.stdout", out), \
                patch.object(tool, "head_revision", lambda checkout: SHA):
            code = tool.post(SHA, "42", call_api=call, shard=shard)
        return code, out.getvalue()

    def posted(self):
        return [payload["body"] for method, path, payload in self.calls if method == "POST"]

    def test_failures_are_posted_once_and_the_job_fails_with_a_fixed_line(self):
        code, out = self.post(self.api())
        self.assertEqual(code, 1)
        self.assertEqual(out, "May backend checks failed; 1 failing tests and 0 type errors posted to may-app #42\n")
        self.assertEqual(len(self.posted()), 1)
        self.assertIn(SECRET_TEXT, self.posted()[0])
        self.assertNotIn(SECRET_TEXT, out)

    def test_a_pass_is_posted_and_passes(self):
        self.write(*recorded("passed", []))
        code, out = self.post(self.api())
        self.assertEqual((code, out), (0, "May backend checks passed; result posted to may-app #42\n"))

    def test_without_the_token_nothing_is_posted_and_the_job_still_fails(self):
        code, out = self.post(self.api(), token=None)
        self.assertEqual(code, 1)
        self.assertIn("MAY_APP_PR_COMMENT_TOKEN is not set", out)
        self.assertEqual(self.calls, [])

    def test_the_step_summary_carries_verdicts_and_counts_only_with_or_without_the_token(self):
        for token in (None, TOKEN):
            with self.subTest(token=bool(token)):
                summary = self.root / "summary.md"
                summary.unlink(missing_ok=True)
                stages = dict(STAGES_PASSED, typecheck="failed", migrations="timeout", tests="failed")
                self.write(*recorded(stages=stages, typecheck=[{"at": "backend/x.ts:1:1", "code": "TS1", "message": SECRET_TEXT}]))
                self.post(self.api(), token=token, extra={"GITHUB_STEP_SUMMARY": str(summary)})
                self.assertEqual(summary.read_text(), "\n".join([
                    "### May backend checks: failed", "", "| Stage | Result |", "|---|---|",
                    "| toolchain | passed |", "| install | passed |", "| typecheck | failed |",
                    "| migrations | did not finish in time |", "| tests | failed |", "",
                    "Tests: 3 tests, 2 passed, 1 failed, 0 skipped.", "",
                    "1 failing tests and 1 type errors. Which ones goes only to the may-app pull request, never here."]) + "\n")
                self.assertNotIn(PRIVATE, summary.read_text())
                self.assertNotIn(SECRET_TEXT, summary.read_text())

    def test_a_run_with_no_test_summary_is_summarised_as_such(self):
        outcome, failed = recorded(stages=dict(STAGES_PASSED, install="failed", typecheck="not run", migrations="not run",
                                               tests="not run"))
        outcome["tests"] = None
        lines = tool.summary_lines(outcome, failed)
        self.assertIn("Tests: no test summary.", lines)
        self.assertIn("| tests | did not run |", lines)

    def test_a_rerun_edits_its_heads_earlier_comment_in_place(self):
        """Coordinator, 23 Dec: a re-run's result replaces the head's earlier one, so a pass is not left showing a
        failure; only the comment app's own comment is edited, and one already reading the result is left alone."""
        earlier = {"id": 7, "body": f"x <!-- {tool.MARKER} head={SHA} -->", "user": BOT}
        code, out = self.post(self.api(comments=[earlier]))
        self.assertEqual(code, 1)
        self.assertEqual(self.posted(), [])
        [(method, path, payload)] = [c for c in self.calls if c[0] == "PATCH"]
        self.assertEqual(path, EDITS + "7")
        self.assertIn(f"<!-- {tool.MARKER} head={SHA} -->", payload["body"])
        self.assertIn("May backend checks: this head's comment on may-app #42 is updated with this run's result", out)
        self.calls = []
        code, out = self.post(self.api(comments=[dict(earlier, body=payload["body"])]))
        self.assertEqual(code, 1)
        self.assertIn("already posted", out)
        self.assertEqual([c[0] for c in self.calls if c[0] != "GET"], [], "a comment already reading this result stays")
        # Review of may-releases #137: a person's or another app's comment quoting the marker is never edited.
        for user in ({"type": "User", "login": "may-ci[bot]"}, {"type": "Bot", "login": "x[bot]"}, {"login": "x"}):
            with self.subTest(user=user):
                self.calls = []
                self.post(self.api(comments=[dict(earlier, user=user)]))
                self.assertEqual((len(self.posted()), [c for c in self.calls if c[0] == "PATCH"]), (1, []))

    def test_the_android_lanes_marker_does_not_count(self):
        code, _ = self.post(self.api(comments=[{"body": f"x <!-- may-android-unit-pr head={SHA} -->"}]))
        self.assertEqual(len(self.posted()), 1)

    def test_a_moved_closed_or_forked_pull_request_gets_nothing(self):
        for case, answer in (("moved", pull(head={"sha": OTHER, "ref": "f", "repo": {"full_name": "May-Assistant/may-app"}})),
                             ("closed", pull(state="closed")),
                             ("fork", pull(head={"sha": SHA, "ref": "f", "repo": {"full_name": "someone/may-app"}}))):
            with self.subTest(case=case):
                self.calls = []
                with self.assertRaises(BackendPostError):
                    self.post(self.api(pull_answer=answer))
                self.assertEqual(self.posted(), [])

    def test_a_pass_on_a_moved_or_closed_pull_request_posts_nothing_and_still_passes(self):
        """Run 50946129503 (22 Dec): every check passed, but the pull request had a newer head by the post."""
        self.write(*recorded("passed", []))
        for case, answer in (("moved", pull(head={"sha": OTHER, "ref": "f", "repo": {"full_name": "May-Assistant/may-app"}})),
                             ("closed", pull(state="closed"))):
            with self.subTest(case=case):
                self.calls = []
                code, out = self.post(self.api(pull_answer=answer))
                self.assertEqual((code, out), (0, "May backend checks passed; the pull request is no longer open at the tested head, so "
                                                  "nothing was posted\n"))
                self.assertEqual(self.posted(), [])
        self.calls = []
        with self.assertRaises(BackendPostError, msg="a fork is still refused, pass or not"):
            self.post(self.api(pull_answer=pull(head={"sha": SHA, "ref": "f", "repo": {"full_name": "someone/may-app"}})))
        self.assertEqual(self.posted(), [])

    def test_a_body_holding_the_token_is_never_posted(self):
        outcome, failed = recorded(tails={"install": ["x " + TOKEN]})
        self.write(outcome, failed)
        with self.assertRaises(BackendPostError) as caught:
            self.post(self.api())
        self.assertIn("holds a credential", caught.exception.args[0])
        self.assertEqual(self.calls, [])

    def test_a_missing_or_malformed_record_is_refused(self):
        outcome, failed = recorded()
        entry = failed["failures"][0]
        cases = {
            "an unknown result": ({**outcome, "result": "maybe"}, failed),
            "a missing stage": ({**outcome, "stages": {"tests": "passed"}}, failed),
            "an unknown verdict": ({**outcome, "stages": {**outcome["stages"], "tests": "flaky"}}, failed),
            "a negative count": ({**outcome, "tests": [1, -1, 0, 0]}, failed),
            "a boolean count": ({**outcome, "tests": [True, 0, 0, 0]}, failed),
            "three counts": ({**outcome, "tests": [1, 1, 0]}, failed),
            "an extra field": (outcome, {**failed, "failures": [{**entry, "suite": "x"}]}),
            "a multi-line message": (outcome, {**failed, "failures": [{**entry, "message": "a\nb"}]}),
            "a too-long name": (outcome, {**failed, "failures": [{**entry, "test": "x" * 201}]}),
            "a total below the list": (outcome, {**failed, "total": 0}),
            "an unknown tail": (outcome, {**failed, "tails": {"toolchain": ["x"]}}),
            "a too-long tail": (outcome, {**failed, "tails": {"install": ["x"] * 41}}),
            "a malformed type error": (outcome, {**failed, "typecheck": [{"at": "x", "code": "TS1"}], "typecheck_total": 1}),
        }
        for case, (o, f) in cases.items():
            with self.subTest(case=case):
                self.write(o, f)
                self.calls = []
                with self.assertRaises(BackendPostError):
                    self.post(self.api())
                self.assertEqual(self.calls, [])
        (self.root / "may-private" / backend_unit.OUTCOME).unlink()
        with self.assertRaises(BackendPostError):
            self.post(self.api())

    def test_another_steps_secret_refuses_before_anything(self):
        for secret in ("MAY_APP_READ_KEY", "MAY_DS_READ_KEY", "MAY_APP_PR_READ_TOKEN"):
            with self.subTest(secret=secret), self.assertRaises(StoreError):
                self.post(self.api(), extra={secret: "x"})
        self.assertEqual(self.calls, [])

    def test_a_record_written_by_the_checks_is_accepted(self):
        source = self.root / "may-source"
        logs = {stage: self.root / "may-private" / name for stage, name in backend_unit.STAGES.items()}
        logs["install"].write_text("npm ERR! x\n")
        stages = dict(STAGES_PASSED, install="failed", typecheck="not run", migrations="not run", tests="not run")
        backend_unit.record_outcome(self.root / "may-private", source, logs, stages, None, None, False)
        code, out = self.post(self.api())
        self.assertEqual(code, 1)
        self.assertIn("Last lines of the install log", self.posted()[0])


class CliTests(unittest.TestCase):
    def test_a_refusal_prints_only_a_fixed_line(self):
        with tempfile.TemporaryDirectory() as raw:
            result = subprocess.run([sys.executable, "-I", "-S", "-B", tool.__file__, "--source-sha", SHA, "--pr-number", "42"],
                                    capture_output=True, env={"PATH": os.environ.get("PATH", ""), "RUNNER_TEMP": raw})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stderr.decode().strip(),
                         "May backend post stopped: No backend outcome is recorded; nothing was posted")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        shutil.copytree(static_check.ROOT / ".github", self.root / ".github")
        shutil.copytree(static_check.ROOT / "tools", self.root / "tools", ignore=shutil.ignore_patterns("__pycache__"))

    def tearDown(self):
        self.directory.cleanup()

    def flagged(self, relative, old, new, message, case):
        self.tearDown()
        self.setUp()
        path = self.root / relative
        text = path.read_text()
        self.assertIn(old, text, "mutation anchor not found: " + case)
        path.write_text(text.replace(old, new, 1))
        found = static_check.problems(self.root)
        self.assertTrue(any(message in problem for problem in found), (case, found))

    def test_the_post_step_holds_the_comment_token_alone(self):
        name = "backend-unit-pr.yml: "
        secret = name + "a secret or env entry other than"
        post_env = "          MAY_APP_PR_COMMENT_TOKEN: ${{ steps.ci-comment.outputs.token || secrets.MAY_APP_PR_COMMENT_TOKEN }}\n"
        checks_step = "      - name: Run the backend checks without any credential, printing only pass or fail and counts\n        env:\n"
        cases = {
            "the comment token on the checks": (checks_step, checks_step + post_env, secret),
            "GH_TOKEN on the post": (post_env, post_env + "          GH_TOKEN: ${{ github.token }}\n", secret),
            "a read key on the post": (post_env, post_env + "          MAY_APP_READ_KEY: ${{ secrets.MAY_APP_READ_KEY }}\n", secret),
            "the post without its token": (post_env, "", secret),
            "no post": ("      - name: Post the backend failures on the may-app pull request, never in this log\n", "      - name: Gone\n",
                        name + "backend's steps are not exactly"),
        }
        for case, (old, new, message) in cases.items():
            with self.subTest(case=case):
                self.flagged(WORKFLOW, old, new, message, case)

    def test_the_step_summary_formats_nothing_but_stage_names_verdicts_and_counts(self):
        message = "the step summary formats something other than fixed words, stage names and counts"
        row = "lines.append(f\"| {name} | {WORDS[outcome['stages'][name]]} |\")"
        cases = {
            "a failing test's name": (row, row + "\n    lines += [f\"{failed['failures'][0]['test']}\"]", message),
            "a raw count": ("{int(counts[0])}", "{counts[0]}", message),
            "a raw verdict": ("{WORDS[outcome['stages'][name]]}", "{outcome['stages'][name]}", message),
            "another loop": ("    for name in STAGES:\n        lines.append(f\"| {name} | {WORDS",
                             "    for name in failed['tails']:\n        lines.append(f\"| {name} | {WORDS", message),
            "the summary from outside write_summary": ("    write_summary(summary_lines(outcome, failed, shard))\n",
                                                       "    write_summary(summary_lines(outcome, failed, shard))\n    os.environ.get(\"GITHUB_STEP_SUMMARY\")\n",
                                                       "writes a GitHub Actions file"),
        }
        for case, (old, new, problem) in cases.items():
            with self.subTest(case=case):
                self.flagged("tools/may_release/backend_unit_post.py", old, new, problem, case)

    def test_the_post_tool_prints_only_fixed_lines_the_number_and_the_counts(self):
        posted = ('print(f"May backend checks failed; {int(total)} failing tests and {int(errors)} type errors posted to '
                  'may-app #{number}")')
        cases = {
            "a printed body": (posted, posted + "\n    print(body)", "prints something other than a fixed line"),
            "a printed failure": (posted, 'print(f"failed: {failed}")', "prints something other than a fixed line"),
            "a formatted refusal": ('raise BackendPostError("The tested checkout is not the dispatched commit; nothing was posted")',
                                    'raise BackendPostError("not " + str(checkout))', "printed error message is not one string literal"),
            "an exit built from data": ('raise SystemExit("May backend post stopped; check may-native-compile-pr, its secrets and the inputs") from None',
                                        'raise SystemExit("stopped: " + str(sys.exc_info()))', "exits with a message that is not a fixed literal"),
        }
        for case, (old, new, message) in cases.items():
            with self.subTest(case=case):
                self.flagged("tools/may_release/backend_unit_post.py", old, new, message, case)


if __name__ == "__main__":
    unittest.main()
