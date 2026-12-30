#!/usr/bin/env python3
"""Send Mac build errors, age-encrypted, to a fresh job that posts them on the private may-app pull request."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import compile_pr_errors as existing
import ds_compile
from gate import AGE_RECIPIENT, APP_REPO, GateDenial, pull_number, validate_pull_request
from macos_app import LOG, OUTCOME, STAGES, remove
from prepare import head_revision
from review_mcp import holds
from store import StoreError, child_env, require_step_secrets, runner_root, write_private
import toolchain

SEALED = "may-macos-errors-sealed"
DOWNLOAD = "may-macos-errors-download"
NAME = "macos-errors.age"
OPENED = "macos-errors.json"
MODES = ("test", "archive")
NO_COLUMN = re.compile(r"(/[^\x00-\x1f\x7f]*?):([0-9]{1,7}): (?:fatal )?error: ([^\x00-\x08\x0a-\x1f\x7f]+)")


class MacErrors(ValueError):
    pass


def exact(sha):
    if not existing.SHA.fullmatch(sha or ""):
        raise MacErrors("Source SHA is not an exact lowercase commit SHA")


def regular(path):
    return path.is_file() and not path.is_symlink()


def single_line(e):
    return isinstance(e, str) and 0 < len(e) <= existing.MAX_ERROR_LINE and not any(
        ord(c) < 32 or ord(c) == 127 for c in e)


def checked(data, sha, mode):
    if not (isinstance(data, dict) and set(data) == {"sha", "mode", "stage", "errors", "total"}
            and data["sha"] == sha and data["mode"] == mode and mode in MODES and data["stage"] in STAGES
            and isinstance(data["errors"], list) and len(data["errors"]) <= existing.MAX_ERRORS
            and all(single_line(e) for e in data["errors"])
            and type(data["total"]) is int and len(data["errors"]) <= data["total"] <= existing.MAX_TOTAL):
        raise MacErrors("The Mac error record is malformed or for another run; nothing was posted")
    return data


def extract(text, source):
    # XCTest failures name file:line without a column. Normalize only those whole diagnostic lines.
    lines = []
    for raw in text.splitlines():
        line = ds_compile.ANSI.sub("", raw)
        match = None if ds_compile.ERROR_LINE.fullmatch(line) else NO_COLUMN.fullmatch(line)
        if match:
            path, row, message = match.groups()
            line = f"{path}:{row}:1: error: {message}"
        lines.append(line)
    errors, total = ds_compile.diagnostics("\n".join(lines), [source, source.resolve()], exclude=existing.EXCLUDED)
    return [e for e in errors if single_line(e)], total


def seal(sha, mode):
    root = runner_root()
    sealed = root / SEALED
    remove(sealed)
    require_step_secrets(())
    exact(sha)
    if mode not in MODES:
        raise MacErrors("Unknown Mac workflow")
    recipient = os.environ.get(existing.RECIPIENT, "").strip()
    if not AGE_RECIPIENT.fullmatch(recipient):
        raise MacErrors("MAY_RENDERS_RECIPIENT is missing or invalid in may-native-compile-pr; no errors were saved")
    private, source = root / "may-private", root / "may-source"
    stage = "prepare"
    errors, total = [], 0
    path = private / OUTCOME
    if regular(path):
        outcome = json.loads(path.read_text())
        if not isinstance(outcome, dict) or outcome.get("mode") != mode or outcome.get("stage") not in STAGES:
            raise MacErrors("The Mac build outcome is for another workflow")
        stage = outcome["stage"]
        if source.is_dir() and head_revision(source) != sha:
            raise MacErrors("The compiled checkout is not the dispatched commit; nothing was sealed")
        log = private / LOG
        if regular(log) and stage != "encrypt":
            fd = os.open(log, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
                errors, total = extract(fh.read(), source)
    record = checked({"sha": sha, "mode": mode, "stage": stage, "errors": errors, "total": total}, sha, mode)
    data = existing.sealed_bytes(record)
    if len(data) > existing.MAX_RECORD:
        raise MacErrors("The Mac error record is too large to seal")
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    plain = private / "macos-errors-plain.json"
    remove(plain)
    try:
        sealed.mkdir(mode=0o700)
        write_private(plain, data + b" " * (existing.MAX_RECORD - len(data)))
        result = subprocess.run([toolchain.tool_path("age", "age"), "-r", recipient, "-o", str(sealed / NAME),
                                 str(plain)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=child_env())
        if result.returncode or not regular(sealed / NAME):
            raise MacErrors("The Mac error record could not be encrypted")
    except BaseException:
        remove(sealed)
        raise
    finally:
        remove(plain)
    print("May Mac: errors are encrypted for the private pull request")


def open_record(sha, mode):
    require_step_secrets((existing.DECRYPT_KEY,))
    exact(sha)
    root = runner_root()
    sealed = root / DOWNLOAD / NAME
    private = root / "may-private"
    remove(private / OPENED)
    if not regular(sealed):
        print("May Mac: no encrypted error record reached the post job")
        return
    recipient = os.environ.get(existing.RECIPIENT, "").strip()
    lines = [l.strip() for l in os.environ.pop(existing.DECRYPT_KEY, "").splitlines()
             if l.strip() and not l.startswith("#")]
    if not AGE_RECIPIENT.fullmatch(recipient) or len(lines) != 1 or not existing.AGE_IDENTITY.fullmatch(lines[0]):
        raise MacErrors("The Mac error decryption key is missing or invalid")
    private.mkdir(mode=0o700, exist_ok=True)
    key, plain = private / "macos-errors.key", private / "macos-errors.part"
    try:
        write_private(key, (lines[0] + "\n").encode())
        derived = subprocess.run([toolchain.tool_path("age", "age-keygen"), "-y", str(key)], capture_output=True,
                                 stdin=subprocess.DEVNULL, env=child_env())
        if derived.returncode or derived.stdout.decode().strip() != recipient:
            raise MacErrors("The decryption key does not match MAY_RENDERS_RECIPIENT")
        write_private(plain, b"")
        result = subprocess.run([toolchain.tool_path("age", "age"), "-d", "-i", str(key), "-o", str(plain),
                                 str(sealed)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, env=child_env())
        if result.returncode or plain.stat().st_size != existing.MAX_RECORD:
            raise MacErrors("The Mac error record failed to decrypt or authenticate")
        record = checked(json.loads(plain.read_text(encoding="utf-8")), sha, mode)
        write_private(private / OPENED, json.dumps(record).encode())
    finally:
        remove(key)
        remove(plain)
    print("May Mac: error record is decrypted and checked")


def body(sha, mode, record, url):
    title = "May Mac build and tests" if mode == "test" else "May Mac staging test build"
    lines = [f"### {title}: failed", "", f"Commit: {sha}."]
    if record is None:
        lines += ["", "No encrypted error details reached the reporting job."]
    else:
        lines += ["", f"Stage: {record['stage']}."]
        errors, total = record["errors"], record["total"]
        if errors:
            fence = ds_compile.fence_for(errors)
            lines += ["", f"**{total} error{'s' if total != 1 else ''}**", "", fence + "text", *errors, fence]
            if total > len(errors):
                lines += ["", f"{total - len(errors)} more errors are not shown."]
        else:
            lines += ["", "No error located in a file of this repository was recorded."]
    if url:
        lines += ["", f"Run: {url}"]
    return "\n".join(lines) + f"\n\n<!-- may-macos-{mode} head={sha} -->"


def post(sha, pr, mode, call_api=existing.github):
    require_step_secrets((existing.COMMENT_TOKEN,))
    token = os.environ.pop(existing.COMMENT_TOKEN, "")
    exact(sha)
    number = pull_number(pr)
    if mode not in MODES:
        raise MacErrors("Unknown Mac workflow")
    if not token or len(token) < 20:
        raise MacErrors("MAY_APP_PR_COMMENT_TOKEN is missing or invalid; Mac errors were not posted")
    path = runner_root() / "may-private" / OPENED
    record = checked(json.loads(path.read_text()), sha, mode) if regular(path) else None
    text = body(sha, mode, record, ds_compile.run_url(os.environ))
    status, pull = call_api("GET", f"/repos/{APP_REPO}/pulls/{number}", None, token)
    if status != 200:
        raise MacErrors("The may-app pull request could not be read; Mac errors were not posted")
    repo = (pull.get("base") or {}).get("repo") if isinstance(pull, dict) else None
    if not isinstance(repo, dict) or repo.get("private") is not True:
        raise MacErrors("The destination repository is not private; Mac errors were not posted")
    try:
        validate_pull_request(pull, number, sha)
    except GateDenial:
        if not existing.moved_but_open(pull, number):
            raise MacErrors("The pull request is closed or invalid; Mac errors were not posted") from None
        text = existing.moved_note(text, sha, pull["head"]["sha"])
    if len(text) > existing.MAX_BODY:
        raise MacErrors("The Mac error comment is too long; nothing was posted")
    if holds(text, token):
        raise MacErrors("The Mac error comment holds a credential; nothing was posted")
    ds_compile.post_or_update(existing.listed_only(call_api), APP_REPO, number, sha, text, token,
                              f"may-macos-{mode}", ds_compile.comment_author(os.environ))
    print("May Mac: errors posted to the private may-app pull request")
    return 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("seal", "open", "post"))
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--pr-number", required=True)
    args = parser.parse_args()
    if args.command == "seal":
        return seal(args.source_sha, args.mode)
    if args.command == "open":
        return open_record(args.source_sha, args.mode)
    return post(args.source_sha, args.pr_number, args.mode)


if __name__ == "__main__":
    try:
        main()
    except MacErrors as error:
        raise SystemExit("::error::" + error.args[0]) from None
    except Exception:
        raise SystemExit("::error::May Mac error reporting stopped; no private details were printed") from None
