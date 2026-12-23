"""Post the web checks' outcome and failures on the may-app pull request, never in this log (web-tests-pr.yml).

The web checks (web_tests.py --record-outcome) keep their logs private, so a red run cannot say what failed. This step
posts it as one comment on that pull request, as backend_unit_post.py does for the backend checks, reusing its record
checks, fence and comment shape, compile_pr_errors.py's pull request recheck and allowlisted calls, and ds_compile.py's
dedupe marker. This repository is public, and so are its logs, step summaries and artifacts; may-app is private. So
nothing derived from may-app (a test name, a message, a path, a log line) is printed, summarised or uploaded here: every
line this script prints is fixed, apart from the dispatch's own pull request number and two counts, and every error is a
fixed literal (static_check.py). The step summary carries each stage's verdict and the test counts, nothing else.

It runs in its own step, after the checks, holding MAY_APP_PR_COMMENT_TOKEN alone (taken out of the environment at
once). The comment is posted after the pull request is read again and is still open at the tested head, and unless a
comment already carries this head's marker. Only that pull request, its comments and its comment post are reachable.
Without the token, nothing is posted and one fixed line says so. Either way, the job fails when the checks failed.
"""

import argparse
import json
import os
from pathlib import Path
import sys

# Run as `python3 -I -S -B`: the script folder is not on sys.path, so append it after the standard library.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from backend_unit_post import fenced, text_or_none
from compile_pr_errors import CompilePrError, github, listed_only
from ds_compile import DsCompileError, MAX_BODY, SHA, comment_author, post_or_update, run_url
from gate import APP_REPO, GateDenial, pull_number, validate_pull_request, validate_web_preview_route
from prepare import PrepareError, head_revision
from review_mcp import FOOTER, holds
from store import StoreError, require_step_secrets
from backend_unit import TAIL_LINES
from web_tests import FAILURES, MAX_FAILURES, MAX_MESSAGE, MAX_NAME, OUTCOME, STAGES, TAILED, VERDICTS

COMMENT_TOKEN = "MAY_APP_PR_COMMENT_TOKEN"
SOURCE, PRIVATE = "may-source", "may-private"
MARKER = "may-web-tests-pr"
LABELS = {"toolchain": "Toolchain (Node 22.22.0)", "design-system": "Design system (`npm run fetch-ds`)",
          "install": "Install (`npm ci`)", "tests": "Tests (`npx vitest run`)", "build": "Build (`npm run build`)"}
# Each recorded verdict, in words: the only stage values formatted into the public step summary.
WORDS = {"passed": "passed", "failed": "failed", "timeout": "did not finish in time", "not run": "did not run"}


class WebPostError(ValueError):
    pass


def read_record(private):
    """(outcome, failures) from web_tests.py's private files, each checked for its shape; refuses otherwise."""
    try:
        outcome = json.loads((private / OUTCOME).read_text())
        failed = json.loads((private / FAILURES).read_text())
    except (OSError, ValueError):
        raise WebPostError("No web outcome is recorded; nothing was posted") from None
    count = lambda v: type(v) is int and 0 <= v <= 10_000_000
    stages = outcome.get("stages") if isinstance(outcome, dict) else None
    tests = outcome.get("tests") if isinstance(outcome, dict) else None
    if not isinstance(outcome, dict) or set(outcome) != {"result", "stages", "tests"} or \
            outcome.get("result") not in ("passed", "failed") or not isinstance(stages, dict) or \
            set(stages) != set(STAGES) or any(v not in VERDICTS for v in stages.values()) or \
            not (tests is None or (isinstance(tests, list) and len(tests) == 4 and all(count(n) for n in tests))):
        raise WebPostError("The web outcome is malformed; nothing was posted")
    if not isinstance(failed, dict):
        raise WebPostError("The web failure record is malformed; nothing was posted")
    entries, errors, tails = failed.get("failures"), failed.get("typecheck"), failed.get("tails")
    if not isinstance(entries, list) or len(entries) > MAX_FAILURES or not count(failed.get("total")) or \
            failed["total"] < len(entries) or any(
                not isinstance(e, dict) or set(e) != {"test", "message", "at"} or not isinstance(e["test"], str) or
                not text_or_none(e["test"], MAX_NAME) or not text_or_none(e["message"], MAX_MESSAGE) or
                not text_or_none(e["at"], MAX_NAME) for e in entries) or \
            not isinstance(errors, list) or len(errors) > MAX_FAILURES or not count(failed.get("typecheck_total")) or \
            failed["typecheck_total"] < len(errors) or any(
                not isinstance(e, dict) or set(e) != {"at", "code", "message"} or
                not all(isinstance(e[k], str) for k in e) or not text_or_none(e["at"], MAX_NAME) or
                not text_or_none(e["code"], 16) or not text_or_none(e["message"], MAX_MESSAGE) for e in errors) or \
            not isinstance(tails, dict) or not set(tails) <= set(TAILED) or any(
                not isinstance(lines, list) or len(lines) > TAIL_LINES or
                not all(isinstance(line, str) and text_or_none(line, MAX_MESSAGE) for line in lines)
                for lines in tails.values()):
        raise WebPostError("The web failure record is malformed; nothing was posted")
    return outcome, failed


def summary_lines(outcome, failed):
    """This run's step summary: each stage's verdict, the test counts and how many failures were found, numbers and
    fixed words only (this repository is public; static_check.py pins every value formatted here)."""
    verdict = "passed" if outcome["result"] == "passed" else "failed"
    lines = [f"### May web checks: {verdict}", "", "| Stage | Result |", "|---|---|"]
    for name in STAGES:
        lines.append(f"| {name} | {WORDS[outcome['stages'][name]]} |")
    counts = outcome["tests"]
    if counts is None:
        lines += ["", "Tests: no test summary."]
    else:
        lines += ["", f"Tests: {int(counts[0])} tests, {int(counts[1])} passed, {int(counts[2])} failed, "
                  f"{int(counts[3])} skipped."]
    lines += ["", f"{int(failed['total'])} failing tests and {int(failed['typecheck_total'])} type errors. Which ones "
              "goes only to the may-app pull request, never here."]
    return lines


def write_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with Path(path).open("a", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")


def comment_body(sha, url, outcome, failed, shown=None):
    """The one comment posted on the pull request. sha is the tested head; url this run, or None. shown, when given,
    caps the failing tests, type errors and log lines listed, so the body fits."""
    if not SHA.fullmatch(sha or ""):
        raise WebPostError("The tested commit is not an exact SHA")
    passed = outcome["result"] == "passed"
    lines = [f"### May web checks: {'passed' if passed else 'failed'}", "",
             f"`{sha}`, `web/` on ubuntu-24.04 with the pinned Node 22.22.0 and the design system at "
             "`web/design-system.lock` (run from may-releases).", "", "| Stage | Result |", "|---|---|"]
    for name in STAGES:
        lines.append(f"| {LABELS[name]} | {WORDS[outcome['stages'][name]]} |")
    counts = outcome["tests"]
    if counts is not None:
        lines += ["", f"Tests: {counts[0]} tests, {counts[1]} passed, {counts[2]} failed, {counts[3]} skipped."]
    entries = failed["failures"] if shown is None else failed["failures"][:shown]
    if entries:
        block = []
        for entry in entries:
            block.append(entry["test"])
            if entry.get("message"):
                block.append(f"    {entry['message']}")
            if entry.get("at"):
                block.append(f"    in {entry['at']}")
        more = failed["total"] - len(entries)
        extra = f" Showing the first {len(entries)}; {more} more not shown." if more > 0 else ""
        lines += ["", f"**{failed['total']} failing test{'s' if failed['total'] != 1 else ''}**: each one's name, the "
                  f"first line of its error, and its file.{extra}", "", *fenced(block)]
    errors = failed["typecheck"] if shown is None else failed["typecheck"][:shown]
    if errors:
        more = failed["typecheck_total"] - len(errors)
        extra = f" Showing the first {len(errors)}; {more} more not shown." if more > 0 else ""
        lines += ["", f"**{failed['typecheck_total']} type error{'s' if failed['typecheck_total'] != 1 else ''}** "
                  f"in the build.{extra}", "", *fenced([f"{e['at']}: {e['code']}: {e['message']}" for e in errors])]
    for stage in TAILED:
        tail = failed["tails"].get(stage)
        if tail:
            tail = tail if shown is None else tail[-shown:] if shown else []
            if tail:
                lines += ["", f"Last lines of the {stage} log:", "", *fenced(tail)]
    if not passed and not entries and not errors and not any(failed["tails"].values()):
        lines += ["", "No detail was recorded for the failure. Nothing else from the logs is posted."]
    if url:
        lines += ["", f"Run: {url}"]
    body = "\n".join(lines) + f"\n\n<!-- {MARKER} head={sha} -->" + FOOTER
    if len(body) > MAX_BODY:
        widest = max([len(failed["failures"]), len(failed["typecheck"]),
                      *(len(t) for t in failed["tails"].values())]) if shown is None else shown
        if not widest:
            raise WebPostError("The comment would be too long to post")
        return comment_body(sha, url, outcome, failed, widest // 2)
    return body


def post(sha, pr, call_api=github):
    require_step_secrets((COMMENT_TOKEN,))
    # Held in memory alone from here: never in a child's environment, a file, an argument or a printed line.
    token = os.environ.pop(COMMENT_TOKEN, "")
    if not SHA.fullmatch(sha or ""):
        raise WebPostError("Source SHA is not an exact lowercase commit SHA")
    number = pull_number(pr)
    raw = os.environ.get("RUNNER_TEMP")
    if not raw or not Path(raw).is_dir():
        raise WebPostError("Runner temporary directory is unavailable")
    root = Path(raw).resolve()
    checkout, private = root / SOURCE, root / PRIVATE
    outcome, failed = read_record(private)
    write_summary(summary_lines(outcome, failed))
    passed = outcome["result"] == "passed"
    total, errors = failed["total"], failed["typecheck_total"]
    if not token:
        print("May web checks: MAY_APP_PR_COMMENT_TOKEN is not set in may-native-compile-pr; no comment posted")
        return 0 if passed else 1
    if len(token) < 20:
        raise WebPostError("The may-app comment token is malformed (MAY_APP_PR_COMMENT_TOKEN); nothing was posted")
    # A sanity check only: the pull request's own code ran on this runner and could have changed the checkout. The
    # pull request's head, read again below, is the check that counts.
    if head_revision(checkout) != sha:
        raise WebPostError("The tested checkout is not the dispatched commit; nothing was posted")
    body = comment_body(sha, run_url(os.environ), outcome, failed)
    if holds(body, token):
        raise WebPostError("The comment holds a credential; nothing was posted")
    status, pull = call_api("GET", f"/repos/{APP_REPO}/pulls/{number}", None, token)
    if status != 200:
        raise WebPostError("The may-app pull request could not be read again; nothing was posted")
    web_preview = isinstance(pull, dict) and isinstance(pull.get("base"), dict) and \
        pull["base"].get("ref") == "codex/may-web-preview"
    try:
        validate_web_preview_route("compile-pr", web_preview, os.environ.get("GITHUB_WORKFLOW_REF"))
    except GateDenial:
        raise WebPostError("The pull request is no longer open at the tested head; nothing was posted") from None
    try:
        validate_pull_request(pull, number, sha, web_preview=web_preview)
    except GateDenial:
        if passed and isinstance(pull, dict) and isinstance(pull.get("head"), dict) and \
                (pull.get("state") != "open" or pull["head"].get("sha") != sha):
            # A newer head (or a closed pull request) has replaced this one; its own run reports on it.
            print("May web checks passed; the pull request is no longer open at the tested head, so nothing was posted")
            return 0
        raise WebPostError("The pull request is no longer open at the tested head; nothing was posted") from None
    # A re-run at the same head edits that head's earlier comment, so its newest result shows; only the comment app's
    # own comments are edited or count as posted, and without its slug (the PAT fallback) none do.
    done = post_or_update(listed_only(call_api), APP_REPO, number, sha, body, token, MARKER, comment_author(os.environ))
    if done == "same":
        print(f"May web checks' result already posted for this head on may-app #{number}; nothing posted again")
        return 0 if passed else 1
    if done == "updated":
        print(f"May web checks: this head's comment on may-app #{number} is updated with this run's result")
    if passed:
        print(f"May web checks passed; result posted to may-app #{number}")
        return 0
    print(f"May web checks failed; {int(total)} failing tests and {int(errors)} type errors posted to may-app #{number}")
    return 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--pr-number", required=True)
    args = parser.parse_args()
    return post(args.source_sha, args.pr_number)


if __name__ == "__main__":
    try:
        failed = main()
    except GateDenial as denial:
        raise SystemExit("May web post denied: " + denial.args[0]) from None
    except (WebPostError, CompilePrError, DsCompileError, StoreError) as error:
        raise SystemExit("May web post stopped: " + error.args[0]) from None
    except (PrepareError, OSError):
        raise SystemExit("May web post stopped; no may-app source, path or credential was printed") from None
    except Exception:
        raise SystemExit("May web post stopped; check may-native-compile-pr, its secrets and the inputs") from None
    if failed:
        raise SystemExit(1)
