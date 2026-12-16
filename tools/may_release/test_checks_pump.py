"""May's checks pump (checks-pump.yml, checks_pump.py): the pull-request schedules dispatched every 15 minutes, then
the pump itself, with GITHUB_TOKEN alone. Nothing here reaches the network."""

import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

import checks_pump as tool
from checks_pump import PUMP, SCHEDULES, ScheduleError, busy, dispatch_path, pump, pump_dispatch, pump_get, round_once
from gate import GateDenial
import static_check

TOKEN = "ghs_" + "E" * 36
RUN = {"GITHUB_REPOSITORY": "May-Assistant/may-releases", "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "schedule"}


def latest(status):
    return 200, json.dumps({"workflow_runs": [{"status": status}] if status else []}).encode()


class Opener:
    def __init__(self, status=204):
        self.requests, self.status = [], status

    def __call__(self, request, timeout):
        self.requests.append(request)
        opener = self

        class Response(io.BytesIO):
            status = opener.status

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False
        return Response(b"{}")


class WriteTests(unittest.TestCase):
    def test_a_bare_main_dispatch_of_each_schedule_and_of_the_pump_is_sent(self):
        for workflow in SCHEDULES + (PUMP,):
            with self.subTest(workflow=workflow):
                opener = Opener()
                self.assertEqual(pump_dispatch(dispatch_path(workflow), TOKEN, {"ref": "main"}, opener), 204)
                [request] = opener.requests
                self.assertEqual(request.full_url, "https://api.github.com/repos/May-Assistant/may-releases/"
                                 f"actions/workflows/{workflow}/dispatches")
                self.assertEqual((request.get_method(), json.loads(request.data)), ("POST", {"ref": "main"}))

    def test_any_other_write_is_refused_before_anything_is_sent(self):
        cases = [
            (dispatch_path("store-release-draft.yml"), {"ref": "main"}),
            (dispatch_path("backend-unit-pr.yml"), {"ref": "main"}),
            ("actions/workflows/web-ci-schedule.yml/dispatches/../../store-release-draft.yml/dispatches", {"ref": "main"}),
            (dispatch_path("web-ci-schedule.yml"), {"ref": "feature"}),
            (dispatch_path("web-ci-schedule.yml"), {"ref": "main", "inputs": {}}),
            (dispatch_path("web-ci-schedule.yml"), {"ref": "main", "inputs": {"pr_number": "1"}}),
            (dispatch_path("web-ci-schedule.yml"), None),
        ]
        for path, payload in cases:
            with self.subTest(path=path, payload=payload):
                opener = Opener()
                with self.assertRaises(ScheduleError):
                    pump_dispatch(path, TOKEN, payload, opener)
                self.assertEqual(opener.requests, [])

    def test_reads_reach_only_a_schedules_latest_run(self):
        for path in ("actions/workflows/store-release-draft.yml/runs?per_page=1", "actions/runs",
                     "actions/workflows/web-ci-schedule.yml/runs?per_page=100"):
            with self.subTest(path=path), self.assertRaises(ScheduleError):
                pump_get(path, TOKEN, Opener())


class RoundTests(unittest.TestCase):
    def test_a_schedule_still_queued_or_running_or_unreadable_waits(self):
        for answer, expected in ((latest("in_progress"), True), (latest("queued"), True), (latest("completed"), False),
                                 (latest(None), False), ((404, b""), True), ((200, b"not json"), True),
                                 ((200, b"[]"), True), ((200, b'{"workflow_runs": 3}'), True)):
            with self.subTest(answer=answer):
                self.assertEqual(busy(SCHEDULES[0], TOKEN, lambda path, token: answer), expected)

    def test_a_round_dispatches_each_idle_schedule_once_and_counts_the_rest(self):
        states = dict(zip(SCHEDULES, ("completed", "in_progress", None, "completed", "completed")))
        sent = []

        def get(path, token):
            return latest(states[path.split("/")[2]])

        def post(path, token, payload):
            sent.append(path)
            return 403 if "ds-tests" in path else 204
        self.assertEqual(round_once(TOKEN, get, post), (3, 1, 1))
        self.assertEqual(sent, [dispatch_path(w) for w in ("android-ci-schedule.yml", "web-ci-schedule.yml",
                                                          "ios-core-schedule.yml", "ds-tests-schedule.yml")])


class PumpTests(unittest.TestCase):
    def run_pump(self, post_status=204):
        now, sent, slept = [0.0], [], []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        def post(path, token, payload):
            sent.append(path)
            return post_status if path == dispatch_path(PUMP) else 204
        with contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                pump(TOKEN, clock=lambda: now[0], sleep=sleep, get=lambda path, token: latest("completed"), post=post)
            finally:
                self.out = out.getvalue()
        return sent, slept

    def test_it_runs_a_round_every_15_minutes_for_330_minutes_then_dispatches_the_next_pump(self):
        sent, slept = self.run_pump()
        self.assertEqual(slept, [900] * 22)
        self.assertEqual(sent.count(dispatch_path(PUMP)), 1)
        self.assertEqual(sent[-1], dispatch_path(PUMP))
        self.assertEqual(len(sent), 23 * 5 + 1)
        self.assertTrue(self.out.endswith("May checks pump: 23 rounds done; the next pump run is dispatched\n"))
        self.assertLess(tool.FOR, 350 * 60, "inside the job's 350-minute timeout")

    def test_a_refused_hand_on_fails_the_run(self):
        with self.assertRaises(ScheduleError):
            self.run_pump(post_status=403)

    def test_it_runs_only_by_its_schedule_or_a_dispatch_of_main_with_the_token(self):
        for changes in ({"GITHUB_REF": "refs/heads/feature"}, {"GITHUB_EVENT_NAME": "pull_request"},
                        {"GITHUB_REPOSITORY": "someone/may-releases"}):
            with self.subTest(changes=changes), patch.dict(os.environ, {**RUN, **changes, "GH_TOKEN": TOKEN}), \
                    patch("sys.argv", ["checks_pump.py"]), self.assertRaises(GateDenial):
                tool.main()
        with patch.dict(os.environ, RUN), patch("sys.argv", ["checks_pump.py"]), self.assertRaises(GateDenial):
            os.environ.pop("GH_TOKEN", None)
            tool.main()


class StaticTests(unittest.TestCase):
    def workflow(self):
        return (static_check.ROOT / ".github/workflows" / static_check.PUMP).read_text()

    def test_the_committed_pump_and_tool_pass(self):
        self.assertEqual(static_check.checks_pump_workflow_problems(self.workflow()), [])
        self.assertEqual(static_check.checks_pump_tool_problems(static_check.ROOT), [])
        self.assertEqual(static_check.PUMP_SCHEDULES, SCHEDULES)

    def test_a_widened_pump_is_flagged(self):
        text = self.workflow()
        cases = {
            "a secret": text.replace("GH_TOKEN: ${{ github.token }}", "GH_TOKEN: ${{ secrets.MAY_APP_READ_KEY }}"),
            "another write": text.replace("      actions: write\n", "      actions: write\n      contents: write\n"),
            "an environment": text.replace("    runs-on: ubuntu-24.04\n",
                                           "    runs-on: ubuntu-24.04\n    environment: may-native-compile-pr\n"),
            "another command": text.replace("checks_pump.py\n", "checks_pump.py && curl example.com\n"),
            "a pull request trigger": text.replace("  workflow_dispatch:\n", "  workflow_dispatch:\n  pull_request:\n"),
            "cancelling": text.replace("cancel-in-progress: false", "cancel-in-progress: true"),
            "a longer job": text.replace("timeout-minutes: 350", "timeout-minutes: 360"),
        }
        for name, changed in cases.items():
            with self.subTest(case=name):
                self.assertNotEqual(changed, text)
                self.assertNotEqual(static_check.checks_pump_workflow_problems(changed), [], name)


if __name__ == "__main__":
    unittest.main()
