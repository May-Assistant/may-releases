"""May's Android unit suites at an open may-app pull request head: pass or fail, and counts.

Runs may-app's four Android unit suites (SUITES: the client core's JVM tests, and the app's Robolectric tests for
May Playground and for May production, both debug, and for May production in release) on a free public Linux runner,
at the head prepare.py fetched (--pr-number), with the pinned JDK (toolchain.py) and the Android SDK packages the app
builds with (SDK_PACKAGES).
android/scripts/fetch-design-system.sh runs first, as on a developer's machine: it rechecks that the design system
prepare.py placed is exactly design-system.lock's revision, clean, and points its build at the runner's SDK.

This repository is public, so nothing the app, its build or its tests print reaches this log: every tool writes to a
private log on the runner. Public output is one fixed line per suite, built only from this file's own words and
integers: the suite's name from SUITES, whether it passed, and its test, failure and skip counts summed from the
JUnit reports' <testsuite> attributes (never a test name, message or class). The job fails unless every suite
reported at least one test, none failed or errored, and Gradle finished.

Test results committed to the pull request are refused before Gradle runs, so a report can only be this run's.

With --record-outcome (android-unit-pr.yml), a suite that fails, errors, ran no test or did not report, and Gradle
failing or timing out, do not fail this step. The outcome, each suite's counts, and each failing test (its class and
method, its kind, the first line of its message and the line of the test's own source it failed at, repo-relative)
go to private files (OUTCOME, FAILURES), and android_unit_post.py, the next step, posts them on the may-app pull
request and then fails the job. When Gradle reaches its 25-minute limit (normal runs take 8 to 13), each Gradle test
JVM's threads are first dumped with the pinned JDK's jcmd into a private file, and every test a worker thread stood on
(its class and method, and the first frame in the checkout's own Kotlin or Java files, path:line) is recorded as a
"hang" entry beside the failures; nothing from the dump is printed. Every check before Gradle (secrets, the pinned JDK, the SDK, fetch-design-system.sh,
committed results) still fails here. The failing tests are never printed.

With --core-breakdown true (the dispatch's core_breakdown input), each failing core test is also located by numbers
alone: the 1-based index of its report among every core TEST-<class>.xml sorted by file name (readable or not), out of
how many, and its 1-based position among that report's test cases sorted by name. Both orders come from the
source: anyone with the same may-app commit lists its test classes and their methods (with any parameterized or
generated case names, which only a local run's reports show) to map them. No name reaches this log, and none goes
into a dispatch input either (those are public too).
"""

import argparse
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
import xml.etree.ElementTree as ElementTree

# Run as `python3 -I -S -B`: the script folder is not on sys.path, so append it
# after the standard library. A file planted here cannot shadow a stdlib import.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from review_mcp import TOKEN_SHAPED
from store import StoreError, child_env, prepared, require_step_secrets, runner_root
import toolchain

# Suite name -> (Gradle task, its JUnit report directory under android/). Order is the printed order.
SUITES = {
    "core": (":core:test", "core/build/test-results/test"),
    "playground": (":app:testPlaygroundDebugUnitTest", "app/build/test-results/testPlaygroundDebugUnitTest"),
    "production": (":app:testProductionDebugUnitTest", "app/build/test-results/testProductionDebugUnitTest"),
    # Coordinator, 2 Nov: M's NoDebugPushInReleaseTest (the debug push hook stays out of release) runs in the
    # release unit tests alone.
    "production-release": (":app:testProductionReleaseUnitTest", "app/build/test-results/testProductionReleaseUnitTest"),
}
# platforms;android-37.0 is the app's compileSdk 37 and build-tools 36.0.0 what its Android Gradle Plugin builds
# with: the same pins as flows.py, without the emulator or a system image (unit tests need neither).
SDK_PACKAGES = ("platform-tools", "platforms;android-37.0", "build-tools;36.0.0")
SDK_INSTALL_ATTEMPTS = 2
SDK_RETRY_SECONDS = 30
SDK_INSTALL_SECONDS = 900
GRADLE_SECONDS = 25 * 60
# When Gradle reaches that limit, each test JVM's threads are dumped (jcmd Thread.print, JCMD_SECONDS each) into a
# private file before Gradle is stopped, and the test each worker thread stood on is recorded as a "hang" entry.
JCMD_SECONDS, MAX_HUNG = 60, 5
THREADS = "android-unit-threads.txt"
LOG = "android-unit.log"
FETCH_DESIGN_SYSTEM = "android/scripts/fetch-design-system.sh"
# Only the head of a report is read: the <testsuite> tag comes right after the XML declaration.
REPORT_HEAD_BYTES = 16 * 1024
MAX_REPORTS = 5000
COUNTS = ("tests", "failures", "errors", "skipped")
# --record-outcome's private files, under may-private, for android_unit_post.py.
OUTCOME, FAILURES = "android-unit-result.json", "android-unit-failures.json"
# Each suite's Gradle module, for a failing test's source path.
MODULES = {"core": "android/core", "playground": "android/app", "production": "android/app",
           "production-release": "android/app"}
# Failing tests recorded (the rest are counted), and the longest name, message and path kept.
MAX_FAILURES = 100
# Failing core test cases located by --core-breakdown.
MAX_BREAKDOWN = 20
MAX_NAME, MAX_MESSAGE = 200, 240
# A report read whole for its failures; a larger one (or one with a DOCTYPE, which Gradle never writes) is counted as
# unreadable rather than parsed.
MAX_REPORT_BYTES = 8 * 1024 * 1024
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# What is left of an absolute path once the checkout's own prefix is taken off: a runner path, never posted.
ABSOLUTE = re.compile(r"(?<![\w.:/~-])/(?:[^\s/:;,'\"()<>\[\]]+/)+[^\s/:;,'\"()<>\[\]]*")
# A stack frame: `at <class>.<method>(<File>.kt:<line>)`.
FRAME = re.compile(r"\s*at ([\w$.]+)\.([\w$<>-]+)\(([\w$-]+\.(?:kt|java)):([0-9]{1,7})\)")


class UnitTestsError(ValueError):
    pass


def quiet(argv, log, *, cwd=None, env=None, timeout=None, on_timeout=None):
    """The tool's exit status; its output goes to the private log alone. At the timeout, on_timeout runs first (while
    the tool and its children are still alive), then the tool's whole process group is stopped and TimeoutExpired is
    raised."""
    with log.open("ab") as output:
        process = subprocess.Popen(argv, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, start_new_session=True)
        try:
            return process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            if on_timeout is not None:
                try:
                    on_timeout()
                except Exception:  # the dump is best effort; the stop below must always happen
                    pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise


def dump_threads(java_home, env, private, log):
    """Each Gradle test JVM's thread dump, appended to the private THREADS file (jcmd from the pinned JDK)."""
    jcmd = str(java_home / "bin" / "jcmd")
    listed = subprocess.run([jcmd, "-l"], env=env, capture_output=True, timeout=JCMD_SECONDS, stdin=subprocess.DEVNULL)
    with (private / THREADS).open("ab") as dump:
        for line in listed.stdout.decode(errors="replace").splitlines():
            pid, _, main = line.strip().partition(" ")
            if pid.isdigit() and ("GradleWorkerMain" in main or "Gradle Test Executor" in main):
                dump.write(f"=== JVM {int(pid)}\n".encode())
                subprocess.run([jcmd, pid, "Thread.print", "-l"], env=env, stdout=dump, stderr=subprocess.STDOUT,
                               timeout=JCMD_SECONDS, stdin=subprocess.DEVNULL)
    quiet_note = "May Android unit tests: Gradle reached its limit; test JVM threads were dumped privately\n"
    with log.open("ab") as output:
        output.write(quiet_note.encode())


# jcmd Thread.print -l: each thread's block starts with its quoted name; "- waiting to lock <0x…>" or "- parking to
# wait for <0x…>" names the lock a thread waits on, and "- locked <0x…>" or a "Locked ownable synchronizers" entry
# the locks it holds.
THREAD_NAME = re.compile(r'"([^"\n]{1,120})"')
WAITING = re.compile(r"- (?:waiting to lock|parking to wait for|waiting on) +<(0x[0-9a-f]+)>")
HELD = re.compile(r"(?m)^\s*- (?:locked )?<(0x[0-9a-f]+)>")


def threads(text):
    """The dump split into one block per thread (each starts at a line beginning with a quoted thread name)."""
    return [block for block in re.split(r'(?m)^(?=")', text) if block.strip()]


def source_files(android):
    """{file name: [repo-relative path, ...]} for the Kotlin and Java files under android/ (build folders left out)."""
    found = {}
    for path in sorted(android.rglob("*")):
        if path.suffix in (".kt", ".java") and "build" not in path.relative_to(android).parts and path.is_file():
            found.setdefault(path.name, []).append(str(path.relative_to(android.parent)))
    return found


def hung_tests(text, source, results, roots):
    """The tests the dumped threads stood on, as {suite, test, kind: "hang", message, at}: per thread, the first frame in
    a test source file of the checkout names the test (class > method), and the first frame in any of its source files
    is where it stood. Only class, method and file names with line numbers are kept; at most MAX_HUNG, one per test."""
    files = source_files(source / "android")
    suite = next((name for name in SUITES if results.get(name) is None), "core")
    found, seen = [], set()
    blocks = threads(text)
    holders = {}
    for block in blocks:
        name = THREAD_NAME.match(block.lstrip())
        for match in HELD.finditer(block):
            holders.setdefault(match.group(1), (name.group(1) if name else "a thread", block))
    for block in blocks:
        frames = [FRAME.fullmatch(line) for line in block.splitlines()]
        frames = [frame for frame in frames if frame]
        ours = [frame for frame in frames if frame.group(3) in files]
        tests = [frame for frame in ours if any("/src/test/" in path for path in files[frame.group(3)])]
        if not tests:
            continue
        test, top = tests[0], ours[0]
        name = f"{test.group(1)} > {test.group(2)}"
        if name in seen:
            continue
        seen.add(name)
        paths = files[top.group(3)]
        at = f"{paths[0] if len(paths) == 1 else top.group(3)}:{int(top.group(4))}"
        short = lambda frame: f"{frame.group(1).rsplit('.', 1)[-1]}.{frame.group(2)}"
        message = f"still running when Gradle reached its {GRADLE_SECONDS // 60}-minute limit, in {short(top)}"
        wait = WAITING.search(block)
        holder = holders.get(wait.group(1)) if wait else None
        if holder and holder[1] is not block:
            held = next((f for f in (FRAME.fullmatch(line) for line in holder[1].splitlines())
                         if f and f.group(3) in files), None)
            message += f"; its lock is held by thread \"{holder[0].split(' @', 1)[0]}\"" + \
                (f" in {short(held)} ({held.group(3)}:{int(held.group(4))})" if held else "")
        elif wait:
            message += "; no thread in the dump holds the lock it waits on"
        found.append({"suite": suite, "test": clean(name, roots, MAX_NAME), "kind": "hang",
                      "message": clean(message, roots, MAX_MESSAGE),
                      "at": clean(at, roots, MAX_NAME)})
        if len(found) == MAX_HUNG:
            break
    return found


def sdk_home():
    home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT")
    if not home or not Path(home).is_dir():
        raise UnitTestsError("The Android SDK is unavailable on this runner")
    return Path(home)


def sleep(seconds):
    time.sleep(seconds)


def install_sdk(home, log, env):
    manager = home / "cmdline-tools/latest/bin/sdkmanager"
    if not manager.is_file():
        raise UnitTestsError("The Android SDK manager is unavailable on this runner")
    with log.open("ab") as output:
        subprocess.run([str(manager), "--licenses"], input=b"y\n" * 20, stdout=output, stderr=subprocess.STDOUT,
                       env=env, check=False)
    # One retry, as flows.py: a download from Google's SDK repository can fail on a runner before any build.
    for attempt in range(SDK_INSTALL_ATTEMPTS):
        try:
            if not quiet([str(manager), "--install", *SDK_PACKAGES], log, env=env, timeout=SDK_INSTALL_SECONDS):
                return
        except subprocess.TimeoutExpired:
            pass
        if attempt + 1 < SDK_INSTALL_ATTEMPTS:
            sleep(SDK_RETRY_SECONDS)
    raise UnitTestsError("The Android SDK did not install after one retry; no suite ran")


def pinned_java_home():
    """The pinned JDK toolchain.py installed (never the runner's own), by absolute path."""
    try:
        return Path(toolchain.tool_path("jdk", "bin/java")).parents[1]
    except StoreError:
        raise UnitTestsError("The pinned JDK is not installed; no suite ran") from None


def refuse_committed_results(android):
    for _, results in SUITES.values():
        path = android / results
        if path.exists() or path.is_symlink():
            raise UnitTestsError("The pull request carries test results of its own; no suite ran")


def report_counts(text):
    """{tests, failures, errors, skipped} from a JUnit report's <testsuite> tag, or None if it has no such tag with
    each count exactly once as a plain number."""
    tag = re.search(r"<testsuite(\s[^<>]*)>", text)
    if not tag:
        return None
    attributes = re.findall(r'\s([\w:.-]+)="([^"]*)"', tag.group(1))
    counts = {}
    for name, value in attributes:
        if name in COUNTS:
            if name in counts or not re.fullmatch(r"[0-9]{1,6}", value):
                return None
            counts[name] = int(value)
    return counts if set(counts) == set(COUNTS) else None


def suite_result(directory):
    """(tests, failed, skipped) summed over a suite's reports, or None if it left no readable report."""
    if directory.is_symlink() or not directory.is_dir():
        return None
    reports = [p for p in sorted(directory.iterdir()) if p.name.startswith("TEST-") and p.name.endswith(".xml")]
    if not reports or len(reports) > MAX_REPORTS:
        return None
    tests = failed = skipped = 0
    for report in reports:
        if report.is_symlink() or not report.is_file():
            return None
        with report.open("rb") as stream:
            counts = report_counts(stream.read(REPORT_HEAD_BYTES).decode("utf-8", errors="replace"))
        if counts is None:
            return None
        tests += counts["tests"]
        failed += counts["failures"] + counts["errors"]
        skipped += counts["skipped"]
    return tests, failed, skipped


def clean(text, roots, limit):
    """One line of report text as it may be posted on the private pull request: no ANSI or control characters,
    whitespace collapsed, the checkout's own prefix taken off (repo-relative), any other absolute path replaced,
    token-shaped strings redacted, and cut to limit characters."""
    text = " ".join(CONTROL.sub(" ", ANSI.sub("", text or "")).split())
    for root in roots:
        text = text.replace(root.rstrip("/") + "/", "")
    text = TOKEN_SHAPED.sub("[redacted]", ABSOLUTE.sub("[runner path]", text))
    return text if len(text) <= limit else text[:limit - 1] + "…"


def source_of(source, suite, test_class, file_name):
    """The failing test's own source file, repo-relative, when exactly one file of that name sits in its package
    folder under the suite module's src/*/kotlin or src/*/java; else None."""
    package = test_class.split("$", 1)[0].rpartition(".")[0].replace(".", "/")
    module = source / MODULES[suite] / "src"
    if not module.is_dir() or module.is_symlink():
        return None
    found = [p for language in ("kotlin", "java") for p in module.glob(f"*/{language}/{package}/{file_name}")
             if p.is_file() and not p.is_symlink()]
    if len(found) != 1:
        return None
    return found[0].relative_to(source).as_posix()


def failure_of(case, problem, source, suite, roots):
    """{suite, test, kind, message, at} for one failing <testcase>: its first message line, and the first stack frame
    in the test's own class, as `path:line` (repo-relative) or `File.kt:line` when the file isn't found."""
    test_class, method = case.get("classname") or "", case.get("name") or ""
    body = problem.text or ""
    message = problem.get("message") or next((line for line in body.splitlines() if line.strip()), "")
    at = None
    for line in body.splitlines():
        frame = FRAME.fullmatch(line)
        if frame and frame.group(1).split("$", 1)[0] == test_class.split("$", 1)[0]:
            path = source_of(source, suite, test_class, frame.group(3))
            at = f"{path or frame.group(3)}:{int(frame.group(4))}"
            break
    return {"suite": suite, "test": clean(f"{test_class} > {method}", roots, MAX_NAME),
            "kind": "error" if problem.tag == "error" else "failure",
            "message": clean(message.splitlines()[0] if message.strip() else "", roots, MAX_MESSAGE),
            "at": clean(at, roots, MAX_NAME) if at else None}


def parsed_report(report):
    """A report's root element, or None when it is too large, linked, or not plain JUnit XML."""
    if report.is_symlink() or not report.is_file() or report.stat().st_size > MAX_REPORT_BYTES:
        return None
    text = report.read_text(encoding="utf-8", errors="replace")
    if "<!DOCTYPE" in text or "<!ENTITY" in text:
        return None
    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None


def core_breakdown(source):
    """(found, count, unreadable), or None when core left no report. found holds (index, count, case, cases) for each
    failing core test case, at most MAX_BREAKDOWN of them. index is its report's 1-based place among every core
    TEST-*.xml sorted by file name (TEST-<class>.xml, so by class name), readable or not, out of count. case is its
    1-based place among that report's test cases sorted by name (never run order), out of cases. Unreadable reports
    keep their place, are counted, and are not looked into. More than MAX_REPORTS reports is refused as one fixed line."""
    folder = source / "android" / SUITES["core"][1]
    if folder.is_symlink() or not folder.is_dir():
        return None
    reports = sorted(r for r in folder.iterdir() if r.name.startswith("TEST-") and r.name.endswith(".xml"))
    if not reports:
        return None
    if len(reports) > MAX_REPORTS:
        return [], len(reports), len(reports)
    found, unreadable = [], 0
    for index, report in enumerate(reports, 1):
        tree = parsed_report(report)
        if tree is None:
            unreadable += 1
            continue
        cases = sorted(tree.iter("testcase"), key=lambda element: element.get("name") or "")
        for case, element in enumerate(cases, 1):
            if any(child.tag in ("failure", "error") for child in element) and len(found) < MAX_BREAKDOWN:
                found.append((index, len(reports), case, len(cases)))
    return found, len(reports), unreadable


def print_breakdown(result):
    if result is None:
        print("May Android unit suite core: no report to locate failing test cases in (core did not run)")
        return
    found, count, unreadable = result
    if count > MAX_REPORTS:
        print("May Android unit suite core: too many reports to locate failing test cases in")
        return
    for index, count, case, cases in found:
        print(f"May Android unit suite core: report {int(index)} of {int(count)} by class name, "
              f"test case {int(case)} of {int(cases)} by name failed")
    if unreadable:
        print(f"May Android unit suite core: {int(unreadable)} of {int(count)} reports could not be read, "
              "so their failing test cases are not located")
    if not found:
        print("May Android unit suite core: no failing test case to locate")


def failing_tests(source, roots):
    """(failures, total, unreadable): the failing tests of every suite's reports, in report order, at most
    MAX_FAILURES of them; total counts all; unreadable counts reports too large, linked, or not plain JUnit XML."""
    failures, total, unreadable = [], 0, 0
    for suite, (_, directory) in SUITES.items():
        folder = source / "android" / directory
        if folder.is_symlink() or not folder.is_dir():
            continue
        for report in sorted(folder.iterdir()):
            if not (report.name.startswith("TEST-") and report.name.endswith(".xml")):
                continue
            tree = parsed_report(report)
            if tree is None:
                unreadable += 1
                continue
            for case in tree.iter("testcase"):
                problem = next((child for child in case if child.tag in ("failure", "error")), None)
                if problem is None:
                    continue
                total += 1
                if len(failures) < MAX_FAILURES:
                    failures.append(failure_of(case, problem, source, suite, roots))
    return failures, total, unreadable


def gradle_reason(log, roots):
    """{suite, test: "Gradle", kind: "error", message, at: None} from Gradle's own "* What went wrong:" lines in the
    private log, when Gradle stopped before any suite reported (may-app #2825 and #2837 on 24 Dec); None without them."""
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return None
    for index, line in enumerate(lines):
        if line.strip() == "* What went wrong:":
            words = []
            for following in lines[index + 1:index + 6]:
                if not following.strip() or following.startswith("* "):
                    break
                words.append(following.strip())
            if words:
                return {"suite": next(iter(SUITES)), "test": "Gradle", "kind": "error",
                        "message": clean("Gradle stopped before any suite ran: " + " ".join(words), roots, MAX_MESSAGE),
                        "at": None}
    return None


def record_outcome(private, source, results, gradle, passed):
    roots = [str(source), str(source.resolve())]
    failures, total, unreadable = failing_tests(source, roots)
    if gradle is None:
        try:
            dump = (private / THREADS).read_text(errors="replace")
        except OSError:
            dump = ""
        hung = hung_tests(dump, source, results, roots)
        failures, total = (hung + failures)[:MAX_FAILURES], total + len(hung)
    elif gradle and not failures and all(results.get(name) is None for name in SUITES):
        why = gradle_reason(private / LOG, roots)
        if why:
            failures, total = [why], 1
    (private / FAILURES).write_text(json.dumps({"failures": failures, "total": total, "unreadable": unreadable}))
    (private / OUTCOME).write_text(json.dumps({
        "result": "passed" if passed else "failed",
        "gradle": "timeout" if gradle is None else "failed" if gradle else "ok",
        "suites": {name: (list(results[name]) if results.get(name) is not None else None) for name in SUITES}}))


def run_suites(source_sha, record=False, breakdown="false"):
    if breakdown not in ("true", "false"):
        raise UnitTestsError("core_breakdown must be true or false")
    require_step_secrets(())
    root = runner_root()
    source, private = prepared(root, source_sha)
    android = source / "android"
    log = private / LOG
    if record:
        for name in (OUTCOME, FAILURES):
            (private / name).unlink(missing_ok=True)
    java_home = pinned_java_home()
    home = sdk_home()
    env = child_env(JAVA_HOME=str(java_home), PATH=str(java_home / "bin") + os.pathsep + os.environ.get("PATH", ""),
                    ANDROID_HOME=str(home), GRADLE_USER_HOME=str(root / "may-gradle"), GIT_TERMINAL_PROMPT="0",
                    JAVA_TOOL_OPTIONS="-Djava.io.tmpdir=" + str(root))
    install_sdk(home, log, env)
    if not (source / FETCH_DESIGN_SYSTEM).is_file() or (source / FETCH_DESIGN_SYSTEM).is_symlink():
        raise UnitTestsError("The pull request has no android/scripts/fetch-design-system.sh; no suite ran")
    if quiet(["bash", FETCH_DESIGN_SYSTEM], log, cwd=source, env=env, timeout=600):
        raise UnitTestsError("fetch-design-system.sh refused the pinned design system; no suite ran")
    refuse_committed_results(android)
    try:
        gradle = quiet(["./gradlew", "--no-daemon", "--continue", *(task for task, _ in SUITES.values())], log,
                       cwd=android, env=env, timeout=GRADLE_SECONDS,
                       on_timeout=lambda: dump_threads(java_home, env, private, log))
    except subprocess.TimeoutExpired:
        gradle = None
    results = {name: suite_result(android / directory) for name, (_, directory) in SUITES.items()}
    if not record:
        try:
            report(results, gradle)
        finally:
            if breakdown == "true":
                print_breakdown(core_breakdown(source))
        return
    try:
        report(results, gradle)
        passed = True
    except UnitTestsError:
        passed = False
    record_outcome(private, source, results, gradle, passed)
    if breakdown == "true":
        print_breakdown(core_breakdown(source))
    print("May Android unit suites finished; any failing tests stay in this runner's private files for the next step")


def report(results, gradle):
    """One fixed line per suite, then pass only if every suite ran tests, none failed, and Gradle finished cleanly."""
    for name in SUITES:
        result = results.get(name)
        if result is None:
            print(f"May Android unit suite {name}: did not run (its build or Gradle stopped before a report)")
            continue
        tests, failed, skipped = (int(value) for value in result)
        verdict = "passed" if tests and not failed else "failed"
        print(f"May Android unit suite {name}: {verdict}, {int(tests)} tests, {int(failed)} failed, {int(skipped)} skipped")
    if gradle is None:
        raise UnitTestsError("Gradle did not finish within 25 minutes")
    if any(results.get(name) is None for name in SUITES):
        raise UnitTestsError("At least one May Android unit suite did not run")
    if any(not tests or failed for tests, failed, _ in results.values()):
        raise UnitTestsError("At least one May Android unit suite did not pass")
    if gradle:
        raise UnitTestsError("Gradle failed although every suite reported; its log stays on this runner")
    print("Every May Android unit suite passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--record-outcome", action="store_true")
    parser.add_argument("--core-breakdown", default="false")
    args = parser.parse_args()
    try:
        run_suites(args.source_sha, args.record_outcome, args.core_breakdown)
    except (UnitTestsError, StoreError) as error:
        raise SystemExit("May Android unit tests: " + error.args[0]) from None
    except Exception:
        # Any other failure, whatever its type or message, prints only this.
        raise SystemExit("May Android unit tests failed; no private detail was published") from None
