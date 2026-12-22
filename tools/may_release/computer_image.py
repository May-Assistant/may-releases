"""May's computer image: fetch may-app, build the image, push it to the staging registry (computer-image.yml).

Three steps, so no step holds two credentials:
- fetch: MAY_APP_READ_KEY alone. The exact may-app commit, which must be in main's history (prepare.fetch).
- build: no credential at all. may-app's own computer-vm/build.sh, without --push, because the build runs code from
  the internet (packages).
- push: MAY_FLY_COMPUTER_STAGING_TOKEN alone, handed to docker login on stdin and kept in a Docker config of its own
  under may-private, which is removed when the push ends, failed or not.

This repository is public. Build and push output stays in may-private on the runner, which is deleted. What is printed is
fixed lines, the image's tag (version and commit) and its digest. The registry repository comes from the dispatch's
event file (repository_name), so neither the workflow nor this log names it: an env: entry would be printed.

It pushes an image and nothing else. It calls no machine or deploy API.
"""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

# Run as `python3 -I -S -B`: the script folder is not on sys.path, so append it
# after the standard library. A file planted here cannot shadow a stdlib import.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import prepare
from store import StoreError, child_env, require_step_secrets, runner_root, write_private

READ_KEY = "MAY_APP_READ_KEY"
REGISTRY_TOKEN = "MAY_FLY_COMPUTER_STAGING_TOKEN"
REGISTRY = "registry.fly.io"
# The registry's login takes any user name; the token is the password.
REGISTRY_USER = "x"
REPOSITORY_NAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
# The registry key as Fly prints it, with or without its "FlyV1" scheme: one or more comma-separated tokens.
TOKEN = re.compile(r"(?:FlyV1 +)?(fm[12][ar]?_[A-Za-z0-9+/=_-]+(?:,fm[12][ar]?_[A-Za-z0-9+/=_-]+)*)")
# build.sh's tag: VERSION, then the commit's short SHA. A "-dirty" tag never matches.
TAG = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+-([0-9a-f]{7,40})")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
RECORD = "computer-image.json"


class ImageError(StoreError):
    pass


def repository():
    """The registry repository, from this dispatch's event file; never printed."""
    try:
        event = json.loads(Path(os.environ.get("GITHUB_EVENT_PATH", "")).read_text())
        name = event["inputs"]["repository_name"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ImageError("The dispatch names no registry repository") from None
    if not isinstance(name, str) or not REPOSITORY_NAME.fullmatch(name):
        raise ImageError("The registry repository name is malformed")
    return f"{REGISTRY}/{name}"


def quiet(argv, log, env, cwd=None, data=b""):
    """Run argv with its output in the private log and data (nothing, by default) on stdin; returns its exit code."""
    with log.open("ab") as output:
        return subprocess.run(argv, stdout=output, stderr=subprocess.STDOUT, input=data, cwd=cwd, env=env).returncode


def folders(root):
    source, private = root / "may-source", root / "may-private"
    if not source.is_dir() or not private.is_dir():
        raise ImageError("The private checkout is not prepared")
    return source, private


def fetch(source_sha):
    require_step_secrets((READ_KEY,))
    root = runner_root()
    private = root / "may-private"
    private.mkdir(mode=0o700)
    prepare.fetch(root / "may-source", prepare.APP, prepare.exact_sha(source_sha), os.environ.get(READ_KEY, ""),
                  private, "app", main_history=True)
    print("Exact private May app source prepared on protected runner")


def built_tag(output, repo, source_sha):
    """The one tag build.sh says it built: this repository's, clean, and of exactly source_sha."""
    tags = re.findall(r"(?m)^Built " + re.escape(repo) + r":(\S+)$", output)
    match = TAG.fullmatch(tags[0]) if len(tags) == 1 else None
    if not match or not source_sha.startswith(match.group(1)):
        raise ImageError("The build did not name one clean image of this commit")
    return tags[0]


def build(source_sha):
    require_step_secrets(())
    source, private = folders(runner_root())
    if not prepare.checkout_is(source, prepare.exact_sha(source_sha)):
        raise ImageError("The private checkout is not the exact commit")
    script = source / "computer-vm/build.sh"
    if not script.is_file() or script.is_symlink():
        raise ImageError("The reviewed image build script is unavailable")
    repo, log = repository(), private / "computer-image-build.log"
    if quiet(["sh", str(script)], log, child_env(MAY_COMPUTER_IMAGE_REPO=repo), cwd=source):
        raise ImageError("The computer image did not build; nothing was pushed")
    tag = built_tag(log.read_text(errors="replace"), repo, source_sha)
    write_private(private / RECORD, json.dumps({"repository": repo, "tag": tag}).encode())
    print(f"Computer image built: {tag}")


def registry_password(value):
    """The registry's password: the key without its scheme, as Fly's own CLI hands it to Docker."""
    match = TOKEN.fullmatch(value.strip())
    if not match:
        raise ImageError("The registry key is missing or is not a Fly token; nothing was pushed")
    return match.group(1)


def pushed_digest(image, repo, env):
    result = subprocess.run(["docker", "image", "inspect", "--format", "{{json .RepoDigests}}", image],
                            capture_output=True, stdin=subprocess.DEVNULL, env=env)
    try:
        digests = [d.partition("@")[2] for d in json.loads(result.stdout) if d.partition("@")[0] == repo]
    except (ValueError, TypeError, AttributeError):
        digests = []
    if result.returncode or len(digests) != 1 or not DIGEST.fullmatch(digests[0]):
        raise ImageError("The push finished but the image's digest is unreadable")
    return digests[0]


def push():
    require_step_secrets((REGISTRY_TOKEN,))
    _, private = folders(runner_root())
    repo = repository()
    try:
        record = json.loads((private / RECORD).read_text())
        tag = record["tag"]
    except (OSError, ValueError, KeyError, TypeError):
        raise ImageError("There is no built image to push") from None
    if record.get("repository") != repo or not isinstance(tag, str) or not TAG.fullmatch(tag):
        raise ImageError("The built image is not this dispatch's")
    password = registry_password(os.environ.get(REGISTRY_TOKEN, ""))
    config, log, image = private / "docker-config", private / "computer-image-push.log", f"{repo}:{tag}"
    env = child_env(DOCKER_CONFIG=str(config))
    config.mkdir(mode=0o700)
    try:
        if quiet(["docker", "login", REGISTRY, "--username", REGISTRY_USER, "--password-stdin"], log, env,
                 data=password.encode()):
            raise ImageError("The registry refused the key; nothing was pushed")
        if quiet(["docker", "push", image], log, env):
            raise ImageError("The registry did not accept the image")
    finally:
        shutil.rmtree(config, ignore_errors=True)
    digest = pushed_digest(image, repo, child_env())
    print(f"Computer image pushed: {tag} ({digest})")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=("fetch", "build", "push"))
    parser.add_argument("--source-sha")
    args = parser.parse_args()
    if (args.source_sha is None) != (args.step == "push"):
        raise ImageError("A source SHA is given with fetch and build, and only then")
    if args.step == "fetch":
        fetch(args.source_sha)
    elif args.step == "build":
        build(args.source_sha)
    else:
        push()


if __name__ == "__main__":
    try:
        main()
    except ImageError as error:
        raise SystemExit("May computer image: " + error.args[0]) from None
    except (StoreError, ValueError, OSError, subprocess.SubprocessError):
        raise SystemExit("May computer image failed; no source or credential was printed") from None
