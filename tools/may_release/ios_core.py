"""may-app's MayCore Swift package suite at an open may-app pull request head (ios-core-pr.yml), on Linux.

ios/MayCore is Foundation only, so it builds and tests on Linux, and nothing else ran its tests before a merge: may-app
#1329 broke one of them on main unseen. This runs it at the head prepare.py fetched (the whole checkout: the
tests read contracts/, shared/test-vectors/, ios/App and ios/project.yml, and skip without them) with the pinned Swift
6.2.4 (toolchain.py swift), in two steps:

  run   (no secret) checks the pinned Swift answers `swift --version` with exactly 6.2.4, refuses a package that
        declares a dependency (nothing is fetched: --disable-automatic-resolution), then runs `swift build
        --build-tests` and `swift test --skip-build` in ios/MayCore, together within RUN_SECONDS (a crash that names no
        test is then placed by running the listed suites, and that suite's tests, one at a time: locate_crash), as sandbox.py's
        unprivileged user (no sudo, no write access to this job's files) in its own copies of the checkout and toolchain,
        all removed at the end (no cache). Every line they print goes to a private log. The outcome (passed, failed, also
        when this commit has no ios/MayCore, or timeout), XCTest's own
        closing counts (`Executed N tests, with S tests skipped and F failures`) plus Swift Testing's (`Test run with N
        tests ... with K issues`), and each compiler error or failing test (where, which, and its message, repo-relative,
        cleaned as android_unit.py cleans) go to private files. Public output is fixed lines and counts. It never fails
        the step: post does.
  post  (MAY_APP_PR_COMMENT_TOKEN alone, taken out of the environment at once) posts a failed outcome as one comment
        on the pull request, after reading it again and finding it still open at the checked head, unless a comment
        already carries this head's marker (swift_checks.py's model and calls). A passed outcome posts a short pass comment (16 Dec: with no comment, a passing head looked
        like a lost run). It fails the job when the suite failed or did not finish.

This repository is public; may-app is private. Nothing derived from may-app (a test name, a message, a path, a compiler
line) is printed, summarised or uploaded here: every printed line is fixed apart from the pull request number and
integer counts, and every error is a fixed literal (static_check.py).
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

# Run as `python3 -I -S -B`: the script folder is not on sys.path, so append it after the standard library.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from android_unit import clean
from compile_pr_errors import CompilePrError, github, listed_only
from ds_compile import DsCompileError, MAX_BODY, SHA, comment_author, fence_for, post_or_update, run_url
from gate import APP_REPO, GateDenial, pull_number, validate_pull_request
from prepare import PrepareError, head_revision
from review_mcp import FOOTER, holds
import sandbox
from sandbox import SandboxError, stop_all
from store import StoreError, child_env, prepared, require_step_secrets, runner_root
import toolchain

COMMENT_TOKEN = "MAY_APP_PR_COMMENT_TOKEN"
PACKAGE = "ios/MayCore"
# N, 30 Oct: the fetch (prepare.py --platform ios) points project.yml's MayDesignSystem at the local checkout for the
# Xcode build, so MayCore's own pin test (it reads project.yml for `revision: <the lock's sha>`) failed on every pull
# request. MayCore is Foundation only and never reads the design system: project.yml goes back to the head's own blob
# before the build, so the tests read what the pull request has.
PROJECT = "ios/project.yml"
SWIFT_VERSION = "6.2.4"
BUILD = ["swift", "build", "--build-tests", "--disable-automatic-resolution"]
TEST = ["swift", "test", "--skip-build", "--disable-automatic-resolution"]
COMMANDS = "`swift build --build-tests` and `swift test --skip-build` in `ios/MayCore`"
# The build and the tests together (the job's 35 minutes leave room for the fetch and the 1 GB toolchain).
RUN_SECONDS = 25 * 60
# A crash that names no test (signal 6 with no running test and no MayCore frame): the tests are listed (`swift test
# list`) and run again one suite at a time, then one test at a time inside the first suite that crashes alone, within
# what is left of RUN_SECONDS and at most LOCATE_RUNS runs.
LIST = ["swift", "test", "list", "--skip-build", "--disable-automatic-resolution"]
LOCATE_RUNS = 300
LISTED = re.compile(r"([\w.]+)/(\S.*)")
# The pull request's Swift runs in sandbox.py's unprivileged user (reviews of #128), in its own copies of the checkout and
# the toolchain (at sandbox.ROOT / "swift").
LOG, OUTCOME, FAILURES = "ios-core.log", "ios-core-result.json", "ios-core-failures.json"
RESULTS = ("passed", "failed", "timeout")
STAGES = ("build", "tests")
MAX_FAILURES, MAX_NAME, MAX_MESSAGE = 100, 200, 400
MARKER = "may-ios-core-pr"
# A dependency would be fetched from the network by the pull request's own manifest; MayCore has none.
DEPENDENCY = re.compile(r"\.package\s*\(")
VERSION = re.compile(r"Swift version ([0-9.]+) ")
# swiftc's errors: `/path/File.swift:12:5: error: message`.
COMPILER_ERROR = re.compile(r"(.+?\.swift):([0-9]{1,7}):([0-9]{1,7}): error: (.*)")
# XCTest's failures on Linux: `/path/FileTests.swift:162: error: Suite.testName : XCTAssert... failed: message`.
XCTEST_FAILURE = re.compile(r"(.+?\.swift):([0-9]{1,7}): error: ([\w.]+) : (.*)")
# Swift Testing's: `✘ Test name() recorded an issue at FileTests.swift:12:3: Expectation failed: message`.
TESTING_FAILURE = re.compile(r"✘ Test (.+?) recorded an issue at (.+?\.swift):([0-9]{1,7}):[0-9]{1,7}: (.*)")
# XCTest's closing summary (the last one is All tests'), and Swift Testing's.
XCTEST_SUMMARY = re.compile(r"Executed ([0-9]{1,7}) tests?, with (?:([0-9]{1,7}) tests? skipped and )?([0-9]{1,7}) "
                            r"failures? \(([0-9]{1,7}) unexpected\)")
# A crash in the tests stops the run before any summary: Swift's runtime prints `/path/File.swift:12: Fatal error: message`
# (or Precondition failed, Assertion failed), and `swift test` the signal. The last test that started and did not finish
# is the one that crashed: XCTest's `Test Case 'Suite.testName' started` or Swift Testing's `◇ Test name() started.`
CRASH = re.compile(r"(?:.*?: )?(.+?\.swift):([0-9]{1,7}): (Fatal error|Precondition failed|Assertion failed)(?:: (.*))?")
# Swift's backtracer on Linux: `💣 Program crashed: Aborted at 0x…`, then frames such as
# `5 0x… closure #1 in FooTests.testBar() + 12 in MayCoreTests at /path/FooTests.swift:42:9`.
# Swift's backtracer marks the crash with 💣 on a terminal and with "*** … ***" when its output is not one (a CI log),
# as on may-app #2779 at 8f864c8a.
PROGRAM_CRASHED = re.compile(r"(?:💣|\*\*\*) Program crashed: (.+?)(?: at 0x[0-9a-f]+)?(?: \*\*\*)?")
# Any backtrace frame, in or out of the checkout: `N [ra] 0x… function + offset in binary [at path:line]`.
ANY_FRAME = re.compile(r"[0-9]{1,4}\s+(?:\[[a-z]+\]\s+)?(?:0x[0-9a-f]+\s+)?(.+?) \+ [0-9]+ in (\S+)(?: at \S+)?")
# Frames of the abort itself, left out of the frames posted when none is in MayCore.
ABORT_FRAMES = ("__pthread_kill", "pthread_kill", "raise", "abort", "gsignal", "__libc_", "_swift_runtime_on_report",
                "swift_reportError", "swift::fatalError", "_assertionFailure", "_fatalErrorMessage")
FRAME = re.compile(r"[0-9]{1,4}\s+(?:\[[a-z]+\]\s+)?(?:0x[0-9a-f]+\s+)?(.+?) in \S+ at (/\S+?\.swift):([0-9]{1,7})(?::[0-9]{1,7})?")
SIGNAL = re.compile(r"error: Exited with (?:unexpected )?signal code ([0-9]{1,3})")
XCTEST_STARTED = re.compile(r"Test Case '(?:-\[)?([\w. ]+?)\]?' started(?: at .*)?\.?")
XCTEST_ENDED = re.compile(r"Test Case '(?:-\[)?([\w. ]+?)\]?' (?:passed|failed|skipped)\b.*")
TESTING_STARTED = re.compile(r"◇ Test (.+?) started\.")
TESTING_ENDED = re.compile(r"[✔✘↪] Test (.+?) (?:passed|failed|skipped|recorded)\b.*")
TESTING_SUMMARY = re.compile(r"Test run with ([0-9]{1,7}) tests?\b.*?\b(?:passed|failed)\b(?:.*? with ([0-9]{1,7}) "
                             r"issues?)?")


class IosCoreError(ValueError):
    pass


def test_counts(text):
    """(tests, skipped, failures) from XCTest's last closing summary plus Swift Testing's, or None without XCTest's."""
    xctest = testing = None
    for line in text.splitlines():
        line = line.strip()
        match = XCTEST_SUMMARY.search(line)
        if match:
            xctest = match
        match = TESTING_SUMMARY.search(line)
        if match:
            testing = match
    if xctest is None:
        return None
    tests, skipped = int(xctest.group(1)), int(xctest.group(2) or 0)
    # XCTest's failure count already holds the unexpected ones (thrown errors) it names in brackets.
    failures = int(xctest.group(3))
    if testing is not None:
        tests += int(testing.group(1))
        failures += int(testing.group(2) or 0)
    return tests, skipped, failures


def compiler_errors(text, roots):
    """(errors, total): swiftc's error lines, deduplicated, at most MAX_FAILURES, as {test: None, message, at}."""
    seen, errors = set(), []
    for line in text.splitlines():
        match = COMPILER_ERROR.fullmatch(line.strip())
        if not match or match.group(0) in seen:
            continue
        seen.add(match.group(0))
        errors.append({"test": None, "message": clean(match.group(4), roots, MAX_MESSAGE),
                       "at": clean(f"{match.group(1)}:{int(match.group(2))}:{int(match.group(3))}", roots, MAX_NAME)})
    return errors[:MAX_FAILURES], len(errors)


def failing_tests(text, roots):
    """(failures, total): each XCTest or Swift Testing failure line, at most MAX_FAILURES, as {test, message, at}."""
    found = []
    for line in text.splitlines():
        line = line.strip()
        match = XCTEST_FAILURE.fullmatch(line)
        if match:
            found.append({"test": clean(match.group(3), roots, MAX_NAME), "message": clean(match.group(4), roots,
                                                                                            MAX_MESSAGE),
                          "at": clean(f"{match.group(1)}:{int(match.group(2))}", roots, MAX_NAME)})
            continue
        match = TESTING_FAILURE.fullmatch(line)
        if match:
            found.append({"test": clean(match.group(1), roots, MAX_NAME), "message": clean(match.group(4), roots,
                                                                                            MAX_MESSAGE),
                          "at": clean(f"{match.group(2)}:{int(match.group(3))}", roots, MAX_NAME)})
    if not found:
        found = crashed(text, roots)
    return found[:MAX_FAILURES], len(found)


def crashed(text, roots):
    """A crash that ended the tests before any failure line: [{test, message, at}] for its Fatal error (or the signal
    alone), naming the last test that started and did not end, or [] when the log shows neither."""
    running, crash, signal, crashed_with, frame, top, thread_done = [], None, None, None, None, [], False
    for line in text.splitlines():
        line = line.strip()
        if crashed_with is not None and not thread_done:
            any_frame = ANY_FRAME.fullmatch(line)
            if any_frame:
                name = re.sub(r"\((?:[^()]|\([^()]*\))*\)", "", any_frame.group(1)) if "::" in any_frame.group(1) \
                    else any_frame.group(1)
                shown = f"{name} ({any_frame.group(2)})"
                if not any(any_frame.group(1).startswith(word) for word in ABORT_FRAMES) and len(top) < 6 and \
                        shown not in top:
                    top.append(shown)
            elif top and line.startswith("Thread "):
                thread_done = True
        for started, ended in ((XCTEST_STARTED, XCTEST_ENDED), (TESTING_STARTED, TESTING_ENDED)):
            match = started.fullmatch(line)
            if match and match.group(1).strip() != "run":
                running.append(match.group(1).strip())
            match = ended.fullmatch(line)
            if match and match.group(1).strip() in running:
                running.remove(match.group(1).strip())
        match = CRASH.fullmatch(line)
        if match and crash is None:
            crash = match
        match = SIGNAL.search(line)
        if match:
            signal = int(match.group(1))
        match = PROGRAM_CRASHED.fullmatch(line)
        if match and crashed_with is None:
            crashed_with = match.group(1)
        match = FRAME.fullmatch(line)
        if match and frame is None and crashed_with is not None and \
                any(match.group(2).startswith(root.rstrip("/") + "/") for root in roots):
            frame = match
    if crash is None and signal is None and crashed_with is None:
        return []
    test = clean(running[-1], roots, MAX_NAME) if running else None
    others = f" ({len(running) - 1} other tests were also running)" if len(running) > 1 else ""
    if crash is None and frame is not None:
        func = re.sub(r" \+ [0-9]+$", "", frame.group(1))
        words = f"Program crashed: {crashed_with or 'signal ' + str(signal)} in {func}{others}"
        return [{"test": test, "message": clean(words, roots, MAX_MESSAGE),
                 "at": clean(f"{frame.group(2)}:{int(frame.group(3))}", roots, MAX_NAME)}]
    if crash is not None:
        words = crash.group(3) + (f": {crash.group(4)}" if crash.group(4) else "")
        if signal is not None:
            words += f" (the tests stopped with signal {signal})"
        words += others
        return [{"test": test, "message": clean(words, roots, MAX_MESSAGE),
                 "at": clean(f"{crash.group(1)}:{int(crash.group(2))}", roots, MAX_NAME)}]
    how = f"crashed ({crashed_with})" if crashed_with else f"stopped with signal {signal}"
    # The project's own frames (a binary that isn't a system library) first, so the one naming May's code fits.
    top = sorted(top, key=lambda shown: shown.rsplit(" (", 1)[-1].startswith("lib"))
    frames = f"; its top frames: {', '.join(top)}" if top else ""
    return [{"test": test, "message": clean(f"The tests {how} before a summary, with no frame in MayCore{others}{frames}",
                                            roots, MAX_MESSAGE), "at": "swift test"}]


def logged(log, argv, package, deadline):
    """(exit status or None, what argv printed) for one sandboxed run, its output kept in the private log."""
    start = log.stat().st_size
    status = sandbox.step(swift(argv), log, package, deadline)
    stop_all(log)
    with log.open("rb") as written:
        written.seek(start)
        return status, written.read().decode("utf-8", errors="replace")


def listed_tests(text):
    """{suite: [test, ...]} from `swift test list` (one `Module.Suite/test` per line), in listed order."""
    suites = {}
    for line in text.splitlines():
        match = LISTED.fullmatch(line.strip())
        if match:
            suites.setdefault(match.group(1), []).append(match.group(2))
    return suites


def locate_crash(log, package, scratch, roots, deadline):
    """(entry, suites listed, runs): entry is {test, message, at} for a crash the full run could not place, the first
    test that crashes when run alone, or the first suite that crashes alone when none of its tests does; None when
    nothing crashes alone or time runs out."""
    status, text = logged(log, LIST + scratch, package, deadline)
    suites = listed_tests(text) if status == 0 else {}
    runs = 0
    if status and not suites:
        listing = crashed(text, roots)
        if listing:
            entry = listing[0]
            entry["message"] = clean(f"{entry['message']}; the test binary crashes even when only listing its tests "
                                     "(swift test list), so the crash is at start-up (a global or static initializer, "
                                     "or test discovery), not inside a test", roots, MAX_MESSAGE)
            return entry, 0, 0
    if not suites:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        shown = " | ".join(lines[-3:]) if lines else "nothing"
        return {"listing": clean(f"swift test list exited with {status} and named no test; its last lines: {shown}",
                                 roots, MAX_MESSAGE)}, 0, 0

    def crashes(pattern):
        nonlocal runs
        runs += 1
        status, text = logged(log, TEST + scratch + ["--filter", pattern], package, deadline)
        return (crashed(text, roots) or None) if status else None

    for suite, tests in suites.items():
        if runs >= LOCATE_RUNS or time.monotonic() >= deadline:
            break
        found = crashes("^" + re.escape(suite) + "/")
        if not found:
            continue
        for test in tests:
            if runs >= LOCATE_RUNS or time.monotonic() >= deadline:
                break
            alone = crashes("^" + re.escape(f"{suite}/{test}") + "$")
            if alone:
                entry = alone[0]
                entry["test"] = clean(f"{suite}/{test}", roots, MAX_NAME)
                entry["message"] = clean(f"{entry['message']} (it crashes when run alone)", roots, MAX_MESSAGE)
                return entry, len(suites), runs
        entry = found[0]
        entry["test"] = clean(suite, roots, MAX_NAME)
        entry["message"] = clean(f"{entry['message']} (this suite crashes when run alone; none of its tests does)",
                                 roots, MAX_MESSAGE)
        return entry, len(suites), runs
    return None, len(suites), runs


def swift(argv):
    """argv as the sandbox's user, with the pinned Swift's copy on PATH."""
    return sandbox.sandboxed(argv, path=[sandbox.ROOT / "swift/usr/bin"])


def pinned_swift_bin():
    try:
        return Path(toolchain.tool_path("swift", "usr/bin/swift-driver")).parent
    except StoreError:
        raise IosCoreError("The pinned Swift is not installed; nothing ran") from None


def swift_version(env):
    try:
        result = subprocess.run(swift(["swift", "--version"]), env=env, capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=60, cwd=sandbox.ROOT)
    except (OSError, subprocess.SubprocessError):
        return None
    match = VERSION.search(result.stdout.decode("utf-8", errors="replace"))
    return match.group(1) if match and not result.returncode else None


def record(private, result, stages, counts, entries, total):
    (private / FAILURES).write_text(json.dumps({"failures": entries, "total": total}))
    (private / OUTCOME).write_text(json.dumps({"result": result, "stages": stages,
                                               "tests": list(counts) if counts is not None else None,
                                               "problems": total}))


def run_suite(source_sha):
    require_step_secrets(())
    if not SHA.fullmatch(source_sha or ""):
        raise IosCoreError("Source SHA is not an exact lowercase commit SHA")
    root = runner_root()
    source, private = prepared(root, source_sha)
    for name in (OUTCOME, FAILURES):
        (private / name).unlink(missing_ok=True)
    package = source / PACKAGE
    manifest = package / "Package.swift"
    if package.is_symlink() or not package.is_dir() or manifest.is_symlink() or not manifest.is_file():
        # Review of #128: a pull request that removes or links the package away fails; it is never a green skip.
        record(private, "failed", dict.fromkeys(STAGES, "not run"), None, [], 0)
        print("May iOS core suite: this commit has no ios/MayCore package; failed")
        return
    if DEPENDENCY.search(manifest.read_text(errors="replace")) or (package / "Package.resolved").exists():
        raise IosCoreError("ios/MayCore declares a package dependency, which this job does not fetch; nothing ran")
    restore_project(source)
    swift_top = pinned_swift_bin().parent.parent
    log = private / LOG
    log.write_bytes(b"")
    try:
        run_sandboxed(source, swift_top, private, log)
    finally:
        if not sandbox.teardown(log):
            print("May iOS core suite: some files of the build user could not be removed")


def restore_project(source, run=subprocess.run):
    """PROJECT exactly as the checked-out head has it (git show HEAD:PROJECT), over prepare's rewrite; nothing when the
    head has none. Nothing from git is printed."""
    path = source / PROJECT
    done = run(["git", "-C", str(source), "show", "HEAD:" + PROJECT], stdin=subprocess.DEVNULL, capture_output=True,
               timeout=60)
    if done.returncode:
        if path.exists() or path.is_symlink():
            raise IosCoreError("ios/project.yml could not be read back from the checked head; nothing ran")
        return
    if path.is_symlink() or not path.parent.is_dir() or path.parent.is_symlink():
        raise IosCoreError("ios/project.yml is not a plain file in the checkout; nothing ran")
    path.write_bytes(done.stdout)


def run_sandboxed(source, swift_top, private, log):
    sandbox.setup(log, source, runner_root(), {"swift": swift_top})
    env = child_env()
    if swift_version(env) != SWIFT_VERSION:
        raise IosCoreError("Swift is not the pinned 6.2.4; nothing ran")
    package = sandbox.ROOT / "src" / PACKAGE
    scratch = ["--scratch-path", str(sandbox.ROOT / "build")]
    roots = [str(sandbox.ROOT / "src"), str(source), str(source.resolve())]
    deadline = time.monotonic() + RUN_SECONDS
    stages = dict.fromkeys(STAGES, "not run")
    status = sandbox.step(swift(BUILD + scratch), log, package, deadline)
    stop_all(log)
    stages["build"] = "timeout" if status is None else "failed" if status else "passed"
    counts, entries, total = None, [], 0
    if stages["build"] == "passed":
        start = log.stat().st_size
        status = sandbox.step(swift(TEST + scratch), log, package, deadline)
        stop_all(log)
        with log.open("rb") as written:
            written.seek(start)
            text = written.read().decode("utf-8", errors="replace")
        counts = test_counts(text)
        stages["tests"] = "timeout" if status is None else \
            "passed" if not status and counts and counts[0] and not counts[2] else "failed"
        if stages["tests"] != "passed":
            entries, total = failing_tests(text, roots)
            if total == 1 and entries[0]["test"] is None and entries[0]["at"] == "swift test":
                found, listed, runs = locate_crash(log, package, scratch, roots, deadline)
                print(f"May iOS core: placing a crash that named no test listed {int(listed)} suites and ran "
                      f"{int(runs)} of them or their tests alone")
                if found and "listing" in found:
                    entries[0]["message"] = clean(f"{entries[0]['message']}; {found['listing']}", roots, MAX_MESSAGE)
                elif found:
                    entries = [found]
                elif listed and runs:
                    entries[0]["message"] = clean(f"{entries[0]['message']}; it did not recur when each of {runs} "
                                                  "listed suites ran alone, so it needs tests from more than one suite "
                                                  "running together", roots, MAX_MESSAGE)
                elif not listed:
                    entries[0]["message"] = clean(f"{entries[0]['message']}; swift test list named no test to run alone",
                                                  roots, MAX_MESSAGE)
    elif stages["build"] == "failed":
        entries, total = compiler_errors(log.read_text(errors="replace"), roots)
    result = "timeout" if "timeout" in stages.values() else \
        "passed" if all(v == "passed" for v in stages.values()) else "failed"
    record(private, result, stages, counts, entries, total)
    for name in STAGES:
        verdict = stages[name]
        if verdict == "timeout":
            print(f"May iOS core {name}: did not finish in time")
        elif verdict == "not run":
            print(f"May iOS core {name}: did not run (the build stopped it)")
        else:
            print(f"May iOS core {name}: {verdict}")
    if counts is not None:
        tests, skipped, failures = (int(n) for n in counts)
        print(f"May iOS core tests: Executed {int(tests)} tests, with {int(skipped)} skipped and {int(failures)} "
              "failures")
    if result != "passed":
        print(f"May iOS core suite: {int(total)} failures found, which go to the may-app pull request only")


def read_record(private):
    """(outcome, failures) from run's private files, each checked for its shape; refuses otherwise."""
    try:
        outcome = json.loads((private / OUTCOME).read_text())
        failed = json.loads((private / FAILURES).read_text())
    except (OSError, ValueError):
        raise IosCoreError("No iOS core outcome is recorded; nothing was posted") from None
    count = lambda v: type(v) is int and 0 <= v <= 10_000_000
    line = lambda v, limit: isinstance(v, str) and len(v) <= limit and "\n" not in v
    stages = outcome.get("stages") if isinstance(outcome, dict) else None
    tests = outcome.get("tests") if isinstance(outcome, dict) else None
    if not isinstance(outcome, dict) or outcome.get("result") not in RESULTS or not count(outcome.get("problems")) or \
            not isinstance(stages, dict) or set(stages) != set(STAGES) or \
            any(v not in ("passed", "failed", "timeout", "not run") for v in stages.values()) or \
            not (tests is None or (isinstance(tests, list) and len(tests) == 3 and all(count(n) for n in tests))):
        raise IosCoreError("The iOS core outcome is malformed; nothing was posted")
    entries = failed.get("failures") if isinstance(failed, dict) else None
    if not isinstance(entries, list) or len(entries) > MAX_FAILURES or not count(failed.get("total")) or \
            failed["total"] < len(entries) or any(
                not isinstance(e, dict) or set(e) != {"test", "message", "at"} or
                not (e["test"] is None or line(e["test"], MAX_NAME)) or not line(e["message"], MAX_MESSAGE) or
                not line(e["at"], MAX_NAME) for e in entries):
        raise IosCoreError("The iOS core failure record is malformed; nothing was posted")
    return outcome, failed


def comment_body(sha, url, outcome, failed, shown=None):
    """The one comment posted on the pull request when the suite failed or did not finish."""
    if not SHA.fullmatch(sha or ""):
        raise IosCoreError("The checked commit is not an exact SHA")
    stages, counts = outcome["stages"], outcome["tests"]
    lines = ["### May iOS core suite: failed", "",
             f"`{sha}`: {COMMANDS} on ubuntu-24.04 with the pinned Swift {SWIFT_VERSION}, from may-releases.", "",
             f"Build: {stages['build']}. Tests: {stages['tests']}."]
    if counts is not None:
        lines += ["", f"Executed {counts[0]} tests, with {counts[1]} skipped and {counts[2]} failures."]
    if outcome["result"] == "timeout":
        lines += ["", "The suite did not finish within 25 minutes."]
    entries = failed["failures"] if shown is None else failed["failures"][:shown]
    if entries:
        block = []
        for entry in entries:
            block.append(f"{entry['at']}: {entry['test']}" if entry["test"] else entry["at"])
            block.append(f"    {entry['message']}")
        more = failed["total"] - len(entries)
        extra = f" Showing the first {len(entries)}; {more} more not shown." if more > 0 else ""
        what = "compiler error" if stages["build"] == "failed" else "failure"
        fence = fence_for(block)
        lines += ["", f"**{failed['total']} {what}{'s' if failed['total'] != 1 else ''}**: where, which, and the "
                  f"message.{extra}", "", fence + "text", *block, fence]
    elif outcome["result"] == "failed" and stages["build"] == "not run":
        lines += ["", "This commit has no `ios/MayCore` package (or it is a link), so nothing ran."]
    elif outcome["result"] == "failed":
        lines += ["", "The suite failed without a readable error or failing test. Nothing else from the log is posted."]
    if url:
        lines += ["", f"Run: {url}"]
    body = "\n".join(lines) + f"\n\n<!-- {MARKER} head={sha} -->" + FOOTER
    if len(body) > MAX_BODY:
        if not entries:
            raise IosCoreError("The comment would be too long to post")
        return comment_body(sha, url, outcome, failed, len(entries) // 2)
    return body


def pass_body(sha, url, outcome):
    """The short comment posted when the suite passed: the commit, the counts and the run, nothing from the log."""
    if not SHA.fullmatch(sha or ""):
        raise IosCoreError("The checked commit is not an exact SHA")
    lines = ["### May iOS core suite: passed", "",
             f"`{sha}`: {COMMANDS} on ubuntu-24.04 with the pinned Swift {SWIFT_VERSION}, from may-releases."]
    counts = outcome["tests"]
    if counts is not None:
        lines += ["", f"Executed {counts[0]} tests, with {counts[1]} skipped and {counts[2]} failures."]
    if url:
        lines += ["", f"Run: {url}"]
    return "\n".join(lines) + f"\n\n<!-- {MARKER} head={sha} -->" + FOOTER


def post(sha, pr, call_api=github):
    require_step_secrets((COMMENT_TOKEN,))
    # Held in memory alone from here: never in a child's environment, a file, an argument or a printed line.
    token = os.environ.pop(COMMENT_TOKEN, "")
    if not SHA.fullmatch(sha or ""):
        raise IosCoreError("Source SHA is not an exact lowercase commit SHA")
    number = pull_number(pr)
    raw = os.environ.get("RUNNER_TEMP")
    if not raw or not Path(raw).is_dir():
        raise IosCoreError("Runner temporary directory is unavailable")
    root = Path(raw).resolve()
    checkout, private = root / "may-source", root / "may-private"
    outcome, failed = read_record(private)
    passed = outcome["result"] == "passed"
    total = failed["total"]
    if not token:
        print("May iOS core suite: MAY_APP_PR_COMMENT_TOKEN is not set in may-native-compile-pr; no comment posted")
        return 0 if passed else 1
    if len(token) < 20:
        raise IosCoreError("The may-app comment token is malformed (MAY_APP_PR_COMMENT_TOKEN); nothing was posted")
    if head_revision(checkout) != sha:
        raise IosCoreError("The checked checkout is not the dispatched commit; nothing was posted")
    body = pass_body(sha, run_url(os.environ), outcome) if passed else comment_body(sha, run_url(os.environ), outcome, failed)
    if holds(body, token):
        raise IosCoreError("The comment holds a credential; nothing was posted")
    status, pull = call_api("GET", f"/repos/{APP_REPO}/pulls/{number}", None, token)
    if status != 200:
        raise IosCoreError("The may-app pull request could not be read again; nothing was posted")
    try:
        validate_pull_request(pull, number, sha)
    except GateDenial:
        if passed and isinstance(pull, dict) and isinstance(pull.get("head"), dict) and \
                (pull.get("state") != "open" or pull["head"].get("sha") != sha):
            # A newer head (or a closed pull request) has replaced this one; its own run reports on it.
            print("May iOS core suite passed; the pull request is no longer open at the checked head, so nothing was "
                  "posted")
            return 0
        raise IosCoreError("The pull request is no longer open at the checked head; nothing was posted") from None
    # A re-run at the same head edits that head's earlier comment, so its newest result shows; only the comment app's
    # own comments are edited or count as posted, and without its slug (the PAT fallback) none do.
    done = post_or_update(listed_only(call_api), APP_REPO, number, sha, body, token, MARKER, comment_author(os.environ))
    if done == "same":
        print(f"May iOS core result already posted for this head on may-app #{number}; nothing posted again")
        return 0 if passed else 1
    if done == "updated":
        print(f"May iOS core: this head's comment on may-app #{number} is updated with this run's result")
    if passed:
        print(f"May iOS core suite passed; the pass posted to may-app #{number}")
        return 0
    print(f"May iOS core suite failed; {int(total)} failures posted to may-app #{number}")
    return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("run", "post"))
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--pr-number")
    args = parser.parse_args()
    if args.command == "run":
        run_suite(args.source_sha)
        return 0
    return post(args.source_sha, args.pr_number)


if __name__ == "__main__":
    try:
        failed = main()
    except GateDenial as denial:
        raise SystemExit("May iOS core suite denied: " + denial.args[0]) from None
    except (IosCoreError, SandboxError, CompilePrError, DsCompileError, StoreError) as error:
        raise SystemExit("May iOS core suite stopped: " + error.args[0]) from None
    except (PrepareError, OSError, subprocess.SubprocessError):
        raise SystemExit("May iOS core suite stopped; no may-app source, path or credential was printed") from None
    except Exception:
        raise SystemExit("May iOS core suite stopped; check may-native-compile-pr, its secrets and the inputs") from None
    if failed:
        raise SystemExit(1)
