#!/usr/bin/env python3
"""Compile and test may-app's Mac target. Public log: pass or fail and counts only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

PRIVATE = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "may-private"
SOURCE = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "may-source"


def run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    PRIVATE.mkdir(parents=True, exist_ok=True)
    log = PRIVATE / "macos-app.log"
    with log.open("a") as fh:
        fh.write("$ " + " ".join(cmd) + "\n")
        proc = subprocess.run(cmd, cwd=cwd, text=True, stdout=fh, stderr=subprocess.STDOUT)
    return proc


def record(ok: bool, tests: int, failures: int) -> None:
    PRIVATE.mkdir(parents=True, exist_ok=True)
    (PRIVATE / "macos-app.json").write_text(json.dumps({"ok": ok, "tests": tests, "failures": failures}))


def compile_and_test() -> int:
    macos = SOURCE / "macos"
    if not macos.is_dir():
        print("macos-app: fail")
        record(False, 0, 1)
        return 1
    gen = run(["xcodegen", "generate"], macos)
    if gen.returncode != 0:
        print("macos-app: fail")
        record(False, 0, 1)
        return 1
    built = run([
        "xcodebuild", "-scheme", "MayMac", "-destination", "platform=macOS",
        "-configuration", "Debug", "CODE_SIGNING_ALLOWED=NO", "build",
    ], macos)
    if built.returncode != 0:
        print("macos-app: fail")
        record(False, 0, 1)
        return 1
    tested = run([
        "xcodebuild", "-scheme", "MayMac", "-destination", "platform=macOS",
        "-configuration", "Debug", "CODE_SIGNING_ALLOWED=NO", "test",
    ], macos)
    ok = tested.returncode == 0
    print("macos-app: pass" if ok else "macos-app: fail")
    record(ok, 1 if ok else 0, 0 if ok else 1)
    return 0 if ok else 1


def archive() -> int:
    macos = SOURCE / "macos"
    out = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "may-macos-app"
    out.mkdir(parents=True, exist_ok=True)
    if run(["xcodegen", "generate"], macos).returncode != 0:
        print("macos-test-build: fail")
        return 1
    built = run([
        "xcodebuild", "-scheme", "MayMac", "-destination", "platform=macOS",
        "-configuration", "Release", "CODE_SIGN_IDENTITY=-", "CODE_SIGNING_ALLOWED=YES",
        "build",
    ], macos)
    if built.returncode != 0:
        print("macos-test-build: fail")
        return 1
    # Find the built app without printing its path contents.
    apps = list(macos.glob("**/Release/May.app")) + list(Path.home().glob("Library/Developer/Xcode/DerivedData/**/Release/May.app"))
    if not apps:
        # xcodebuild default derived data
        derived = macos / "build"
        apps = list(derived.glob("**/May.app"))
    if not apps:
        print("macos-test-build: fail")
        return 1
    app = apps[0]
    zip_path = out / "May-mac-staging.zip"
    subprocess.run(["ditto", "-c", "-k", "--keepParent", str(app), str(zip_path)], check=False)
    if not zip_path.exists():
        print("macos-test-build: fail")
        return 1
    print("macos-test-build: pass")
    return 0


def main() -> int:
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "test":
        return compile_and_test()
    if action == "archive":
        return archive()
    print("usage: macos_app.py test|archive", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
