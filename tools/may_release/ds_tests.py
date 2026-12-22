#!/usr/bin/env python3
"""The design system's own test suites at a may-design-system pull request head, with the result posted on that pull
request only (ds-tests-pr.yml).

Samuel's decision (27-28 Oct): every may-design-system pull request into claude/may-integration or main runs both of
its suites here, on GitHub's runners, so no local Mac has to: the Swift package's `xcodebuild test` on an iPhone 16 Pro
simulator (Xcode 26.3, macos-15) and Android's `android/gradlew :components:testDebugUnitTest` (the pinned Temurin JDK 21,
ubuntu-24.04). Each suite's pass or fail and counts, and its failing tests, go as one comment on that private pull
request. This repository is public, and so are its logs, step summaries and artifacts; may-design-system is private.
So nothing derived from the design system (a test, file, class or scheme name, a message, a log line) is printed,
summarised or uploaded here in the clear: every line this script prints is fixed, apart from the dispatch's own
commit and pull request number and counts (static_check.py).

The suites run the pull request's own code as the runner user, so their jobs hold no secret but the read-only deploy
key in the fetch (ds_compile.py fetch), and never a token: each seals its record to the environment's own age key and
hands over only that; a fresh post job opens both and posts (the split of may-releases #133).

  swift    (macos-15, no secret) the package's -Package scheme, `xcodebuild test` on the simulator; the result bundle's
           summary (xcresulttool) is reduced to counts and the failing tests, in a private file.
  android  (ubuntu-24.04, no secret) `./gradlew --no-daemon --continue :components:testDebugUnitTest` in android/; its JUnit
           reports are reduced the same way.
  tokens   (ubuntu-24.04, no secret, the pinned Node; coordinator, 30 Oct) both generators' --check and
           `node --test tools/*.test.mjs` with its JUnit report: each check is one test, node's own tests one each.
  web      (ubuntu-24.04, no secret, the pinned Node) npm ci, npm test, npm run typecheck and npm run build in web/: each
           step is one test, vitest's own tests one each when it reports them. With no web/ yet: skipped, and a pass.
  prototype (ubuntu-24.04, no secret, the pinned Node) `npm --prefix prototype ci` and `npm --prefix prototype test`
           from the checkout (its pretest builds web/ first), counted as web. With no prototype/ yet: skipped, a pass.
  seal     (the same job, no secret) that suite's record ({sha, suite, ran, passed, total, failed, skipped, failures,
           tail: the last lines of its private log, cleaned, when it did not pass and lists no failing test})
           padded to MAX_RECORD and age-encrypted to MAY_RENDERS_RECIPIENT; without the recipient nothing is sealed.
  verdict  (the same job, no secret) fails the job when the suite did not pass, whether or not the post job can post.
  open     (post job, MAY_RENDERS_DECRYPT_KEY alone) decrypts each sealed record after checking the key against the
           recipient, and checks its shape and commit before anything reads it.
  status   (post job, MAY_DS_STATUS_TOKEN alone, before post) sets the head commit's "may-ds-tests" status: success
           when every suite passed, failure otherwise (error when none finished), with counts alone, so a merge can
           gate on one check (coordinator, 28 Oct).
  post     (post job, MAY_DS_PR_COMMENT_TOKEN alone, taken out of the environment at once) posts one comment for every
           suite on the pull request, after it is read again and is still open at that head; a comment of the comment
           app's own that already carries this head's marker is edited in place instead, so a re-run's result wins.
           A suite whose record never arrived is reported from its job's result alone (MAY_SWIFT_RESULT,
           MAY_ANDROID_RESULT, MAY_TOKENS_RESULT, MAY_WEB_RESULT, MAY_PROTOTYPE_RESULT: success, failure, or cancelled
           or abandoned, which is infra: no runner was acquired, or the job was cancelled). It fails when a suite did not pass.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# Run as `python3 -I -S -B`: the script folder is not on sys.path, so append it after the standard library.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from android_unit import ANSI, UnitTestsError, clean, install_sdk, parsed_report, pinned_java_home, sdk_home
from compile import credentials_left
from ds_compile import (DEVELOPER, PACKAGES, PRIVATE, SOURCE, XCODE, DsCompileError, build_env, comment_author,
                        fence_for, github, post_or_update, request, run_url, runner_root, schemes_of)
from gate import AGE_RECIPIENT, DS_REPO, GateDenial, pull_number, validate_ds_pull_request
from prepare import PrepareError, head_revision
from renders import DEVICE, RendersError, quiet, simulator
from review_mcp import FOOTER, holds
from store import StoreError, child_env, require_step_secrets, write_private
import toolchain

COMMENT_TOKEN = "MAY_DS_PR_COMMENT_TOKEN"
STATUS_TOKEN = "MAY_DS_STATUS_TOKEN"
# The one call status makes: a commit status on a design-system commit.
STATUS_CALL = r"/repos/May-Assistant/may-design-system/statuses/[0-9a-f]{40}"
CONTEXT = "may-ds-tests"
RECIPIENT, DECRYPT_KEY = "MAY_RENDERS_RECIPIENT", "MAY_RENDERS_DECRYPT_KEY"
AGE_IDENTITY = re.compile(r"AGE-SECRET-KEY-1[02-9AC-HJ-NP-Z]{58}")
SHA = re.compile(r"[0-9a-f]{40}")
SUITES = ("swift", "android", "tokens", "web", "prototype")
# A job that never finished: run 41624718553's Swift job ended "cancelled" with no macOS runner, and run 41660051862's
# reached the post job as "abandoned" (coordinator, 3 Nov). Either is infra, in the comment and the status alike.
NEVER_FINISHED = ("cancelled", "abandoned")
INFRA = "infra: the job did not finish (no runner was acquired, or it was cancelled)"
# post --early (the early job): the suites with no Mac posted as soon as they end, Swift still running (coordinator,
# 22 Dec). post then edits that comment in place with every result.
PENDING = "pending"
EARLY = ("swift",)
RESULT_ENV = {"swift": "MAY_SWIFT_RESULT", "android": "MAY_ANDROID_RESULT", "tokens": "MAY_TOKENS_RESULT",
              "web": "MAY_WEB_RESULT", "prototype": "MAY_PROTOTYPE_RESULT"}
DERIVED = "may-ds-tests-derived"
SEALED, DOWNLOAD = "may-ds-tests-sealed", "may-ds-tests-download"
# Every sealed record is padded to MAX_RECORD bytes, so its size says nothing about how many tests failed.
MAX_RECORD = 262144  # 256 KiB
MAX_FAILURES, MAX_NAME, MAX_MESSAGE, MAX_COUNT = 100, 200, 240, 1_000_000
# Android's stops before any result (22 to 24 seconds in, three times on 22 Dec) left nothing to go on: the log stays on
# the runner. So a suite that did not pass and lists no failing test carries the last TAIL_LINES lines of its private
# log in its sealed record, each cleaned as clean() does, and only the private pull request's comment shows them
# (coordinator, 22 Dec). A line that sets or exports a variable is left out, so nothing of the environment goes.
TAIL_LINES = 40
ASSIGNMENT = re.compile(r"\s*(?:export\s+|declare\s+-x\s+|setenv\s+)?[A-Za-z_][A-Za-z0-9_.]*\s*=")
MAX_LOG_BYTES = 256 * 1024
TEST_SECONDS = 45 * 60
# The Gradle build is in the design system's android/ folder (settings.gradle.kts there includes :components).
GRADLE_ROOT = "android"
GRADLE_TASK = ":components:testDebugUnitTest"
REPORTS = "android/components/build/test-results/testDebugUnitTest"
# The suites' sizes at b0e9c28 (coordinator, 27 Oct): fewer tests than this adds a warning line, never a failure.
BASELINE_SHA = "b0e9c28"
BASELINES = {"swift": 283, "android": 1533}
MARKER = "may-ds-tests"
# The tokens and web suites (coordinator, 30 Oct), with the pinned Node (toolchain.py, 22.22.0). Each command is one
# check; node --test's own tests (its JUnit report) and vitest's (its closing `Tests` line) count one each instead of
# their command when they report.
TOKEN_CHECKS = (("tools/generate-tokens.mjs", "--check"), ("tools/generate-agent-marks.mjs", "--check"))
TOKEN_TESTS = "tools"
WEB = "web"
WEB_STEPS = (("npm ci", ("npm", "ci", "--no-audit", "--no-fund")), ("npm test", ("npm", "test")),
             ("npm run typecheck", ("npm", "run", "typecheck")), ("npm run build", ("npm", "run", "build")))
# The prototype's tests (coordinator, 30 Oct), run from the checkout as given: its pretest builds the web package first.
PROTOTYPE = "prototype"
PROTOTYPE_STEPS = (("npm --prefix prototype ci", ("npm", "--prefix", "prototype", "ci", "--no-audit", "--no-fund")),
                   ("npm --prefix prototype test", ("npm", "--prefix", "prototype", "test")))
# A suite whose folder is not there yet: skipped, and a pass (web/ until DS #223, prototype/ until DS #235).
OPTIONAL = {"web": WEB, "prototype": PROTOTYPE}
NODE_SECONDS = 20 * 60
VITEST_TOTAL = re.compile(r"\s*Tests\s+(.*?)\s*\((\d+)\)\s*")
VITEST_PART = re.compile(r"(\d+) (passed|failed|skipped|todo)")
# vitest's own summary of each failing test (its default reporter): ` FAIL  file > describe > test`, then the error's
# first line. Only the private pull request's comment shows them (coordinator, 22 Dec: ds #375's one failing web test
# had no name).
VITEST_FAIL = re.compile(r"\s*FAIL\s+(\S.*?)\s*")
VITEST_RULE = re.compile(r"\s*⎯+.*")
TITLES = {"swift": f"Swift (`xcodebuild test`, Xcode {XCODE}, {DEVICE} simulator)",
          "android": f"Android (`{GRADLE_TASK}`, JDK 21)",
          "tokens": "Tokens (`generate-tokens.mjs --check`, `generate-agent-marks.mjs --check`, "
                    "`node --test tools/*.test.mjs`, Node 22.22.0)",
          "web": "Web (`npm ci`, `npm test`, `npm run typecheck`, `npm run build` in `web/`, Node 22.22.0)",
          "prototype": "Prototype (`npm --prefix prototype ci`, `npm --prefix prototype test`, Node 22.22.0)"}


class DsTestsError(ValueError):
    pass


def exact(sha):
    if not SHA.fullmatch(sha or ""):
        raise DsTestsError("Design-system SHA is not an exact lowercase commit SHA")
    return sha


def checked_record(data, sha, suite):
    """A suite's record, checked whole; refuses otherwise."""
    count = lambda v: type(v) is int and 0 <= v <= MAX_COUNT
    if not (isinstance(data, dict) and set(data) == {"sha", "suite", "ran", "passed", "total", "failed", "skipped",
                                                     "failures", "tail"} and data["sha"] == sha and data["suite"] == suite and
            type(data["ran"]) is bool and type(data["passed"]) is bool and all(count(data[k]) for k in
                                                                               ("total", "failed", "skipped")) and
            data["failed"] + data["skipped"] <= data["total"] and isinstance(data["failures"], list) and
            len(data["failures"]) <= MAX_FAILURES and len(data["failures"]) <= data["failed"] and
            all(isinstance(f, dict) and set(f) == {"name", "message"} and isinstance(f["name"], str) and
                0 < len(f["name"]) <= MAX_NAME and isinstance(f["message"], str) and len(f["message"]) <= MAX_MESSAGE and
                "\n" not in f["name"] + f["message"] for f in data["failures"]) and
            isinstance(data["tail"], list) and len(data["tail"]) <= TAIL_LINES and
            all(isinstance(line, str) and 0 < len(line) <= MAX_MESSAGE and "\n" not in line for line in data["tail"]) and
            (not data["tail"] or (not data["passed"] and not data["failures"])) and
            (not data["passed"] or (data["ran"] and data["total"] > 0 and data["failed"] == 0) or absent(data))):
        raise DsTestsError("A suite record is malformed or for another commit; nothing was posted")
    return data


def absent(record):
    """An optional suite's record when the design system does not have its folder yet: not run, and a pass
    (coordinator, 30 Oct)."""
    return record["suite"] in OPTIONAL and not record["ran"] and record["passed"] and record["total"] == 0 and \
        not record["failures"]


def prepared():
    """(root, checkout, private) once the exact commit is fetched and no read key or host file is left on disk."""
    root = runner_root()
    checkout, private = root / SOURCE, root / PRIVATE
    if not checkout.is_dir() or not private.is_dir():
        raise DsTestsError("The exact design-system commit is not fetched")
    if credentials_left(private):
        raise DsTestsError("A read key or host file is still on disk; no suite ran")
    return root, checkout, private


def write_record(private, record):
    (private / f"{record['suite']}.json").unlink(missing_ok=True)
    (private / f"{record['suite']}.json").write_text(json.dumps(record))


def record_of(sha, suite, ran, total, failed, skipped, failures, tail=()):
    passed = ran and total > 0 and failed == 0
    failures = failures[:min(MAX_FAILURES, failed)]
    return checked_record({"sha": sha, "suite": suite, "ran": ran, "passed": passed, "total": total, "failed": failed,
                           "skipped": skipped, "failures": failures,
                           "tail": [] if passed or failures else list(tail)[-TAIL_LINES:]}, sha, suite)


def log_tail(log, roots):
    """The last TAIL_LINES non-empty lines of a private log, each cleaned as clean() does, with any line that sets or
    exports a variable left out; empty when the log is missing or linked."""
    if log.is_symlink() or not log.is_file():
        return []
    with log.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, size - MAX_LOG_BYTES))
        text = stream.read().decode("utf-8", errors="replace")
    lines = [clean(line, roots, MAX_MESSAGE) for line in text.splitlines()
             if line.strip() and not ASSIGNMENT.match(ANSI.sub("", line))]
    return [line for line in lines if line][-TAIL_LINES:]


# ---- swift ----

def swift_summary(data, roots):
    """(total, failed, skipped, failures) from `xcresulttool get test-results summary`, or None."""
    if not isinstance(data, dict):
        return None
    numbers = [data.get(k) for k in ("totalTestCount", "failedTests", "skippedTests")]
    if not all(type(n) is int and 0 <= n <= MAX_COUNT for n in numbers) or numbers[1] + numbers[2] > numbers[0]:
        return None
    failures = []
    for entry in data.get("testFailures") if isinstance(data.get("testFailures"), list) else []:
        if not isinstance(entry, dict) or len(failures) == MAX_FAILURES:
            continue
        name = clean(f"{entry.get('targetName') or ''} > {entry.get('testName') or ''}", roots, MAX_NAME)
        text = entry.get("failureText") if isinstance(entry.get("failureText"), str) else ""
        failures.append({"name": name or "unnamed test", "message": clean(text.splitlines()[0] if text.strip() else "",
                                                                           roots, MAX_MESSAGE)})
    return numbers[0], numbers[1], numbers[2], failures


def run_swift(sha, run=subprocess.run, find=simulator):
    # The suite runs the design system's own code (SwiftPM, macros, plugins, tests) and holds no secret at all.
    require_step_secrets(())
    exact(sha)
    root, checkout, private = prepared()
    if head_revision(checkout) != sha:
        raise DsTestsError("The checkout is not the exact design-system commit")
    if not DEVELOPER.is_dir():
        raise DsTestsError("Pinned Xcode 26.3 is unavailable")
    (private / "tmp").mkdir(mode=0o700, exist_ok=True)
    env, log, bundle = build_env(root), private / "swift.log", private / "swift.xcresult"
    version = run(["xcodebuild", "-version"], capture_output=True, stdin=subprocess.DEVNULL, env=env)
    if version.returncode or version.stdout.splitlines()[:1] != [b"Xcode " + XCODE.encode()]:
        raise DsTestsError("Pinned Xcode version differs")
    summary = None
    try:
        udid = find(log, env)
        with log.open("ab") as output, (private / "schemes.json").open("wb") as listed:
            done = run(["xcodebuild", "-list", "-json"], cwd=checkout, env=env, stdout=listed, stderr=output,
                       stdin=subprocess.DEVNULL, timeout=600)
        schemes = [s for s in schemes_of((private / "schemes.json").read_text(errors="replace"))
                   if s.endswith("-Package")] if not done.returncode else []
        if len(schemes) == 1:
            with log.open("ab") as output:
                run(["xcodebuild", "test", "-scheme", schemes[0], "-destination", "id=" + udid,
                     "-derivedDataPath", str(root / DERIVED), "-clonedSourcePackagesDirPath", str(root / PACKAGES),
                     "-resultBundlePath", str(bundle), "-skipMacroValidation", "-skipPackagePluginValidation",
                     "CODE_SIGNING_ALLOWED=NO"], cwd=checkout, env=env, stdout=output, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL, timeout=TEST_SECONDS)
            read = run(["xcrun", "xcresulttool", "get", "test-results", "summary", "--path", str(bundle)],
                       capture_output=True, stdin=subprocess.DEVNULL, env=env, timeout=600)
            summary = swift_summary(json.loads(read.stdout or b"null"), [str(checkout), str(checkout.resolve())]) \
                if not read.returncode else None
    except (subprocess.SubprocessError, OSError, ValueError, RendersError):
        summary = None
    total, failed, skipped, failures = summary or (0, 0, 0, [])
    record = record_of(sha, "swift", summary is not None, total, failed, skipped, failures)
    write_record(private, record)
    report(record)


# ---- android ----

def junit_results(folder, roots):
    """(total, failed, skipped, failures) from the JUnit reports in folder, or None when it holds none it can read."""
    if folder.is_symlink() or not folder.is_dir():
        return None
    total = failed = skipped = 0
    failures, read = [], 0
    for report_file in sorted(folder.iterdir()):
        if not (report_file.name.startswith("TEST-") and report_file.name.endswith(".xml")):
            continue
        tree = parsed_report(report_file)
        if tree is None:
            continue
        read += 1
        for case in tree.iter("testcase"):
            total += 1
            problem = next((child for child in case if child.tag in ("failure", "error")), None)
            if any(child.tag == "skipped" for child in case):
                skipped += 1
            elif problem is not None:
                failed += 1
                if len(failures) < MAX_FAILURES:
                    message = problem.get("message") or next((l for l in (problem.text or "").splitlines() if l.strip()), "")
                    failures.append({"name": clean(f"{case.get('classname') or ''} > {case.get('name') or ''}", roots,
                                                   MAX_NAME) or "unnamed test",
                                     "message": clean(message.splitlines()[0] if message.strip() else "", roots,
                                                      MAX_MESSAGE)})
    return (min(total, MAX_COUNT), min(failed, MAX_COUNT), min(skipped, MAX_COUNT), failures) if read else None


def run_android(sha, tool=quiet, sdk=install_sdk):
    require_step_secrets(())
    exact(sha)
    root, checkout, private = prepared()
    if head_revision(checkout) != sha:
        raise DsTestsError("The checkout is not the exact design-system commit")
    reports = checkout / REPORTS
    if reports.exists() or reports.is_symlink():
        raise DsTestsError("The pull request carries test results of its own; no suite ran")
    project = checkout / GRADLE_ROOT
    gradlew = project / "gradlew"
    log = private / "android.log"
    results = None
    if not project.is_symlink() and gradlew.is_file() and not gradlew.is_symlink():
        try:
            java_home, home = pinned_java_home(), sdk_home()
            env = child_env(JAVA_HOME=str(java_home), PATH=str(java_home / "bin") + os.pathsep + os.environ.get("PATH", ""),
                            ANDROID_HOME=str(home), GRADLE_USER_HOME=str(root / "may-ds-gradle"), GIT_TERMINAL_PROMPT="0",
                            JAVA_TOOL_OPTIONS="-Djava.io.tmpdir=" + str(root))
            sdk(home, log, env)
            tool(["bash", "./gradlew", "--no-daemon", "--continue", GRADLE_TASK], log, cwd=project, env=env,
                 timeout=TEST_SECONDS)
        except (subprocess.SubprocessError, OSError, UnitTestsError):
            pass
        results = junit_results(reports, [str(checkout), str(checkout.resolve())])
    total, failed, skipped, failures = results or (0, 0, 0, [])
    roots = [str(checkout), str(checkout.resolve()), str(root), str(root.resolve())]
    record = record_of(sha, "android", results is not None, total, failed, skipped, failures, log_tail(log, roots))
    write_record(private, record)
    report(record)


# ---- tokens and web ----

def node_env(root):
    """The suites' environment: the pinned Node's bin folder first (never the runner's own Node), npm's cache in the
    runner's temporary folder, and nothing secret."""
    try:
        node_bin = Path(toolchain.tool_path("node", "bin/node")).parent
    except StoreError:
        raise DsTestsError("The pinned Node is not installed; no suite ran") from None
    return child_env(PATH=str(node_bin) + os.pathsep + os.environ.get("PATH", ""), npm_config_cache=str(root / "may-ds-npm"),
                     npm_config_update_notifier="false", npm_config_fund="false", npm_config_audit="false",
                     GIT_TERMINAL_PROMPT="0")


def checked_run(argv, log, cwd, env, tool):
    """True when the command exited 0 within NODE_SECONDS; its output goes to the private log alone."""
    try:
        return tool(list(argv), log, cwd=cwd, env=env, timeout=NODE_SECONDS).returncode == 0
    except (subprocess.SubprocessError, OSError):
        return False


def counted(checks, tests):
    """(total, failed, skipped, failures) from the checks (name, passed) and a test runner's own counts, or None."""
    total, failed, skipped, failures = tests or (0, 0, 0, [])
    for name, passed in checks:
        total += 1
        if not passed:
            failed += 1
            failures = failures + [{"name": name, "message": "failed"}]
    return min(total, MAX_COUNT), min(failed, MAX_COUNT), skipped, failures[:MAX_FAILURES]


def run_tokens(sha, tool=quiet):
    # The design system's own Node scripts and tests run with no secret at all.
    require_step_secrets(())
    exact(sha)
    root, checkout, private = prepared()
    if head_revision(checkout) != sha:
        raise DsTestsError("The checkout is not the exact design-system commit")
    env, log = node_env(root), private / "tokens.log"
    roots = [str(checkout), str(checkout.resolve())]
    checks = [(" ".join(check), checked_run(("node",) + check, log, checkout, env, tool)) for check in TOKEN_CHECKS]
    folder = checkout / TOKEN_TESTS
    files = sorted(f"{TOKEN_TESTS}/{p.name}" for p in folder.glob("*.test.mjs") if p.is_file() and not p.is_symlink()) \
        if folder.is_dir() and not folder.is_symlink() else []
    reports = private / "tokens-junit"
    shutil.rmtree(reports, ignore_errors=True)
    reports.mkdir(mode=0o700)
    tests = None
    if files:
        done = checked_run(("node", "--test", "--test-reporter=junit",
                            "--test-reporter-destination=" + str(reports / "TEST-node.xml"), *files),
                           log, checkout, env, tool)
        tests = junit_results(reports, roots)
        if tests is None or (not done and not tests[1]):
            checks.append(("node --test tools/*.test.mjs", done and tests is not None))
    else:
        checks.append(("node --test tools/*.test.mjs (no test file)", False))
    total, failed, skipped, failures = counted(checks, tests)
    record = record_of(sha, "tokens", True, total, failed, skipped, failures)
    write_record(private, record)
    report(record)


def vitest_counts(text):
    """(total, failed, skipped) from vitest's last closing `Tests` line, or None."""
    found = None
    for line in text.splitlines():
        match = VITEST_TOTAL.fullmatch(ANSI.sub("", line))
        if match:
            parts = {kind: int(n) for n, kind in VITEST_PART.findall(match.group(1))}
            total = int(match.group(2))
            failed, skipped = parts.get("failed", 0), parts.get("skipped", 0) + parts.get("todo", 0)
            found = (total, failed, skipped) if failed + skipped <= total <= MAX_COUNT else None
    return found


def vitest_failures(text, roots):
    """Each failing test vitest's summary lists, as {name, message}, cleaned as clean() does; at most MAX_FAILURES."""
    failures, lines = [], [ANSI.sub("", line) for line in text.splitlines()]
    for at, line in enumerate(lines):
        match = VITEST_FAIL.fullmatch(line)
        if not match or len(failures) == MAX_FAILURES:
            continue
        message = next((l for l in lines[at + 1:at + 6] if l.strip() and not VITEST_RULE.fullmatch(l)
                        and not VITEST_FAIL.fullmatch(l)), "")
        name = clean(match.group(1), roots, MAX_NAME)
        if name and all(f["name"] != name for f in failures):
            failures.append({"name": name, "message": clean(message, roots, MAX_MESSAGE)})
    return failures


def run_npm(sha, suite, steps, cwd_of, tool):
    """An npm suite: each step in order (a failed install leaves the rest unrun and failed), vitest's own tests
    counted in place of the test step when it reports them. With no package.json in the suite's folder: skipped."""
    require_step_secrets(())
    exact(sha)
    root, checkout, private = prepared()
    if head_revision(checkout) != sha:
        raise DsTestsError("The checkout is not the exact design-system commit")
    folder = checkout / OPTIONAL[suite]
    if folder.is_symlink() or not folder.is_dir() or not (folder / "package.json").is_file() or \
            (folder / "package.json").is_symlink():
        record = checked_record({"sha": sha, "suite": suite, "ran": False, "passed": True, "total": 0, "failed": 0,
                                 "skipped": 0, "failures": [], "tail": []}, sha, suite)
        write_record(private, record)
        report(record)
        return
    cwd = cwd_of(checkout)
    env, log, test_log = node_env(root), private / f"{suite}.log", private / f"{suite}-test.log"
    # Counts come only from this run's own test output, never a log left from before.
    test_log.unlink(missing_ok=True)
    checks, tests = [], None
    installed = checked_run(steps[0][1], log, cwd, env, tool)
    checks.append((steps[0][0], installed))
    for name, argv in steps[1:]:
        if not installed:
            checks.append((name + f" (not run: {steps[0][0]} failed)", False))
            continue
        testing = argv[-1] == "test"
        done = checked_run(argv, test_log if testing else log, cwd, env, tool)
        if testing:
            text = test_log.read_text(errors="replace") if test_log.is_file() else ""
            counts = vitest_counts(text) if text else None
            if counts and (done or counts[1]):
                named = vitest_failures(text, [str(checkout), str(checkout.resolve()), str(root), str(root.resolve())]) \
                    if counts[1] else []
                tests = (counts[0], counts[1], counts[2],
                         named[:counts[1]] or ([{"name": name, "message": f"{int(counts[1])} vitest tests failed"}]
                                               if counts[1] else []))
                continue
        checks.append((name, done))
    total, failed, skipped, failures = counted(checks, tests)
    record = record_of(sha, suite, True, total, failed, skipped, failures)
    write_record(private, record)
    report(record)


def run_web(sha, tool=quiet):
    return run_npm(sha, "web", WEB_STEPS, lambda checkout: checkout / WEB, tool)


def run_prototype(sha, tool=quiet):
    return run_npm(sha, "prototype", PROTOTYPE_STEPS, lambda checkout: checkout, tool)


def report(record):
    """One fixed line: the suite and its counts, never a name or a message."""
    suite = record["suite"]
    if absent(record):
        if suite == "web":
            print("May DS tests web: skipped: no web/")
        else:
            print("May DS tests prototype: skipped: no prototype/")
        return
    if not record["ran"]:
        print(f"May DS tests {suite}: did not run (the build or the tool stopped before a result)")
        return
    verdict = "passed" if record["passed"] else "failed"
    total, failed, skipped = int(record["total"]), int(record["failed"]), int(record["skipped"])
    print(f"May DS tests {suite}: {verdict}, {total} tests, {failed} failed, {skipped} skipped")


# ---- seal, verdict, open ----

def suite_of(suite):
    if suite not in SUITES:
        raise DsTestsError("The suite is not swift, android, tokens, web or prototype")
    return suite


def sealed_bytes(record):
    """The record as UTF-8 JSON within MAX_RECORD. Non-ASCII text stays as itself (ensure_ascii's \\u escapes cost six
    bytes a character, so a hundred long non-ASCII lines did not fit), and while it is still too large its last listed
    failures are dropped, its counts kept, so the comment says how many more there were."""
    record = dict(record, failures=list(record["failures"]))
    while True:
        data = json.dumps(record, ensure_ascii=False).encode("utf-8")
        if len(data) <= MAX_RECORD or not record["failures"]:
            return data
        record["failures"].pop()


def seal(sha, suite):
    require_step_secrets(())
    exact(sha)
    suite_of(suite)
    root = runner_root()
    private = root / PRIVATE
    try:
        record = checked_record(json.loads((private / f"{suite}.json").read_text()), sha, suite)
    except (OSError, ValueError):
        raise DsTestsError("The suite left no record; nothing was sealed") from None
    recipient = os.environ.get(RECIPIENT, "").strip()
    if not recipient:
        print("May DS tests: MAY_RENDERS_RECIPIENT is not set in may-ds-renders; nothing is sealed, so only the result "
              "will be posted")
        return
    if not AGE_RECIPIENT.fullmatch(recipient):
        raise DsTestsError("MAY_RENDERS_RECIPIENT is not an age public key")
    data = sealed_bytes(record)
    if len(data) > MAX_RECORD:
        raise DsTestsError("The suite record is too large to seal")
    plain, sealed = private / f"{suite}.plain", root / SEALED
    sealed.mkdir(mode=0o700, exist_ok=True)
    try:
        plain.unlink(missing_ok=True)
        write_private(plain, data + b" " * (MAX_RECORD - len(data)))
        if subprocess.run([toolchain.tool_path("age", "age"), "-r", recipient, "-o", str(sealed / f"{suite}.age"),
                           str(plain)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          stdin=subprocess.DEVNULL, env=child_env()).returncode:
            raise DsTestsError("The suite record could not be encrypted")
    finally:
        plain.unlink(missing_ok=True)
    print(f"May DS tests {suite}: its record is encrypted for the post job")


def verdict(suite):
    require_step_secrets(())
    suite_of(suite)
    try:
        record = json.loads((runner_root() / PRIVATE / f"{suite}.json").read_text())
    except (OSError, ValueError):
        record = None
    if isinstance(record, dict) and record.get("passed") is True:
        return 0
    print(f"May DS tests {suite}: did not pass; its failing tests go to the design-system pull request only")
    return 1


def open_records(sha):
    require_step_secrets((DECRYPT_KEY,))
    lines = [l.strip() for l in os.environ.pop(DECRYPT_KEY, "").splitlines() if l.strip() and not l.startswith("#")]
    exact(sha)
    root = runner_root()
    found = [s for s in SUITES if (root / DOWNLOAD / s / f"{s}.age").is_file() and
             not (root / DOWNLOAD / s / f"{s}.age").is_symlink()]
    if not found:
        print("May DS tests: no sealed record reached the post job; only the suites' results will be posted")
        return
    recipient = os.environ.get(RECIPIENT, "").strip()
    if not AGE_RECIPIENT.fullmatch(recipient):
        raise DsTestsError("MAY_RENDERS_RECIPIENT is not set to an age public key in may-ds-renders")
    if len(lines) != 1 or not AGE_IDENTITY.fullmatch(lines[0]):
        raise DsTestsError("The decryption key is malformed (MAY_RENDERS_DECRYPT_KEY in may-ds-renders)")
    private = root / PRIVATE
    private.mkdir(mode=0o700, exist_ok=True)
    key, env = private / "ds-tests.key", child_env()
    try:
        write_private(key, (lines[0] + "\n").encode())
        derived = subprocess.run([toolchain.tool_path("age", "age-keygen"), "-y", str(key)], capture_output=True,
                                 stdin=subprocess.DEVNULL, env=env)
        if derived.returncode or derived.stdout.decode().strip() != recipient:
            raise DsTestsError("The decryption key does not match MAY_RENDERS_RECIPIENT")
        for suite in found:
            plain = private / f"{suite}.part"
            try:
                plain.unlink(missing_ok=True)
                write_private(plain, b"")
                if subprocess.run([toolchain.tool_path("age", "age"), "-d", "-i", str(key), "-o", str(plain),
                                   str(root / DOWNLOAD / suite / f"{suite}.age")], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env).returncode or \
                        plain.stat().st_size != MAX_RECORD:
                    raise DsTestsError("A suite record failed to decrypt or authenticate")
                try:
                    record = checked_record(json.loads(plain.read_text(encoding="utf-8")), sha, suite)
                except (ValueError, RecursionError):
                    raise DsTestsError("A suite record is malformed or for another commit; nothing was posted") from None
                write_record(private, record)
            finally:
                plain.unlink(missing_ok=True)
    finally:
        key.unlink(missing_ok=True)
    print(f"May DS tests: {len(found)} suite records decrypted and checked")


# ---- post ----

def comment_body(sha, url, records, results):
    """The one comment: both suites' results and counts, each failing test, and a warning when a suite ran fewer tests
    than its baseline. records holds the opened records; results each job's own result, for a suite with none."""
    passed = all((records[s]["passed"] if s in records else results.get(s) == "success") for s in SUITES)
    waiting = [s for s in SUITES if s not in records and results.get(s) == PENDING]
    failing = any(not records[s]["passed"] if s in records else results.get(s) not in ("success", PENDING)
                  for s in SUITES)
    heading = "passed" if passed else "failed" if failing or not waiting else "still running"
    lines = [f"### May design-system tests: {heading}", "",
             f"At `{sha}`.", "", "| Suite | Result | Tests | Failed | Skipped |", "| --- | --- | --- | --- | --- |"]
    details = []
    for suite in SUITES:
        record = records.get(suite)
        if record is None:
            # Run 41624718553: the Swift job never got a macOS runner and ended "cancelled", which read "no result".
            if results.get(suite) == PENDING:
                lines.append(f"| {TITLES[suite]} | still running (this comment is updated when it finishes) | | | |")
                continue
            state = INFRA if results.get(suite) in NEVER_FINISHED else \
                {"success": "passed", "failure": "failed"}.get(results.get(suite), "no result")
            lines.append(f"| {TITLES[suite]} | {state} (no detail reached the post job) | | | |")
            continue
        if absent(record):
            lines.append(f"| {TITLES[suite]} | skipped (no `{OPTIONAL[suite]}/` yet) | | | |")
            continue
        state = "passed" if record["passed"] else "failed" if record["ran"] else "did not run"
        lines.append(f"| {TITLES[suite]} | {state} | {int(record['total'])} | {int(record['failed'])} | "
                     f"{int(record['skipped'])} |")
        if record["ran"] and suite in BASELINES and record["total"] < BASELINES[suite]:
            details.append(f"> **Warning:** {suite} ran {int(record['total'])} tests, fewer than the "
                           f"{BASELINES[suite]} at `{BASELINE_SHA}`.")
        if record["failures"]:
            entries = [f"{f['name']}: {f['message']}" if f["message"] else f["name"] for f in record["failures"]]
            fence = fence_for(entries)
            more = int(record["failed"]) - len(record["failures"])
            details += ["", f"**{suite} failing tests**" + (f" (first {len(entries)}; {more} more)" if more else ""),
                        "", fence, *entries, fence]
        if record["tail"]:
            fence = fence_for(record["tail"])
            details += ["", f"**Last lines of the {suite} log**", "", fence, *record["tail"], fence]
    lines += details and [""] + details
    if url:
        lines += ["", f"Run: {url}"]
    return "\n".join(lines) + f"\n\n<!-- {MARKER} head={sha} -->" + FOOTER


def gathered(sha, early=False):
    """(records, results, passed, finished): the opened records, each suite job's own result, whether both suites
    passed, and whether either finished at all."""
    private = runner_root() / PRIVATE
    records = {}
    for suite in SUITES:
        path = private / f"{suite}.json"
        if path.is_file() and not path.is_symlink():
            try:
                records[suite] = checked_record(json.loads(path.read_text()), sha, suite)
            except (OSError, ValueError, RecursionError):
                raise DsTestsError("A suite record is malformed or for another commit; nothing was posted") from None
    results = {suite: PENDING if early and suite in EARLY else os.environ.get(RESULT_ENV[suite], "") for suite in SUITES}
    passed = all((records[s]["passed"] if s in records else results[s] == "success") for s in SUITES)
    finished = bool(records) or any(results[s] in ("success", "failure") for s in SUITES)
    return records, results, passed, finished


def status_api(method, path, payload, token):
    """The one call status makes; anything else is refused before a request is made."""
    if method != "POST" or not re.fullmatch(STATUS_CALL, path):
        raise DsTestsError("Only a design-system commit's status is written")
    return request(method, path, payload, token)


def status_description(records, results):
    parts = []
    for suite in SUITES:
        record = records.get(suite)
        if record is None:
            result = results.get(suite)
            parts.append(f"{suite} " + ("infra (did not finish)" if result in NEVER_FINISHED else
                                        "passed" if result == "success" else "failed"))
        elif absent(record):
            parts.append(f"{suite} skipped")
        elif not record["ran"]:
            parts.append(f"{suite} did not run")
        else:
            parts.append(f"{suite} {int(record['total'])} tests, {int(record['failed'])} failed")
    return "; ".join(parts)[:140]


def set_status(sha, call_api=status_api):
    require_step_secrets((STATUS_TOKEN,))
    # Held in memory alone from here: never in a child's environment, a file, an argument or a printed line.
    token = os.environ.pop(STATUS_TOKEN, "")
    exact(sha)
    records, results, passed, finished = gathered(sha)
    state = "success" if passed and finished else "failure" if finished else "error"
    if not token:
        print("May DS tests: MAY_DS_STATUS_TOKEN is not set in may-ds-renders; no commit status set")
        return 0
    if len(token) < 20:
        raise DsTestsError("The design-system status token is malformed (MAY_DS_STATUS_TOKEN); no status was set")
    payload = {"state": state, "context": CONTEXT,
               "description": status_description(records, results) if finished else "neither suite finished"}
    url = run_url(os.environ)
    if url:
        payload["target_url"] = url
    status, _ = call_api("POST", f"/repos/{DS_REPO}/statuses/{sha}", payload, token)
    if status != 201:
        raise DsTestsError("GitHub did not accept the commit status")
    print(f"May DS tests: the may-ds-tests commit status is {state} on the design-system head")
    return 0


# Coordinator, 3 Nov: run 41627215058 re-ran may-design-system #267's head and passed, but post_once found the first
# run's "failed" comment by its marker and posted nothing, so the pull request still read "failed" under a success
# status. The head's comment is now posted or edited in place (ds_compile.post_or_update), the newest run winning: only
# the comment app's own comments count, and an edit reaches only a comment this pull request's pages listed.
EDIT = re.compile(r"/repos/" + re.escape(DS_REPO) + r"/issues/comments/[1-9][0-9]{0,19}")


def editing(call_api, edit=request):
    """call_api (github: the pull request, its comment pages, a new comment), plus the edit of a comment the pull
    request's own comment pages listed, through edit (ds_compile.request); any other edit is refused."""
    listed = set()

    def call(method, path, payload, token):
        if method == "PATCH":
            if not EDIT.fullmatch(path) or path.rsplit("/", 1)[-1] not in listed:
                raise DsTestsError("Only this pull request's own comments can be edited")
            return edit(method, path, payload, token)
        status, data = call_api(method, path, payload, token)
        if method == "GET" and "/comments?" in path and isinstance(data, list):
            listed.update(str(c["id"]) for c in data if isinstance(c, dict) and type(c.get("id")) is int)
        return status, data
    return call


def post(sha, pr, call_api=github, edit=request, early=False):
    require_step_secrets((COMMENT_TOKEN,))
    # Held in memory alone from here: never in a child's environment, a file, an argument or a printed line.
    token = os.environ.pop(COMMENT_TOKEN, "")
    exact(sha)
    number = pull_number(pr)
    records, results, passed, finished = gathered(sha, early)
    if early:
        return early_post(sha, number, token, records, results, call_api, edit)
    if not finished:
        print("May DS tests: neither suite finished (cancelled or skipped); nothing posted")
        return 1
    if not token:
        print("May DS tests: MAY_DS_PR_COMMENT_TOKEN is not set in may-ds-renders; no comment posted")
        return 0 if passed else 1
    if len(token) < 20:
        raise DsTestsError("The design-system comment token is malformed (MAY_DS_PR_COMMENT_TOKEN); nothing was posted")
    body = comment_body(sha, run_url(os.environ), records, results)
    if holds(body, token):
        raise DsTestsError("The comment holds a credential; nothing was posted")
    status, pull = call_api("GET", f"/repos/{DS_REPO}/pulls/{number}", None, token)
    if status != 200:
        raise DsTestsError("The design-system pull request could not be read again; nothing was posted")
    try:
        validate_ds_pull_request(pull, number, sha)
    except GateDenial:
        if passed and isinstance(pull, dict) and isinstance(pull.get("head"), dict) and \
                (pull.get("state") != "open" or pull["head"].get("sha") != sha):
            # A newer head (or a closed pull request) has replaced this one; its own run reports on it.
            print("May DS tests passed; the pull request is no longer open at the tested head, so nothing was posted")
            return 0
        raise DsTestsError("The pull request is no longer open at the tested head; nothing was posted") from None
    done = post_or_update(editing(call_api, edit), DS_REPO, number, sha, body, token, MARKER,
                          comment_author(os.environ))
    if done == "same":
        print(f"May DS tests: the result is already posted for this head on may-design-system #{number}")
        return 0 if passed else 1
    if done == "updated":
        print(f"May DS tests {'passed' if passed else 'failed'}; this head's comment on may-design-system #{number} "
              "is updated with this run's result")
        return 0 if passed else 1
    print(f"May DS tests {'passed' if passed else 'failed'}; result posted to may-design-system #{number}")
    return 0 if passed else 1


def early_post(sha, number, token, records, results, call_api, edit):
    """The suites with no Mac, posted before Swift ends; never fails the run (their verdicts and post do)."""
    if not records and not any(results[s] in ("success", "failure") for s in SUITES):
        print("May DS tests: no suite without a Mac finished; nothing posted early")
        return 0
    if len(token) < 20:
        print("May DS tests: no comment token for the early post; the post job posts every result")
        return 0
    body = comment_body(sha, run_url(os.environ), records, results)
    if holds(body, token):
        raise DsTestsError("The comment holds a credential; nothing was posted")
    status, pull = call_api("GET", f"/repos/{DS_REPO}/pulls/{number}", None, token)
    try:
        if status != 200:
            raise GateDenial("unread")
        validate_ds_pull_request(pull, number, sha)
    except GateDenial:
        print("May DS tests: the pull request is not open at the tested head; nothing posted early")
        return 0
    post_or_update(editing(call_api, edit), DS_REPO, number, sha, body, token, MARKER, comment_author(os.environ))
    print(f"May DS tests: the finished suites' results are posted early to may-design-system #{number}")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("swift", "android", "tokens", "web", "prototype", "seal", "verdict", "open",
                                            "status", "post"))
    parser.add_argument("--ds-sha")
    parser.add_argument("--pr-number")
    parser.add_argument("--suite")
    parser.add_argument("--early", action="store_true")
    args = parser.parse_args()
    if args.command == "swift":
        return run_swift(args.ds_sha)
    if args.command == "android":
        return run_android(args.ds_sha)
    if args.command == "tokens":
        return run_tokens(args.ds_sha)
    if args.command == "web":
        return run_web(args.ds_sha)
    if args.command == "prototype":
        return run_prototype(args.ds_sha)
    if args.command == "seal":
        return seal(args.ds_sha, args.suite)
    if args.command == "verdict":
        return verdict(args.suite)
    if args.command == "open":
        return open_records(args.ds_sha)
    if args.command == "status":
        return set_status(args.ds_sha)
    return post(args.ds_sha, args.pr_number, early=args.early)


if __name__ == "__main__":
    try:
        failed = main()
    except GateDenial as denial:
        raise SystemExit("May DS tests denied: " + denial.args[0]) from None
    except (DsTestsError, DsCompileError, StoreError) as error:
        raise SystemExit("May DS tests stopped: " + error.args[0]) from None
    except (PrepareError, OSError):
        raise SystemExit("May DS tests stopped; no design-system source, path or credential was printed") from None
    except Exception:
        raise SystemExit("May DS tests stopped; check may-ds-renders, its secrets and the inputs") from None
    if failed:
        raise SystemExit(1)
