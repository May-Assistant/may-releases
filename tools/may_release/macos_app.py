#!/usr/bin/env python3
"""Compile, test and package may-app's Mac target. Public log: fixed pass or fail lines only."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import compile as native
from store import StoreError, child_env, runner_root

PASSPHRASE = "MAC_TEST_BUILD_PASSPHRASE"
DEVELOPER = Path("/Applications/Xcode_26.3.app/Contents/Developer")
ARCHIVE = "May-mac-staging.zip"
ENCRYPTED = "May-mac-staging.zip.enc"
OUTCOME = "macos-app.json"
LOG = "macos-app.log"
STAGES = ("prepare", "xcode", "install", "generate", "build", "test", "package", "encrypt")


class MacAppError(ValueError):
    """A fixed error message."""


class Build:
    def __init__(self, root: Path):
        self.root = root
        self.private = root / "may-private"
        self.source = root / "may-source"
        self.macos = self.source / "macos"
        self.derived = root / "may-derived"
        self.stage = "prepare"
        self.env = child_env()

    def run(self, cmd: list[str], cwd: Path) -> None:
        self.private.mkdir(parents=True, exist_ok=True)
        log = self.private / LOG
        fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "ab") as fh:
            fh.write(("$ " + " ".join(cmd) + "\n").encode())
            fh.flush()
            proc = subprocess.run(cmd, cwd=cwd, env=self.env, stdout=fh, stderr=subprocess.STDOUT,
                                  stdin=subprocess.DEVNULL)
        if proc.returncode:
            raise MacAppError("Mac build command failed")

    def prepare(self) -> None:
        if not self.macos.is_dir():
            raise MacAppError("Mac source is missing")
        self.private.mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.private / LOG).unlink(missing_ok=True)
        if native.credentials_left(self.private):
            raise MacAppError("A read key is still on disk")

        self.stage = "xcode"
        if not DEVELOPER.is_dir():
            raise MacAppError("Pinned Xcode is unavailable")
        self.env["DEVELOPER_DIR"] = str(DEVELOPER)
        version = subprocess.run(["xcodebuild", "-version"], capture_output=True, stdin=subprocess.DEVNULL,
                                 env=self.env)
        if version.returncode or version.stdout.splitlines()[:1] != [b"Xcode 26.3"]:
            raise MacAppError("Pinned Xcode version differs")

        self.stage = "install"
        archive = self.private / "xcodegen.zip"
        self.run(["curl", "-fsSL", "--retry", "2", "-o", str(archive), native.XCODEGEN_URL], self.macos)
        if hashlib.sha256(archive.read_bytes()).hexdigest() != native.XCODEGEN_SHA256:
            raise MacAppError("Pinned XcodeGen download hash differs")
        binary = native.extract_generator(archive, self.private / "xcodegen")
        self.env["PATH"] = str(binary.parent) + os.pathsep + self.env.get("PATH", "")

        self.stage = "generate"
        self.run([str(binary), "generate"], self.macos)
        if not (self.macos / "MayMac.xcodeproj").is_dir():
            raise MacAppError("XcodeGen did not create the Mac project")

    def xcode(self, configuration: str, action: str, signing: list[str]) -> None:
        self.stage = "build" if action == "build" else "test"
        self.run(["xcodebuild", "-project", str(self.macos / "MayMac.xcodeproj"), "-scheme", "MayMac",
                  "-destination", "platform=macOS", "-configuration", configuration,
                  "-derivedDataPath", str(self.derived),
                  "-clonedSourcePackagesDirPath", str(self.root / "may-packages"),
                  *signing, action], self.macos)


def remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def passphrase() -> str:
    value = os.environ.get(PASSPHRASE, "")
    if not value.strip():
        raise MacAppError("MAC_TEST_BUILD_PASSPHRASE is missing; add it to may-releases secrets")
    return value


def check_passphrase() -> None:
    passphrase()
    os.environ.pop(PASSPHRASE, None)
    print("macos-test-build: encryption passphrase is set")


def save(root: Path, ok: bool, mode: str, stage: str) -> None:
    private = root / "may-private"
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = private / OUTCOME
    remove(path)
    path.write_text(json.dumps({"ok": ok, "mode": mode, "stage": stage}))


def execute(mode: str) -> int:
    root = runner_root()
    build = Build(root)
    plain = build.private / ARCHIVE
    try:
        save(root, False, mode, "prepare")
        if mode == "archive":
            remove(plain)
            remove(root / "may-macos-app")
        build.prepare()
        if mode == "test":
            build.xcode("Debug", "build", ["CODE_SIGNING_ALLOWED=NO"])
            build.xcode("Debug", "test", ["CODE_SIGNING_ALLOWED=NO"])
        else:
            build.xcode("Release", "build", ["CODE_SIGN_IDENTITY=-", "CODE_SIGNING_ALLOWED=YES"])
            build.stage = "package"
            app = build.derived / "Build/Products/Release/May.app"
            if not app.is_dir() or app.is_symlink():
                raise MacAppError("Mac app was not built")
            build.run(["ditto", "-c", "-k", "--keepParent", str(app), str(plain)], build.macos)
            if not plain.is_file() or plain.is_symlink() or not zipfile.is_zipfile(plain):
                raise MacAppError("Mac app zip is missing or invalid")
    except (MacAppError, native.CompileError, StoreError, OSError, subprocess.SubprocessError, zipfile.BadZipFile):
        if mode == "archive":
            remove(plain)
        save(root, False, mode, build.stage)
        print("macos-app: fail" if mode == "test" else "macos-test-build: fail")
        return 1
    save(root, True, mode, build.stage)
    if mode == "test":
        print("macos-app: pass")
    else:
        print("macos-test-build: packaged privately")
    return 0


def encrypt_archive() -> int:
    root = runner_root()
    private = root / "may-private"
    plain = private / ARCHIVE
    out = root / "may-macos-app"
    target = out / ENCRYPTED
    try:
        remove(out)
        secret = passphrase()
        os.environ.pop(PASSPHRASE, None)
        try:
            outcome = json.loads((private / OUTCOME).read_text())
        except (OSError, ValueError):
            raise MacAppError("No Mac package is recorded") from None
        if not isinstance(outcome, dict) or outcome.get("ok") is not True or outcome.get("mode") != "archive":
            raise MacAppError("No successful Mac package is recorded")
        if not plain.is_file() or plain.is_symlink():
            raise MacAppError("Mac app zip is missing")
        out.mkdir(mode=0o700)
        partial = private / (ENCRYPTED + ".part")
        remove(partial)
        try:
            result = subprocess.run(
                ["openssl", "enc", "-aes-256-cbc", "-salt", "-pbkdf2", "-iter", "200000", "-md", "sha256",
                 "-in", str(plain), "-out", str(partial), "-pass", "env:" + PASSPHRASE],
                env=child_env(**{PASSPHRASE: secret}), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if result.returncode or not partial.is_file() or partial.is_symlink():
                raise MacAppError("Mac app could not be encrypted")
            with partial.open("rb") as fh:
                header = fh.read(16)
            if len(header) != 16 or not header.startswith(b"Salted__"):
                raise MacAppError("Encrypted Mac app is invalid")
            partial.chmod(0o600)
            partial.replace(target)
        finally:
            remove(partial)
    except (MacAppError, StoreError, OSError, subprocess.SubprocessError) as error:
        remove(out)
        save(root, False, "archive", "encrypt")
        if isinstance(error, MacAppError):
            print("::error::" + error.args[0])
        else:
            print("::error::Mac app encryption failed; nothing will be uploaded")
        return 1
    finally:
        os.environ.pop(PASSPHRASE, None)
        remove(plain)
    print("macos-test-build: pass")
    return 0


def main() -> int:
    action = sys.argv[1] if len(sys.argv) == 2 else ""
    if action in ("test", "archive"):
        return execute(action)
    if action == "check-passphrase":
        check_passphrase()
        return 0
    if action == "encrypt":
        return encrypt_archive()
    print("usage: macos_app.py test|archive|check-passphrase|encrypt")
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except MacAppError as error:
        raise SystemExit("::error::" + error.args[0]) from None
    except Exception:
        raise SystemExit("Mac app workflow stopped; no private details were printed") from None
