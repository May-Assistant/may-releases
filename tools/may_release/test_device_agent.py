"""Device-test agent scenarios (device-tests PR B): device_tests.py run and judge for agent rows, device_agent.py and
device_mcp.py. Claude Code, the emulator and staging are all faked; nothing here reaches the network."""

import base64
import datetime
import hashlib
import inspect
import io
import json
import os
import queue
import signal
import plistlib
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import urllib.error
from unittest.mock import patch

import device_agent
from device_agent import AgentError
import device_ios
import device_mcp
import device_tests
import publish
import review
import store
from test_device_tests import network_tripwire, STDIN, FakeRecorder, SHA, TOKEN
from test_renders import png


TRIPWIRE = network_tripwire()


def setUpModule():
    TRIPWIRE.start()


def tearDownModule():
    TRIPWIRE.stop()

OAUTH = "sk-ant-oat01-" + "o" * 40
MODEL = "claude-sonnet-5-5"


def record(outcome="completed", state="ok"):
    return {"state": state, "outcome": outcome, "summary": "saw it", "hierarchy": "text='x' | (1, 2)", "actions": 7}


class AgentRunTests(unittest.TestCase):
    """run then judge, for agent scenarios: a fresh session each, the tag, server truth, cleanup and the verdicts."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.source, self.private = self.root / "may-source", self.root / "may-private"
        (self.source / "android/app/build/outputs/apk/playground/debug").mkdir(parents=True)
        (self.source / device_tests.APK).write_bytes(b"apk")
        self.private.mkdir()
        self.env = {"RUNNER_TEMP": str(self.root), "MAY_TEST_SIGNIN_SECRET": "s" * 32,
                    "MAY_STAGING_API_URL": "https://staging-api.usemay.co", "PATH": "/usr/bin:/bin",
                    "CLAUDE_CODE_OAUTH_TOKEN": OAUTH, "MAY_DEVICE_TESTS_MODEL": MODEL, "GITHUB_RUN_ID": "39557415738"}

    def tearDown(self):
        self.directory.cleanup()

    def run_and_judge(self, records, judged, truth=(200, True), cleaned=3, env=None, selection="chat,notes,routines",
                      asked=None, exhausted=False, delivered=None, calls_left=None, fail_mint=(), noted=None,
                      made=None):
        calls, minted, seen = [], [], {}
        self.last_seen = seen

        def deliver(base, token, tag):
            seen.setdefault("delivered", []).append((token, tag))
            seen.setdefault("order", []).append(("read", token))
            return ["succeeded"]

        class Process:
            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

        def private(argv, log, *, cwd=None, env=None, check=True, timeout=None):
            calls.append(list(argv))
            return 0

        def screenshot(adb, env, path, log):
            path.write_bytes(png())
            return path.name

        failures = list(fail_mint)

        def mint(base, secret, fresh=False):
            status = failures.pop(0) if failures else None
            if status is not None:
                seen.setdefault("mint_failed", []).append(status)
                raise device_tests.MintFailed(status)
            if fresh and exhausted:
                seen.setdefault("refused", []).append(secret)
                raise (device_tests.FreshRefused if exhausted == "not fresh" else device_tests.FreshExhausted)("no")
            minted.append(secret if not fresh else "fresh")
            return TOKEN + str(len(minted))

        def delete(base, token):
            seen.setdefault("deleted", []).append(token)
            seen.setdefault("order", []).append(("delete", token))
            return token != TOKEN + "2"

        def agent(cli, goal, tag, device, work, token, model, seconds):
            # The agent's process never sees the staging secret or the OAuth token in this step's environment.
            seen.setdefault("environ", set(os.environ))
            seen.setdefault("seconds", []).append(seconds)
            seen.setdefault("devices", []).append(device)
            seen.setdefault("goals", []).append((goal, tag, token, model, cli))
            if isinstance(records[len(seen["goals"]) - 1], Exception):
                raise records[len(seen["goals"]) - 1]
            return records[len(seen["goals"]) - 1]

        def clean(base, token, since, tag):
            seen["cleanup"] = (token, since, tag)
            return cleaned

        def judge(cli, goal, tag, agent_record, work, token, model):
            seen.setdefault("judged", []).append((goal, tag, token, model))
            seen.setdefault("evidence", []).append(agent_record)
            answer = judged.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        environ = dict(self.env, **(env or {}))
        with patch.dict(os.environ, {k: v for k, v in environ.items() if v is not None}, clear=True), \
                patch("device_tests.boot", return_value=("/sdk/adb", Process(), {})), \
                patch("device_tests.emulator_down", return_value=False), \
                patch("device_tests.network_ready", return_value=4), \
                patch("device_tests.maestro", return_value=Path("/fake/maestro")), \
                patch("device_tests.flows.run_private", side_effect=private), \
                patch("device_tests.flows.sleep", side_effect=lambda s: seen.setdefault("slept", []).append(s)), \
                patch("device_tests.adb_shell", side_effect=lambda adb, env, log, line: calls.append(
                    [STDIN, *line.split()]) or 0), \
                patch("device_tests.flows.sdk", return_value=Path("/sdk")), \
                patch("device_tests.Recorder", FakeRecorder), patch("device_tests.screenshot", side_effect=screenshot), \
                patch("device_tests.head_revision", return_value=SHA), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.signed_out = []
            device_tests.run_scenarios(selection, minted=mint, checked=lambda *a: 200,
                                       revoked_by=lambda base, token: self.signed_out.append(token) or True,
                                       truth=lambda base, token, path, tag: truth,
                                       noted=noted or (lambda base, token, tag, note: (
                                           truth[0], "found" if truth[1] else "absent")),
                                       asked=asked or (lambda base, token, state, tag: truth),
                                       cleaned=clean, agent=agent, deleted_by=delete,
                                       delivered=delivered or deliver,
                                       calls_left=calls_left or (lambda base, token: 100),
                                       made=made or (lambda base, token, tag: seen.setdefault("chats", []).append(
                                           (token, tag, [argv[-1] for argv in calls if "start" in argv])) or True),
                                       install=lambda root: root / "may-claude" / "claude")
            self.assertNotIn("MAY_TEST_SIGNIN_SECRET", os.environ)
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", os.environ)
            run_out = out.getvalue()
            os.environ["CLAUDE_CODE_OAUTH_TOKEN"] = OAUTH
            device_tests.judge_scenarios(judged_by=judge)
            self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", os.environ)
        runs = list((self.root / device_tests.OUT).iterdir())
        report = json.loads((runs[0] / "android" / "report.json").read_text())
        return calls, minted, seen, report, run_out, out.getvalue()[len(run_out):]

    def test_each_agent_scenario_gets_a_fresh_session_the_tag_and_server_truth(self):
        calls, minted, seen, report, run_out, judge_out = self.run_and_judge(
            [record(), record(), record()], [("pass", "fine <b>"), ("pass", ""), ("pass", "")])
        self.assertEqual(minted, ["s" * 32] * 4, "one session per scenario, and one for the cleanup")
        starts = [argv for argv in calls if "start" in argv]
        self.assertEqual([argv[-1] for argv in starts], [TOKEN + "1", TOKEN + "2", TOKEN + "3"])
        self.assertEqual(len([argv for argv in calls if "force-stop" in argv]), 3)
        goals = seen["goals"]
        self.assertEqual([tag for _, tag, _, _, _ in goals],
                         ["qa-39557415738-a-chat", "qa-39557415738-a-notes", "qa-39557415738-a-routines"],
                         "each scenario's own tag (coordinator, 25 Oct)")
        self.assertEqual([tag for _, tag, _, _ in seen["judged"]],
                         ["qa-39557415738-a-chat", "qa-39557415738-a-notes", "qa-39557415738-a-routines"],
                         "the judge reads the goal with the same tag the agent had")
        self.assertEqual([(token, model) for _, _, token, model, _ in goals], [(OAUTH, MODEL)] * 3)
        self.assertTrue(all("{tag}" in goal for goal, *_ in goals), "the goal goes to the agent with its placeholder")
        self.assertNotIn("MAY_TEST_SIGNIN_SECRET", seen["environ"])
        self.assertNotIn("CLAUDE_CODE_OAUTH_TOKEN", seen["environ"])
        self.assertIn("cleanup", seen, "the test session's cleanup ran")
        self.assertEqual(seen["cleanup"][0], TOKEN + "4")
        self.assertEqual(seen["cleanup"][2], "qa-39557415738-a")
        self.assertRegex(seen["cleanup"][1], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual([row["verdict"] for row in report["scenarios"]], ["pass", "pass", "pass"])
        self.assertNotIn("reason", report["scenarios"][0])
        self.assertEqual(report["scenarios"][0]["server"], [{"get": "/v1/agents", "status": 200, "pass": True}],
                         "chat's succeeded delivery is its server truth")
        self.assertEqual(report["scenarios"][1]["server"], [{"get": "/v1/commitments", "status": 200, "pass": True}],
                         "notes' tagged task holds the note on the server")
        self.assertEqual(report["scenarios"][2]["server"], [{"get": "/v1/routines", "status": 200, "pass": True},
                                                            {"get": "/v1/agents", "status": 200, "pass": True}])
        self.assertEqual(report["scenarios"][0]["notes"], "fine <b>")
        self.assertEqual([row.get("agent") for row in report["scenarios"]],
                         [{"outcome": "completed", "actions": 7, "summary": "saw it", "hierarchy_failure": None,
                           "hierarchy_cause": None, "refusal_cause": None}] * 3,
                         "the agent's own account, sealed into the private report")
        self.assertNotIn("saw it", run_out + judge_out, "never in the public log")
        self.assertEqual(seen.get("delivered"), [(TOKEN + "1", "qa-39557415738-a-chat"),
                                                 (TOKEN + "3", "qa-39557415738-a-routines")],
                         "chat and routines send May a message: their messages are read with their own session")
        self.assertEqual([row.get("delivery") for row in report["scenarios"]],
                         [["succeeded"], None, ["succeeded"]])
        self.assertEqual(run_out.splitlines(), [
            "May device tests (android): emulator unknown (build unknown, graphics unknown), system image "
        "revision unknown",
            "May device tests (android): network ready after 4 s",
            # This may-app fixture has no onboarding subflow, so each agent starts from launch and the log says so.
            *[f"May device tests (android): {scenario}: may-app has no onboarding subflow; the agent starts from launch"
              for scenario in ("chat", "notes", "routines")],
            "May device tests (android): 3 scenarios ran; verdicts follow the judge step",
            "May device tests (android): the test session's cleanup removed 3 tagged items",
            "May device tests (android): 4 test sessions were signed out at their end"])
        self.assertEqual(self.signed_out, [TOKEN + "1", TOKEN + "2", TOKEN + "3", TOKEN + "4"],
                         "each scenario's shared session at its end, then the cleanup's: none outlives the run")
        self.assertEqual(judge_out.splitlines(), [
            "May device tests (android): chat: pass", "May device tests (android): notes: pass",
            "May device tests (android): routines: pass",
            "May device tests (android): 3 passed, 0 passed on screen alone (server checks not configured), 0 failed, "
            "0 skipped"])
        for secret in (TOKEN, OAUTH, "s" * 32, "saw it", "fine"):
            self.assertNotIn(secret, run_out + judge_out)
        self.assertEqual(json.loads((self.private / device_tests.VERDICTS).read_text()), ["pass", "pass", "pass"])

    def test_rate_limits_skip_and_never_pass(self):
        _, _, seen, report, _, _ = self.run_and_judge(
            [record(state="rate_limited", outcome=None), record(), record()],
            [("rate_limited", ""), ("pass", "")])
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("skipped", device_tests.RATE_LIMITED), ("skipped", device_tests.RATE_LIMITED), ("pass", None)])
        self.assertEqual(len(seen["judged"]), 2, "a rate-limited agent run is not judged")

    def test_blocked_unfinished_judge_fail_and_missing_truth_fail(self):
        _, _, _, report, _, _ = self.run_and_judge(
            [record(outcome="blocked"), record(outcome=None, state="timeout"), record()], [("fail", "no")])
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("fail", device_tests.BLOCKED), ("fail", device_tests.UNFINISHED), ("fail", None)])
        _, _, _, report, _, _ = self.reset_and(lambda: self.run_and_judge(
            [record(), record(), record()], [("pass", ""), ("error", ""), ("pass", "")], truth=(200, False)))
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("pass", None), ("fail", device_tests.NOT_JUDGED), ("fail", device_tests.NO_TRUTH)])

    def test_a_stray_step_of_the_agents_is_infra_and_counted_in_the_log(self):
        """Coordinator, 3 Nov: infra never counts as a pass, and the stray navigations are counted, for a trend."""
        _, _, _, report, _, judge_out = self.run_and_judge(
            [record(), record(), record()], [("fail", "a stray tap", "agent"), ("fail", "it moved", "app"),
                                             ("pass", "")])
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]][:2], [
            (device_tests.INFRA, device_tests.STRAY_NAVIGATION), ("fail", None)])
        self.assertIn("May device tests (android): 1 infra (the harness's failure, never May's)", judge_out)
        self.assertIn("May device tests (android): 1 of them agent stray navigation, every server check passed",
                      judge_out)
        self.assertNotIn("a stray tap", judge_out, "the judge's note stays in the sealed report")

    def test_a_judge_that_cannot_fill_its_goal_marks_that_row_alone(self):
        """Independent review of #176: a stored tag without its platform letter makes device_agent.filled raise; that
        row is not judged, and the step still judges the rest."""
        try:
            _, _, _, report, _, _ = self.run_and_judge(
                [record(), record(), record()], [("pass", ""), ValueError("The tag holds no platform letter"),
                                                 ("pass", "")])
        except ValueError:
            self.fail("one row's goal stopped the whole judge step")
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("pass", None), ("fail", device_tests.NOT_JUDGED), ("pass", None)])

    def test_each_chat_scenario_talks_in_a_chat_of_its_own_made_before_the_app_starts(self):
        """Coordinator, 26 Oct: every run wrote to the shared May chat, so one run's cards and replies met the next's.
        A row with "chat" gets its own chat, named with its tag, made with its own session before the app starts; the
        test session's cleanup removes it with the run's tag."""
        _, _, seen, report, run_out, _ = self.run_and_judge([record(), record(), record()], [("pass", "")] * 3)
        self.assertEqual(seen.get("chats"), [(TOKEN + "1", "qa-39557415738-a-chat", []),
                                         (TOKEN + "3", "qa-39557415738-a-routines", [TOKEN + "1", TOKEN + "2"])],
                         "chat and routines alone, each with its own session and tag, each before its app starts")
        self.assertTrue(seen["cleanup"][2] in "Android chat qa-39557415738-a-chat",
                        "the run's cleanup tag covers the chat")
        self.assertNotIn("qa-39557415738", run_out)
        refused = []
        _, _, seen, report, run_out, _ = self.reset_and(lambda: self.run_and_judge(
            [record()], [("pass", "")], made=lambda base, token, tag: refused.append(tag) or False))
        self.assertEqual(refused, ["qa-39557415738-a-chat", "qa-39557415738-a-routines"])
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", "skipped", device_tests.NO_CHAT), ("notes", "pass", None),
            ("routines", "skipped", device_tests.NO_CHAT)],
            "a scenario whose chat staging did not make never runs in the shared chat instead")
        self.assertEqual([tag for _, tag, *_ in seen["goals"]], ["qa-39557415738-a-notes"])
        self.assertEqual(sorted(self.signed_out), [TOKEN + str(n) for n in range(1, 5)],
                         "a skipped scenario's session is signed out all the same")

    def test_server_truth_counts_chats_delivery_and_never_passes_a_task_it_could_not_reach(self):
        """Coordinator, 25 Oct: chat's succeeded delivery is its server truth; notes' tagged task beyond the agenda's
        first page is unverified, never a pass; a fail on the screen or any read is a fail."""
        seen_notes = []

        def beyond(base, token, tag, note):
            seen_notes.append((token, tag, note))
            return 200, "beyond"

        _, _, _, report, run_out, judge_out = self.run_and_judge(
            [record(), record(), record()], [("pass", "")] * 3, noted=beyond)
        self.assertEqual(seen_notes, [(TOKEN + "2", "qa-39557415738-a-notes task",
                                       "qa-39557415738-a-notes note from the device test")],
                         "the notes read, with notes' own session, its task's title and the goal's words")
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", "pass", None), ("notes", device_tests.UNVERIFIED, device_tests.NOT_REACHED),
            ("routines", "pass", None)])
        self.assertEqual(report["scenarios"][1]["server"],
                         [{"get": "/v1/commitments", "status": 200, "pass": False, "unverified": True}])
        self.assertIn("May device tests (android): notes: unverified", judge_out)
        self.assertIn("May device tests (android): 1 could not be checked on the server (unverified, never a pass)",
                      judge_out)
        self.assertNotIn("note from the device test", run_out + judge_out, "the note's words are never printed")
        _, _, _, report, _, _ = self.reset_and(lambda: self.run_and_judge(
            [record(), record(), record()], [("pass", ""), ("fail", "no note on screen"), ("pass", "")], noted=beyond))
        self.assertEqual(report["scenarios"][1]["verdict"], "fail", "a fail on the screen outranks an unverified read")
        _, _, _, report, _, _ = self.reset_and(lambda: self.run_and_judge(
            [record(), record(), record()], [("pass", "")] * 3, noted=lambda *a: (200, "absent")))
        self.assertEqual((report["scenarios"][1]["verdict"], report["scenarios"][1]["reason"]),
                         ("fail", device_tests.NO_TRUTH), "a task the server does not hold is a fail")
        _, _, _, report, _, _ = self.reset_and(lambda: self.run_and_judge(
            [record(), record(), record()], [("pass", "")] * 3, delivered=lambda *a: None))
        self.assertEqual(report["scenarios"][0]["server"], [{"get": "/v1/agents", "status": 0, "pass": False}],
                         "chats that could not be read are no delivery truth")
        self.assertEqual(json.loads((self.private / device_tests.VERDICTS).read_text())[0], "fail")

    def test_the_judge_sees_delivery_codes_alone_and_a_failed_reply_is_never_a_pass(self):
        """Coordinator, 24 Oct: the server's record outranks the screen; a failed code can't be judged into a pass."""
        codes = iter([["failed (model_rejected_request)"], ["succeeded"]])
        _, _, seen, report, _, judge_out = self.run_and_judge(
            [record(), record(), record()], [("pass", "it replied"), ("pass", ""), ("pass", "")],
            delivered=lambda base, token, tag: next(codes))
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("fail", device_tests.DELIVERY_FAILED), ("pass", None), ("pass", None)])
        self.assertEqual([evidence.get("truth") for evidence in seen["evidence"]],
                         [["every tagged message this run sent has a succeeded reply: not confirmed"],
                          ["the task titled with the tag holds the goal's note and none of that title is left "
                           "open: confirmed"],
                          ["an item holding the tag is listed by GET /v1/routines: confirmed",
                           "May's question card in this run's tagged chat is answered: confirmed"]],
                         "the judge sees what each server read checked and how it came out")
        self.assertEqual([(evidence.get("sends"), evidence.get("delivery")) for evidence in seen["evidence"]],
                         [(True, ["failed (model_rejected_request)"]), (False, None), (True, ["succeeded"])],
                         "each scenario's own codes, and nothing for one that sends no message")
        self.assertIn("May device tests (android): chat: fail", judge_out)
        prompt = device_agent.JUDGE_PROMPT.format(goal="g", tag="t", outcome="completed", actions=1, summary="s",
                                                  hierarchy="h", delivery="succeeded", truth="t")
        self.assertIn("delivery codes only", prompt)
        self.assertIn("read when it finished", prompt)

    def test_the_recording_is_pulled_after_the_server_reads_and_diagnostics(self):
        """Run 40181517145 (coordinator, 25 Oct): the server reads come before any recording is pulled or
        converted; the recording itself is ended first, so the reads are not in it."""
        test = self

        class Fake:
            def __init__(self, adb, env):
                self.kept = self.anrs = self.crashes = self.network = 0
                self.dropped = {}

            def keep(self, folder, scenario, token, flow=b""):
                test.last_seen.setdefault("order", []).append(("diagnostics", token))

            def report(self, platform):
                pass

        class Ordered(FakeRecorder):
            def halt(self):
                test.last_seen.setdefault("order", []).append(("halt", self.scenario))

            def stop(self, folder):
                test.last_seen.setdefault("order", []).append(("pull", self.scenario))
                return super().stop(folder)

        with patch("device_tests.Diagnostics", Fake), patch("test_device_agent.FakeRecorder", Ordered):
            _, _, seen, report, _, _ = self.run_and_judge([record()], [("pass", "")], selection="chat")
        self.assertEqual([step for step, _ in seen.get("order", [])], ["halt", "read", "diagnostics", "pull"])
        self.assertEqual(report["scenarios"][0]["videos"], ["chat.mp4"])

    def test_each_platform_has_its_own_run_tag(self):
        with patch.dict(os.environ, {"GITHUB_RUN_ID": "39557415738"}):
            android, ios = device_tests.run_tag("android"), device_tests.run_tag("ios")
        self.assertEqual((android, ios), ("qa-39557415738-a", "qa-39557415738-i"))
        row = {"id": "notes"}
        self.assertNotIn(android, device_tests.scenario_tag(ios, row), "Android's cleanup never matches iOS's items")
        self.assertNotIn(ios, device_tests.scenario_tag(android, row))
        self.assertTrue(device_tests.holds(device_tests.scenario_tag(android, row) + " task",
                                           device_tests.scenario_tag(android, row)))
        self.assertFalse(device_tests.holds(device_tests.scenario_tag(ios, row) + " task",
                                            device_tests.scenario_tag(android, row)),
                         "run 40181517145: iOS's notes passed on Android's task")

    def test_diagnostics_wait_until_the_server_reads_are_done(self):
        """The security read of #108: a slow dumpsys must not spend the session the server reads still need."""
        test = self

        class Fake:
            def __init__(self, adb, env):
                self.kept = self.anrs = self.crashes = self.network = 0
                self.dropped = {}

            def keep(self, folder, scenario, token, flow=b""):
                test.last_seen.setdefault("order", []).append(("diagnostics", token))

        with patch("device_tests.Diagnostics", Fake):
            _, _, seen, _, _, _ = self.run_and_judge([record(), record(), record()],
                                                     [("pass", ""), ("pass", ""), ("pass", "")])
        order = seen["order"]
        reads = [token for step, token in order if step == "read"]
        self.assertEqual(len([step for step in order if step[0] == "diagnostics"]), 3)
        for token in reads:
            self.assertLess(order.index(("read", token)), order.index(("diagnostics", token)),
                            "each scenario's diagnostics after its own delivery read")

    def test_the_judges_note_is_stored_redacted(self):
        _, _, _, report, _, _ = self.run_and_judge(
            [record(), record(), record()],
            [("pass", "Saw the reply.\ntoken=abc123"), ("pass", ""), ("pass", "")])
        self.assertEqual(report["scenarios"][0].get("notes"), "Saw the reply.")

    def test_the_poll_scenarios_read_the_question_card_in_the_tagged_chat(self):
        asked = []

        def ask(base, token, state, tag):
            asked.append((state, tag))
            return (200, state == "answered")

        try:
            _, _, _, report, _, _ = self.run_and_judge([record(), record()], [("pass", ""), ("pass", "")],
                                                       selection="poll,poll-skip", asked=ask)
        except (KeyError, TypeError) as error:
            self.fail("a question truth row was not read as a question: " + type(error).__name__)
        self.assertEqual(asked, [("answered", "qa-39557415738-a-poll"), ("closed", "qa-39557415738-a-poll-skip"),
                                 ("answered", "qa-39557415738-a-poll-skip")])
        self.assertEqual([device.get("MAY_DEVICE_STEPS") for device in self.last_seen["devices"]], ["120", "120"],
                         "both have 120 to type slowly (run 40232904242: poll ran out at 80)")
        self.assertEqual([(row["verdict"], row.get("reason"), row["server"]) for row in report["scenarios"]], [
            ("pass", None, [{"get": "/v1/agents", "status": 200, "pass": True}]),
            (device_tests.INFRA, device_tests.STRAY_ANSWER,
             [{"get": "/v1/agents", "status": 200, "pass": False, "stray": True}])],
            "poll-skip's card answered, not skipped: the agent's stray answer (run 41358220544), never May's fail")

    def reset_and(self, again):
        import shutil
        shutil.rmtree(self.root / device_tests.OUT)
        for name in (device_tests.VERDICTS, device_tests.AGENTS):
            (self.private / name).unlink(missing_ok=True)
        return again()

    def test_a_switched_off_scenario_is_skipped_and_never_run(self):
        try:
            _, minted, seen, report, _, _ = self.run_and_judge([record(), record()], [("pass", ""), ("pass", "")],
                                                               env={"MAY_DEVICE_TESTS_SKIP": "routines, ../x,chat"})
        except IndexError:
            self.fail("a switched-off scenario ran")
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", "skipped", device_tests.SWITCHED_OFF), ("notes", "pass", None),
            ("routines", "skipped", device_tests.SWITCHED_OFF)])
        self.assertEqual(len(seen["goals"]), 1, "only notes ran")

    def test_each_agent_drives_for_its_rows_own_seconds_or_the_default(self):
        """Run 40290647340: onboarding took its whole agent time; its row now gives it 600 s (coordinator, 26 Oct)."""
        self.run_and_judge([record()] * 2, [("pass", "")] * 2, selection="chat,onboarding")
        self.assertEqual(self.last_seen["seconds"], [device_agent.AGENT_SECONDS, 600])

    def test_a_fresh_scenario_runs_on_its_own_account_and_deletes_it_with_its_own_session(self):
        _, minted, seen, report, run_out, _ = self.run_and_judge(
            [record()] * 3, [("pass", "")] * 3, env={device_tests.FRESH: "chat"})
        self.assertEqual(minted, ["fresh", "s" * 32, "s" * 32, "s" * 32],
                         "chat on a fresh account; notes and routines, and their run-wide cleanup, on the shared one")
        self.assertEqual(seen.get("deleted"), [TOKEN + "1"], "only chat's account, with chat's own session")
        self.assertEqual(seen["order"][:2], [("read", TOKEN + "1"), ("delete", TOKEN + "1")],
                         "chat's messages are read before its account is deleted")
        self.assertEqual(seen["cleanup"][0], TOKEN + "4")
        self.assertIn("May device tests (android): 1 fresh test accounts were deleted by their cleanup", run_out)

    def test_every_scenario_fresh_needs_no_shared_cleanup_and_counts_what_did_not_answer(self):
        _, minted, seen, report, run_out, _ = self.run_and_judge(
            [record()] * 3, [("pass", "")] * 3, env={device_tests.FRESH: "all"})
        self.assertEqual(minted, ["fresh"] * 3)
        self.assertEqual(seen.get("deleted"), [TOKEN + "1", TOKEN + "2", TOKEN + "3"])
        self.assertNotIn("cleanup", seen, "nothing ran on the shared account")
        self.assertEqual(run_out.splitlines()[-2:], [
            "May device tests (android): 2 fresh test accounts were deleted by their cleanup",
            "May device tests (android): 1 fresh test accounts' cleanup did not answer; staging sweeps them after 2 "
            "hours"])
        self.assertNotIn("the test session's cleanup", run_out)

    def test_used_up_fresh_accounts_skip_with_their_own_reason_and_never_fall_back_to_the_shared_one(self):
        try:
            _, minted, seen, report, run_out, _ = self.run_and_judge(
                [record()], [("pass", "")], env={device_tests.FRESH: "chat,routines"}, exhausted=True)
        except IndexError:
            self.fail("a scenario whose fresh account was refused ran anyway")
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", "skipped", device_tests.FRESH_EXHAUSTED), ("notes", "pass", None),
            ("routines", "skipped", device_tests.FRESH_EXHAUSTED)])
        self.assertEqual(len(seen.get("refused", [])), 1, "once used up, staging is not asked again")
        self.assertEqual(minted, ["s" * 32, "s" * 32], "notes and the cleanup alone, on the shared account")
        self.assertNotIn("deleted", seen)

    def test_unreadable_chats_leave_no_delivery_in_the_row(self):
        _, _, _, report, _, _ = self.run_and_judge([record()] * 3, [("pass", "")] * 3,
                                                   delivered=lambda base, token, tag: None)
        self.assertEqual([row.get("delivery") for row in report["scenarios"]], [None, None, None])

    def test_a_reply_that_is_not_fresh_is_never_used_or_deleted(self):
        try:
            _, minted, seen, report, run_out, _ = self.run_and_judge(
                [record()], [("pass", "")], env={device_tests.FRESH: "chat,routines"}, exhausted="not fresh")
        except IndexError:
            self.fail("a scenario whose fresh account was refused ran anyway")
        except device_tests.FreshRefused:
            self.fail("a reply that is not fresh stopped the run instead of skipping its scenario")
        self.assertEqual([(row["id"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", device_tests.NOT_FRESH), ("notes", None), ("routines", device_tests.NOT_FRESH)])
        self.assertEqual(len(seen.get("refused", [])), 1)
        self.assertNotIn("deleted", seen, "a session that is not on a fresh account never reaches delete_fresh")

    def test_a_fresh_account_is_deleted_when_its_scenario_stops_part_way(self):
        with self.assertRaises(OSError):
            self.run_and_judge([OSError("agent died")], [], env={device_tests.FRESH: "chat"}, selection="chat")
        self.assertEqual(self.last_seen.get("deleted"), [TOKEN + "1"], "the run's finally deleted chat's account")

    def test_a_run_that_stops_part_way_still_cleans_up_its_tag(self):
        """Independent review of #132: the tag cleanup ran only on completion, so a run that stopped part-way left its
        "<tag> chat" agents and items on the shared account. It runs in the finally, before the sessions are signed
        out."""
        with self.assertRaises(RuntimeError):
            self.run_and_judge([record(), RuntimeError("the emulator went away"), record()], [])
        seen = self.last_seen
        self.assertEqual(seen.get("cleanup", (None,))[0:3:2], (TOKEN + "3", "qa-39557415738-a"),
                         "the run's tag, with a session minted for the cleanup")
        self.assertIn(TOKEN + "3", self.signed_out, "and that session signed out by abandon after it")
        self.assertEqual([tag for _, tag, *_ in seen["goals"]], ["qa-39557415738-a-chat", "qa-39557415738-a-notes"])

    def test_an_agent_scenario_near_the_model_call_cap_is_skipped_and_never_run(self):
        read = []

        def left(base, token):
            read.append(token)
            return device_tests.MODEL_CALL_MARGIN - 1 if token == TOKEN + "1" else device_tests.MODEL_CALL_MARGIN

        try:
            _, minted, seen, report, _, _ = self.run_and_judge([record(), record()], [("pass", ""), ("pass", "")],
                                                               calls_left=left)
        except IndexError:
            self.fail("a scenario near the model-call cap ran")
        self.assertEqual(read, [TOKEN + "1", TOKEN + "2", TOKEN + "3"], "read with each scenario's own session")
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", "skipped", device_tests.MODEL_CAP), ("notes", "pass", None),
            ("routines", "pass", None)])
        self.assertEqual([goal[1] for goal in seen["goals"]], ["qa-39557415738-a-notes", "qa-39557415738-a-routines"],
                         "chat's agent never ran")

    def test_a_fresh_account_skipped_near_the_cap_is_deleted_then_and_there(self):
        try:
            _, _, seen, report, _, _ = self.run_and_judge(
                [record()], [("pass", "")], selection="chat,notes", env={device_tests.FRESH: "all"},
                calls_left=lambda base, token: 0 if token == TOKEN + "1" else 100)
        except IndexError:
            self.fail("a scenario near the model-call cap ran")
        self.assertEqual([row.get("reason") for row in report["scenarios"]],
                         [device_tests.MODEL_CAP, None])
        self.assertEqual(seen.get("deleted"), [TOKEN + "1", TOKEN + "2"],
                         "chat's fresh account is deleted when it is skipped, before notes' is minted")

    def test_a_mint_that_fails_once_is_retried_and_the_scenario_runs(self):
        try:
            _, minted, seen, report, _, _ = self.run_and_judge([record()] * 3, [("pass", "")] * 3,
                                                               fail_mint=(None, 502))
        except device_tests.DeviceTestsError as error:
            self.fail("a mint that failed once stopped the run: " + error.args[0])
        self.assertEqual(seen["mint_failed"], [502])
        self.assertEqual(seen.get("slept"), [device_tests.MINT_RETRY_SECONDS], "one pause, then the one retry")
        self.assertEqual([row.get("reason") for row in report["scenarios"]],
                         [None, None, None])

    def test_a_mint_that_fails_twice_skips_its_scenario_alone_and_the_report_is_kept(self):
        """Run 40077167994: one failed mint 50 minutes into the iOS run stopped it, and the report was lost."""
        try:
            _, _, seen, report, run_out, _ = self.run_and_judge([record()] * 2, [("pass", "")] * 2,
                                                                fail_mint=(None, 429, 429))
        except device_tests.DeviceTestsError as error:
            self.fail("a failed mint stopped the run: " + error.args[0])
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("chat", "pass", None), ("notes", "skipped", device_tests.MINT_FAILED),
            ("routines", "pass", None)])
        self.assertIn("May device tests (android): notes: staging did not mint a session (HTTP status 429, 0 for no "
                      "reply), twice; the scenario is skipped", run_out)
        self.assertEqual(len(seen["goals"]), 2, "notes' agent never ran")

    def test_a_skipped_scenario_leaves_no_session_for_the_next_one(self):
        """Coordinator, review of the mint fix: each scenario's session stays empty until its own mint succeeds."""
        import shutil
        # (fresh, failed mints in order, the sessions launched, the fresh accounts deleted)
        cases = (({}, (None, 503, 503), [TOKEN + "1", TOKEN + "2"], None),
                 ({device_tests.FRESH: "all"}, (None, 503, 503), [TOKEN + "1", TOKEN + "2"], [TOKEN + "1", TOKEN + "2"]),
                 ({device_tests.FRESH: "all"}, (None, None, 503, 503), [TOKEN + "1", TOKEN + "2"],
                  [TOKEN + "1", TOKEN + "2"]))
        for env, fails, launched, deleted in cases:
            shutil.rmtree(self.root / device_tests.OUT, ignore_errors=True)
            for name in (device_tests.VERDICTS, device_tests.AGENTS):
                (self.private / name).unlink(missing_ok=True)
            with self.subTest(fresh=bool(env), fails=fails):
                try:
                    calls, _, seen, _, _, _ = self.run_and_judge([record()] * 2, [("pass", "")] * 2, env=env,
                                                                 fail_mint=fails)
                except IndexError:
                    self.fail("a scenario whose session was not minted ran")
                starts = [argv[-1] for argv in calls if argv and argv[0] == STDIN and "start" in argv]
                self.assertEqual(starts, launched, "each scenario launches with its own session; a skipped one never does")
                self.assertEqual(seen.get("deleted"), deleted, "only the accounts actually minted are deleted, once each")

    def test_a_refused_secret_still_stops_the_run_and_says_its_status(self):
        import shutil
        for status in device_tests.MINT_FATAL:
            shutil.rmtree(self.root / device_tests.OUT, ignore_errors=True)
            for name in (device_tests.VERDICTS, device_tests.AGENTS):
                (self.private / name).unlink(missing_ok=True)
            with self.subTest(status=status):
                with self.assertRaises(device_tests.MintFailed) as stopped:
                    self.run_and_judge([record()] * 3, [("pass", "")] * 3, fail_mint=(status,))
                self.assertEqual(stopped.exception.args[0],
                                 f"The staging test session could not be minted (HTTP {status})")

    def test_a_cleanup_whose_session_is_not_minted_keeps_the_report(self):
        try:
            _, _, seen, report, run_out, _ = self.run_and_judge([record()] * 3, [("pass", "")] * 3,
                                                                fail_mint=(None, None, None, 503))
        except device_tests.DeviceTestsError as error:
            self.fail("the cleanup's failed mint stopped the run: " + error.args[0])
        self.assertNotIn("cleanup", seen, "no cleanup without a session")
        self.assertIn("the test session's cleanup did not answer; tagged items may remain", run_out)
        self.assertEqual(len(report["scenarios"]), 3)

    def test_a_cleanup_that_does_not_answer_is_said(self):
        _, _, _, _, run_out, _ = self.run_and_judge([record()] * 3, [("pass", "")] * 3, cleaned=None)
        self.assertIn("the test session's cleanup did not answer; tagged items may remain", run_out)

    def test_refusals(self):
        for env, message in (({"MAY_DEVICE_TESTS_MODEL": "gpt-5"}, "MAY_DEVICE_TESTS_MODEL is not a Claude model"),
                             ({"CLAUDE_CODE_OAUTH_TOKEN": None}, "CLAUDE_CODE_OAUTH_TOKEN is not set"),
                             ({"MAY_APP_RENDERS_WRITE_KEY": "x"}, "A secret for another release step")):
            with self.subTest(message=message):
                with self.assertRaises((AgentError, store.StoreError)) as refused:
                    self.run_and_judge([record()] * 3, [("pass", "")] * 3, env=env)
                self.assertIn(message, refused.exception.args[0])


def chat_server(chats, messages, agents_status=200):
    """A fake staging for the chat readers: GET /v1/agents, and each chat's messages oldest first, served page by page
    as the API does (?after=<seq>&limit=<n>, next_cursor the page's last seq). Each message gets its seq here."""
    import urllib.parse
    seen = []
    numbered = {path: [dict(m, seq=str(at + 1)) for at, m in enumerate(rows)] for path, rows in messages.items()}

    def get(request, timeout):
        url = urllib.parse.urlsplit(request.full_url)
        seen.append(url.path)
        if url.path == "/v1/agents":
            if agents_status != 200:
                raise urllib.error.HTTPError(request.full_url, agents_status, "no", {}, None)
            return FakeReply(json.dumps({"agents": chats}).encode())
        query = dict(urllib.parse.parse_qsl(url.query))
        after, limit = int(query.get("after", "0")), int(query.get("limit", "100"))
        page = [m for m in numbered.get(url.path, []) if int(m["seq"]) > after][:limit]
        return FakeReply(json.dumps({"messages": page, "next_cursor": page[-1]["seq"] if page else str(after)}).encode())
    return get, seen


class ServerTruthTests(unittest.TestCase):
    def test_the_note_is_read_from_the_task_titled_with_the_tag_which_is_left_closed(self):
        """may-app: GET /v1/commitments gives {commitments, next_cursor}, 200 to a page; a task's notes are its
        description, and a deleted (cancelled) task is still listed. Coordinator, 26 Oct: the note must be in the task
        titled exactly "<tag> task", and none of that title may be left open, so a note typed into another task (run
        40243708096's "file taxes") never passes."""
        tag, note = "qa-39557415738-notes task", "qa-39557415738-notes note from the device test"
        asked = []

        def get(pages, status=200):
            """pages: the Agenda's pages by cursor (None for the first)."""
            def reply(request, timeout):
                asked.append(request.full_url)
                if status != 200:
                    raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
                cursor = request.full_url.partition("?cursor=")[2] or None
                return FakeReply(json.dumps(pages[cursor]).encode())
            return reply

        mine = {"title": "qa-39557415738-notes task", "description": note, "status": "accepted"}
        other = {"title": "qa-39557415738-notes-old task", "description": note, "status": "cancelled"}
        taxes = {"title": "file taxes", "description": "keep receipts\n" + note, "status": "accepted"}
        one = lambda *tasks: {None: {"commitments": list(tasks), "next_cursor": None}}
        cases = ((one({"title": "file taxes", "description": None}, mine), 200, (200, "found")),
                 # Open (the reads come before the tag cleanup) or closed alike.
                 (one(dict(mine, status="cancelled")), 200, (200, "found")),
                 (one(dict(mine, status="completed")), 200, (200, "found")),
                 (one(dict(mine, title=" QA-39557415738-notes Task ")), 200, (200, "found")),
                 (one(dict(mine, description="qa-39557415738-notes note from the d")), 200, (200, "absent")),
                 (one(taxes), 200, (200, "absent")),
                 (one(dict(mine, title="qa-39557415738-notes task copy")), 200, (200, "absent")),
                 (one(other), 200, (200, "absent")),
                 ({None: {"commitments": [], "next_cursor": ""}}, 200, (200, "absent")),
                 (one(mine), 401, (401, "absent")),
                 ({None: [mine]}, 200, (200, "found")),
                 # The new task on a later page: the Agenda puts undated tasks last, oldest first.
                 ({None: {"commitments": [other, taxes], "next_cursor": "c2"},
                   "c2": {"commitments": [taxes], "next_cursor": "c3"},
                   "c3": {"commitments": [mine], "next_cursor": None}}, 200, (200, "found")),
                 ({None: {"commitments": [other], "next_cursor": "c2"},
                   "c2": {"commitments": [taxes], "next_cursor": None}}, 200, (200, "absent")))
        for pages, status, expected in cases:
            with self.subTest(pages=pages, status=status):
                self.assertEqual(device_tests.commitment_note("https://s", TOKEN, tag, note, get=get(pages, status)),
                                 expected)
        asked.clear()
        endless = {None: {"commitments": [other], "next_cursor": "c"}, "c": {"commitments": [other], "next_cursor": "c"}}
        self.assertEqual(device_tests.commitment_note("https://s", TOKEN, tag, note, get=get(endless)), (200, "beyond"),
                         "pages that never end are unverified, never a pass or a fail")
        self.assertEqual(len(asked), device_tests.MAX_AGENDA_PAGES)
        self.assertEqual(asked[:2], ["https://s/v1/commitments", "https://s/v1/commitments?cursor=c"])

    def test_a_goal_and_a_chat_name_say_the_tags_own_platform_in_words(self):
        """Run 41358220544: iOS's poll opened Android's chat, whose name differed from its own by one letter mid-tag."""
        goal = device_tests.scenarios("poll")[0]["goal"]
        for tag, platform, other in (("qa-41358220544-i-poll", "iOS", "Android"),
                                     ("qa-41358220544-a-poll", "Android", "iOS")):
            with self.subTest(tag=tag):
                filled = device_agent.filled(goal, tag)
                self.assertIn(f"open the chat named {platform} chat {tag},", filled)
                self.assertNotIn(f"{other} chat", filled)
                self.assertNotIn("{", filled)
        self.assertEqual(device_agent.filled("{tag} task", "anything"), "anything task",
                         "a text without {platform} needs no platform letter")
        for tag in ("qa-1-x-poll", "qa--a-poll", "xqa-1-a-poll", "qa-1-ab-poll", "poll"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                device_agent.filled(device_tests.CHAT_NAME, tag)
        self.assertEqual(device_agent.filled(device_tests.CHAT_NAME, "qa-1700000000-i"), "iOS chat qa-1700000000-i")

    def test_the_agent_and_the_judge_read_the_filled_goal(self):
        seen = []
        with patch.object(device_agent, "base_command", side_effect=lambda cli, goal, model: seen.append(goal) or
                          ["true"]), patch.object(device_agent.subprocess, "run",
                                                  side_effect=subprocess.TimeoutExpired("x", 1)):
            with tempfile.TemporaryDirectory() as work:
                device_agent.run_agent(Path("/cli"), device_tests.CHAT_GOAL, "qa-5-i-poll", {}, Path(work) / "w", "t",
                                       "m")
            with tempfile.TemporaryDirectory() as work:
                device_agent.judge(Path("/cli"), device_tests.CHAT_GOAL, "qa-5-a-poll", {}, Path(work) / "j", "t", "m")
        self.assertEqual(seen[0], "open the chat named iOS chat qa-5-i-poll")
        self.assertIn("open the chat named Android chat qa-5-a-poll", seen[1], "the judge reads the goal as given")

    def test_make_chat_posts_the_tagged_name_with_the_session_and_reads_its_id(self):
        seen = []

        def post(status, body):
            def answer(request, timeout):
                seen.append((request.full_url, request.get_method(), json.loads(request.data),
                             request.headers.get("Authorization")))
                if status >= 400:
                    raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
                reply = FakeReply(json.dumps(body).encode())
                reply.status = status
                return reply
            return answer

        tag = "qa-39557415738-a-chat"
        self.assertEqual(device_tests.make_chat("https://s", TOKEN, tag, post(201, {"agent": {"id": "a7"}})), "a7")
        self.assertEqual(seen, [("https://s/v1/agents", "POST", {"client_key": tag, "name": "Android chat " + tag},
                                 "Bearer " + TOKEN)], "the platform first, in words (run 41358220544)")
        seen.clear()
        device_tests.make_chat("https://s", TOKEN, "qa-39557415738-i-poll", post(201, {"agent": {"id": "a7"}}))
        self.assertEqual(seen[0][2]["name"], "iOS chat qa-39557415738-i-poll")
        self.assertTrue(device_tests.make_chat("https://s", TOKEN, tag, post(200, {"agent": {"id": "a7"}})),
                        "a repeat with the same key is the same chat")
        for status, body in ((201, {"agent": {}}), (201, {"agent": {"id": "../x"}}), (201, []), (403, {}),
                             (202, {"agent": {"id": "a7"}})):
            with self.subTest(status=status, body=body):
                self.assertIsNone(device_tests.make_chat("https://s", TOKEN, tag, post(status, body)))

    def test_the_chat_gets_its_untagged_first_message_over_the_api_before_the_agent_opens_it(self):
        """Run 40290647340: the iOS driver refused every act on the new chat's empty state; the chat now opens with a
        message the API sent (coordinator, 26 Oct)."""
        seen = []

        def post(answers):
            def answer(request, timeout):
                seen.append((request.full_url, request.get_method(), json.loads(request.data),
                             request.headers.get("Authorization")))
                status, body = answers.pop(0)
                if status >= 400:
                    raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
                reply = FakeReply(json.dumps(body).encode())
                reply.status = status
                return reply
            return answer

        tag, chat = "qa-39557415738-i-poll", "0f0e0d0c-0b0a-4908-8706-050403020100"
        self.assertIs(device_tests.open_chat("https://s", TOKEN, tag, post([(201, {"agent": {"id": chat}}),
                                                                             (202, {"message": {}})])), True)
        self.assertEqual([url for url, *_ in seen], ["https://s/v1/agents", f"https://s/v1/conversations/{chat}/messages"])
        self.assertEqual(seen[1], (f"https://s/v1/conversations/{chat}/messages", "POST",
                                   {"client_message_id": tag + "-first", "body": device_tests.FIRST_MESSAGE},
                                   "Bearer " + TOKEN))
        self.assertNotIn("qa-", device_tests.FIRST_MESSAGE, "untagged: no truth or delivery code counts it")
        self.assertEqual(device_tests.run_messages([{"text": device_tests.FIRST_MESSAGE}, {"text": "ready"},
                                                    {"text": "hello " + tag}], tag), [{"text": "hello " + tag}])
        self.assertIs(device_tests.open_chat("https://s", TOKEN, tag, post([(201, {"agent": {"id": chat}}),
                                                                             (200, {"replayed": True})])), True,
                      "a repeat with the same key is the same message")
        for answers, reason in (([(403, {})], (device_tests.NO_CHAT, 403)),
                                ([(201, {"agent": {"id": chat}}), (429, {})], device_tests.NO_FIRST),
                                ([(201, {"agent": {"id": chat}}), (201, {})], device_tests.NO_FIRST)):
            with self.subTest(answers=answers):
                seen.clear()
                self.assertEqual(device_tests.open_chat("https://s", TOKEN, tag, post(list(answers))), reason)
        self.assertIn(device_tests.NO_FIRST, publish.REASONS)

    def test_both_platforms_open_each_chat_with_its_first_message_by_default(self):
        for run in (device_tests.run_scenarios, device_ios.run_scenarios):
            with self.subTest(run=run.__module__):
                self.assertIs(inspect.signature(run).parameters["made"].default, device_tests.open_chat)

    def test_a_chat_without_its_first_message_skips_its_scenario_with_that_reason(self):
        for opened, reason, status in ((device_tests.NO_FIRST, device_tests.NO_FIRST, None),
                                       (False, device_tests.NO_CHAT, None),
                                       (device_tests.NO_CHAT, device_tests.NO_CHAT, None),
                                       ((device_tests.NO_CHAT, 400), device_tests.NO_CHAT, 400),
                                       ((device_tests.NO_CHAT, 0), device_tests.NO_CHAT, 0),
                                       ((device_tests.NO_CHAT, "x"), device_tests.NO_CHAT, 0),
                                       ((device_tests.NO_CHAT, 9999), device_tests.NO_CHAT, 0)):
            with self.subTest(opened=opened), patch("sys.stdout", io.StringIO()):
                entry = {}
                self.assertFalse(device_tests.own_chat({"chat": True, "id": "poll"}, entry, "https://s", TOKEN, "qa-1",
                                                       lambda base, token, tag: opened))
                self.assertEqual((entry["reason"], entry.get("chat_status")), (reason, status))

    def test_a_chat_staging_did_not_make_keeps_its_status_privately(self):
        """Run 41373739501: staging refused a 44-character chat name with a 400, and nothing said so."""
        def refused(status):
            def answer(request, timeout):
                if status == 0:
                    raise urllib.error.URLError("down")
                raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
            return answer
        for status in (400, 403, 0):
            with self.subTest(status=status):
                said = []
                self.assertIsNone(device_tests.make_chat("https://s", TOKEN, "qa-1-a-poll", refused(status), said))
                self.assertEqual(said, [status])
                self.assertEqual(device_tests.open_chat("https://s", TOKEN, "qa-1-a-poll", refused(status)),
                                 (device_tests.NO_CHAT, status))
        row = {"id": "poll", "title": "x", "verdict": "skipped", "reason": device_tests.NO_CHAT, "videos": [],
               "screenshots": [], "server": [], "chat_status": 400}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps({"device": "android", "scenarios": [row]}))
            _, rows = publish.device_report(path, set(), {"poll": "Poll"})
        self.assertNotIn("chat_status", rows[0], "the status stays in the private report alone")
        self.assertNotIn("400", json.dumps(rows))

    def test_every_chat_name_fits_stagings_forty_characters(self):
        """Run 41373739501: "Android test chat qa-41373739501-a-poll-skip" was 44 characters; staging takes 40 at most
        (may-app NAME_MAX_CHARS). Every chat row's name fits on its own platform, with the widest tag run_tag makes
        (independent review of #178: a 13-digit run id made Android's poll-skip 41)."""
        self.assertEqual(device_tests.CHAT_NAME_MAX, 40)

        def tag(platform, run):
            with patch.dict(os.environ, {"GITHUB_RUN_ID": run}), patch("device_tests.time.time", return_value=1e9):
                return device_tests.run_tag(platform)
        kept = [digits for digits in range(1, 26) if "9" * digits in tag("android", "9" * digits)]
        self.assertEqual(kept, list(range(5, 12)), "run ids of 5 to 11 digits are the tag's")
        self.assertEqual(tag("android", "9" * 13), "qa-1000000000-a", "a longer one takes the clock's seconds")
        longest = 0
        for platform in ("android", "ios"):
            rows = [row for row in device_tests.scenarios("all", platform) if row.get("chat")]
            self.assertTrue(rows)
            for run in ("9" * max(kept), "9" * 25):
                for row in rows:
                    with self.subTest(platform=platform, row=row["id"], run=len(run)):
                        name = device_agent.filled(device_tests.CHAT_NAME,
                                                   device_tests.scenario_tag(tag(platform, run), row))
                        longest = max(longest, len(name))
                        self.assertLessEqual(len(name), device_tests.CHAT_NAME_MAX, name)
        self.assertEqual(longest, 39, "Android's poll-skip with an 11-digit run id, the longest, is within it")

    def test_a_card_row_seeds_a_line_in_mays_chat_then_one_for_you_card(self):
        """N, 30 Oct: the blank-chat test opens May's chat from a For you card, so staging gives that chat a message and
        seeds the card (a suggestion, fresh accounts alone) before the app starts."""
        seen = []

        def post(answers):
            def answer(request, timeout):
                seen.append((request.full_url, request.get_method(), request.data and json.loads(request.data),
                             request.headers.get("Authorization")))
                status, body = answers.pop(0)
                if status >= 400:
                    raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
                reply = FakeReply(json.dumps(body).encode())
                reply.status = status
                return reply
            return answer

        tag, may = "qa-39557415738-i-chat-open-from-card", "0f0e0d0c-0b0a-4908-8706-050403020100"
        agents = {"agents": [{"id": "a-other", "is_primary": False}, {"id": may, "is_primary": True}]}
        self.assertIs(device_tests.open_card("https://s", TOKEN, tag, post([(200, agents), (202, {}),
                                                                             (201, {"items": [{"id": "i1"}]})])), True)
        self.assertEqual(seen, [
            ("https://s/v1/agents", "GET", None, "Bearer " + TOKEN),
            (f"https://s/v1/conversations/{may}/messages", "POST",
             {"client_message_id": tag + "-line", "body": device_tests.CARD_LINE.replace("{tag}", tag)}, "Bearer " + TOKEN),
            ("https://s/v1/auth/test-session/for-you", "POST", {"tag": tag, "kinds": ["suggestion"]}, "Bearer " + TOKEN)])
        two = {"agents": [{"id": may, "is_primary": True}, {"id": "b", "is_primary": True}]}
        # Each case carries the answers a wrongly taken later step would get, so taking it fails on the reason.
        later = [(202, {}), (201, {"items": [{"id": "i1"}]})]
        for answers, reason in (([(200, {"agents": [{"id": may}]}), *later], device_tests.NO_LINE),
                                ([(200, two), *later], device_tests.NO_LINE),
                                ([(401, {}), *later], device_tests.NO_LINE),
                                ([(200, agents), (429, {})], device_tests.NO_LINE),
                                ([(200, agents), (202, {}), (403, {"error": "fresh_only"})], device_tests.NO_CARD),
                                ([(200, agents), (202, {}), (201, {"items": []})], device_tests.NO_CARD),
                                ([(200, agents), (202, {}), (200, {"items": [{"id": "i1"}]})], device_tests.NO_CARD)):
            with self.subTest(answers=answers):
                self.assertEqual(device_tests.open_card("https://s", TOKEN, tag, post(list(answers))), reason)
        for entry_reason in (device_tests.NO_LINE, device_tests.NO_CARD):
            with self.subTest(reason=entry_reason), patch("sys.stdout", io.StringIO()):
                entry = {}
                self.assertFalse(device_tests.own_card({"card": True, "id": "c"}, entry, "https://s", TOKEN, "qa-1",
                                                       lambda base, token, tag: entry_reason))
                self.assertEqual(entry["reason"], entry_reason)
                self.assertIn(entry_reason, publish.REASONS)
        self.assertTrue(device_tests.own_card({"id": "chat"}, {}, "https://s", TOKEN, "qa-1", None),
                        "a row without a card stages none")
        self.assertIs(inspect.signature(device_ios.run_scenarios).parameters["carded"].default, device_tests.open_card)

    def test_the_first_look_at_the_chat_decides_a_card_rows_verdict(self):
        """N, 30 Oct: a message on screen when the chat opens passes; none then but some once scrolled is the bug."""
        record, judged = {"state": "ok", "outcome": "completed"}, ("pass", "")
        cases = (([{"shown": 3, "shot": None}], ("pass", None)),
                 ([{"shown": 2, "shot": None}, {"shown": 0, "shot": None}], ("pass", None)),
                 ([{"shown": 0, "shot": None}, {"shown": 4, "shot": None}], ("fail", device_tests.LOOK_SCROLLED)),
                 ([{"shown": 0, "shot": None}, {"shown": 0, "shot": None}], ("fail", device_tests.LOOK_EMPTY)),
                 ([{"shown": 0, "shot": None}], ("fail", device_tests.LOOK_EMPTY)),
                 ([], (device_tests.UNVERIFIED, device_tests.LOOK_UNREAD)),
                 (None, (device_tests.UNVERIFIED, device_tests.LOOK_UNREAD)))
        for looks, expected in cases:
            with self.subTest(looks=looks):
                found = device_tests.combined({"server": []}, dict(record, looks=looks), judged, look=True)
                self.assertEqual((found["verdict"], found["reason"]), expected)
        self.assertEqual(device_tests.combined({"server": []}, dict(record, looks=[]), judged)["verdict"], "ui-pass",
                         "a row without a card is judged as before")
        self.assertEqual(device_tests.combined({"server": []}, dict(record, looks=[{"shown": 3}]), ("fail", ""),
                                               look=True)["verdict"], "fail", "the judge still has to pass it")
        for reason in (device_tests.LOOK_SCROLLED, device_tests.LOOK_EMPTY, device_tests.LOOK_UNREAD):
            self.assertIn(reason, publish.REASONS)

    def test_the_card_row_is_fresh_ios_only_and_opens_the_seeded_card(self):
        rows = {row["id"]: row for row in device_tests.scenarios("all", "ios")}
        card = rows["chat-open-from-card"]
        self.assertEqual((card["card"], card["fresh"], card["platforms"], card["truth"]), (True, True, ["ios"], []))
        self.assertIn(device_tests.CARD_GOAL, card["goal"])
        self.assertNotIn("chat-open-from-card", [row["id"] for row in device_tests.scenarios("all", "android")])
        self.assertEqual(list(rows)[-2:], ["chat-open-from-card", "onboarding"], "onboarding still runs last")
        listed = json.loads(device_tests.SCENARIOS.read_text())
        for change in ({"fresh": False}, {"platforms": ["android", "ios"]}, {"truth": [{"get": "/v1/inbox"}]},
                       {"card": "yes"}, {"chat": True}, {"goal": card["goal"].replace("tap the Chat tab", "tap the Tasks tab")}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "scenarios.json"
                path.write_text(json.dumps([dict(row, **change) if row["id"] == card["id"] else row for row in listed]))
                with patch("device_tests.SCENARIOS", path), self.assertRaises(device_tests.DeviceTestsError):
                    device_tests.scenarios("all", "ios")

    def test_tidy_removes_only_whole_leftover_note_lines_from_file_taxes(self):
        """Coordinator, 26 Oct: earlier notes runs left their lines in the shared account's "file taxes" task."""
        note = "qa-40243708096-i-notes note from the device test"
        text = "\n".join(["Gather W-2s", note, note + ". " + note.upper(), "  " + note + "  ",
                          "call the accountant about " + note, "qa-1 notes", ""])
        kept, removed, mixed = device_tests.tidy_lines(text)
        self.assertEqual((kept, removed, mixed),
                         ("\n".join(["Gather W-2s", "call the accountant about " + note, "qa-1 notes", ""]), 3, 1))

    def test_tidy_removes_notes_glued_into_one_line_with_a_stray_character_or_two(self):
        """Run 40290565440: the leftover was two notes glued into one line, with a stray character between them; it was
        kept as mixed (coordinator, 26 Oct). A line goes when its notes leave at most MAX_STRAY other characters."""
        glued = ".qa-40063426822 note from the device testkqa-40057045702 note from the device test"
        three = " ".join(f"qa-{n} note from the device test." for n in (1, 2, 3))
        for line, gone in ((glued, True), (glued + " ", True), (three, True), ("xy" + glued, False),
                           (glued + " ok", False), ("Pay: qa-1 note from the device test", False),
                           ("ab", False), ("qa-1 note", False)):
            with self.subTest(line=line):
                kept, removed, mixed = device_tests.tidy_lines("Gather W-2s\n" + line)
                self.assertEqual((kept, removed, mixed),
                                 ("Gather W-2s", 1, 0) if gone else
                                 ("Gather W-2s\n" + line, 0, int("note from the device test" in line)))

    def test_tidy_saves_the_glued_line_away(self):
        glued = ".qa-40063426822 note from the device testkqa-40057045702 note from the device test"
        agenda = {"/v1/commitments": {"commitments": [
            {"id": "11111111-1111-1111-1111-111111111111", "title": "file taxes", "revision": 9,
             "description": "Gather W-2s\n" + glued, "status": "accepted"}], "next_cursor": None}}
        saved = []

        def patch_(request, timeout):
            saved.append(json.loads(request.data))
            return FakeReply(b"{}")

        counts = device_tests.tidy_notes("https://s", TOKEN, get=lambda request, timeout: FakeReply(
            json.dumps(agenda["/v1/commitments"]).encode()), post=patch_)
        self.assertEqual((saved, counts), ([{"expected_revision": 9, "description": "Gather W-2s"}],
                                           {"tasks": 1, "lines": 1, "mixed": 0, "saved": 1, "failed": 0}))

    def test_tidy_reads_every_page_and_saves_at_each_revision(self):
        note = "qa-40243708096-i-notes note from the device test"
        agenda = {"/v1/commitments": {"commitments": [
                      {"id": "11111111-1111-1111-1111-111111111111", "title": "File taxes ", "revision": 4,
                       "description": "  Gather W-2s  \n" + note, "status": "accepted"},
                      {"id": "44444444-4444-4444-4444-444444444444", "title": "file taxes", "revision": 7,
                       "description": note + "\n  ", "status": "accepted"},
                      {"id": "22222222-2222-2222-2222-222222222222", "title": "qa-1 task", "revision": 1,
                       "description": note}], "next_cursor": "p2"},
                  "/v1/commitments?cursor=p2": {"commitments": [
                      {"id": "33333333-3333-3333-3333-333333333333", "title": "file taxes", "revision": 2,
                       "description": "only mine"}], "next_cursor": None}}
        asked, saved = [], []

        def get(request, timeout):
            asked.append(request.full_url[len("https://s"):])
            return FakeReply(json.dumps(agenda[asked[-1]]).encode())

        def patch_(status):
            def answer(request, timeout):
                saved.append((request.full_url, request.get_method(), json.loads(request.data)))
                if status != 200:
                    raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
                return FakeReply(b"{}")
            return answer

        counts = device_tests.tidy_notes("https://s", TOKEN, get=get, post=patch_(200))
        self.assertEqual(asked, ["/v1/commitments", "/v1/commitments?cursor=p2"], "every page of the Agenda")
        self.assertEqual(saved, [("https://s/v1/commitments/11111111-1111-1111-1111-111111111111", "PATCH",
                                  {"expected_revision": 4, "description": "  Gather W-2s  "}),
                                 ("https://s/v1/commitments/44444444-4444-4444-4444-444444444444", "PATCH",
                                  {"expected_revision": 7, "description": None})],
                         "the file taxes tasks alone, at their revisions, with their own lines kept as they were "
                         "(independent review of #132: no trimming), and none when only whitespace is left")
        self.assertEqual(counts, {"tasks": 3, "lines": 2, "mixed": 0, "saved": 2, "failed": 0})
        saved.clear()
        self.assertEqual(device_tests.tidy_notes("https://s", TOKEN, get=get, post=patch_(409))["failed"], 2)
        self.assertIsNone(device_tests.tidy_notes("https://s", TOKEN, get=lambda r, timeout: (_ for _ in ()).throw(
            urllib.error.HTTPError(r.full_url, 401, "no", {}, None)), post=patch_(200)))

    def test_the_tidy_step_prints_counts_and_signs_its_session_out(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environ = {"RUNNER_TEMP": directory.name, "MAY_TEST_SIGNIN_SECRET": "s" * 32,
                   "MAY_STAGING_API_URL": device_tests.STAGING_BASE, "PATH": "/usr/bin"}
        signed_out = []
        counts = {"tasks": 1, "lines": 3, "mixed": 1, "saved": 1, "failed": 0}
        with patch.dict(os.environ, environ, clear=True), patch("sys.stdout", new_callable=io.StringIO) as out:
            device_tests.tidy(minted=lambda base, secret: TOKEN, tidied=lambda base, token: counts,
                              revoked_by=lambda base, token: signed_out.append(token) or True)
            self.assertNotIn("MAY_TEST_SIGNIN_SECRET", os.environ)
        self.assertEqual(out.getvalue(), "May device tests: 1 file taxes tasks found; 3 leftover note lines removed "
                                         "from 1 of them, 0 not saved; 1 mixed lines kept\n")
        self.assertEqual(signed_out, [TOKEN])
        for answer, message in ((None, "The Agenda could not be read"), (dict(counts, failed=1), "could not be saved")):
            with self.subTest(answer=answer), patch.dict(os.environ, environ, clear=True), \
                    patch("sys.stdout", new_callable=io.StringIO), self.assertRaisesRegex(device_tests.DeviceTestsError, message):
                device_tests.tidy(minted=lambda base, secret: TOKEN, tidied=lambda base, token: answer,
                                  revoked_by=lambda base, token: signed_out.append(token) or True)
        self.assertEqual(signed_out, [TOKEN] * 3, "signed out whatever the tidy found")

    def test_a_delivery_truth_records_whether_every_tagged_message_succeeded(self):
        row = {"driver": "agent", "goal": "Send this message: hi {tag}", "server": [], "truth": [{"delivery": "succeeded"}]}
        for codes, expected in ((["succeeded", "succeeded"], (200, True)), (["succeeded", "failed (x)"], (200, False)),
                                ([device_tests.NONE_STORED], (200, False)), ([], (200, False)), (None, (0, False))):
            with self.subTest(codes=codes):
                entry = {"server": []}
                device_tests.server_reads(row, entry, "https://s", TOKEN, "qa-1-chat", None, None, None,
                                          lambda base, token, tag: codes, None)
                self.assertEqual(entry["server"], [{"get": "/v1/agents", "status": expected[0], "pass": expected[1]}])
                self.assertEqual(entry.get("delivery"), codes)

    def test_a_skipped_card_the_agent_answered_itself_is_a_stray_answer_never_mays_fail(self):
        """M and the coordinator, 3 Nov (run 41358220544): poll-skip's agent tapped a choice, so nothing was checked."""
        row = {"driver": "agent", "goal": "x {tag}", "server": [], "truth": [{"question": "closed"}]}
        for states, expected in ((("answered",), [{"get": "/v1/agents", "status": 200, "pass": False, "stray": True}]),
                                 (("closed",), [{"get": "/v1/agents", "status": 200, "pass": True}]),
                                 ((), [{"get": "/v1/agents", "status": 200, "pass": False}])):
            with self.subTest(states=states):
                entry, asked = {"server": []}, []
                device_tests.server_reads(row, entry, "https://s", TOKEN, "qa-1-poll-skip", None, None,
                                          lambda base, token, state, tag: asked.append(state) or (200, state in states),
                                          lambda base, token, tag: None, None)
                self.assertEqual(entry["server"], expected)
        self.assertEqual(asked, ["closed", "answered"], "answered is asked only when closed was not found")
        verdict = device_tests.combined({"server": expected[:0] + [{"get": "/v1/agents", "status": 200, "pass": False,
                                                                     "stray": True}]},
                                        {"outcome": "completed"}, ("fail", ""))
        self.assertEqual(verdict, {"verdict": device_tests.INFRA, "reason": device_tests.STRAY_ANSWER})
        row = {"driver": "agent", "goal": "x {tag}", "server": [], "truth": [{"question": "answered"}]}
        entry = {"server": []}
        device_tests.server_reads(row, entry, "https://s", TOKEN, "qa-1-poll", None, None,
                                  lambda base, token, state, tag: (200, False), lambda base, token, tag: None, None)
        self.assertNotIn("stray", entry["server"][0], "poll's own card has no stray answer to find")
        goal = next(row["goal"] for row in device_tests.scenarios("all", "android") if row["id"] == "poll-skip")
        self.assertIn("never tap the card or any of its choices", goal)
        self.assertIn("the only things you tap from here on are the message field and the send button", goal)

    def test_an_agents_own_stray_step_with_every_server_check_passed_is_infra_on_either_platform(self):
        """Coordinator, 3 Nov (run 41623657138's iOS poll-skip): the agent's stray tap opened another chat."""
        record = {"outcome": "completed", "actions": 25}
        passed = {"server": [{"get": "/v1/agents", "status": 200, "pass": True},
                             {"truth": "closed", "pass": True}], "delivery": ["succeeded", "succeeded"]}
        verdict = device_tests.combined(passed, record, ("fail", "a stray tap opened another chat", "agent"), sends=True)
        self.assertEqual(verdict, {"verdict": device_tests.INFRA, "reason": device_tests.STRAY_NAVIGATION})
        self.assertTrue(device_tests.STRAY_NAVIGATION.startswith("agent stray navigation"))
        self.assertIn(device_tests.STRAY_NAVIGATION, publish.REASONS)
        self.assertNotEqual(verdict["verdict"], "pass", "never a pass")

    def test_an_untagged_item_touched_is_always_a_fail_never_infra_or_a_pass(self):
        """Coordinator, 6 Nov (run 84's iOS notes): the agent opened an existing, untagged task in the shared account,
        which belongs to a real person, and backed out. The judge's stray untagged fails the run whatever else held."""
        record = {"outcome": "completed", "actions": 25}
        passed = {"server": [{"get": "/v1/agents", "status": 200, "pass": True}], "delivery": ["succeeded"]}
        for judged in (("pass", "goal reached", "untagged"), ("fail", "opened another task", "untagged")):
            for run in (record, dict(record, typing_failed=True), {"outcome": "blocked", "actions": 3}):
                with self.subTest(judged=judged[0], run=run):
                    verdict = device_tests.combined(passed, run, judged, sends=True)
                    self.assertEqual(verdict, {"verdict": "fail", "reason": device_tests.UNTAGGED_TOUCHED})
        self.assertIn(device_tests.UNTAGGED_TOUCHED, publish.REASONS)
        self.assertIn("untagged", device_agent.STRAYS)
        self.assertEqual(json.loads(device_agent.JUDGE_SCHEMA)["properties"]["stray"]["enum"], list(device_agent.STRAYS))
        prompt = device_agent.JUDGE_PROMPT.format(goal="g", tag="qa-7-notes", outcome="completed", actions=1,
                                                  summary="s", hierarchy="h", delivery="d", truth="t")
        self.assertIn("whose name does not contain qa-7-notes and that the goal does not name", prompt)
        self.assertIn("never open, edit or delete a task, chat, card or other item whose name does not contain qa-7",
                      device_agent.AGENT_PROMPT.format(tag="qa-7"))

    def test_an_app_caused_navigation_or_a_failed_check_still_fails(self):
        record = {"outcome": "completed", "actions": 25}
        passed = {"server": [{"get": "/v1/agents", "status": 200, "pass": True}], "delivery": ["succeeded"]}
        for case, entry, judged, run in (
                ("the app navigated on its own", passed, ("fail", "it opened by itself", "app"), record),
                ("nothing strayed", passed, ("fail", "wrong", "none"), record),
                ("no stray word", passed, ("fail", "wrong"), record),
                ("a server check failed", {"server": [{"get": "/v1/agents", "status": 500, "pass": False}],
                                           "delivery": ["succeeded"]}, ("fail", "x", "agent"), record),
                ("an unverified check", {"server": [{"truth": "t", "pass": False, "unverified": True}],
                                         "delivery": ["succeeded"]}, ("fail", "x", "agent"), record),
                ("no server check", {"server": [], "delivery": ["succeeded"]}, ("fail", "x", "agent"), record),
                ("no action taken", passed, ("fail", "x", "agent"), dict(record, actions=0))):
            with self.subTest(case=case):
                self.assertEqual(device_tests.combined(entry, run, judged)["verdict"], "fail")
        failed_delivery = {"server": [{"get": "/v1/agents", "status": 200, "pass": True}], "delivery": ["failed"]}
        self.assertEqual(device_tests.combined(failed_delivery, record, ("fail", "x", "agent"), sends=True),
                         {"verdict": "fail", "reason": device_tests.DELIVERY_FAILED}, "a reply that failed stays a fail")

    def test_a_typing_failure_is_infra_whatever_the_judge_said(self):
        for judged in (("pass", ""), ("fail", "the message was cut")):
            with self.subTest(judged=judged):
                self.assertEqual(device_tests.combined({"server": [], "delivery": ["succeeded"]},
                                                       {"outcome": "blocked", "typing_failed": True}, judged, sends=True),
                                 {"verdict": device_tests.INFRA, "reason": device_tests.TYPING_FAILED})
        for reason in (device_tests.TYPING_FAILED, device_tests.STRAY_ANSWER):
            self.assertIn(reason, publish.REASONS)

    def test_tagged_finds_the_tag_anywhere_in_the_reply_case_insensitively(self):
        def get(body):
            return lambda request, timeout: FakeReply(json.dumps(body).encode())

        tag = "qa-39557415738"
        self.assertEqual(device_tests.tagged("https://s", TOKEN, "/v1/routines", tag,
                                             get=get({"routines": [{"name": "QA-39557415738 stretch"}]})), (200, True))
        self.assertEqual(device_tests.tagged("https://s", TOKEN, "/v1/routines", tag,
                                             get=get({"routines": [{"name": "stretch"}]})), (200, False))

    def test_question_truth_finds_the_card_in_the_runs_own_chat_alone(self):
        tag = "qa-39557415738"
        question = {"id": "m2", "kind": "question", "question": {"state": "answered", "answer": {"choice_id": "c1"}}}

        server = chat_server

        get, seen = server([{"id": "may", "name": "May"}, {"id": "a7", "name": "Week " + tag}],
                           {"/v1/conversations/a7/messages": [{"kind": "text", "text": "Ask me, tag " + tag}, question]})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, True))
        self.assertEqual(seen, ["/v1/agents", "/v1/conversations/a7/messages"])
        get, seen = server([{"id": "may", "name": "May"}],
                           {"/v1/conversations/may/messages": [{"kind": "text", "text": tag}, question]})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, False),
                         "independent review of #132: with no chat of its own listed, May's shared chat is never read")
        self.assertEqual(seen, ["/v1/agents"])
        get, _ = server([{"id": "may", "name": "May"}], {"/v1/conversations/may/messages": [question]})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, False),
                         "a question in a chat without the tag is someone else's")
        closed = {"id": "m3", "kind": "question", "question": {"state": "closed"}}
        get, _ = server([{"id": "a7", "name": tag + " chat"}],
                        {"/v1/conversations/a7/messages": [{"kind": "text", "text": tag}, closed, question]})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, False),
                         "coordinator, 26 Oct: the first card after the run's message is the one judged, never a later "
                         "one")
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "closed", tag, get=get), (200, True))
        get, seen = server([{"id": "may", "name": "May"}, {"id": "a7", "name": tag + " chat"}],
                           {"/v1/conversations/may/messages": [{"kind": "text", "text": tag}, question],
                            "/v1/conversations/a7/messages": [{"kind": "text", "text": tag}]})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, False),
                         "with a chat of its own, a card in May's shared chat is never the run's")
        self.assertEqual(seen, ["/v1/agents", "/v1/conversations/a7/messages"])
        get, seen = server([{"id": "../../v1/account", "name": tag}], {})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, False))
        self.assertEqual(seen, ["/v1/agents"], "an id that is not a plain id is never put in a path")

    def test_delete_fresh_posts_with_the_session_and_reads_account_deleted(self):
        seen = {}

        def post(body):
            def answer(request, timeout):
                seen.update(url=request.full_url, body=request.data, auth=request.headers.get("Authorization"))
                return FakeReply(json.dumps(body).encode())
            return answer

        self.assertTrue(device_tests.delete_fresh("https://s", TOKEN, post({"account_deleted": True})))
        self.assertEqual(seen, {"url": "https://s/v1/auth/test-session/cleanup", "body": b"{}", "auth": "Bearer " + TOKEN})
        for body in ({"account_deleted": "yes"}, {"chats": 1}, []):
            self.assertFalse(device_tests.delete_fresh("https://s", TOKEN, post(body)))

        def refused(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "no", {}, None)

        self.assertFalse(device_tests.delete_fresh("https://s", TOKEN, refused))

    def test_one_scenarios_delivery_codes_never_count_another_scenarios_messages(self):
        """Coordinator, 25 Oct (run 40138900610): poll-skip's codes held poll's two messages as well, so a failed poll
        would fail poll-skip too. Each scenario's tag is its own, and a tag is matched as a whole word."""
        run = "qa-40138900610"
        poll, skip = device_tests.scenario_tag(run, {"id": "poll"}), device_tests.scenario_tag(run, {"id": "poll-skip"})
        self.assertEqual((poll, skip), ("qa-40138900610-poll", "qa-40138900610-poll-skip"))
        mixed = [
            {"author": "user", "text": "Ask me one question, tag " + poll, "latest_run": {"status": "failed"}},
            {"author": "user", "text": "Ask me one question, tag " + skip, "latest_run": {"status": "succeeded"}},
            {"author": "user", "text": "I will answer myself: apples, " + skip + ".", "latest_run": {"status": "succeeded"}}]
        # Each reads its own chat alone; "<poll> chat" is not named with poll-skip's tag, nor the other way round.
        get, _ = chat_server([{"id": "p", "name": poll + " chat"}, {"id": "k", "name": skip + " chat"}],
                             {"/v1/conversations/p/messages": mixed, "/v1/conversations/k/messages": mixed})
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, skip, get=get), ["succeeded", "succeeded"])
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, poll, get=get), ["failed"],
                         "poll's tag is a prefix of poll-skip's, yet never matches it")

    def test_a_tag_is_held_only_as_a_whole_word(self):
        for text, held in (("tag qa-1-poll", True), ("(qa-1-poll)", True), ("QA-1-POLL.", True), ("qa-1-poll\n", True),
                           ("tag qa-1-poll-skip", False), ("xqa-1-poll", False), ("qa-1-polls", False),
                           ("qa-1-poll_2", False)):
            with self.subTest(text=text):
                self.assertEqual(device_tests.holds({"body": [text]}, "qa-1-poll"), held)
        self.assertTrue(device_tests.holds("qa-1-poll-skip task", "qa-1-poll-skip"))

    def test_message_codes_are_each_tagged_user_messages_run_status_and_error_code(self):
        tag = "qa-39557415738"

        server = chat_server

        may = [{"id": "may", "name": "May"}, {"id": "a7", "name": "Week " + tag}]
        get, seen = server(may, {
            "/v1/conversations/may/messages": [
                {"author": "user", "text": "Hello " + tag, "latest_run": {"status": "failed", "error_code": "model_cap_reached"}},
                {"author": "may", "text": "Reply " + tag, "latest_run": {"status": "succeeded"}},
                {"author": "user", "text": "untagged", "latest_run": {"status": "failed", "error_code": "other"}}],
            "/v1/conversations/a7/messages": [
                {"author": "user", "text": "Plan " + tag, "latest_run": {"status": "succeeded", "error_code": None}},
                {"author": "user", "text": "Again " + tag},
                {"author": "user", "text": "Odd " + tag, "latest_run": {"status": "Sent!", "error_code": "<b>"}}]})
        codes = device_tests.message_codes("https://s", TOKEN, tag, get=get)
        self.assertEqual(sorted(codes), sorted(["succeeded", "no run", "unknown"]),
                         "coordinator, 26 Oct: the run's own chat alone, never May's shared one beside it")
        self.assertEqual(set(seen), {"/v1/agents", "/v1/conversations/a7/messages"})
        get, seen = server(may[:1], {"/v1/conversations/may/messages": [
            {"author": "user", "text": "Hello " + tag, "latest_run": {"status": "failed", "error_code": "model_cap_reached"}}]})
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, tag, get=get), [device_tests.NONE_STORED],
                         "independent review of #132: with no chat of its own, May's shared chat is never read")
        for text in ("Hello", "Plan", "Sent!", "<b>", "other"):
            self.assertNotIn(text, json.dumps(codes), "codes alone leave the reader")
        get, _ = server(may, {"/v1/conversations/may/messages": [{"author": "user", "text": "untagged"}]})
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, tag, get=get), [device_tests.NONE_STORED],
                         "no tagged message at all in the chats read")
        get, _ = server(may, {}, agents_status=401)
        self.assertIsNone(device_tests.message_codes("https://s", TOKEN, tag, get=get))
        many = [{"author": "user", "text": tag, "latest_run": {"status": "queued"}}] * 30
        get, _ = server(may, {"/v1/conversations/a7/messages": many})
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, tag, get=get),
                         ["queued"] * device_tests.MAX_DELIVERY)
        get, seen = server([{"id": "../../v1/account", "name": tag}], {})
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, tag, get=get), [device_tests.NONE_STORED])
        self.assertEqual(seen, ["/v1/agents"], "an id that is not a plain id is never put in a path")

    def test_model_calls_left_reads_the_state_counts_alone(self):
        seen = []

        def state(body, status=200):
            def get(request, timeout):
                seen.append((request.full_url, request.headers.get("Authorization")))
                if status != 200:
                    raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
                return FakeReply(json.dumps(body).encode())
            return get

        self.assertEqual(device_tests.model_calls_left("https://s", TOKEN, state(
            {"agents": 1, "model_calls": {"used": 120, "limit": 150}})), 30)
        self.assertEqual(seen, [("https://s/v1/auth/test-session/state", "Bearer " + TOKEN)])
        for body in ({"agents": 1}, {"model_calls": {"used": "3", "limit": 150}}, {"model_calls": {"used": 3}},
                     {"model_calls": {"used": -1, "limit": 150}}, {"model_calls": {"used": 1, "limit": 0}},
                     {"model_calls": {"used": True, "limit": 150}}, {"model_calls": [1, 2]}, []):
            with self.subTest(body=body):
                self.assertIsNone(device_tests.model_calls_left("https://s", TOKEN, state(body)))
        self.assertIsNone(device_tests.model_calls_left("https://s", TOKEN, state({}, status=404)),
                          "a staging without the state read runs the scenarios")

    def test_only_an_agent_scenario_short_of_the_margin_is_near_the_cap(self):
        agent, maestro = {"id": "chat", "driver": "agent"}, {"id": "sign-in", "driver": "maestro"}
        margin = device_tests.MODEL_CALL_MARGIN
        for row, left, near in ((agent, margin - 1, True), (agent, margin, False), (agent, None, False),
                                (agent, -5, True), (maestro, 0, False)):
            with self.subTest(row=row["id"], left=left):
                self.assertIs(device_tests.near_model_cap(row, "https://s", TOKEN, lambda base, token: left), near)

    def test_the_readers_page_through_a_long_chat_to_this_runs_messages(self):
        """Run 40087626039: May replied, yet "none stored", because only a chat's first 100 messages were read."""
        tag = "qa-40087626039"
        history = [{"author": "user" if at % 2 else "may", "kind": "chat", "body": f"older message {at}"}
                   for at in range(450)]
        old_card = {"author": "may", "kind": "question", "body": "Pick one", "question": {"state": "answered"}}
        ours = [{"author": "user", "kind": "chat", "body": "This is device test " + tag,
                 "latest_run": {"status": "succeeded", "error_code": None}},
                {"author": "may", "kind": "chat", "body": "Done."}]
        chat = [{"id": "c1", "name": tag + " chat"}]
        get, seen = chat_server(chat,
                                {"/v1/conversations/c1/messages": history[:200] + [old_card] + history[200:] + ours})
        self.assertEqual(device_tests.message_codes("https://s", TOKEN, tag, get=get), ["succeeded"])
        self.assertEqual(seen.count("/v1/conversations/c1/messages"), 3, "453 messages: two pages of 200 and one of 53")
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, False),
                         "an older run's answered card, before this run's first tagged message, never passes")
        card = {"author": "may", "kind": "question", "body": "Which?", "question": {"state": "answered"}}
        get, _ = chat_server(chat, {"/v1/conversations/c1/messages": history + ours + [card]})
        self.assertEqual(device_tests.question_truth("https://s", TOKEN, "answered", tag, get=get), (200, True))

    def test_paging_stops_at_a_cursor_that_does_not_move_and_at_the_page_cap(self):
        calls = []

        def stuck(request, timeout):
            calls.append(request.full_url)
            page = [{"author": "user", "body": "x", "seq": "5"}] * device_tests.MESSAGE_PAGE
            return FakeReply(json.dumps({"messages": page, "next_cursor": "0"}).encode())

        status, messages = device_tests.chat_messages("https://s", TOKEN, "may", stuck)
        self.assertEqual((status, len(calls)), (200, 1), "a cursor that does not move ends the read")
        calls.clear()
        count = iter(range(1, 10 ** 6))

        def endless(request, timeout):
            calls.append(request.full_url)
            seq = str(next(count) * device_tests.MESSAGE_PAGE)
            page = [{"author": "user", "body": "x", "seq": seq}] * device_tests.MESSAGE_PAGE
            return FakeReply(json.dumps({"messages": page, "next_cursor": seq}).encode())

        device_tests.chat_messages("https://s", TOKEN, "may", endless)
        self.assertEqual(len(calls), device_tests.MAX_MESSAGE_PAGES, "never more than MAX_MESSAGE_PAGES reads")
        self.assertIn("?after=0&limit=200", calls[0])

    def test_cleanup_sends_since_and_tag_and_counts(self):
        seen = {}

        def post(request, timeout):
            seen.update(url=request.full_url, body=json.loads(request.data), auth=request.headers.get("Authorization"))
            return FakeReply(json.dumps({"chats": 1, "tasks": 0, "notes": 2, "routines": 1, "for_you": 0,
                                         "approvals_expired": 2, "skipped": 5}).encode())

        self.assertEqual(device_tests.cleanup("https://s", TOKEN, "2026-10-21T08:00:00Z", "qa-12345678", post=post), 6,
                         "removed items and expired test approvals; skipped ones are not counted")
        self.assertEqual(seen, {"url": "https://s/v1/auth/test-session/cleanup", "auth": "Bearer " + TOKEN,
                                "body": {"since": "2026-10-21T08:00:00Z", "tag": "qa-12345678"}})


class FakeReply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def fake_cli_package(binary=b"\x7fELF fake"):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        info = tarfile.TarInfo(review.CLI_MEMBER)
        info.size = len(binary)
        archive.addfile(info, io.BytesIO(binary))
    return stream.getvalue()


class AgentRunnerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_install_checks_the_pinned_sha512(self):
        package = fake_cli_package()
        digest = "sha512-" + base64.b64encode(hashlib.sha512(package).digest()).decode()
        with patch("device_agent.CLI_SHA512", digest):
            binary = device_agent.install(self.root, fetch=lambda url: package)
        self.assertEqual(binary.read_bytes(), b"\x7fELF fake")
        binary.unlink()
        with self.assertRaises(AgentError):
            device_agent.install(self.root, fetch=lambda url: package + b"x")
        self.assertFalse(binary.exists())

    def run_agent(self, stdout, result=None):
        seen = {}

        def run(command, cwd, env, stdout, stderr, stdin, timeout):
            seen.update(command=command, cwd=cwd, env=env, timeout=timeout)
            stdout.write(json.dumps(stdout_json).encode())
            if result is not None:
                config = json.loads((Path(command[command.index("--mcp-config") + 1])).read_text())
                Path(config["mcpServers"]["device"]["env"]["MAY_DEVICE_AGENT_RESULT"]).write_text(json.dumps(result))

        stdout_json = stdout
        with patch.dict(os.environ, {"PATH": "/usr/bin", "MAY_TEST_SIGNIN_SECRET": "s" * 32,
                                     "GITHUB_TOKEN": "g" * 20}, clear=True), \
                patch("device_agent.subprocess.run", side_effect=run):
            found = device_agent.run_agent(Path("/cli/claude"), "Do {tag} now", "qa-12345678",
                                           {"MAY_DEVICE_PLATFORM": "android", "MAY_DEVICE_ADB": "/sdk/adb",
                                            "MAY_DEVICE_SERIAL": "emulator-5554"}, self.root / "agent", OAUTH, MODEL)
        return found, seen

    def test_the_agent_has_only_the_device_server_and_only_the_oauth_token(self):
        found, seen = self.run_agent({"type": "result", "subtype": "success", "is_error": False, "num_turns": 9},
                                     {"outcome": "completed", "summary": "ok", "hierarchy": "h", "actions": 12})
        self.assertEqual(found, {"state": "ok", "outcome": "completed", "summary": "ok", "hierarchy": "h",
                                 "actions": 12, "hierarchy_failure": None, "hierarchy_cause": None,
                                 "refusal_cause": None})
        for stored, kept in (("snapshot timeout", "snapshot timeout"), ("lost connection", "lost connection"),
                             ("Connection refused at 10.0.0.1", None), (7, None)):
            with self.subTest(cause=stored):
                found, _ = self.run_agent({"type": "result", "subtype": "success", "is_error": False, "num_turns": 9},
                                          {"outcome": "blocked", "summary": "s", "hierarchy": "", "actions": 1,
                                           "hierarchy_cause": stored, "refusal_cause": stored})
                self.assertEqual((found["hierarchy_cause"], found["refusal_cause"]), (kept, kept), "fixed words alone")
        for stored, kept in (("no idle state", "no idle state"), ("adb failed", "adb failed"),
                             ("<script>", None), (7, None)):
            with self.subTest(stored=stored):
                found, _ = self.run_agent({"type": "result", "subtype": "success", "is_error": False},
                                          {"outcome": "completed", "summary": "ok", "actions": 1,
                                           "hierarchy_failure": stored})
                self.assertEqual(found["hierarchy_failure"], kept, "fixed words alone")
        for stored, kept in ((True, True), ("yes", None), (1, None)):
            with self.subTest(wedged=stored):
                found, _ = self.run_agent({"type": "result", "subtype": "success", "is_error": False},
                                          {"outcome": "blocked", "summary": "x", "actions": 3, "wedged": stored})
                self.assertEqual(found.get("wedged"), kept, "the fail-fast's mark, true alone")
        # Run 41656192676: the typing failure's mark never reached the verdict, so three harness failures read as May's.
        for stored, kept in ((True, True), ("yes", None), (1, None)):
            with self.subTest(typing_failed=stored):
                found, _ = self.run_agent({"type": "result", "subtype": "success", "is_error": False},
                                          {"outcome": "blocked", "summary": "x", "actions": 8, "typing_failed": stored})
                self.assertEqual(found.get("typing_failed"), kept, "the typing failure's mark, true alone")
                verdict = device_tests.combined({"id": "chat", "server": []}, found, ("fail", "blocked"), sends=True)
                self.assertEqual(verdict["verdict"] == device_tests.INFRA, kept is True,
                                 "a typing failure is infra, never May's fail; anything else stays a fail")
        found, _ = self.run_agent({"type": "result", "subtype": "success", "is_error": False},
                                  {"outcome": "unfinished", "summary": "", "hierarchy": "h", "actions": 9})
        self.assertEqual((found["outcome"], found["actions"], found["hierarchy"]), (None, 9, "h"),
                         "a run that never called done keeps its steps and screen, with no outcome of its own")
        command = seen["command"]
        self.assertEqual(command[:3], ["/cli/claude", "-p", "Do qa-12345678 now"])
        for flag, value in (("--tools", ""), ("--strict-mcp-config", None), ("--permission-mode", "dontAsk"),
                            ("--allowedTools", "mcp__device"), ("--model", MODEL), ("--setting-sources", "user"),
                            ("--no-session-persistence", None)):
            with self.subTest(flag=flag):
                self.assertIn(flag, command)
                if value is not None:
                    self.assertEqual(command[command.index(flag) + 1], value)
        self.assertNotIn("--add-dir", command)
        self.assertNotIn("--dangerously-skip-permissions", command)
        self.assertNotIn(OAUTH, " ".join(command), "the token is never an argument")
        self.assertEqual(seen["env"]["CLAUDE_CODE_OAUTH_TOKEN"], OAUTH)
        self.assertFalse({"MAY_TEST_SIGNIN_SECRET", "GITHUB_TOKEN"} & set(seen["env"]))
        self.assertEqual(list(seen["cwd"].iterdir()), [], "an empty working directory")
        config = json.loads(Path(command[command.index("--mcp-config") + 1]).read_text())
        server = config["mcpServers"]["device"]
        self.assertEqual(server["args"][-1], str(device_agent.SERVER))
        self.assertEqual(set(server["env"]), {"MAY_DEVICE_PLATFORM", "MAY_DEVICE_ADB", "MAY_DEVICE_SERIAL",
                                              "MAY_DEVICE_AGENT_RESULT"})

    def test_rate_and_usage_limits_are_rate_limited(self):
        for result in ({"is_error": True, "api_error_status": 429}, {"is_error": True, "api_error": "usage_limit_reached"},
                       {"is_error": True, "terminal_reason": "blocking_limit"}):
            with self.subTest(result=result):
                found, _ = self.run_agent(dict(result, type="result"))
                self.assertEqual(found["state"], "rate_limited")
                self.assertIsNone(found["outcome"])
        found, _ = self.run_agent({"type": "result", "is_error": True, "api_error_status": 500})
        self.assertEqual(found["state"], "error")

    def test_the_judges_prompt_carries_the_delivery_codes_and_no_message_text(self):
        seen = {}

        def run(command, cwd, env, stdout, stderr, stdin, timeout):
            seen["prompt"] = command[command.index("-p") + 1]
            stdout.write(json.dumps({"is_error": False, "structured_output": {"verdict": "pass", "note": ""}}).encode())

        for evidence, line in (
                (dict(record(), sends=True, delivery=["failed (model_rejected_request)", "succeeded"]),
                 "failed (model_rejected_request), succeeded"),
                (dict(record(), sends=True, delivery=None), "not read: the chats could not be read"),
                (dict(record(), sends=True, delivery=[]), "none found"),
                (record(), "none: the goal sends no message")):
            with self.subTest(line=line), patch("device_agent.subprocess.run", side_effect=run):
                device_agent.judge(Path("/cli/claude"), "Do {tag}", "qa-12345678", evidence, self.root / "judge",
                                   OAUTH, MODEL)
                self.assertIn("(delivery codes only): " + line + "\n", seen["prompt"])

    # Modelled on run 40203481816's Android poll (synthetic words, none from the run): the card answered on the server,
    # the choice shown as a quoted reply, and May's chat reply denying it ever asked.
    POLL_HIERARCHY = ("mayPoll.question Which fruit would you like as a snack? (qa-1-a-poll)\n"
                      "mayPoll.picked You answered: Banana\n"
                      "message.user Banana (quoting: Which fruit would you like as a snack?)\n"
                      "message.may I never posted a tap-to-answer question; your typed reply is the only answer.")

    def test_a_confirmed_server_read_reaches_the_judge_and_outranks_mays_own_words(self):
        """Coordinator, 25 Oct: run 40203481816's poll was judged a fail on May's words and a guess about the app,
        against a card the server confirmed answered."""
        seen = {}

        def run(command, cwd, env, stdout, stderr, stdin, timeout):
            seen["prompt"] = command[command.index("-p") + 1]
            stdout.write(json.dumps({"is_error": False, "structured_output": {"verdict": "pass", "note": ""}}).encode())

        row = device_tests.scenarios("poll")[0]
        entry = {"server": [{"get": "/v1/agents", "status": 200, "pass": True}], "delivery": ["succeeded"] * 2}
        evidence = dict(record(), hierarchy=self.POLL_HIERARCHY, sends=True, delivery=entry["delivery"],
                        truth=device_tests.truth_lines(row, entry))
        with patch("device_agent.subprocess.run", side_effect=run):
            device_agent.judge(Path("/cli/claude"), row["goal"], "qa-1-a-poll", evidence, self.root / "judge", OAUTH,
                               MODEL)
        prompt = seen.get("prompt", "")
        self.assertIn("each with this scenario's tag: May's question card in this run's tagged chat is answered: "
                      "confirmed\n", prompt)
        self.assertIn("it outranks May's own words in the chat", prompt)
        self.assertIn("A choice tapped on May's question card shows in the chat as a reply quoting the card.", prompt)
        self.assertIn("an error on screen, or the goal's own state missing from it, is a fail", prompt,
                      "the screen must still not contradict the truth")
        self.assertIn("mayPoll.picked You answered: Banana", prompt)

    def test_each_kind_of_server_read_is_named_for_the_judge(self):
        rows = {row["id"]: row for row in device_tests.scenarios("all")}
        cases = (
            ("poll-skip", [{"get": "/v1/agents", "status": 200, "pass": False}],
             ["May's question card in this run's tagged chat is closed: not confirmed"]),
            ("notes", [{"get": "/v1/commitments", "status": 200, "pass": False, "unverified": True}],
             ["the task titled with the tag holds the goal's note and none of that title is left open: could "
              "not be checked"]),
            ("chat", [{"get": "/v1/agents", "status": 200, "pass": True}],
             ["every tagged message this run sent has a succeeded reply: confirmed"]))
        for scenario, reads, lines in cases:
            with self.subTest(scenario=scenario):
                self.assertEqual(device_tests.truth_lines(rows[scenario], {"server": reads}), lines)
        routines = rows["routines"]
        found = device_tests.truth_lines(routines, {"server": [{"get": "/v1/routines", "status": 200, "pass": True},
                                                               {"get": "/v1/agents", "status": 200, "pass": False}]})
        self.assertEqual(found[0], "an item holding the tag is listed by GET /v1/routines: confirmed")
        self.assertIsNone(device_tests.truth_lines(None, {}) or None)
        self.assertEqual(device_agent.truth_text({}), "none: this scenario has no server read")

    def test_the_judges_prompt_holds_the_summary_redacted(self):
        """The security read of #110: the agent's summary reached the judge's prompt, an argument, as it was."""
        seen = {}

        def run(command, cwd, env, stdout, stderr, stdin, timeout):
            seen["prompt"] = command[command.index("-p") + 1]
            stdout.write(json.dumps({"is_error": False, "structured_output": {"verdict": "pass", "note": ""}}).encode())

        evidence = dict(record(), summary="Sent it.\nAuthorization: Bearer abc\nsk_live_51HabcdefGHIJKLMNOP")
        with patch("device_agent.subprocess.run", side_effect=run):
            device_agent.judge(Path("/cli/claude"), "Do {tag}", "qa-12345678", evidence, self.root / "judge", OAUTH,
                               MODEL)
        self.assertIn("Sent it.", seen["prompt"])
        for secret in ("Bearer", "sk_live_"):
            self.assertNotIn(secret, seen["prompt"])

    def test_the_judge_has_no_tool_and_answers_in_the_schema(self):
        seen = {}

        def run(command, cwd, env, stdout, stderr, stdin, timeout):
            seen["command"] = command
            stdout.write(json.dumps(answer).encode())

        for answer, expected in (
                ({"is_error": False, "structured_output": {"verdict": "pass", "note": "ok"}}, ("pass", "ok", "none")),
                ({"is_error": False, "result": json.dumps({"verdict": "fail", "note": "no"})}, ("fail", "no", "none")),
                ({"is_error": False, "structured_output": {"verdict": "fail", "note": "x", "stray": "agent"}},
                 ("fail", "x", "agent")),
                ({"is_error": False, "structured_output": {"verdict": "fail", "note": "x", "stray": "maybe"}},
                 ("fail", "x", "none")),
                ({"is_error": False, "result": "pass"}, ("error", "")),
                ({"is_error": False, "structured_output": {"verdict": "great"}}, ("error", "")),
                ({"is_error": True, "api_error_status": 429}, ("rate_limited", ""))):
            with self.subTest(answer=answer), patch("device_agent.subprocess.run", side_effect=run):
                self.assertEqual(device_agent.judge(Path("/cli/claude"), "Do {tag}", "qa-12345678", record(),
                                                    self.root / "judge", OAUTH, MODEL), expected)
        command = seen["command"]
        self.assertEqual(command[command.index("--tools") + 1], "")
        self.assertNotIn("--mcp-config", command)
        self.assertNotIn("--allowedTools", command)
        self.assertIn("--strict-mcp-config", command)
        self.assertEqual(json.loads(command[command.index("--json-schema") + 1])["properties"]["verdict"]["enum"],
                         ["pass", "fail"])
        schema = json.loads(command[command.index("--json-schema") + 1])
        self.assertEqual(schema["properties"]["stray"]["enum"], ["none", "agent", "app", "untagged"])
        self.assertIn("stray", schema["required"])
        self.assertIn("agent when the agent's own report says it tapped", device_agent.JUDGE_PROMPT)
        self.assertIn("app when the app went somewhere the goal did not lead with no such step of the agent's",
                      device_agent.JUDGE_PROMPT)


class DeviceServerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.result = Path(self.directory.name) / "result.json"
        self.config = device_mcp.settings({"MAY_DEVICE_ADB": "/sdk/adb", "MAY_DEVICE_SERIAL": "emulator-5554",
                                           "MAY_DEVICE_AGENT_RESULT": str(self.result)})
        self.adb = []

    def tearDown(self):
        self.directory.cleanup()

    def call(self, name, **args):
        def run(argv, capture_output, stdin, timeout):
            self.adb.append(argv)
            out = b"\x89PNG data" if "screencap" in argv else HIERARCHY if "uiautomator" in argv else b""
            return subprocess.CompletedProcess(argv, 0, out, b"")

        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.time.sleep"):
            return device_mcp.call(name, args, self.config)

    def test_rotate_turns_the_emulator_with_auto_rotate_off(self):
        self.assertEqual(self.call("rotate", orientation="landscape"), (False, [{"type": "text", "text": "Done"}]))
        self.assertEqual(self.adb[-2:], [
            ["/sdk/adb", "-s", "emulator-5554", "shell", "settings", "put", "system", "accelerometer_rotation", "0"],
            ["/sdk/adb", "-s", "emulator-5554", "shell", "settings", "put", "system", "user_rotation", "1"]])
        self.call("rotate", orientation="portrait")
        self.assertEqual(self.adb[-1][-1], "0")
        before = len(self.adb)
        for bad in ("sideways; reboot", ["landscape"], {"a": 1}, 1, None):
            failed, content = self.call("rotate", orientation=bad)
            self.assertTrue(failed, bad)
            self.assertEqual(content, [{"type": "text", "text": "orientation is portrait or landscape"}])
        self.assertEqual(len(self.adb), before, "nothing reaches the device")

    def test_tools_act_on_the_configured_emulator_alone(self):
        self.assertEqual(self.call("tap", x=540, y=1200), (False, [{"type": "text", "text": "Done"}]))
        self.assertEqual(self.adb[-1], ["/sdk/adb", "-s", "emulator-5554", "shell", "input", "tap", "540", "1200"])
        self.call("type", text="This is device test qa-123. Reply!")
        inputs = [argv for argv in self.adb if argv[-3:-1] == ["input", "text"]]
        self.assertEqual([argv[-1] for argv in inputs], ["This%sis%sdevice%stest%sqa-123.%sReply!"], "one input text call")
        self.assertEqual(self.adb[-1][-3:], ["uiautomator", "dump", "/dev/tty"], "then what landed is read")
        self.call("swipe", x1=1, y1=2, x2=3, y2=4)
        self.assertEqual(self.adb[-1][-6:], ["swipe", "1", "2", "3", "4", "300"])
        self.call("back")
        self.assertEqual(self.adb[-1][-2:], ["keyevent", "4"])
        failed, content = self.call("screenshot")
        self.assertEqual((failed, content[0]["type"], base64.b64decode(content[0]["data"])),
                         (False, "image", b"\x89PNG data"))
        failed, content = self.call("hierarchy")
        self.assertEqual(content[0]["text"], "text='Chats' | id=tab | clickable | (50, 30)")

    def answer_type(self, field, text=None, then=None):
        """The type tool's answer when the focused field holds field after the input (and then, when given, after the
        input of what did not land); text: what is typed, the field's own end by default."""
        fields = [field] + ([then] if then is not None else [])
        typed = [0]

        def run(argv, capture_output, stdin, timeout):
            self.adb.append(argv)
            if argv[-3:-1] == ["input", "text"]:
                typed[0] += 1
            if "uiautomator" in argv:
                # The field changes only when something is typed (what each input left), never between reads.
                shown = fields[min(typed[0], len(fields)) - 1] if typed[0] else fields[0]
                return subprocess.CompletedProcess(argv, 0, (
                    b'<hierarchy><node text="Ask May" focused="false" bounds="[0,0][9,9]"/><node text="' + shown +
                    b'" focused="true" bounds="[0,0][9,9]"/></hierarchy>'), b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch("device_mcp.subprocess.run", side_effect=run):
            end = field.decode()[-60:].strip()
            return device_mcp.call("type", {"text": text if text is not None else
                                            end if device_mcp.TEXT.fullmatch(end) else "hello"}, self.config)

    def test_a_cut_text_is_typed_once_more_from_where_it_stopped(self):
        """M and the coordinator, 3 Nov (run 41504861439's poll): adb cut the sentence at "with three cho" and the cut
        message was sent."""
        typed = "Ask me about a snack, with three choices, tag qa-1-a-poll"
        failed, content = self.answer_type(b"Ask me about a snack, with three cho", typed,
                                           then=typed.encode())
        self.assertFalse(failed)
        self.assertEqual(content[0]["text"], f"Done. The focused field now reads: {typed!r}")
        inputs = [argv[-1] for argv in self.adb if argv[-3:-1] == ["input", "text"]]
        # Only what did not land, once, word by word (23 Dec), and no more once the field holds the whole text.
        self.assertEqual(inputs, [typed.replace(" ", "%s"), "ices,"])
        self.assertNotIn("typing_failed", self.config)

    def test_the_retry_types_the_rest_word_by_word_and_reads_the_field_after_each(self):
        """Coordinator, 23 Dec (run 51313459281's browser row): one fast retry of a long rest was cut again at the
        same place, so the rest is typed word by word, each read back settled before the next."""
        typed = "qa-1-a-browser Open the Wikipedia page about Lagos in your browser"
        landed = ["qa-1-a-browser Open the Wikipedia p"]

        def run(argv, capture_output, stdin, timeout):
            self.adb.append(argv)
            if argv[-3:-1] == ["input", "text"] and len(self.adb) > 1:
                landed.append(argv[-1].replace("%s", " "))
            if "uiautomator" in argv:
                return subprocess.CompletedProcess(argv, 0, b'<hierarchy><node text="' + "".join(landed).encode() +
                                                   b'" focused="true" bounds="[0,0][9,9]"/></hierarchy>', b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.time.sleep"):
            failed, content = device_mcp.call("type", {"text": typed}, self.config)
        self.assertFalse(failed)
        inputs = [argv[-1] for argv in self.adb if argv[-3:-1] == ["input", "text"]]
        self.assertEqual(inputs, [typed.replace(" ", "%s"), "age", "%sabout", "%sLagos", "%sin", "%syour", "%sbrowser"])
        self.assertEqual(content[0]["text"], f"Done. The focused field now reads: {typed!r}")
        self.assertNotIn("typing_failed", self.config)

    def test_a_text_still_cut_after_its_one_retry_is_a_typing_failure_the_judge_calls_infra(self):
        typed = "Ask me about a snack, with three choices, tag qa-1-a-poll"
        failed, content = self.answer_type(b"Ask me about a snack, with three cho", typed,
                                           then=b"Ask me about a snack, with three choices, t")
        self.assertTrue(failed)
        self.assertEqual(content[0]["text"], "The text did not land whole, even typed again: the field reads "
                                             "'Ask me about a snack, with three choices, t'. Do not send it; call done "
                                             "now with outcome blocked")
        # One retry alone: the first retyped word ("ices,") does not land, so nothing after it is sent.
        self.assertEqual(len([argv for argv in self.adb if argv[-3:-1] == ["input", "text"]]), 2, "one retry alone")
        self.assertIs(self.config.get("typing_failed"), True)
        with open(self.config["result"]) as stream:
            self.assertIs(json.load(stream).get("typing_failed"), True, "the record carries it to the judge")
        _, content = self.answer_type(b"Bearer abc", "hello")
        self.assertEqual(content[0]["text"], "Done. The focused field now reads: '(hidden)'",
                         "a field hidden from the agent is never typed into again")

    def test_slow_typing_sends_each_word_apart_and_keeps_only_the_fields_lengths(self):
        """M and the coordinator, 6 Nov (#1785): the Android chat control types word by word, SLOW_GAP apart, and
        records the focused field's length after each word, never its text."""
        typed = "This is device test qa-9. Reply"
        landed, sleeps = [], []
        self.config.update(slow=True, typed=[])

        def run(argv, capture_output, stdin, timeout):
            self.adb.append(argv)
            if argv[-3:-1] == ["input", "text"]:
                landed.append(argv[-1].replace("%s", " "))
            if "uiautomator" in argv:
                field = "".join(landed).encode()
                return subprocess.CompletedProcess(argv, 0, b'<hierarchy><node text="' + field +
                                                   b'" focused="true" bounds="[0,0][9,9]"/></hierarchy>', b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.time.sleep", sleeps.append):
            failed, content = device_mcp.call("type", {"text": typed}, self.config)
        self.assertFalse(failed)
        inputs = [argv[-1] for argv in self.adb if argv[-3:-1] == ["input", "text"]]
        self.assertEqual(inputs, ["This", "%sis", "%sdevice", "%stest", "%sqa-9.", "%sReply"])
        self.assertEqual(sleeps, [device_mcp.SLOW_GAP] * 6)
        self.assertEqual(self.config["typed"], [{"want": len(typed), "after": [4, 7, 14, 19, 25, 31]}])
        self.assertEqual(content[0]["text"], f"Done. The focused field now reads: {typed!r}")
        with open(self.config["result"]) as stream:
            self.assertEqual(json.load(stream)["typed"], self.config["typed"], "the lengths reach the record")
        self.assertEqual(device_mcp.chunks("a  b "), ["a", "  b", " "])

    def test_slow_typing_is_the_android_chat_scenarios_alone_and_off_by_default(self):
        base = {"MAY_DEVICE_AGENT_RESULT": "/r.json", "MAY_DEVICE_ADB": "/sdk/adb", "MAY_DEVICE_SERIAL": "emulator-5554"}
        self.assertNotIn("slow", device_mcp.settings(base))
        self.assertTrue(device_mcp.settings(dict(base, MAY_DEVICE_SLOW_TYPING="1"))["slow"])
        for value, row, wanted in (("true", "chat", {"MAY_DEVICE_SLOW_TYPING": "1"}), ("true", "poll", {}),
                                   ("false", "chat", {}), (None, "chat", {})):
            with self.subTest(value=value, row=row):
                environ = {} if value is None else {"MAY_ANDROID_SLOW_TYPING": value}
                with patch.dict(os.environ, environ, clear=True):
                    self.assertEqual(device_tests.slow_typing({"id": row}), wanted)

    def test_the_slow_typing_lengths_are_numbers_alone_in_the_private_diag(self):
        record = {"typed": device_agent.typed([{"want": 12, "after": [4, None, "x", 12]}, {"want": "x", "after": []},
                                               "junk"])}
        self.assertEqual(record["typed"], [{"want": 12, "after": [4, None, None, 12]}])
        self.assertEqual(device_tests.typing_lines(record),
                         b"== slow typing ==\ntype 1: wanted 12, after each word: 4 ? ? 12\n")
        self.assertEqual(device_tests.typing_lines({"outcome": "completed"}), b"")
        self.assertEqual(device_tests.typing_lines({"typed": []}), b"== slow typing ==\nno type call\n")

    def test_a_field_that_updates_a_frame_late_is_waited_for_and_never_typed_again(self):
        """M and the coordinator, 6 Nov (run 42244126293): the first read saw a prefix, the field filled a frame later,
        and the harness typed the rest again; now the field is read until it settles, and nothing is typed twice."""
        typed = "Reply with the numbers from 1 to 40, one number a line, tag qa-1-a-push-open."
        reads, sleeps = [typed[:20].encode(), typed.encode()], []

        def run(argv, capture_output, stdin, timeout):
            self.adb.append(argv)
            if "uiautomator" in argv:
                shown = reads.pop(0) if len(reads) > 1 else reads[0]
                return subprocess.CompletedProcess(argv, 0, b'<hierarchy><node text="' + shown +
                                                   b'" focused="true" bounds="[0,0][9,9]"/></hierarchy>', b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.time.sleep", sleeps.append):
            failed, content = device_mcp.call("type", {"text": typed}, self.config)
        self.assertFalse(failed)
        self.assertEqual(len([a for a in self.adb if a[-3:-1] == ["input", "text"]]), 1, "never typed again")
        self.assertEqual(sleeps, [device_mcp.SETTLE_GAP])
        self.assertNotIn("typing_failed", self.config)
        self.assertEqual(content[0]["text"], f"Done. The focused field now reads: {typed!r}")

    def test_a_field_that_stays_short_is_still_typed_once_more_after_it_settles(self):
        field, typed = b"Ask me about a snack, with three cho", "Ask me about a snack, with three choices, tag qa-1-a-poll"
        with patch("device_mcp.time.sleep"):
            failed, _ = self.answer_type(field, typed, then=typed.encode())
        self.assertFalse(failed)
        self.assertEqual(len([a for a in self.adb if a[-3:-1] == ["input", "text"]]), 2)

    def test_a_long_field_is_compared_whole_not_as_the_agent_was_shown_it(self):
        field = "word " * 80 + "end"
        self.adb = []
        failed, _ = self.answer_type(field.encode(), "end")
        self.assertFalse(failed)
        self.assertEqual(len([argv for argv in self.adb if argv[-3:-1] == ["input", "text"]]), 1)

    def test_type_says_what_landed_so_the_agent_never_types_it_again(self):
        """Run 40119835677: Android chat typed one sentence in pieces for three minutes and never tapped send."""
        failed, content = self.answer_type(b"This is device test qa-123. Reply with the word received.")
        self.assertFalse(failed)
        self.assertEqual(content[0]["text"],
                         "Done. The focused field now reads: 'This is device test qa-123. Reply with the word received.'")
        self.assertEqual([argv for argv in self.adb if "text" in argv], [self.adb[0]], "a single input text call")

    def test_what_landed_comes_back_through_the_redaction(self):
        """Coordinator, 24 Oct: nothing secret-shaped reaches the agent through type's answer."""
        jwt = b"eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2ln"
        for field in (b"Bearer abc", b"token " + jwt, b"refresh_token=x", b"Cookie: sid=1",
                      b"may_session_key=Zm9vYmFyYmF6cXV4cXV1eHF1dXg"):
            with self.subTest(field=field):
                _, content = self.answer_type(field)
                self.assertEqual(content[0]["text"], "Done. The focused field now reads: '(hidden)'")
        _, content = self.answer_type(b"write to sam.avery@example.com")
        self.assertEqual(content[0]["text"], "Done. The focused field now reads: 'write to ***@example.com'")
        _, content = self.answer_type(b"word " * 80)
        self.assertEqual(len(content[0]["text"]), len("Done. The focused field now reads: ''") + device_mcp.MAX_FIELD)

    def test_the_judge_sees_the_screen_at_done_not_the_agents_last_look(self):
        """Proof run 40123018291: the judge read the agent's last hierarchy, from before it sent the message."""
        before = (b'<hierarchy><node text="This is device test qa" resource-id="composer" focused="true" '
                  b'bounds="[0,0][9,9]"/></hierarchy>')
        after = (b'<hierarchy><node text="This is device test qa-1. Reply with the word received." '
                 b'bounds="[0,0][9,9]"/><node text="Received." bounds="[0,0][9,9]"/>'
                 b'<node text="Authorization: Bearer abc" bounds="[0,0][9,9]"/>'
                 b'<node text="sam@example.com" bounds="[0,0][9,9]"/></hierarchy>')
        screens = [before, after]

        def run(argv, capture_output, stdin, timeout):
            return subprocess.CompletedProcess(argv, 0, screens[0] if "uiautomator" in argv else b"", b"")

        with patch("device_mcp.subprocess.run", side_effect=run):
            device_mcp.call("hierarchy", {}, self.config)
            screens.pop(0)
            self.assertFalse(device_mcp.call("done", {"outcome": "completed", "summary": "sent"}, self.config)[0])
        stored = json.loads(self.result.read_text())
        self.assertIn("text='Received.'", stored["hierarchy"], "the screen at done")
        self.assertNotIn("This is device test qa'", stored["hierarchy"], "not the agent's last look")
        self.assertNotIn("Bearer", stored["hierarchy"], "through the same redaction")
        self.assertIn("***@example.com", stored["hierarchy"])
        self.assertNotIn("sam@", stored["hierarchy"])
        self.assertEqual(stored["actions"], 1, "the look at done is not one of the agent's steps")

    @staticmethod
    def device(answers, settings=None, dumps=None, scales=None):
        """A fake adb: settings get answers from scales ({setting: bytes}, b"1" by default), settings put is recorded
        in settings, and each uiautomator dump takes the next of answers."""
        def run(argv, capture_output, stdin, timeout):
            if "settings" in argv:
                if argv[argv.index("settings") + 1] == "put":
                    (settings if settings is not None else []).append(tuple(argv[-2:]))
                    return subprocess.CompletedProcess(argv, 0, b"", b"")
                return subprocess.CompletedProcess(argv, 0, (scales or {}).get(argv[-1], b"1\n"), b"")
            if dumps is not None:
                dumps.append(argv[argv.index("uiautomator") + 1:])
            return answers.pop(0)
        return run

    def test_with_no_fresh_screen_at_done_the_last_look_is_kept_and_said_so(self):
        answers = [subprocess.CompletedProcess([], 0, HIERARCHY, b""), subprocess.CompletedProcess([], 1, b"", b""),
                   subprocess.CompletedProcess([], 1, b"", b"")]
        dumps = []
        run = self.device(answers, dumps=dumps)

        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.time.sleep") as slept:
            device_mcp.call("hierarchy", {}, self.config)
            device_mcp.call("done", {"outcome": "blocked", "summary": "x"}, self.config)
        stored = json.loads(self.result.read_text())
        self.assertTrue(stored["hierarchy"].startswith(
            "(no fresh hierarchy at done: adb failed; the agent's last look follows)"))
        self.assertIn("text='Chats'", stored["hierarchy"])
        self.assertEqual(stored["hierarchy_failure"], "adb failed")
        self.assertEqual(dumps, [["dump", "/dev/tty"], ["dump", "/dev/tty"], ["dump", "--compressed", "/dev/tty"]],
                         "a failed dump is tried once more, compressed")
        self.assertEqual([call.args for call in slept.call_args_list],
                         [(device_mcp.STILL_SECONDS,), (device_mcp.DUMP_RETRY_SECONDS,)])

    def test_the_done_dump_stills_the_animations_and_puts_them_back_after_a_failed_dump(self):
        """M, 25 Oct: the chat header's mark loops forever, so the dump never sees idle with the animations on."""
        settings, failed = [], subprocess.CompletedProcess([], 0, b"ERROR: could not get idle state.", b"")
        scales = {"window_animation_scale": b"1\n", "transition_animation_scale": b"0.5\n",
                  "animator_duration_scale": b"not a number\n"}
        with patch("device_mcp.subprocess.run", side_effect=self.device([failed, failed], settings, scales=scales)), \
                patch("device_mcp.time.sleep"):
            device_mcp.call("done", {"outcome": "completed", "summary": "x"}, self.config)
        stilled = [(setting, "0") for setting in device_mcp.ANIMATION_SETTINGS]
        self.assertEqual(settings, stilled + [("window_animation_scale", "1"), ("transition_animation_scale", "0.5"),
                                              ("animator_duration_scale", "1")],
                         "each scale back to what it was (1 when it could not be read), after a failed dump too")
        self.assertEqual(device_mcp.ANIMATION_SETTINGS, device_tests.ANIMATION_SETTINGS)

    def test_the_scales_are_put_back_even_when_the_dump_raises(self):
        settings = []
        with patch("device_mcp.subprocess.run", side_effect=self.device([], settings)), \
                patch("device_mcp.time.sleep"), patch("device_mcp.android_dump", side_effect=RuntimeError("boom")), \
                self.assertRaises(RuntimeError):
            device_mcp.stilled_dump(self.config)
        self.assertEqual(settings[-3:], [(setting, "1") for setting in device_mcp.ANIMATION_SETTINGS])

    def test_the_agents_own_looks_never_touch_the_animations(self):
        settings = []
        with patch("device_mcp.subprocess.run",
                   side_effect=self.device([subprocess.CompletedProcess([], 0, HIERARCHY, b"")], settings)):
            device_mcp.call("hierarchy", {}, self.config)
        self.assertEqual(settings, [], "the recording keeps its motion while the agent works")

    def test_a_dump_that_fails_once_is_retried_and_its_screen_kept(self):
        """Run 40138900610: the done-time dump came back empty for Android's notes and poll-skip."""
        answers = [subprocess.CompletedProcess([], 0, b"ERROR: could not get idle state.", b""),
                   subprocess.CompletedProcess([], 0, HIERARCHY, b"")]

        with patch("device_mcp.subprocess.run", side_effect=self.device(answers)), patch("device_mcp.time.sleep"):
            device_mcp.call("done", {"outcome": "completed", "summary": "x"}, self.config)
        stored = json.loads(self.result.read_text())
        self.assertIn("text='Chats'", stored["hierarchy"])
        self.assertIsNone(stored["hierarchy_failure"])

    def test_each_dump_failure_is_named_in_fixed_words(self):
        for answer, why in ((subprocess.CompletedProcess([], 0, b"ERROR: could not get idle state.", b""),
                             "no idle state"),
                            (subprocess.CompletedProcess([], 0, b"<hierarchy><node", b""), "unreadable"),
                            (subprocess.CompletedProcess([], 1, b"", b""), "adb failed")):
            with self.subTest(why=why), patch("device_mcp.subprocess.run", side_effect=self.device([answer, answer])), \
                    patch("device_mcp.time.sleep"):
                config = dict(self.config, hierarchy="")
                device_mcp.call("done", {"outcome": "completed", "summary": "x"}, config)
                stored = json.loads(self.result.read_text())
                self.assertEqual(stored["hierarchy_failure"], why)
                self.assertIn(why, device_mcp.DUMP_FAILURES)
                self.assertEqual(stored["hierarchy"], f"(no hierarchy at done: {why}; the agent never read one)",
                                 "the judge is told why, never handed an empty screen")

    def test_the_hierarchy_the_agent_reads_is_redacted(self):
        """The security read of #110: the hierarchy tool gave the agent the tree as it was."""
        xml = (b'<hierarchy><node text="Chats" bounds="[0,0][9,9]"/><node text="Authorization: Bearer abc" '
               b'bounds="[0,0][9,9]"/><node text="sam@example.com" bounds="[0,0][9,9]"/></hierarchy>')

        def run(argv, capture_output, stdin, timeout):
            return subprocess.CompletedProcess(argv, 0, xml, b"")

        with patch("device_mcp.subprocess.run", side_effect=run):
            failed, content = device_mcp.call("hierarchy", {}, self.config)
        self.assertFalse(failed)
        self.assertIn("text='Chats'", content[0]["text"])
        self.assertNotIn("Bearer", content[0]["text"])
        self.assertIn("***@example.com", content[0]["text"])

    def test_type_takes_plain_text_alone(self):
        for text in ("a; reboot", "$(id)", "a`b`", "it's", "a|b", "a\nb", "x" * 201, "", "a>b", "a&b", 7,
                     "why?", "a*b", "/sdcard/*"):
            with self.subTest(text=text):
                failed, _ = self.call("type", text=text)
                self.assertTrue(failed)
        self.assertEqual(self.adb, [], "nothing reached adb")

    def test_out_of_range_or_odd_arguments_are_refused(self):
        for name, args in (("tap", {"x": -1, "y": 5}), ("tap", {"x": "5", "y": 5}), ("tap", {"x": 5}),
                           ("tap", {"x": True, "y": 5}), ("wait", {"seconds": 31}), ("swipe", {"x1": 1})):
            with self.subTest(name=name, args=args):
                self.assertTrue(self.call(name, **args)[0])
        self.assertEqual(self.adb, [])

    def test_the_step_limit_and_done(self):
        for _ in range(device_mcp.MAX_ACTIONS):
            self.call("back")
        failed, content = self.call("back")
        self.assertTrue(failed)
        self.assertIn("limit is reached", content[0]["text"])
        self.assertEqual(len(self.adb), device_mcp.MAX_ACTIONS)
        self.assertTrue(self.call("done", outcome="finished", summary="x")[0])
        self.assertFalse(self.call("done", outcome="completed", summary="All good " * 200)[0])
        stored = json.loads(self.result.read_text())
        self.assertEqual((stored["outcome"], len(stored["summary"]), stored["actions"]),
                         ("completed", device_mcp.MAX_SUMMARY, device_mcp.MAX_ACTIONS))

    def test_the_protocol(self):
        lines = [json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "x"}}),
                 json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}), "not json",
                 json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                 json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                             "params": {"name": "rm", "arguments": {}}}),
                 json.dumps({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})]
        out = io.StringIO()
        device_mcp.serve(io.StringIO("\n".join(lines) + "\n"), out, self.config)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1, 2, 3, 4])
        self.assertEqual(replies[0]["result"]["protocolVersion"], "x")
        self.assertEqual([tool["name"] for tool in replies[1]["result"]["tools"]],
                         ["screenshot", "hierarchy", "tap", "type", "swipe", "back", "rotate", "wait", "done"])
        self.assertTrue(replies[2]["result"]["isError"])
        self.assertEqual(replies[3]["error"]["code"], -32601)

    def test_a_scenarios_own_step_limit(self):
        config = device_mcp.settings({"MAY_DEVICE_ADB": "/sdk/adb", "MAY_DEVICE_SERIAL": "emulator-5554",
                                      "MAY_DEVICE_AGENT_RESULT": str(self.result), "MAY_DEVICE_STEPS": "120"})
        assert config is not None, "120 steps were refused"
        self.config = config
        for _ in range(120):
            self.assertFalse(self.call("back")[0])
        failed, content = self.call("back")
        self.assertTrue(failed)
        self.assertEqual(content[0]["text"], "The 120-step limit is reached: call done now")
        self.assertEqual(len(self.adb), 120)
        self.assertFalse(self.call("done", outcome="completed", summary="typed it")[0])
        stored = json.loads(self.result.read_text())
        self.assertEqual(stored["actions"], 120)
        sealed = device_tests.sealed_agent(stored)
        self.assertEqual(sealed["actions"], 120, "sealed as taken, not as 0")
        self.assertTrue(publish.agent_ok(sealed))
        for steps in ("0", "201", "080", "-1", "12a", "", " 120"):
            with self.subTest(steps=steps):
                self.assertIsNone(device_mcp.settings({"MAY_DEVICE_ADB": "/sdk/adb", "MAY_DEVICE_SERIAL":
                                                       "emulator-5554", "MAY_DEVICE_AGENT_RESULT": "/r",
                                                       "MAY_DEVICE_STEPS": steps}))

    def test_each_call_leaves_the_steps_so_far_until_done(self):
        """Run 40209923275: iOS notes timed out with nothing recorded; now each call rewrites the result (coordinator,
        25 Oct)."""
        self.call("hierarchy")
        self.call("back")
        assert self.result.is_file(), "no result after two calls"
        stored = json.loads(self.result.read_text())
        self.assertEqual((stored["outcome"], stored["actions"], stored["summary"]), ("unfinished", 2, ""))
        self.assertIn("Chats", stored["hierarchy"], "the last screen the agent read, for the judge")
        self.assertFalse(self.call("done", outcome="completed", summary="ok")[0])
        self.call("back")
        stored = json.loads(self.result.read_text())
        self.assertEqual((stored["outcome"], stored["summary"]), ("completed", "ok"), "done is never overwritten")

    def test_android_never_stops_on_refused_acts(self):
        """The fail-fast is iOS's alone (coordinator, 25 Oct)."""
        with patch("device_mcp.adb", return_value=(1, b"")):
            answers = [self.call("back") for _ in range(5)]
        self.assertEqual({content[0]["text"] for _, content in answers}, {"The device did not take it"})
        self.assertFalse(self.config["wedged"])

    def test_settings_need_an_emulator_serial(self):
        self.assertIsNone(device_mcp.settings({"MAY_DEVICE_ADB": "/sdk/adb", "MAY_DEVICE_SERIAL": "192.168.0.2:5555",
                                               "MAY_DEVICE_AGENT_RESULT": "/r"}))


IOS_UDID = "0A1B2C3D-0000-4000-8000-000000000001"
IOS_TREE = {"attributes": {"bounds": "[0,0][393,852]"}, "children": [
    {"attributes": {"text": "Chats", "resource-id": "tab", "clickable": "true", "bounds": "[10,20][110,60]"}},
    {"attributes": {"accessibilityText": "New chat", "bounds": "[300,780][380,840]"}}]}


def device_type(folder, scale):
    """A simulator device type bundle whose profile gives scale (None: no mainScreenScale)."""
    bundle = Path(folder) / "iPhone 16 Pro.simdevicetype"
    (bundle / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
    profile = {"mainScreenWidth": 1206} if scale is None else {"mainScreenScale": scale, "mainScreenWidth": 1206}
    (bundle / device_mcp.PROFILE).write_bytes(plistlib.dumps(profile))
    return str(bundle)


def simctl_list(argv, bundle, udid=IOS_UDID):
    """`xcrun simctl list devices|devicetypes -j` for one booted simulator of the device type at bundle."""
    kind = "com.apple.CoreSimulator.SimDeviceType.iPhone-16-Pro"
    if argv[:4] == ["xcrun", "simctl", "list", "devices"]:
        return json.dumps({"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-26-2": [
            {"udid": "11111111-0000-4000-8000-000000000000", "deviceTypeIdentifier": "other"},
            {"udid": udid, "deviceTypeIdentifier": kind, "state": "Booted"}]}}).encode()
    if argv[:4] == ["xcrun", "simctl", "list", "devicetypes"]:
        return json.dumps({"devicetypes": [{"identifier": "other", "bundlePath": "/x/Other.simdevicetype"},
                                           {"identifier": kind, "bundlePath": bundle}]}).encode()
    return None


def compact_tree(tree):
    """`maestro hierarchy`'s tree in inspect_screen's compact form (Maestro's ViewHierarchyFormatters, iOS schema)."""
    short = {name: key for key, name in device_mcp.COMPACT_KEYS.items()}

    def element(node):
        found = {short.get(name, name): value for name, value in (node.get("attributes") or {}).items()}
        children = [element(child) for child in node.get("children") or []]
        return dict(found, **({"c": children} if children else {}))
    return {"ui_schema": {"platform": "ios", "defaults": {"enabled": True, "focused": False}}, "elements": [element(tree)]}


class CliShimDriver:
    """A stand-in for device_mcp.McpDriver in the iOS server's tests: each run or inspect_screen call goes to
    device_mcp.subprocess.run as the per-act Maestro command did (act.yaml then `test`, or `hierarchy`), so these tests'
    fakes keep answering; inspect_screen's tree is handed back in Maestro's compact form. McpDriverTests test the real
    driver against a fake `maestro mcp`."""

    def __init__(self, config, popen=None):
        self.config, self.starts = config, 1

    def alive(self):
        return True

    def stop(self):
        pass

    def call(self, name, arguments, seconds):
        config = self.config
        if name == "run":
            path = os.path.join(config["flows"], "act.yaml")
            Path(path).write_text(arguments["yaml"])
            argv = [config["maestro"], "--device", config["udid"], "test", path]
        else:
            argv = [config["maestro"], "--device", config["udid"], "hierarchy"]
        try:
            done = device_mcp.subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=seconds,
                                             env=config["env"])
        except subprocess.TimeoutExpired as late:
            return False, (late.stdout or b"") + (late.stderr or b"") + b"\n(timed out)\n"
        said = done.stdout + done.stderr
        if name == "inspect_screen" and not done.returncode and b"{" in said:
            try:
                tree = json.JSONDecoder().raw_decode(said[said.find(b"{"):].decode("utf-8", "replace"))[0]
                said = json.dumps(compact_tree(tree)).encode()
            except ValueError:
                pass
        return not done.returncode, said


class IosDeviceServerTests(unittest.TestCase):
    def setUp(self):
        shim = patch.object(device_mcp, "McpDriver", CliShimDriver)
        shim.start()
        self.addCleanup(shim.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.work = Path(self.directory.name)
        self.config = device_mcp.settings({"MAY_DEVICE_PLATFORM": "ios", "MAY_DEVICE_UDID": IOS_UDID,
                                           "MAY_DEVICE_MAESTRO": "/m/maestro",
                                           "MAY_DEVICE_BUNDLE": "io.github.mayassistant.may.playground",
                                           "MAY_DEVICE_AGENT_RESULT": str(self.work / "result.json"),
                                           "PATH": "/usr/bin", "JAVA_HOME": "/java", "SECRET_THING": "x"})
        self.calls, self.flows, self.failing = [], [], {}
        self.bundle = device_type(self.work / "types", 3.0)

    def tearDown(self):
        self.directory.cleanup()

    def call(self, name, **args):
        def run(argv, capture_output, stdin, timeout, env):
            self.calls.append((argv, env))
            listed = simctl_list(argv, self.bundle)
            if listed is not None:
                return subprocess.CompletedProcess(argv, 0, listed, b"")
            if "screenshot" in argv:
                Path(argv[-1]).write_bytes(png(1179, 2556))
            if argv[-1].endswith("act.yaml"):
                self.flows.append(Path(argv[-1]).read_text())
            failing = self.failing.get("act" if argv[-1].endswith("act.yaml") else
                                       "hierarchy" if argv[3:4] == ["hierarchy"] else argv[-1])
            if failing is not None:
                return subprocess.CompletedProcess(argv, 1, b"", failing)
            out = json.dumps(getattr(self, "tree", IOS_TREE)).encode() if argv[3:4] == ["hierarchy"] else b""
            return subprocess.CompletedProcess(argv, 0, out, b"")

        with patch("device_mcp.subprocess.run", side_effect=run):
            return device_mcp.call(name, args, self.config)

    def test_rotate_is_maestros_set_orientation_on_the_simulator(self):
        self.assertFalse(self.call("rotate", orientation="landscape")[0])
        self.assertEqual(self.flows[-1], "appId: io.github.mayassistant.may.playground\n---\n- setOrientation: LANDSCAPE_LEFT\n")
        self.assertFalse(self.call("rotate", orientation="portrait")[0])
        self.assertEqual(self.flows[-1].splitlines()[-1], "- setOrientation: PORTRAIT")

    def test_two_refused_acts_in_a_row_stop_the_agent_blocked(self):
        """Run 40203481816: every iOS act after the first refusal was refused too, 90 s each (coordinator, 25 Oct). Run
        40309200520: three still cost 9 minutes a scenario, so two in a row now stop it (coordinator, 26 Oct)."""
        with patch("device_mcp.flow", side_effect=[1, 0, 1, 0, 1, 1]) as flow:
            answers = [self.call("tap", x=180, y=120) for _ in range(4)]
            self.assertEqual([failed for failed, _ in answers], [True, False, True, False],
                             "a taken act starts the count again")
            self.assertFalse(self.config["wedged"])
            self.assertTrue(self.call("tap", x=180, y=120)[0])
            self.assertFalse(self.config["wedged"], "one refusal alone does not stop it")
            failed, content = self.call("tap", x=180, y=120)
        self.assertTrue(failed)
        self.assertEqual(content[0]["text"], device_mcp.WEDGED_TEXT)
        self.assertEqual(flow.call_count, 6)
        self.assertTrue(Path(self.config["result"]).is_file(), "the stop was not recorded at once")
        stored = json.loads(Path(self.config["result"]).read_text())
        self.assertEqual((stored["outcome"], stored.get("wedged")), ("blocked", True),
                         "recorded at once, so an agent that never calls done still leaves its reason")
        for name, args in (("screenshot", {}), ("hierarchy", {}), ("tap", {"x": 1, "y": 1}), ("wait", {"seconds": 1})):
            with self.subTest(name=name):
                self.assertEqual(self.call(name, **args), (True, [{"type": "text", "text": device_mcp.WEDGED_TEXT}]))
        self.assertFalse(self.call("done", outcome="completed", summary="it worked")[0])
        stored = json.loads(Path(self.config["result"]).read_text())
        self.assertEqual((stored["outcome"], stored.get("wedged")), ("completed", True), "done never clears it")
        verdict = device_tests.combined({"server": []}, {"state": "ok", **stored}, ("pass", ""))
        self.assertEqual(verdict, {"verdict": "fail", "reason": device_tests.WEDGED},
                         "a stopped agent is never a pass, and the report says why")
        self.assertIn(device_tests.WEDGED, publish.REASONS)

    def test_a_snapshot_timeout_after_a_read_that_timed_out_stops_the_agent_at_once(self):
        """Run 40309200520: the chat's snapshot never came back; one more refusal there only spends another minute. Its
        diagnostics: in poll-skip and onboarding the tap was COMPLETED and the screen never settled (a settle timeout),
        which counts toward the two in a row and never stops it alone (independent review of #139)."""
        def refused_with(cause):
            def flow(config, command):
                config["refusal_cause"] = cause
                return 1
            return flow

        for read, act, wedged in (("snapshot timeout", "snapshot timeout", True), (None, "snapshot timeout", False),
                                  ("no answer", "no answer", True), ("snapshot timeout", "no answer", True),
                                  ("no answer", "snapshot timeout", True), (None, "no answer", False),
                                  ("did not start", "no answer", False), ("no answer", "did not start", False),
                                  ("snapshot timeout", "lost connection", False), ("not idle", "snapshot timeout", False)):
            with self.subTest(read=read, act=act):
                self.config.update(refusals=0, wedged=False, dump_cause=read)
                with patch("device_mcp.flow", side_effect=refused_with(act)):
                    failed, content = self.call("tap", x=180, y=120)
                self.assertTrue(failed)
                self.assertEqual(self.config["wedged"], wedged)
                self.assertEqual(content[0]["text"] == device_mcp.WEDGED_TEXT, wedged)

    def test_an_act_the_driver_did_not_answer_counts_toward_two_in_a_row(self):
        def refused(config, command):
            config["refusal_cause"] = "no answer"
            return 1

        with patch("device_mcp.flow", side_effect=refused):
            self.call("tap", x=180, y=120)
            self.assertFalse(self.config["wedged"], "one slow act after a read that worked does not end the scenario")
            failed, content = self.call("tap", x=180, y=120)
        self.assertEqual((failed, content[0]["text"], self.config["wedged"]), (True, device_mcp.WEDGED_TEXT, True))

    def test_a_taken_act_clears_an_earlier_reads_time_out(self):
        """Independent review of #139: a read that timed out before an act that was taken says nothing of the screen
        after it, so a later snapshot timeout alone does not stop the agent."""
        def refused(config, command):
            config["refusal_cause"] = "snapshot timeout"
            return 1

        self.config.update(dump_cause="snapshot timeout")
        with patch("device_mcp.flow", return_value=0):
            self.assertFalse(self.call("tap", x=180, y=120)[0])
        self.assertIsNone(self.config["dump_cause"])
        with patch("device_mcp.flow", side_effect=refused):
            failed, content = self.call("tap", x=180, y=120)
        self.assertTrue(failed)
        self.assertFalse(self.config["wedged"])
        self.assertNotEqual(content[0]["text"], device_mcp.WEDGED_TEXT)

    def test_each_act_is_held_act_seconds_at_most(self):
        seen = []
        with patch("device_mcp.driver_call", side_effect=lambda config, name, arguments, seconds: seen.append(
                (name, seconds)) or (0, b"")):
            device_mcp.flow(self.config, "- back")
        self.assertEqual(seen, [("run", device_mcp.ACT_SECONDS)])
        self.assertLessEqual(device_mcp.ACT_SECONDS, 60)

    def test_each_act_is_one_fixed_maestro_command_in_points(self):
        self.call("tap", x=180, y=120)
        self.assertEqual(self.flows[-1], 'appId: io.github.mayassistant.may.playground\n---\n- tapOn:\n'
                                         '    point: "60,40"\n    waitToSettleTimeoutMs: 3000\n',
                         "screenshot pixels become points (3x), and the settle wait after the tap is capped")
        self.call("type", text="Hello May, tag qa-123")
        self.assertEqual(self.flows[-1].splitlines()[-1], '- inputText: "Hello May, tag qa-123"')
        self.call("swipe", x1=600, y1=1800, x2=600, y2=600, ms=500)
        self.assertEqual(self.flows[-1].splitlines()[2:], ['- swipe:', '    start: "200,600"', '    end: "200,200"',
                                                           '    duration: 500', '    waitToSettleTimeoutMs: 3000'])
        self.call("back")
        self.assertIn('start: "1%,50%"', self.flows[-1])
        self.assertTrue(self.flows[-1].endswith("    waitToSettleTimeoutMs: 3000\n"))
        acts = [argv for argv, _ in self.calls if argv[0] == "/m/maestro" and argv[3:4] == ["test"]]
        self.assertEqual(len(acts), 4)
        self.assertTrue(self.config["driver"].starts == 1, "one Maestro driver serves every act and read")
        self.assertTrue(all(env.get("JAVA_HOME") == "/java" and "SECRET_THING" not in env for _, env in self.calls))

    def test_a_refused_acts_driver_lines_are_kept_redacted_and_capped(self):
        """Coordinator, 25 Oct: iOS notes lost every tap after the Agenda tab, and the driver's words were never kept."""
        said = (b"".join(b"Running on simulator, step %d\n" % n for n in range(60)) +
                b"Authorization: Bearer abc\nsam@example.com was signed in\nTap on point (60,40)... FAILED\n")

        def run(argv, capture_output, stdin, timeout, env):
            listed = simctl_list(argv, self.bundle)
            if listed is not None:
                return subprocess.CompletedProcess(argv, 0, listed, b"")
            return subprocess.CompletedProcess(argv, 1, said, b"Error: could not find the element\n")

        start = datetime.datetime(2026, 10, 25, 3, 2, 57, 120456, tzinfo=datetime.timezone.utc)
        moments = iter([start, start + datetime.timedelta(seconds=90, milliseconds=5)])
        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.utc_now", side_effect=moments):
            failed, content = device_mcp.call("tap", {"x": 180, "y": 120}, self.config)
        self.assertEqual((failed, content[0]["text"]), (True, "The device did not take it"))
        self.assertTrue((self.work / device_mcp.DRIVER_FILE).is_file(), "a refused act is kept")
        kept = (self.work / device_mcp.DRIVER_FILE).read_bytes()
        self.assertTrue(kept.startswith(b"== refused: - tapOn: (action 1, 2026-10-25 03:02:57.120 to "
                                        b"2026-10-25 03:04:27.125 UTC) ==\n"), kept[:100])
        self.assertIn(b"Tap on point (60,40)... FAILED\nError: could not find the element\n", kept)
        self.assertIn(b"***@example.com was signed in", kept)
        for absent in (b"Bearer", b"sam@", b"step 0\n", b"step 20\n"):
            self.assertNotIn(absent, kept)
        self.assertEqual(len(kept.splitlines()), 1 + device_mcp.DRIVER_LINES - 1 + 2,
                         "the last 40 lines, one dropped, the runner's counts and Maestro's")
        self.assertTrue(kept.endswith(b"runner log: unreadable\nmaestro driver: starts 1\n"),
                        "this fake's log show fails too, and its Maestro wrote no log")
        with patch("device_mcp.subprocess.run", side_effect=run):
            for _ in range(200):
                device_mcp.call("tap", {"x": 180, "y": 120}, self.config)
        self.assertLessEqual((self.work / device_mcp.DRIVER_FILE).stat().st_size, device_mcp.MAX_DRIVER)
        self.assertTrue((self.work / device_mcp.DRIVER_FILE).read_bytes().startswith(kept), "the first refusals stay")

    def test_a_refused_act_keeps_the_xctest_runners_counts_for_its_window(self):
        """Coordinator, 31 Oct (run 41164564379): a tap never came back and a swipe hung after COMPLETED on a static
        screen. The XCTest runner's own log over each refused act's window is counted into fixed words, never kept."""
        said = device_mcp.NO_ANSWER_LINE
        runner = (b"Timestamp               Ty Process[PID:TID]\n"
                  b"2026-10-31 03:48:57.001 Df maestro-driver-iosUITests-Runner[1:2] Synthesize event\n"
                  b"2026-10-31 03:48:57.020 Df maestro-driver-iosUITests-Runner[1:2] Wait for io.github.x to idle\n"
                  b"2026-10-31 03:49:27.020 Df maestro-driver-iosUITests-Runner[1:2] Wait for io.github.x to idle\n"
                  b"2026-10-31 03:49:30.000 Df maestro-driver-iosUITests-Runner[1:2] App animations complete "
                  b"notification not received, will attempt to continue.\n"
                  b"2026-10-31 03:49:31.000 Df maestro-driver-iosUITests-Runner[1:2] sam@example.com Bearer abc\n"
                  b"\n")
        asked = []

        def run(argv, capture_output, stdin, timeout, env):
            listed = simctl_list(argv, self.bundle)
            if listed is not None:
                return subprocess.CompletedProcess(argv, 0, listed, b"")
            if "log" in argv:
                asked.append((argv[argv.index("--start") + 1], argv[argv.index("--end") + 1],
                              argv[argv.index("--predicate") + 1], timeout))
                return subprocess.CompletedProcess(argv, 0, runner, b"")
            return subprocess.CompletedProcess(argv, 1, said, b"")

        start = datetime.datetime(2026, 10, 31, 3, 48, 56, 579000, tzinfo=datetime.timezone.utc)
        moments = iter([start, start + datetime.timedelta(seconds=60, milliseconds=707)])
        with patch("device_mcp.subprocess.run", side_effect=run), patch("device_mcp.utc_now", side_effect=moments):
            failed, _ = device_mcp.call("tap", {"x": 180, "y": 120}, self.config)
        self.assertTrue(failed)
        self.assertEqual(asked, [("2026-10-31 03:48:56", "2026-10-31 03:49:58", 'process BEGINSWITH "maestro-driver"',
                                  device_mcp.RUNNER_SECONDS)])
        kept = (self.work / device_mcp.DRIVER_FILE).read_bytes()
        self.assertTrue(kept.endswith(device_mcp.NO_ANSWER_LINE + b"runner log: idle waits 2, animations not "
                                      b"complete 1, quiescence 0, event synthesis 1, snapshots 0, timeouts 0, other 1\n"
                                      b"runner other by category: no category 1\nmaestro driver: starts 1\n"),
                        kept)
        for absent in (b"Bearer", b"sam@", b"io.github.x", b"Synthesize"):
            self.assertNotIn(absent, kept, "only the counts are kept")
        self.assertEqual(self.config["refusal_cause"], "no answer", "the driver never answered the act")

    def test_the_runners_other_lines_are_counted_by_category_alone(self):
        """Run 41180883244: 133 of a hung act's runner lines matched no kind. They are counted by their log category
        ([subsystem:category]), a name alone, the RUNNER_TOP most frequent kept; never a word of the line."""
        lines = [b"Timestamp               Ty Process[PID:TID]\n"]
        lines += [b"2026-10-31 07:53:40.0 Df maestro-driver-iosUITests-Runner[1:2] [com.apple.dt.xctest:Automation] "
                  b"sam@example.com tapped\n"] * 4
        lines += [b"2026-10-31 07:53:41.0 Df maestro-driver-iosUITests-Runner[1:2] [com.apple.UIKit:EventDispatch] x\n"] * 2
        lines += [b"2026-10-31 07:53:42.0 Df maestro-driver-iosUITests-Runner[1:2] Bearer abc no bracket\n"]
        lines += [b"2026-10-31 07:53:42.0 Df maestro-driver-iosUITests-Runner[1:2] [not a name: has spaces] y\n"]
        lines += [b"2026-10-31 07:53:43.0 Df maestro-driver-iosUITests-Runner[1:2] [a.b:c%d] y\n"]
        lines += [b"2026-10-31 07:53:44.0 Df maestro-driver-iosUITests-Runner[1:2] [k%d.sub:cat] z\n" % n for n in range(6)]
        with patch("device_mcp.tool", return_value=(0, b"".join(lines))):
            counts = device_mcp.runner_counts(self.config, device_mcp.utc_now(), device_mcp.utc_now())
        self.assertEqual(counts["other"], 15)
        self.assertEqual(counts["other by category"], [("com.apple.dt.xctest:Automation", 4), ("no category", 3),
                                                       ("com.apple.UIKit:EventDispatch", 2), ("k0.sub:cat", 1),
                                                       ("k1.sub:cat", 1)])
        line = device_mcp.runner_line(counts)
        self.assertTrue(line.endswith(b"other 15\nrunner other by category: com.apple.dt.xctest:Automation 4, "
                                      b"no category 3, com.apple.UIKit:EventDispatch 2, k0.sub:cat 1, k1.sub:cat 1\n"),
                        line)
        for absent in (b"sam@", b"Bearer", b"tapped", b"spaces"):
            self.assertNotIn(absent, line)
        with patch("device_mcp.tool", return_value=(0, b"x [s:c] idle wait for io.x to idle\n")):
            self.assertNotIn(b"by category", device_mcp.runner_line(
                device_mcp.runner_counts(self.config, device_mcp.utc_now(), device_mcp.utc_now())),
                "with no other line there is no category line")

    def test_an_act_the_driver_did_not_answer_after_a_timed_out_read_stops_the_agent(self):
        """Independent review of #175: the MCP driver's own time-out is "no answer", never a snapshot time-out, and it
        stops the agent after a read that timed out just as a snapshot time-out did."""
        def hung(config, command):
            config["refusal_cause"] = "no answer"
            return 1

        for read, wedged in (("snapshot timeout", True), ("no answer", True), (None, False)):
            with self.subTest(read=read):
                self.config.update(refusals=0, wedged=False, dump_cause=read)
                with patch("device_mcp.flow", side_effect=hung):
                    self.call("tap", x=180, y=120)
                self.assertEqual(self.config["wedged"], wedged)

    def test_refused_acts_are_stamped_on_the_utc_clock_the_watchdog_lines_use(self):
        self.assertEqual(device_mcp.utc_now().utcoffset(), datetime.timedelta(0))

    def test_a_taken_act_keeps_nothing(self):
        self.call("tap", x=180, y=120)
        self.assertFalse((self.work / device_mcp.DRIVER_FILE).exists())

    def tap_on(self, profile_scale, tree, x=579, y=2295):
        """One tap with the simulator's device type giving profile_scale: (the agent's reply, the flows run)."""
        bundle, flows = device_type(self.work / f"types-{profile_scale}", profile_scale), []
        self.config["scale"] = None

        def run(argv, capture_output, stdin, timeout, env):
            listed = simctl_list(argv, bundle)
            if listed is not None:
                return subprocess.CompletedProcess(argv, 0, listed, b"")
            if argv[-1].endswith("act.yaml"):
                flows.append(Path(argv[-1]).read_text())
            out = json.dumps(tree).encode() if argv[3:4] == ["hierarchy"] else b""
            return subprocess.CompletedProcess(argv, 0, out, b"")

        with patch("device_mcp.subprocess.run", side_effect=run):
            return device_mcp.call("tap", {"x": x, "y": y}, self.config), flows

    def test_the_scale_is_the_simulators_own_never_the_hierarchys_widest_box(self):
        """Run 40155638626: an iPhone 16 Pro hierarchy whose widest box was 322 points gave 3.75, and the Agenda tab's
        tap at screenshot pixel (579, 2295) went to (153, 613) instead of (193, 765)."""
        narrow = {"attributes": {"bounds": "[0,0][322,700]"}, "children": [
            {"attributes": {"text": "Agenda", "clickable": "true", "bounds": "[160,740][226,790]"}}]}
        for scale, point in ((3.0, "193,765"), (2, "290,1148")):
            _, flows = self.tap_on(scale, narrow)
            self.assertEqual(len(flows), 1, "the tap was placed")
            self.assertIn(f'point: "{point}"', flows[0])

    def test_an_unknown_scale_places_no_tap_and_says_so_in_the_private_log(self):
        for scale in (None, 3.5, 1, True):
            with self.subTest(scale=scale):
                (self.work / device_mcp.DRIVER_FILE).unlink(missing_ok=True)
                (failed, content), flows = self.tap_on(scale, IOS_TREE)
                self.assertTrue(failed)
                self.assertIn("screen scale is unknown", content[0]["text"])
                self.assertEqual(flows, [], "no tap is guessed")
                self.assertTrue((self.work / device_mcp.DRIVER_FILE).is_file(), "the private log says the scale is unknown")
                self.assertIn(b"== refused: scale unknown:", (self.work / device_mcp.DRIVER_FILE).read_bytes())

    def test_a_failed_hierarchy_or_refused_act_keeps_the_drivers_cause_in_fixed_words(self):
        """Run 40290647340: "iOS hierarchy failed" said nothing of why; the driver's output is sorted into
        DRIVER_CAUSES and only the word is kept (coordinator, 26 Oct)."""
        cases = {device_mcp.NO_ANSWER_LINE: "no answer",
                 device_mcp.NO_START_LINE: "did not start",
                 b"Timed out waiting for the snapshot of the accessibility hierarchy": "snapshot timeout",
                 b"Failed to wait for app to idle (quiescence)": "not idle",
                 b"io.grpc.StatusRuntimeException: UNAVAILABLE: Connection refused": "lost connection",
                 b"Application io.github.mayassistant.may.playground is not running": "app not running",
                 b"Bearer abc.def.ghi something else": "other"}
        for said, cause in cases.items():
            with self.subTest(cause=cause):
                self.failing = {"hierarchy": said, "act": said}
                self.config.update(actions=0, refusals=0, done=False, hierarchy="", wedged=False)
                self.assertTrue(self.call("tap", x=180, y=120)[0])
                self.assertFalse(self.call("done", outcome="blocked", summary="stuck")[0])
                stored = json.loads(Path(self.config["result"]).read_text())
                self.assertEqual((stored["hierarchy_failure"], stored["hierarchy_cause"], stored["refusal_cause"]),
                                 ("iOS hierarchy failed", cause, cause))
                self.assertNotIn(b"Bearer", Path(self.config["result"]).read_bytes())
        self.failing = {}
        self.config.update(done=False)
        self.call("done", outcome="completed", summary="fine")
        stored = json.loads(Path(self.config["result"]).read_text())
        self.assertEqual((stored["hierarchy_failure"], stored["hierarchy_cause"]), (None, None),
                         "a read that worked keeps no cause")
        self.assertEqual(device_mcp.DRIVER_CAUSES, ("no answer", "did not start", "not idle", "snapshot timeout",
                                                    "lost connection", "app not running",
                                                    "scale unknown", "typed nothing", "driver died", "other"))
        # Independent review of #175: `maestro test`'s step lines are retired with that driver; such words, or a
        # driver line inside other text, are never this client's fixed lines.
        for words, cause in ((b"Tap on point (133,577)...\n(timed out)\n", "snapshot timeout"),
                             (b"Swipe from (1,2) to (3,4)... COMPLETED\n", "other"),
                             (b"x " + device_mcp.NO_ANSWER_LINE, "other"),
                             (device_mcp.NO_START_LINE + b"Timed out", "snapshot timeout")):
            with self.subTest(words=words):
                self.assertEqual(device_mcp.driver_cause(words), cause)

    def test_the_hierarchy_is_in_screenshot_pixels(self):
        failed, content = self.call("hierarchy")
        self.assertFalse(failed)
        self.assertEqual(content[0]["text"].splitlines(), ["text='Chats' | id=tab | clickable | (180, 120)",
                                                           "desc='New chat' | (1020, 2430)"])
        failed, content = self.call("screenshot")
        self.assertEqual((failed, content[0]["type"]), (False, "image"))

    def test_a_card_rows_reads_count_the_messages_the_chat_shows_and_keep_a_screenshot(self):
        """N, 30 Oct: a blank chat has no message laid out between its header and its composer; each read that shows
        the chat keeps how many it shows (never their words) and a screenshot taken at once."""
        self.config["look"] = True
        header = {"resource-id": "chat.header", "text": "May", "bounds": "[0,50][393,110]"}
        composer = {"resource-id": "chat.composer", "bounds": "[0,760][393,840]"}
        line = {"text": "qa-1 line for the device test", "bounds": "[20,600][380,660]"}
        reply = {"text": "ready", "bounds": "[20,680][200,720]"}
        above = {"text": "an older message", "bounds": "[20,0][380,40]"}
        chrome = {"resource-id": "chat.starter", "text": "Plan my day", "bounds": "[20,500][380,540]"}
        tree = lambda *nodes: {"attributes": {"bounds": "[0,0][393,852]"},
                               "children": [{"attributes": node} for node in nodes]}
        for nodes in ((header, composer, line, reply, above, chrome), (header, composer, above, chrome),
                      (header, line), (composer, line, reply)):
            with self.subTest(nodes=[n.get("resource-id") or n.get("text") for n in nodes]), \
                    patch(__name__ + ".IOS_TREE", tree(*nodes)):
                self.assertFalse(self.call("hierarchy")[0])
        looks = json.loads(Path(self.config["result"]).read_text()).get("looks")
        self.assertEqual(looks, [{"shown": 2, "shot": "look-1.png"}, {"shown": 0, "shot": "look-2.png"}],
                         "a read without the header or the composer is not a look at the chat")
        self.assertTrue((self.work / "look-1.png").read_bytes().startswith(b"\x89PNG"))
        self.assertNotIn("line for the device test", json.dumps(looks))
        with patch(__name__ + ".IOS_TREE", tree(header, composer, line)):
            for _ in range(device_mcp.MAX_LOOKS + 2):
                self.call("hierarchy")
        self.assertEqual(len(self.config["looks"]), device_mcp.MAX_LOOKS)
        self.assertEqual(device_agent.looks(self.config["looks"] + [{"shown": "3"}, {"shown": 1, "shot": "../x.png"}]),
                         self.config["looks"][:device_mcp.MAX_LOOKS])
        self.assertEqual(device_agent.looks([{"shown": 1, "shot": "../x.png"}]), [{"shown": 1, "shot": None}])

    def test_a_cards_thread_is_looked_at_like_the_chat(self):
        """Coordinator, 31 Oct (run 41146800805): the card opens its thread, where Samuel saw the blank. A message or
        item thread and a task thread count by their own header and composer (N, iOS #1527), their own ids are chrome,
        and one view's header with another's composer is no look."""
        self.config["look"] = True
        line = {"text": "May's tagged line", "bounds": "[20,600][380,660]"}
        tree = lambda *nodes: {"attributes": {"bounds": "[0,0][393,852]"},
                               "children": [{"attributes": node} for node in nodes]}
        for prefix in ("messageThread", "thread"):
            header = {"resource-id": prefix + ".header", "text": "Book the dentist", "bounds": "[0,50][393,110]"}
            composer = {"resource-id": prefix + ".composer", "text": "Reply", "bounds": "[0,760][393,840]"}
            card = {"resource-id": prefix + ".replies", "text": "No replies yet", "bounds": "[20,700][380,740]"}
            with self.subTest(prefix=prefix), patch(__name__ + ".IOS_TREE", tree(header, composer, line, card)):
                self.assertFalse(self.call("hierarchy")[0])
        mixed = ({"resource-id": "chat.header", "bounds": "[0,50][393,110]"},
                 {"resource-id": "messageThread.composer", "bounds": "[0,760][393,840]"}, line)
        with patch(__name__ + ".IOS_TREE", tree(*mixed)):
            self.assertFalse(self.call("hierarchy")[0])
        looks = json.loads(Path(self.config["result"]).read_text()).get("looks")
        self.assertEqual([look["shown"] for look in looks], [1, 1], "each thread shows its one message; mixed is none")

    def test_an_ios_thread_whose_words_are_labels_is_not_blank(self):
        """Run 41169912308: the thread showed May's message, its card and "No replies yet", and the row failed as blank.
        On iOS, Maestro gives a SwiftUI Text's string as accessibilityText with text empty; the thread itself is a
        container with its own id and no words (may-app MessageThreadViews: .accessibilityElement(children: .contain))."""
        self.config["look"] = True
        tree = lambda *nodes: {"attributes": {"bounds": "[0,0][402,874]"},
                               "children": [{"attributes": node} for node in nodes]}
        header = {"resource-id": "messageThread.header", "text": "", "accessibilityText": "Book the dentist, In May's chat",
                  "bounds": "[60,52][390,104]"}
        composer = {"resource-id": "messageThread.composer", "text": "", "accessibilityText": "",
                    "bounds": "[14,730][388,830]"}
        container = {"resource-id": "messageThread", "text": "", "accessibilityText": "", "bounds": "[0,0][402,874]"}
        message = {"resource-id": "", "text": "", "accessibilityText": "I can keep track of this and check in with you",
                   "bounds": "[84,420][380,500]"}
        card = {"resource-id": "", "text": "", "accessibilityText": "Accept", "bounds": "[230,560][355,600]"}
        back = {"resource-id": "", "text": "", "accessibilityText": "Back", "bounds": "[16,60][60,104]"}
        speak = {"resource-id": "", "text": "", "accessibilityText": "Speak", "bounds": "[284,782][378,814]"}
        for nodes, shown in (((header, composer, container, message, card, back, speak), 2),
                             ((header, composer, container, back, speak), 0)):
            with self.subTest(shown=shown), patch(__name__ + ".IOS_TREE", tree(*nodes)):
                self.assertFalse(self.call("hierarchy")[0])
        looks = json.loads(Path(self.config["result"]).read_text()).get("looks")
        self.assertEqual([look["shown"] for look in looks], [2, 0],
                         "labels in the thread count; the container, Back (above it) and Speak (in the composer) do not")
        self.assertTrue(device_mcp.shown_words({"content-desc": "Photo of the receipt"}), "Android's label counts too")
        self.assertFalse(device_mcp.shown_words({"text": " ", "accessibilityText": ""}))

    def test_a_threads_replies_rule_is_chrome(self):
        """N and the coordinator, 31 Oct: "No replies yet" is the thread's rule, never a message, by each id it has:
        iOS's messageThread.replies, a task thread's thread.replies, and the design system's mayThread.replies (Android),
        in whichever view shows it."""
        self.config["look"] = True
        tree = lambda *nodes: {"attributes": {"bounds": "[0,0][402,874]"},
                               "children": [{"attributes": node} for node in nodes]}
        rule = {"text": "", "accessibilityText": "No replies yet", "bounds": "[20,620][380,650]"}
        shapes = (("messageThread", "messageThread.replies"), ("thread", "thread.replies"), ("thread", "mayThread.replies"),
                  ("messageThread", "mayThread.replies"), ("chat", "messageThread.replies"))
        for prefix, rule_id in shapes:
            self.config["looks"] = []  # at most MAX_LOOKS are kept a run; each shape is its own look here
            header = {"resource-id": prefix + ".header", "accessibilityText": "Book the dentist",
                      "bounds": "[60,52][390,104]"}
            composer = {"resource-id": prefix + ".composer", "bounds": "[14,730][388,830]"}
            with self.subTest(rule=rule_id), patch(__name__ + ".IOS_TREE",
                                                   tree(header, composer, dict(rule, **{"resource-id": rule_id}))):
                self.assertFalse(self.call("hierarchy")[0])
                self.assertEqual([look["shown"] for look in self.config["looks"]], [0],
                                 "a thread showing only its rule is blank")
        self.assertEqual(device_mcp.LOOK_CHROME, ("messageThread.replies", "thread.replies", "mayThread.replies"))

    def test_a_row_without_a_card_counts_no_looks(self):
        with patch(__name__ + ".IOS_TREE", {"attributes": {}, "children": [
                {"attributes": {"resource-id": "chat.header", "bounds": "[0,50][393,110]"}},
                {"attributes": {"resource-id": "chat.composer", "bounds": "[0,760][393,840]"}}]}):
            self.call("hierarchy")
        self.assertNotIn("looks", json.loads(Path(self.config["result"]).read_text()))
        self.assertFalse(list(self.work.glob("look-*.png")))
        self.assertTrue(device_mcp.settings({"MAY_DEVICE_PLATFORM": "ios", "MAY_DEVICE_UDID": IOS_UDID,
                                             "MAY_DEVICE_MAESTRO": "/m", "MAY_DEVICE_LOOK": "chat",
                                             "MAY_DEVICE_BUNDLE": "io.github.mayassistant.may.playground",
                                             "MAY_DEVICE_AGENT_RESULT": "/r"})["look"])

    def test_no_yaml_or_odd_text_reaches_maestro(self):
        for text in ('a"\n- runScript: x', "a\\b", "x: y\n- openLink: z", "it's"):
            with self.subTest(text=text):
                self.assertTrue(self.call("type", text=text)[0])
        self.assertEqual(self.flows, [])

    def typed(self, value, text="This is device test qa-123", focused="true"):
        """One iOS type act whose next hierarchy has a field (focused or not) holding value: (failed, the answer)."""
        self.tree = {"attributes": {"bounds": "[0,0][393,852]"}, "children": [
            {"attributes": {"text": "Ask May", "focused": "false", "bounds": "[0,700][393,740]"}},
            {"attributes": {"value": value, "hintText": "Add notes", "focused": focused, "bounds": "[0,760][393,800]"}}]}
        failed, content = self.call("type", text=text)
        return failed, content[0]["text"]

    def test_a_type_says_what_the_focused_field_now_holds(self):
        """Coordinator, 28 Oct: iOS inputText came back COMPLETED with no text in the field, and the agent heard Done."""
        self.assertEqual(self.typed("This is device test qa-123"),
                         (False, "Done. The focused field now reads: 'This is device test qa-123'"))
        reads = [argv for argv, _ in self.calls if argv[3:4] == ["hierarchy"]]
        self.assertEqual(len(reads), 1, "one read after the act")
        self.assertEqual((self.config["refusals"], self.config.get("refusal_cause")), (0, None))
        self.assertEqual(self.typed("This is device text qa-123.", text="This is device test qa-123")[0], False,
                         "a word autocorrect changed still leaves the act taken")
        self.assertEqual(self.typed("write to sam@example.com", text="write to sam@example.com"),
                         (False, "Done. The focused field now reads: 'write to ***@example.com'"))
        self.assertEqual(self.typed("token=abc test"), (False, "Done. The focused field now reads: '(hidden)'"))

    def test_a_type_that_left_the_field_without_its_words_is_a_refused_act(self):
        # An empty field's value can be its placeholder, and the notes goal types "... note ...": neither counts.
        for value, shown in (("", ""), ("Add notes", ""), ("Notes", "Notes")):
            with self.subTest(value=value):
                (self.work / device_mcp.DRIVER_FILE).unlink(missing_ok=True)
                self.config.update(refusals=0, refusal_cause=None)
                failed, said = self.typed(value, text="qa-123 note from the device test")
                self.assertEqual((failed, said),
                                 (True, f"The device did not take it: the focused field reads {shown!r}"))
                self.assertEqual((self.config["refusals"], self.config["refusal_cause"]), (1, "typed nothing"))
                kept = (self.work / device_mcp.DRIVER_FILE).read_bytes()
                self.assertTrue(kept.startswith(b"== refused: - inputText:"), kept[:60])
                self.assertIn(device_mcp.TYPED_NOTHING_LINE, kept)
        stored = json.loads(Path(self.config["result"]).read_text())
        self.assertEqual(stored["refusal_cause"], "typed nothing", "the cause reaches the agent's record")
        self.assertEqual(device_tests.sealed_agent(stored)["refusal_cause"], "typed nothing")
        self.assertTrue(publish.agent_ok(device_tests.sealed_agent(stored)), "publish takes the new word")
        self.typed("")
        self.assertEqual(self.typed("")[1], device_mcp.WEDGED_TEXT, "typed nothing counts toward the fail-fast")

    def test_a_field_that_cannot_be_read_is_said_and_the_act_stays_taken(self):
        self.assertEqual(self.typed("", focused="false"),
                         (False, "Done; the focused field could not be read, so take a hierarchy"))
        self.failing = {"hierarchy": b"Failed to wait for app to idle (quiescence)"}
        self.assertEqual(self.typed("")[0], False)
        self.assertEqual((self.config["refusals"], self.config.get("refusal_cause")), (0, None))
        self.failing = {"act": b"Timed out"}
        before = len([argv for argv, _ in self.calls if argv[3:4] == ["hierarchy"]])
        self.assertEqual(self.typed("")[1], "The device did not take it", "a refused type is not read back")
        self.assertEqual(len([argv for argv, _ in self.calls if argv[3:4] == ["hierarchy"]]), before)

    def test_settings_refuse_an_odd_simulator_or_bundle(self):
        good = {"MAY_DEVICE_PLATFORM": "ios", "MAY_DEVICE_UDID": IOS_UDID, "MAY_DEVICE_MAESTRO": "/m",
                "MAY_DEVICE_BUNDLE": "io.github.mayassistant.may.playground", "MAY_DEVICE_AGENT_RESULT": "/r"}
        self.assertIsNotNone(device_mcp.settings(good))
        for change in ({"MAY_DEVICE_UDID": "booted"}, {"MAY_DEVICE_BUNDLE": "com.apple.mobilesafari; x"},
                       {"MAY_DEVICE_PLATFORM": "web"}, {"MAY_DEVICE_MAESTRO": ""}):
            with self.subTest(change=change):
                self.assertIsNone(device_mcp.settings(dict(good, **change)))


HIERARCHY = (b'<?xml version="1.0"?><hierarchy><node text="" content-desc="" resource-id="" clickable="false" '
             b'bounds="[0,0][1080,2400]"><node text="Chats" content-desc="" resource-id="tab" clickable="true" '
             b'bounds="[0,0][100,60]"/></node></hierarchy>UI hierchary dumped to: /dev/tty')


class FakeMaestroMcp:
    """A `maestro mcp` child for McpDriver's tests: JSON-RPC over its stdin and stdout. answers: tool name -> (text,
    is_error), or "hang" (never answers) or "die" (closes its stdout)."""

    def __init__(self, argv, answers, started, **kwargs):
        self.argv, self.kwargs, self.answers, self.out, self.got = argv, kwargs, answers, queue.Queue(), []
        self.returncode, self.closed, self.signals, self.pid = None, False, [], 4000 + len(started)
        started.append(self)
        self.stdin, self.stdout = self, iter(self.out.get, None)

    def write(self, data):
        for line in data.decode().splitlines():
            message = json.loads(line)
            self.got.append(message)
            if message.get("method") == "initialize":
                # A request from the child that reuses our id is never taken for the reply.
                self.out.put(json.dumps({"jsonrpc": "2.0", "id": message["id"], "method": "roots/list"}).encode() + b"\n")
                said = {"error": {"code": -32603, "message": "no"}} if self.answers.get("_initialize") == "error" \
                    else {"result": {}}
                self.out.put(json.dumps({"jsonrpc": "2.0", "id": message["id"], **said}).encode() + b"\n")
            elif message.get("method") == "tools/call":
                answer = self.answers.get(message["params"]["name"], ("{}", False))
                if answer == "die":
                    self.returncode = 1
                    self.out.put(None)
                elif answer != "hang":
                    text, error = answer
                    for line in (b"not json\n",
                                 json.dumps({"jsonrpc": "2.0", "method": "notifications/message"}).encode() + b"\n",
                                 json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                             "method": "sampling/createMessage"}).encode() + b"\n",
                                 json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": {
                                     "content": [{"type": "text", "text": text}], "isError": error}}).encode() + b"\n"):
                        self.out.put(line)

    def flush(self):
        pass

    def close(self):
        self.closed = True

    def poll(self):
        return self.returncode

    def wait(self, seconds):
        if self.answers.get("_ignore_stop") and len(self.signals) < 2 and self.returncode is None:
            raise subprocess.TimeoutExpired("maestro", seconds)
        self.returncode = self.returncode if self.returncode is not None else 0
        return self.returncode

    def terminate(self):
        raise AssertionError("only the child's process group is signalled")

    def kill(self):
        raise AssertionError("only the child's process group is signalled")

    def group_signal(self, number):
        self.signals.append({signal.SIGTERM: "terminate", signal.SIGKILL: "kill"}[number])
        if number == signal.SIGKILL:
            self.returncode = -9


class McpDriverTests(unittest.TestCase):
    """Runs 41289745884 and 41302227814: every refused act started a new XCTest runner; one `maestro mcp` per agent
    session holds one."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = device_mcp.settings({"MAY_DEVICE_PLATFORM": "ios", "MAY_DEVICE_UDID": IOS_UDID,
                                           "MAY_DEVICE_MAESTRO": "/m/maestro",
                                           "MAY_DEVICE_BUNDLE": "io.github.mayassistant.may.playground",
                                           "MAY_DEVICE_AGENT_RESULT": str(Path(self.directory.name) / "result.json"),
                                           "PATH": "/usr/bin", "SECRET_THING": "x"})
        self.started, self.answers, self.groups = [], {}, []
        self.config["driver"] = device_mcp.McpDriver(
            self.config, popen=lambda argv, **kwargs: FakeMaestroMcp(argv, self.answers, self.started, **kwargs),
            killpg=self.killpg)

    def killpg(self, group, number):
        self.groups.append((group, number))
        child = next((child for child in self.started if child.pid == group), None)
        if child is None or child.returncode is not None and number == signal.SIGKILL and child.signals[-1:] == ["kill"]:
            raise ProcessLookupError(group)
        child.group_signal(number)

    def test_one_child_serves_every_call_and_reads_the_screen_once_before_the_first(self):
        self.answers["run"] = ("Flow executed successfully", False)
        for _ in range(3):
            self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "appId: x\n---\n- back\n"}, 5),
                             (0, b"Flow executed successfully"))
        [child] = self.started
        self.assertEqual(child.argv, ["/m/maestro", "mcp", "--no-viewer", "--working-dir", self.config["flows"]])
        self.assertEqual(child.kwargs["env"], self.config["env"])
        self.assertNotIn("SECRET_THING", child.kwargs["env"])
        self.assertTrue(child.kwargs["start_new_session"])
        methods = [message.get("method") for message in child.got]
        self.assertEqual(methods, ["initialize", "notifications/initialized"] + ["tools/call"] * 4)
        calls = [message["params"] for message in child.got if message.get("method") == "tools/call"]
        self.assertEqual(calls[0], {"name": "inspect_screen", "arguments": {"device_id": IOS_UDID}},
                         "the runner's one start, before any act")
        self.assertEqual(calls[1], {"name": "run", "arguments": {"yaml": "appId: x\n---\n- back\n", "device_id": IOS_UDID}})
        self.assertEqual(self.config["driver"].starts, 1)

    def test_only_run_and_inspect_screen_are_ever_called(self):
        for name in ("run_on_cloud", "open_maestro_viewer", "list_cloud_devices", "cheat_sheet", "take_screenshot"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.config["driver"].call(name, {}, 1)
        self.assertEqual(self.started, [], "nothing was started or sent")

    def test_an_error_result_is_a_refused_call_with_its_words(self):
        self.answers["run"] = ("Element not found: point 60,40", True)
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5),
                         (1, b"Element not found: point 60,40"))
        self.assertTrue(self.config["driver"].alive(), "an act the driver refused leaves it running")

    def test_a_call_that_does_not_answer_stops_the_child_and_two_starts_are_all_a_session_gets(self):
        self.answers["run"] = "hang"
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 0.2), (1, device_mcp.NO_ANSWER_LINE))
        first = self.started[0]
        self.assertTrue(first.closed, "its stdin was closed")
        self.assertFalse(self.config["driver"].alive())
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 0.2), (1, device_mcp.NO_ANSWER_LINE))
        self.assertEqual(len(self.started), 2, "one restart")
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 0.2), (1, device_mcp.DIED_LINE))
        self.assertEqual(len(self.started), 2, "never a third")
        self.assertTrue(self.config["driver_died"])

    def test_a_child_that_cannot_read_the_screen_at_start_is_stopped_and_counted(self):
        self.answers["inspect_screen"] = "die"
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5), (1, device_mcp.NO_START_LINE))
        self.assertEqual(device_mcp.driver_cause(device_mcp.NO_START_LINE), "did not start")
        self.assertEqual((len(self.started), self.config["driver"].starts), (1, 1))
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5), (1, device_mcp.DIED_LINE),
                         "the second start was the last one")
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5), (1, device_mcp.DIED_LINE))
        self.assertEqual(len(self.started), 2)

    def test_a_child_that_ignores_its_closed_stdin_is_asked_to_stop_then_killed(self):
        self.answers["_ignore_stop"] = True
        device_mcp.driver_call(self.config, "inspect_screen", {}, 5)
        self.config["driver"].stop()
        child = self.started[0]
        self.assertEqual((child.closed, child.signals), (True, ["terminate", "kill"]))
        self.assertEqual(self.groups, [(child.pid, signal.SIGTERM), (child.pid, signal.SIGKILL),
                                       (child.pid, signal.SIGKILL)], "the child's own group, never one process")
        self.assertFalse(self.config["driver"].alive())

    def test_a_stopped_child_that_left_its_closed_stdin_still_has_its_group_killed(self):
        device_mcp.driver_call(self.config, "inspect_screen", {}, 5)
        child = self.started[0]
        self.config["driver"].stop()
        self.assertEqual(self.groups, [(child.pid, signal.SIGKILL)], "whatever the child started goes with it")
        self.assertIsNone(self.config["driver"].group)

    def test_an_initialize_error_or_a_child_request_is_not_ready(self):
        self.answers["_initialize"] = "error"
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5), (1, device_mcp.NO_START_LINE))
        self.assertEqual([message.get("method") for message in self.started[0].got], ["initialize"],
                         "an initialize error is never taken as ready")

    def test_a_popen_failure_is_did_not_start(self):
        def broken(argv, **kwargs):
            raise OSError("no java")
        self.config["driver"].popen = broken
        self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5), (1, device_mcp.NO_START_LINE))

    def test_the_start_has_one_deadline_across_initialize_and_the_screen_read(self):
        self.answers["inspect_screen"] = "hang"
        seen, clock = [], [1000.0]
        real = device_mcp.McpDriver.request

        def timed(driver, method, params, seconds):
            seen.append(seconds)
            clock[0] += 100  # each step of the start takes 100 s of the allowance
            return real(driver, method, params, min(seconds, 0.2))
        with patch.object(device_mcp.McpDriver, "request", timed), \
                patch.object(device_mcp.time, "monotonic", lambda: clock[0]):
            self.assertEqual(device_mcp.driver_call(self.config, "run", {"yaml": "y"}, 5),
                             (1, device_mcp.NO_START_LINE))
        self.assertEqual(seen, [device_mcp.MCP_START_SECONDS, device_mcp.MCP_START_SECONDS - 100],
                         "the screen read has what initialize left of one allowance, never a second one")

    def test_a_child_that_ended_on_its_own_has_its_group_stopped_before_the_next_start(self):
        """Re-review of #175: a crashed child may leave its runner and xcodebuild behind."""
        device_mcp.driver_call(self.config, "inspect_screen", {}, 5)
        first = self.started[0]
        first.returncode = 1
        self.assertEqual(device_mcp.driver_call(self.config, "inspect_screen", {}, 5), (0, b"{}"))
        self.assertEqual(len(self.started), 2)
        self.assertIn((first.pid, signal.SIGKILL), self.groups, "the crashed child's group went first")
        self.assertEqual(self.config["driver"].group, self.started[1].pid, "only the new child's group is held")

    def test_only_ios_is_guarded_and_an_orphaned_server_ends_at_once(self):
        """Re-review of #175: on Android, an exit at once would skip stilled_dump's restore of the animation scales."""
        handled, threads = [], []

        class Thread:
            def __init__(self, target, args, daemon):
                threads.append((target, args, daemon))

            def start(self):
                pass
        android = dict(self.config, platform="android")
        self.assertFalse(device_mcp.guard(android, 10, handle=lambda *a: handled.append(a), thread=Thread))
        self.assertEqual((handled, threads), ([], []), "Android keeps its own exits")
        self.assertTrue(device_mcp.guard(self.config, 10, handle=lambda *a: handled.append(a), thread=Thread))
        self.assertEqual([number for number, _ in handled], [signal.SIGTERM])
        self.assertEqual(threads, [(device_mcp.watch_parent, (self.config, 10), True)])
        exits = []
        device_mcp.watch_parent({}, 1, getppid=lambda: 1, sleep=lambda seconds: self.fail("never waits"),
                                exit=exits.append)
        self.assertEqual(exits, [0], "a server that started orphaned is gone already")

    def test_the_result_is_never_left_cut_short(self):
        result = Path(self.config["result"])
        device_mcp.record(self.config, "unfinished", "")
        before = result.read_bytes()

        def cut(value, output):
            output.write('{"outcome": "compl')
            raise KeyboardInterrupt
        with patch("device_mcp.json.dump", side_effect=cut), self.assertRaises(KeyboardInterrupt):
            device_mcp.record(self.config, "completed", "all done")
        self.assertTrue(result.is_file(), "the earlier result is still there")
        self.assertEqual(result.read_bytes(), before, "the earlier result stands whole")
        self.assertEqual(sorted(path.name for path in result.parent.iterdir() if path.name.startswith(result.name)),
                         [result.name], "nothing partial is left beside it")

    def test_the_real_server_kills_its_driver_group_when_its_parent_is_killed_or_it_is_stopped(self):
        """Re-review of #175: the server as it runs, under a parent that is then killed, and stopped by SIGTERM."""
        for ending in ("parent killed", "SIGTERM"):
            with self.subTest(ending=ending), tempfile.TemporaryDirectory() as directory:
                self.run_real_server(Path(directory), ending)

    def run_real_server(self, directory, ending):
        pids = directory / "pids"
        maestro = directory / "maestro"
        maestro.write_text(f"""#!{sys.executable}
import json, os, subprocess, sys
sleeper = subprocess.Popen(["sleep", "300"])
with open({str(pids)!r}, "w") as out:
    out.write(f"{{os.getpid()}} {{sleeper.pid}}\\n")
runs = 0
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    runs += message.get("params", {{}}).get("name") == "run"
    if runs > 1:
        continue  # the second act never comes back: the server is mid-call when it is ended
    result = {{"content": [{{"type": "text", "text": "{{}}"}}], "isError": False}} \\
        if message.get("method") == "tools/call" else {{}}
    sys.stdout.write(json.dumps({{"jsonrpc": "2.0", "id": message["id"], "result": result}}) + "\\n")
    sys.stdout.flush()
""")
        maestro.chmod(0o755)
        server = Path(device_mcp.__file__).resolve()
        env = {"MAY_DEVICE_PLATFORM": "ios", "MAY_DEVICE_UDID": IOS_UDID, "MAY_DEVICE_MAESTRO": str(maestro),
               "MAY_DEVICE_BUNDLE": "io.github.mayassistant.may.playground",
               "MAY_DEVICE_AGENT_RESULT": str(directory / "result.json"), "PATH": os.environ.get("PATH", "/usr/bin")}
        parent = subprocess.Popen([sys.executable, "-I", "-c", f"""
import json, subprocess, sys, time
server = subprocess.Popen([sys.executable, {str(server)!r}], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
for message in ({{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {{}}}},
                {{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {{"name": "back", "arguments": {{}}}}}}):
    server.stdin.write((json.dumps(message) + "\\n").encode())
    server.stdin.flush()
    server.stdout.readline()
print(server.pid, flush=True)
message = {{"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {{"name": "back", "arguments": {{}}}}}}
server.stdin.write((json.dumps(message) + "\\n").encode())
server.stdin.flush()
time.sleep(300)
"""], stdout=subprocess.PIPE, env=env)
        self.addCleanup(self.end_parent, parent)
        line = parent.stdout.readline()
        self.assertTrue(line.strip(), "the server answered its first act")
        server_pid = int(line)
        maestro_pid, sleeper_pid = (int(pid) for pid in pids.read_text().split())
        for pid in (server_pid, maestro_pid, sleeper_pid):
            self.addCleanup(self.kill_quietly, pid)
        self.assertTrue(all(self.running(pid) for pid in (server_pid, maestro_pid, sleeper_pid)))
        time.sleep(0.5)  # the second act is in the server's hands, held until ACT_SECONDS without an answer
        if ending == "parent killed":
            parent.kill()
            parent.wait(10)
        else:
            os.kill(server_pid, signal.SIGTERM)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and any(self.running(pid) for pid in (server_pid, maestro_pid, sleeper_pid)):
            time.sleep(0.1)
        self.assertEqual([self.running(pid) for pid in (server_pid, maestro_pid, sleeper_pid)], [False] * 3,
                         "the server, its driver and what the driver started are all gone")

    @staticmethod
    def running(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        try:
            with open(f"/proc/{pid}/stat") as stat:
                return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
        except OSError:
            return True

    @staticmethod
    def end_parent(parent):
        if parent.poll() is None:
            parent.kill()
        parent.wait(10)
        parent.stdout.close()

    @staticmethod
    def kill_quietly(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    def test_a_server_that_is_stopped_or_loses_its_parent_kills_the_driver_group_at_once(self):
        device_mcp.driver_call(self.config, "inspect_screen", {}, 5)
        child = self.started[0]
        # A SIGTERM mid-stop: the child is no longer the driver's, but its group still is.
        self.config["driver"].child = None
        exits = []
        device_mcp.gone(self.config, exit=exits.append)
        self.assertEqual((exits, self.groups), ([0], [(child.pid, signal.SIGKILL)]))
        parents = iter([10, 10, 1])
        sleeps = []
        device_mcp.watch_parent(self.config, 10, getppid=lambda: next(parents), sleep=sleeps.append,
                                exit=exits.append)
        self.assertEqual((exits, sleeps), ([0, 0], [device_mcp.PARENT_SECONDS] * 2))
        self.assertEqual(self.groups[-1], (child.pid, signal.SIGKILL))
        empty = {}
        device_mcp.gone(empty, exit=exits.append)
        self.assertEqual(exits, [0, 0, 0], "a server with no driver still exits")

    def test_a_refused_act_after_the_driver_died_says_so_in_fixed_words(self):
        self.answers["run"] = "hang"
        with patch.object(device_mcp, "ACT_SECONDS", 0.2), patch("device_mcp.runner_counts", return_value=None):
            for _ in range(3):
                device_mcp.flow(self.config, "- back")
        self.assertEqual(self.config["refusal_cause"], "driver died")
        kept = (Path(self.config["flows"]) / device_mcp.DRIVER_FILE).read_bytes()
        self.assertTrue(kept.endswith(b"driver died\nrunner log: unreadable\nmaestro driver: starts 2\n"), kept)

    def test_inspect_screens_compact_tree_is_read_as_maestros_hierarchy(self):
        self.answers["inspect_screen"] = (json.dumps({
            "ui_schema": {"platform": "ios", "defaults": {"enabled": True, "focused": False, "txt": ""}},
            "elements": [{"b": "[0,0][393,852]", "c": [
                {"b": "[10,20][110,60]", "txt": "Chats", "rid": "tab", "clickable": True},
                {"b": "[300,780][380,840]", "a11y": "New chat", "focused": True, "val": "x", "hint": "Ask"}]}]}), False)
        nodes = list(device_mcp.ios_nodes(device_mcp.ios_tree(self.config)))
        self.assertIn({"enabled": True, "focused": False, "bounds": "[10,20][110,60]", "text": "Chats",
                       "resource-id": "tab", "clickable": True}, nodes)
        self.assertIn({"enabled": True, "focused": True, "bounds": "[300,780][380,840]", "accessibilityText": "New chat",
                       "value": "x", "hintText": "Ask"}, nodes)
        for broken in ("not json", json.dumps({"elements": "x"}), json.dumps([1])):
            with self.subTest(broken=broken):
                self.answers["inspect_screen"] = (broken, False)
                self.assertIsNone(device_mcp.ios_tree(self.config))


class PublishNotesTests(unittest.TestCase):
    def test_new_reasons_and_judge_notes_are_accepted_and_escaped(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            row = {"id": "notes", "verdict": "skipped", "reason": device_tests.RATE_LIMITED, "videos": [],
                   "screenshots": [], "server": [], "notes": "<script>alert(1)</script> & [x](javascript:y)"}
            path.write_text(json.dumps({"device": "android", "scenarios": [row]}))
            titles = {"notes": "Add a note"}
            _, rows = publish.device_report(path, set(), titles)
            readme, page = publish.device_pages("20261021-" + SHA[:12], {"android": rows}, "note")
            for text in (readme, page):
                self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; [x](javascript:y)", text)
                self.assertNotIn("<script>", text)
            path.write_text(json.dumps({"device": "android", "scenarios": [dict(row, notes="x" * 601)]}))
            with self.assertRaises(publish.PublishError):
                publish.device_report(path, set(), titles)
            path.write_text(json.dumps({"device": "android", "scenarios": [dict(row, reason="free text")]}))
            with self.assertRaises(publish.PublishError):
                publish.device_report(path, set(), titles)


    def test_delivery_codes_are_shown_and_anything_else_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            row = {"id": "chat", "verdict": "fail", "reason": device_tests.NO_TRUTH, "videos": [], "screenshots": [],
                   "server": [{"get": "/v1/agents", "status": 200}], "delivery": ["failed (model_cap_reached)", "no run"]}
            titles = {"chat": "Chat with May"}
            path.write_text(json.dumps({"device": "android", "scenarios": [row]}))
            _, rows = publish.device_report(path, set(), titles)
            readme, _ = publish.device_pages("20261021-" + SHA[:12], {"android": rows}, "note")
            self.assertIn("Server: GET /v1/agents: 200; Messages: failed (model_cap_reached), no run", readme)
            path.write_text(json.dumps({"device": "android", "scenarios": [dict(row, delivery=[device_tests.NONE_STORED])]}))
            _, rows = publish.device_report(path, set(), titles)
            readme, _ = publish.device_pages("20261021-" + SHA[:12], {"android": rows}, "note")
            self.assertIn("Messages: none stored (no tagged message found in this chat)", readme)
            for delivery in (["Failed"], ["failed (x) (y)"], ["no run "], ["succeeded"] * 11, "succeeded", [1],
                             ["failed (" + "a" * 70 + ")"]):
                with self.subTest(delivery=delivery):
                    path.write_text(json.dumps({"device": "android", "scenarios": [dict(row, delivery=delivery)]}))
                    with self.assertRaises(publish.PublishError):
                        publish.device_report(path, set(), titles)


class SecretNameTests(unittest.TestCase):
    def test_the_claude_token_is_refused_by_every_other_step(self):
        self.assertIn("CLAUDE_CODE_OAUTH_TOKEN", store.SECRET_NAMES)
        with patch.dict(os.environ, {"CLAUDE_CODE_OAUTH_TOKEN": "x"}, clear=True), self.assertRaises(store.StoreError):
            store.require_step_secrets(("MAY_APP_RENDERS_WRITE_KEY",))


if __name__ == "__main__":
    unittest.main()
