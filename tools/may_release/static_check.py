"""No-secret structural guard for this public control repository.

problems(root) returns fixed descriptions of every violated rule; the CLI exits
non-zero if there is any. Dependency-free on purpose: it runs in the PR check.

It also pins the store workflow's activation stage (STAGE, STORE_JOB_IF,
UPLOAD_IF, PLAY_UPLOAD_TRACKS, and the sign-only steps): exactly which jobs and
steps carry the never-matching event guard, which uploads may happen, and the one
sign-only publication of May production's encrypted signed bundle. Moving to another
stage, or back to an earlier one, means changing those constants in the same
reviewed change as the workflow, never the workflow alone.
"""

import ast
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
PINNED_USES = re.compile(r"(\./\S+|[\w.-]+/[\w.-]+(/[\w./-]+)?@[0-9a-f]{40}|docker://\S+@sha256:[0-9a-f]{64})")
# Messages these exceptions (and any subclass) carry may be printed by a CLI, so
# each must be one string literal: never formatted, never from provider or file data.
PRINTED_ERRORS = {"StoreError", "PlayRefusal", "GateDenial", "VerifyError", "FlowsError", "ReviewError",
                  "DsCompileError", "CompilePrError", "RehearsalError", "UnitTestsError", "UnitPostError",
                  "BackendTestsError", "BackendPostError", "FeedbackError", "DsTestsError", "ImageError"}
# The one printed error whose message is not a single literal: it adds Play's
# numeric HTTP status, so that a 403 can be told from a 401 or a 404 in the public
# log. What is enforced (message_problems):
# - exactly one class of this name exists, at the top level of play_upload.py,
#   and it parses to exactly STATUS_ERROR_SOURCE's syntax tree (comments and
#   formatting aside). Any edit to the class fails this check until this copy is
#   updated in the same reviewed change;
# - it is called only in play_upload.py, with exactly one argument of the form
#   `<name>.status_code`;
# - play_upload.py never rebinds the names the class relies on (PROTECTED_NAMES,
#   in any binding form) and never refers to FORBIDDEN_NAMES (builtins,
#   globals(), vars(), setattr, exec, eval, __import__);
# - no module assigns an exception's `.args`, or any attribute of this class.
STATUS_ERROR = "PlayStatusError"
STATUS_ERROR_SOURCE = '''
class PlayStatusError(StoreError):
    """A non-2xx Play reply; the message names its numeric HTTP status and nothing else."""

    def __init__(self, status):
        if type(status) is int and 100 <= status <= 999:
            super().__init__("Google Play request was rejected or uncertain (HTTP " + str(status) + ")")
        else:
            super().__init__("Google Play request was rejected or uncertain (no HTTP status)")
'''
# Names play_upload.py may never rebind: the builtins the pinned class calls, the
# class itself, and its base (bound only by `from store import ... StoreError`).
PROTECTED_NAMES = {"str", "type", "int", "super", STATUS_ERROR, "StoreError"}
# Ways round a name check: play_upload.py may not refer to any of these at all.
FORBIDDEN_NAMES = {"builtins", "__builtins__", "globals", "vars", "setattr", "exec", "eval", "__import__"}
CHECKOUT = "actions/checkout@11d5960a326750d5838078e36cf38b85af677262"
UPLOAD_ARTIFACT = "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02"
DOWNLOAD_ARTIFACT = "actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093"
FETCH = "Fetch exact private source and pinned design system"
DECRYPT = "Decrypt and check the build handoff"
REPORT = "Report what the dry run would have uploaded"
CONFIRM = "Fail unless the requested store upload succeeded"
SEAL_SIGNED = "Seal the signed bundle for one Play Console upload"
PUBLISH_SIGNED = "Publish the sealed signed bundle for 3 days"
CONFIRM_SIGNED = "Fail unless the signed bundle was published, not uploaded"
UPLOADS = {"android-release": "Upload update to the internal track only",
           "ios-release": "Upload verified IPA for internal TestFlight"}
# Each upload step's id, which the loud-failure step reads (steps.<id>.outcome).
UPLOAD_IDS = {"android-release": "play_upload", "ios-release": "testflight_upload"}
# A job or step whose condition requires this event never runs: the workflow
# registers only workflow_dispatch. That is how a job or step is held inert.
INERT = "github.event_name == 'may-store-disabled-pending-review'"
STAGE = "stage 4"
# Activation stage 4 (Android uploads to the Play internal track, May and May
# Playground; sign-only for May production; iOS uploads to internal TestFlight, May
# and May Playground, Samuel's go of 19 Oct). Each store job's exact job-level
# `if:` (None: no condition). Every job is active and keeps its platform
# condition, both upload steps are active (UPLOAD_IF), and the guard appears
# nowhere in the workflow's code.
STORE_JOB_IF = {
    "admission": None,
    "android-build": "${{ inputs.platform == 'android' }}",
    "android-release": "${{ inputs.platform == 'android' && github.event.inputs.sign_only != 'true' }}",
    "android-sign-only": "${{ inputs.platform == 'android' && github.event.inputs.sign_only == 'true' }}",
    "ios-build": "${{ inputs.platform == 'ios' }}",
    "ios-release": "${{ inputs.platform == 'ios' }}",
}
# A store upload runs only when dry_run is exactly 'false' (github.event.inputs
# holds booleans as strings, so a missing value never uploads), and the upload
# script receives the same value to recheck. The report runs in every other case.
# A held upload also carries the guard first (HELD_UPLOAD_IF). Stage 4: both
# uploads are active (DRY_RUN_UPLOAD_IF).
DRY_RUN_UPLOAD_IF = "${{ github.event.inputs.dry_run == 'false' }}"
HELD_UPLOAD_IF = "${{ " + INERT + " && github.event.inputs.dry_run == 'false' }}"
UPLOAD_IF = {"android-release": DRY_RUN_UPLOAD_IF, "ios-release": DRY_RUN_UPLOAD_IF}
REPORT_IF = "${{ github.event.inputs.dry_run != 'false' }}"
# Loud failure: right after each upload step, whenever dry_run is false (unless the
# run was cancelled, and even after an earlier failure), confirm_upload.py fails the
# job unless that upload step's outcome is success. It never carries the guard, so
# it is already in place when an upload's guard comes off.
CONFIRM_IF = "${{ !cancelled() && github.event.inputs.dry_run == 'false' }}"
# Stage 3: store.py's PLAY_UPLOAD_TRACKS must be exactly this (May and May
# Playground to the Play internal track only), and play_upload.py's TRACK must be
# "internal".
PLAY_UPLOAD_TRACKS = {"playground": "internal", "production": "internal"}
DRY_RUN_ENV = "${{ github.event.inputs.dry_run }}"
DRY_RUN_INPUT = ("      dry_run:\n        description: [^\n]+\n        required: true\n"
                 "        type: boolean\n        default: true\n")
# Sign-only (stage 3, May production Android): a required boolean input that
# defaults to false, so it is always an explicit choice. When it is 'true',
# android-release does not run and SIGN_ONLY_JOB does (STORE_JOB_IF): the same
# environment, decrypt, sign and verify, then its three sign-only steps, the
# check also after an earlier failure unless the run was cancelled. That job
# references no Play secret or variable, so MAY_PLAY_JSON never reaches its
# runner (a job's referenced secrets reach the runner even when the step that
# uses them is skipped).
SIGN_ONLY_JOB = "android-sign-only"
SIGN_ONLY_ENV = "${{ github.event.inputs.sign_only }}"
SIGN_ONLY_INPUT = ("      sign_only:\n        description: [^\n]+\n        required: true\n"
                   "        type: boolean\n        default: false\n")
CONFIRM_SIGNED_IF = "${{ !cancelled() }}"
SIGNED_ID = "signed_artifact"
# The publish step, exactly: only the may-signed folder (the encrypted bundle, its
# SHA-256 and its record), bound to the run attempt, kept 3 days.
PUBLISH_SIGNED_STEP = (
    "name: " + PUBLISH_SIGNED + "\n"
    "        id: " + SIGNED_ID + "\n"
    "        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4\n"
    "        with:\n"
    "          name: may-signed-android-${{ github.run_attempt }}\n"
    "          path: ${{ runner.temp }}/may-signed/\n"
    "          if-no-files-found: error\n"
    "          retention-days: 3\n"
    "          compression-level: 0\n")
READ_KEYS = {"MAY_APP_READ_KEY", "MAY_DS_READ_KEY"}
# The Android build step holds the PostHog crash-report key and the Firebase config (store.GOOGLE_SERVICES_SECRET)
# and nothing else.
ANDROID_BUILD = "Build unsigned Android App Bundle with only the crash-report key and Firebase config"
# That step runs exactly this and nothing else (it is the one build step holding a secret past the fetch), and only it
# may read the PostHog host variable.
ANDROID_BUILD_COMMAND = ('python3 -I -S -B tools/may_release/store.py --platform android --target "$MAY_TARGET" '
                         '--source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER"')
POSTHOG_HOST_ENV = "MAY_POSTHOG_HOST: ${{ vars.MAY_POSTHOG_HOST }}"
# The iOS build step likewise holds the iOS PostHog key and nothing else, runs exactly the build, and alone may read
# the iOS host variable (store.POSTHOG_NAMES).
IOS_BUILD = "Build unsigned iOS archive with only the crash-report key"
IOS_BUILD_COMMAND = ('python3 -I -S -B tools/may_release/store.py --platform ios --target "$MAY_TARGET" '
                     '--source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER"')
# build job -> (its crash-report key's build step, the command it runs, its PostHog host variable).
POSTHOG_BUILD_STEPS = {"android-build": (ANDROID_BUILD, ANDROID_BUILD_COMMAND, "MAY_POSTHOG_HOST"),
                       "ios-build": (IOS_BUILD, IOS_BUILD_COMMAND, "MAY_POSTHOG_IOS_HOST")}
# The TestFlight "What to test" notes (testflight_notes.py; coordinator, 30 Oct): composed in the iOS build job from
# may-app's history with GITHUB_TOKEN alone, sealed in the handoff, and set after a successful upload with the
# upload's own App Store Connect key alone.
NOTES_COMPOSE = "Compose the TestFlight notes from may-app's history, printing only their count"
NOTES_SEND = "Set the TestFlight What to test notes on the uploaded build"
NOTES_IF = "${{ !cancelled() && steps.testflight_upload.outcome == 'success' }}"
NOTES_SEND_COMMAND = ('python3 -I -S -B tools/may_release/testflight_notes.py send --target "$MAY_TARGET" '
                      '--source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER"')
# The dSYM upload (dsym_upload.py; coordinator, 6 Nov): after a successful TestFlight upload alone, as the notes, with
# the PostHog symbols key alone and the project id and iOS host variables; it never fails the release.
DSYM_SEND = "Upload the archive's dSYMs to PostHog, never failing the release"
DSYM_COMMAND = ('python3 -I -S -B tools/may_release/dsym_upload.py --target "$MAY_TARGET" '
                '--source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER"')
# Store workflow: job -> (ordered named steps, {step: exact secrets}, allowed actions).
STORE_JOBS = {
    "android-build": (
        ["Install pinned JDK and age", FETCH, ANDROID_BUILD,
         "Encrypt unsigned bundle to the target's public key"],
        {FETCH: READ_KEYS, ANDROID_BUILD: {"MAY_POSTHOG_ANDROID_KEY", "MAY_GOOGLE_SERVICES_JSON"}}, {CHECKOUT, UPLOAD_ARTIFACT}),
    "android-release": (
        ["Install pinned JDK and age", DECRYPT, "Sign and verify Android App Bundle",
         "Upload update to the internal track only", CONFIRM, REPORT],
        {DECRYPT: {"MAY_ARTIFACT_DECRYPT_KEY"},
         "Sign and verify Android App Bundle": {"MAY_ANDROID_KEYSTORE_BASE64", "MAY_ANDROID_STORE_PASSWORD",
                                                "MAY_ANDROID_KEY_PASSWORD"},
         "Upload update to the internal track only": {"MAY_PLAY_JSON"}},
        {CHECKOUT, DOWNLOAD_ARTIFACT}),
    SIGN_ONLY_JOB: (
        ["Install pinned JDK and age", DECRYPT, "Sign and verify Android App Bundle",
         SEAL_SIGNED, PUBLISH_SIGNED, CONFIRM_SIGNED],
        {DECRYPT: {"MAY_ARTIFACT_DECRYPT_KEY"},
         "Sign and verify Android App Bundle": {"MAY_ANDROID_KEYSTORE_BASE64", "MAY_ANDROID_STORE_PASSWORD",
                                                "MAY_ANDROID_KEY_PASSWORD"}},
        {CHECKOUT, DOWNLOAD_ARTIFACT, UPLOAD_ARTIFACT}),
    "ios-build": (
        ["Install pinned age", FETCH, NOTES_COMPOSE, IOS_BUILD,
         "Encrypt unsigned archive to the target's public key"],
        {FETCH: READ_KEYS, IOS_BUILD: {"MAY_POSTHOG_IOS_KEY"}}, {CHECKOUT, UPLOAD_ARTIFACT}),
    "ios-release": (
        ["Install pinned age", DECRYPT, "Sign and verify internal-TestFlight IPA",
         "Upload verified IPA for internal TestFlight", CONFIRM, REPORT, NOTES_SEND, DSYM_SEND],
        {DECRYPT: {"MAY_ARTIFACT_DECRYPT_KEY"},
         "Sign and verify internal-TestFlight IPA": {"MAY_IOS_CERT_BASE64", "MAY_IOS_CERT_PASSWORD",
                                                     "MAY_IOS_PROFILE_BASE64"},
         "Upload verified IPA for internal TestFlight": {"MAY_ASC_KEY_BASE64", "MAY_ASC_ISSUER_ID"},
         NOTES_SEND: {"MAY_ASC_KEY_BASE64", "MAY_ASC_ISSUER_ID"},
         DSYM_SEND: {"MAY_POSTHOG_IOS_SYMBOLS_KEY"}},
        {CHECKOUT, DOWNLOAD_ARTIFACT}),
}
# In a release job every command is this repository's own Python, with arguments
# from a safe character set: no ; | & ` ( ) < > { } or newline, so no $( or chaining.
RELEASE_COMMAND = re.compile(
    r"python3 -I -S -B tools/may_release/(gate|toolchain|handoff|sign|sign_only|play_upload|ios_upload|confirm_upload|dry_run|cleanup|integrity|testflight_notes|dsym_upload)\.py"
    r"( [A-Za-z0-9_./\"$=-]+)*")
ADMISSION_GATE = ('python3 -I -S -B tools/may_release/gate.py --action "$MAY_PLATFORM" --target "$MAY_TARGET" '
                  '--source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER" --dry-run "$MAY_DRY_RUN" '
                  '--sign-only "$MAY_SIGN_ONLY"')
CONTINUE_ON_ERROR = re.compile(r"(?m)^\s*(-\s+)?continue-on-error:")
VARS = {"MAY_ANDROID_KEY_ALIAS", "MAY_ANDROID_CERT_SHA256", "MAY_PLAY_ACCOUNT", "MAY_ASC_KEY_ID", "MAY_POSTHOG_HOST",
        "MAY_POSTHOG_IOS_HOST", "MAY_POSTHOG_IOS_PROJECT_ID"}
INPUTS = {"MAY_TARGET": "target", "MAY_SOURCE_SHA": "source_sha", "MAY_BUILD_NUMBER": "build_number"}


def job_text(workflow, job):
    jobs = workflow.partition("\njobs:\n")[2]
    match = re.search(r"(?ms)^  " + re.escape(job) + r":\n(.*?)(?=^  [\w-]+:\n|\Z)", jobs)
    return match.group(1) if match else ""


def job_steps(workflow, job):
    """(header, [(name, text)]) for one job of a workflow in this repository's layout."""
    text = job_text(workflow, job)
    header, _, body = text.partition("    steps:\n")
    steps = []
    for chunk in re.split(r"(?m)^      - ", body)[1:]:
        name = re.search(r"(?m)^(?:        )?name: (.+)$", chunk)
        steps.append((name.group(1).strip() if name else "", chunk))
    return header, steps


# GitHub App tokens in place of Samuel's fine-grained PATs (may-app #104; the coordinator's decisions, 23 Oct). The org's
# May CI app (may-app and may-design-system: contents read, pull requests write) is minted into a one-hour installation
# token by the pinned actions/create-github-app-token, and so is the May Renders app (may-renders: contents write), in
# device-tests' publish job alone (APPS: a mint's id names its app). Each mint:
#   - is a step of exactly MINT_STEP's form, narrowed by repositories: and permission-*: to what the PAT it replaces needs
#     (CI_MINTS: the calls each tool makes, allowlisted in the tool itself);
#   - comes right after the job's first checkout, before any other step, so the private key never reaches a runner that
#     has run pull request code (it is in the mint step's inputs alone: never a job env, a file or another step);
#   - runs only when its app's ID variable (MAY_CI_APP_ID, MAY_RENDERS_APP_ID) is set, and fails the job if it can't
#     mint (no continue-on-error). Until the app exists, the step is skipped and its consumers read the PAT:
#     `steps.<id>.outputs.token || secrets.<PAT>`.
#     A follow-up drops the `||` once the PATs are deleted.
# unminted() checks every mint of a workflow and hands its own checker the workflow as it was with the PATs alone, so
# every other pin stays exactly as it was.
CREATE_APP_TOKEN = "actions/create-github-app-token@bcd2ba49218906704ab6c1aa796996da409d3eb1"
CI_APP_ID, CI_APP_KEY = "MAY_CI_APP_ID", "MAY_CI_APP_PRIVATE_KEY"
RENDERS_APP_ID, RENDERS_APP_KEY = "MAY_RENDERS_APP_ID", "MAY_RENDERS_APP_PRIVATE_KEY"
# app: (its name in the step, its ID variable, its private-key secret)
APPS = {"ci": ("May CI", CI_APP_ID, CI_APP_KEY), "renders": ("May Renders", RENDERS_APP_ID, RENDERS_APP_KEY)}
# step id: (the PAT it replaces, the one repository it reaches, its permissions)
CI_MINTS = {
    "ci-read": ("MAY_APP_PR_READ_TOKEN", "may-app", (("pull-requests", "read"),)),
    "ci-comment": ("MAY_APP_PR_COMMENT_TOKEN", "may-app", (("pull-requests", "write"),)),
    "ci-ds-read": ("MAY_DS_PR_READ_TOKEN", "may-design-system", (("pull-requests", "read"),)),
    "ci-ds-comment": ("MAY_DS_PR_COMMENT_TOKEN", "may-design-system", (("pull-requests", "write"),)),
    # ds_tests.py status sets the may-ds-tests commit status on the tested design-system head (statuses).
    "ci-ds-status": ("MAY_DS_STATUS_TOKEN", "may-design-system", (("statuses", "write"),)),
    # review.py fetches the head over HTTPS (contents) and posts its review and STARTED marker (pull requests).
    "ci-review": ("MAY_APP_REVIEW_TOKEN", "may-app", (("contents", "read"), ("pull-requests", "write"))),
    # testflight_feedback.py lists may-app's testflight-feedback issues and files new ones (issues).
    "ci-issues": ("MAY_APP_ISSUES_TOKEN", "may-app", (("issues", "write"),)),
    # The same for a may-design-system pull request (may-ds-review.yml, review.py --target ds).
    "ci-ds-review": ("MAY_DS_REVIEW_TOKEN", "may-design-system", (("contents", "read"), ("pull-requests", "write"))),
    # publish.py device-release creates the run's may-renders release and uploads its assets (contents).
    "renders-release": ("MAY_RENDERS_RELEASE_TOKEN", "may-renders", (("contents", "write"),)),
}
# workflow: {job: its mints, in order}
WORKFLOW_MINTS = {
    # native runs the pull request's build code as the runner, so it mints nothing and the App key is never referenced
    # there: the read token is minted in pull, the comment token in post (reviews of #130 and #133).
    "native-compile-pr.yml": {"pull": ("ci-read",), "swift-checks": ("ci-read", "ci-comment"),
                              "core": ("ci-read", "ci-comment"), "post": ("ci-comment",)},
    "android-unit-pr.yml": {"unit": ("ci-read", "ci-comment")},
    "ios-archive-rehearsal.yml": {"rehearsal": ("ci-read",)},
    "android-ci-schedule.yml": {"pick": ("ci-read",)},
    "weekly-release.yml": {"pick": ("ci-read",)},
    "backend-unit-pr.yml": {"backend": ("ci-read", "ci-comment")},
    "web-tests-pr.yml": {"web": ("ci-read", "ci-comment")},
    "backend-ci-schedule.yml": {"pick": ("ci-read",)},
    "web-ci-schedule.yml": {"pick": ("ci-read",)},
    "ios-core-schedule.yml": {"pick": ("ci-read",)},
    "ios-core-pr.yml": {"core": ("ci-read", "ci-comment")},
    "ios-renders.yml": {"render": ("ci-read",), "publish": ("ci-comment",)},
    "android-renders.yml": {"render": ("ci-read",), "publish": ("ci-comment",)},
    # ds-swift-compile.yml splits like ds-tests-pr.yml: native runs the design system's code and mints nothing.
    "ds-swift-compile.yml": {"pull": ("ci-ds-read",), "post": ("ci-ds-comment",)},
    "may-app-review.yml": {"review": ("ci-review",)},
    "may-ds-review.yml": {"review": ("ci-ds-review",)},
    "device-tests.yml": {"publish": ("renders-release",)},
    "testflight-feedback.yml": {"feedback": ("ci-issues",)},
    # ds-tests-pr.yml splits like native-compile-pr.yml: swift and android run the design system's code and mint
    # nothing; the read token is minted in pull, the comment token in post.
    "ds-tests-pr.yml": {"pull": ("ci-ds-read",), "early": ("ci-ds-comment",), "post": ("ci-ds-comment", "ci-ds-status")},
    "ds-tests-schedule.yml": {"pick": ("ci-ds-read",)},
    "macos-app-pr.yml": {"pull": ("ci-read",), "post": ("ci-comment",)},
    "macos-test-build.yml": {"pull": ("ci-read",), "post": ("ci-comment",)},
}
FIRST_CHECKOUT = "      - uses: " + CHECKOUT + " # v4\n        with:\n          persist-credentials: false\n"
# review.py's schedule passes over heads whose STARTED marker is the token's own user's; an installation token has no
# user (GET /user), so the fetch step, where the schedule picks, is told the app's slug: the marker is the app bot's.
REVIEW_SLUG = "          MAY_REVIEW_APP_SLUG: ${{{{ steps.{}.outputs.app-slug }}}}\n"
# Each review mint: the fetch step's run line, which the slug sits right above.
REVIEW_FETCHES = {"ci-review": 'review.py fetch --pr-number "$MAY_PR_NUMBER"\n',
                  "ci-ds-review": 'review.py fetch --pr-number "$MAY_PR_NUMBER" --target ds\n'}
# Each post is told its comment app's slug, so only that bot's own comments are edited or count as this head's
# earlier post (review of may-releases #137): {(workflow, job): (the comment mint, the post step's run line it sits
# right above)}.
COMMENT_SLUG_POSTS = {
    ("native-compile-pr.yml", "post"): ("ci-comment", "compile_pr_errors.py post "),
    ("native-compile-pr.yml", "swift-checks"): ("ci-comment", "swift_checks.py post "),
    ("ios-core-pr.yml", "core"): ("ci-comment", "ios_core.py post "),
    ("native-compile-pr.yml", "core"): ("ci-comment", "ios_core.py post "),
    ("ios-renders.yml", "publish"): ("ci-comment", "publish.py comment "),
    ("android-renders.yml", "publish"): ("ci-comment", "publish.py android-comment "),
    ("ds-swift-compile.yml", "post"): ("ci-ds-comment", "ds_compile.py post "),
    # Coordinator, 23 Dec: a re-run's pass edits the failed comment of its head, so only this bot's own counts.
    ("android-unit-pr.yml", "unit"): ("ci-comment", "android_unit_post.py "),
    ("web-tests-pr.yml", "web"): ("ci-comment", "web_tests_post.py "),
    ("backend-unit-pr.yml", "backend"): ("ci-comment", "backend_unit_post.py "),
    # Coordinator, 3 Nov: a re-run at the same head edits that head's comment, so only this bot's own counts.
    ("ds-tests-pr.yml", "post"): ("ci-ds-comment", 'ds_tests.py post --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"\n'),
    # Coordinator, 22 Dec: the early job posts the suites with no Mac first; post edits that comment in place.
    ("ds-tests-pr.yml", "early"): ("ci-ds-comment",
                                   'ds_tests.py post --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR" --early\n'),
    ("macos-app-pr.yml", "post"): ("ci-comment", "macos_errors.py post --mode test "),
    ("macos-test-build.yml", "post"): ("ci-comment", "macos_errors.py post --mode archive "),
}


def comment_slug(step_id):
    return f"          MAY_CI_APP_SLUG: ${{{{ steps.{step_id}.outputs.app-slug }}}}\n"
APP_TOKEN_TRACES = ("create-github-app-token", CI_APP_ID, CI_APP_KEY, RENDERS_APP_ID, RENDERS_APP_KEY, "steps.ci-",
                    "steps.renders-", "MAY_REVIEW_APP_SLUG")


def mint_step(step_id):
    secret, repository, permissions = CI_MINTS[step_id]
    app, app_id, app_key = APPS[step_id.split("-", 1)[0]]
    return (f"      - name: Mint the {app} token for {secret}, before any pull request code\n"
            f"        id: {step_id}\n"
            f"        if: vars.{app_id} != ''\n"
            f"        uses: {CREATE_APP_TOKEN} # v3.2.0\n"
            "        with:\n"
            f"          app-id: ${{{{ vars.{app_id} }}}}\n"
            f"          private-key: ${{{{ secrets.{app_key} }}}}\n"
            "          owner: May-Assistant\n"
            f"          repositories: {repository}\n" +
            "".join(f"          permission-{name}: {level}\n" for name, level in permissions))


def job_span(workflow, job):
    """(start, end) of one job's text in the workflow, or None."""
    jobs_at = workflow.find("\njobs:\n")
    match = re.search(r"(?ms)^  " + re.escape(job) + r":\n.*?(?=^  [\w-]+:\n|\Z)", workflow[jobs_at:]) \
        if jobs_at >= 0 else None
    return (jobs_at + match.start(), jobs_at + match.end()) if match else None


def unminted(workflow_name, text):
    """(the workflow as it was with the PATs alone, problems): each expected mint, exactly MINT_STEP's form, right after
    its job's first checkout, taken out, and each consumer's `steps.<id>.outputs.token || secrets.<PAT>` read as the
    PAT. Any other trace of the app (its action, key, variable, outputs) is refused."""
    found, name = [], workflow_name + ": "
    for job, mints in WORKFLOW_MINTS.get(workflow_name, {}).items():
        span = job_span(text, job)
        if span is None:
            found.append(name + f"job {job} is missing, so its GitHub App token mint is too")
            continue
        body = text[span[0]:span[1]]
        expected = FIRST_CHECKOUT + "".join(mint_step(step_id) for step_id in mints)
        first = body.find("      - uses: ")
        if first < 0 or body[first:first + len(expected)] != expected:
            found.append(name + f"job {job}'s GitHub App token mints are not exactly the pinned, narrowed steps right "
                         "after its first checkout")
            continue
        body = body[:first] + FIRST_CHECKOUT + body[first + len(expected):]
        for step_id in mints:
            secret = CI_MINTS[step_id][0]
            either = f"${{{{ steps.{step_id}.outputs.token || secrets.{secret} }}}}"
            if f": {either}\n" not in body:
                found.append(name + f"job {job} mints {step_id} but never hands its token on in place of {secret}")
            body = body.replace(f": {either}\n", f": ${{{{ secrets.{secret} }}}}\n")
            if step_id in REVIEW_FETCHES:
                slug = REVIEW_SLUG.format(step_id)
                if body.count(slug) != 1 or slug + "        run: python3 -I -S -B tools/may_release/" + \
                        REVIEW_FETCHES[step_id] not in body:
                    found.append(name + "the fetch step is not told the May CI app's slug exactly once")
                body = body.replace(slug, "")
            if COMMENT_SLUG_POSTS.get((workflow_name, job), (None,))[0] == step_id:
                line, run = comment_slug(step_id), COMMENT_SLUG_POSTS[(workflow_name, job)][1]
                if body.count(line) != 1 or line + "        run: python3 -I -S -B tools/may_release/" + run not in body:
                    found.append(name + f"job {job}'s post is not told the May CI app's slug exactly once")
                body = body.replace(line, "")
        text = text[:span[0]] + body + text[span[1]:]
    if any(trace in text for trace in APP_TOKEN_TRACES):
        found.append(name + "a GitHub App token is minted or used other than by its pinned, narrowed step right after "
                     "checkout, or its key, variable or output reaches another step")
    return text, found


def with_app_tokens(workflow_name):
    """A workflow checker that first checks the workflow's GitHub App mints (unminted) and then checks it as it was."""
    def wrap(check):
        def checked(text):
            plain, found = unminted(workflow_name, text)
            return found + check(plain)
        checked.__doc__ = check.__doc__
        return checked
    return wrap


def step_condition(step):
    """The step's `if:` expression, or None. It may be on the step's dash line, like name:."""
    match = re.search(r"(?m)^(?:        )?if: (.+)$", step)
    return match.group(1).strip() if match else None


def step_condition_count(step):
    return len(re.findall(r"(?m)^(?:        )?if: ", step))


def code_lines(text):
    """text without YAML comments, so a guard named in a comment is not counted."""
    return "\n".join(re.sub(r"(^|\s)#.*$", "", line) for line in text.splitlines())


def stage_problems(store):
    """Where the inert guard must, and must not, be in this activation stage."""
    found = []
    for job, expected in STORE_JOB_IF.items():
        header = job_text(store, job).partition("    steps:\n")[0]
        if not header:
            found.append(f"store {job}: job is missing")
            continue
        conditions = [c.strip() for c in re.findall(r"(?m)^    if: (.+)$", header)]
        if len(conditions) > 1:
            found.append(f"store {job}: has more than one job-level if:")
        condition = conditions[0] if conditions else None
        if expected is not None and INERT in expected:
            if condition is None or INERT not in condition:
                found.append(f"store {job}: the job is not held inert ({STAGE})")
            elif condition != expected:
                found.append(f"store {job}: the inert job does not keep its exact platform condition")
        elif condition is not None and INERT in condition:
            found.append(f"store {job}: the job is held inert, but {STAGE} activates it "
                         "(stage mismatch: change STORE_JOB_IF in static_check.py on purpose)")
        elif condition != expected:
            found.append(f"store {job}: does not keep its platform condition" if expected else
                         f"store {job}: its job-level condition is not the one {STAGE} expects")
    held = sum(1 for c in STORE_JOB_IF.values() if c and INERT in c) + \
        sum(1 for c in UPLOAD_IF.values() if INERT in c)
    if code_lines(store).count(INERT) != held:
        found.append(f"store-release-draft.yml: the inert guard appears or is missing somewhere {STAGE} does not expect")
    return found


# Every code line of the store workflow is in this repository's plain block layout,
# so the line-based rules here read what GitHub's YAML parser reads: no quoted,
# spaced or explicit (`?`) keys, no anchors, aliases, tags or merge keys, no tabs,
# no multi-line quoted, plain or flow values (block scalars only after `key: |`).
# The store run's name: the app, platform and build number, plus "(dry run)" or "(sign only)", from its inputs alone.
STORE_RUN_NAME = ("run-name: ${{ inputs.target == 'playground' && 'May Playground' || 'May' }} · ${{ inputs.platform == 'ios' && 'iOS' || 'Android' }} · build ${{ inputs.build_number }} at ${{ inputs.source_sha }}${{ inputs.dry_run && ' (dry run)' || '' }}${{ inputs.sign_only && ' (sign only)' || '' }}")
LAYOUT_LINE = re.compile(r"( *)(- )?([A-Za-z][\w-]*):(?: (.*))?")
LAYOUT_VALUE = re.compile(r"""[^\s&*!{}?|>%@`'"\[\]#,][^#]*|'(?:[^']|'')*'|\[[^\[\]{}'"#]*\]|[|>]-?""")
ADMISSION_ENV = [("GH_TOKEN", "${{ github.token }}"), ("MAY_PLATFORM", "${{ inputs.platform }}"),
                 ("MAY_TARGET", "${{ inputs.target }}"), ("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"),
                 ("MAY_BUILD_NUMBER", "${{ inputs.build_number }}"), ("MAY_DRY_RUN", DRY_RUN_ENV),
                 ("MAY_SIGN_ONLY", SIGN_ONLY_ENV)]
ADMISSION_OUTPUTS = ("    outputs:\n      environment: ${{ steps.gate.outputs.environment }}\n"
                     "      build_environment: ${{ steps.gate.outputs.build_environment }}\n")


def layout_problems(store):
    found, block = [], None
    for number, line in enumerate(store.splitlines(), 1):
        indent = len(line) - len(line.lstrip(" "))
        if block is not None and (not line.strip() or indent > block):
            continue
        block = None
        if not line.strip() or line.strip().startswith("#"):
            continue
        match = LAYOUT_LINE.fullmatch(line)
        value = re.sub(r"(^|\s)#.*$", "", (match.group(4) or "") if match else "").strip()
        if "\t" in line or not match or (value and not LAYOUT_VALUE.fullmatch(value)):
            found.append(f"store-release-draft.yml:{number}: is not a plain one-line `key: value` in this repository's layout")
            continue
        if value[:1] in ("|", ">"):
            block = len(match.group(1)) + (2 if match.group(2) else 0)
    if re.findall(r"(?m)^([\w-]+):", store) != ["name", "run-name", "on", "permissions", "concurrency", "jobs"]:
        found.append("store-release-draft.yml: top-level keys are not exactly name, run-name, on, permissions, concurrency, jobs")
    if store.count("\nrun-name: ") != 1 or "\n" + STORE_RUN_NAME + "\n" not in store:
        found.append("store-release-draft.yml: run-name is not exactly the app, platform, build number, source SHA and mode "
                     "from its inputs")
    if re.findall(r"(?m)^  ([\w-]+):", store.partition("\non:\n")[2].partition("\npermissions:")[0]) != ["workflow_dispatch"]:
        found.append("store-release-draft.yml: is triggered by something other than workflow_dispatch")
    if re.findall(r"(?m)^  ([\w-]+):", store.partition("\njobs:\n")[2]) != list(STORE_JOB_IF):
        found.append(f"store-release-draft.yml: jobs are not exactly the ones {STAGE} pins")
    admission = job_text(store, "admission")
    if uses_in(admission) != [CHECKOUT] or env_entries(admission) != ADMISSION_ENV or \
            ADMISSION_OUTPUTS not in admission or admission.count("      - id: gate\n") != 1:
        found.append("store admission: its actions, env or outputs are not exactly the gate's")
    return found


def secrets_in(text):
    return set(re.findall(r"secrets\.([A-Z0-9_]+)", text))


def uses_in(text):
    return re.findall(r"(?m)^\s*(?:-\s+)?uses:\s*['\"]?([^\s'\"#]+)", text)


def run_commands(step):
    """Command lines of a step's run: (single line or block)."""
    match = re.search(r"(?ms)^        run: (\|\n(.*)|(.*?)$)", step)
    if not match:
        return []
    if match.group(3) is not None:
        return [match.group(3).strip()]
    return [line.strip() for line in match.group(2).splitlines() if line.strip()]


def env_entries(text):
    """(name, value) for every entry of every env: block in text."""
    found, env_indent = [], None
    for line in text.splitlines():
        indent = len(line) - len(line.lstrip(" "))
        if env_indent is not None and line.strip() and indent > env_indent:
            name, _, value = line.strip().partition(":")
            found.append((name, value.strip()))
            continue
        env_indent = indent if re.fullmatch(r"\s*(-\s+)?env:", line) else None
    return found


def release_env_allowed(name, value, secrets, job):
    if name == "MAY_UPLOAD_OUTCOME":
        return job in UPLOAD_IDS and value == "${{ steps." + UPLOAD_IDS[job] + ".outcome }}"
    if name == "MAY_PUBLISH_OUTCOME":
        return job == SIGN_ONLY_JOB and value == "${{ steps." + SIGNED_ID + ".outcome }}"
    if name == "MAY_SIGN_ONLY":
        return job == SIGN_ONLY_JOB and value == SIGN_ONLY_ENV
    if name in secrets:
        return value == "${{ secrets." + name + " }}"
    if name in VARS:
        return value == "${{ vars." + name + " }}"
    if name in INPUTS:
        return value == "${{ inputs." + INPUTS[name] + " }}"
    return (name, value) in {("PYTHONDONTWRITEBYTECODE", "'1'"), ("GH_TOKEN", "${{ github.token }}"),
                             ("MAY_DRY_RUN", DRY_RUN_ENV)}


def bare_secret_references(text):
    """Any use of the secrets context other than secrets.NAME (e.g. secrets[...],
    toJSON(secrets), `secrets: inherit`). Comments and name/description values are prose."""
    found = 0
    for line in text.splitlines():
        code = re.sub(r"(^|\s)#.*$", "", line)
        if re.match(r"\s*(-\s+)?(name|description):", code):
            continue
        found += len(re.findall(r"\bsecrets\b(?!\.[A-Za-z_][A-Za-z0-9_]*)", code))
    return found


def workflow_problems(root):
    found = []
    workflows = sorted((root / ".github/workflows").glob("*.y*ml"))
    if not workflows:
        found.append("No workflows found")
    for path in workflows:
        text = path.read_text()
        for ref in uses_in(text):
            if not PINNED_USES.fullmatch(ref):
                found.append(f"{path.name}: action reference is not pinned to a 40-hex commit SHA")
            if ref.startswith("actions/setup-java@"):
                found.append(f"{path.name}: setup-java does not verify its JDK; use toolchain.py")
        if bare_secret_references(text):
            found.append(f"{path.name}: secrets are referenced other than as secrets.NAME")
        if re.search(r"(?m)^\s*(-\s+)?env:[ \t]*[^\s#]", text):
            found.append(f"{path.name}: uses a flow-style env mapping")
        if re.search(r"(?m)^\s*deployments:", text):
            found.append(f"{path.name}: requests deployments permission")
        if "pull_request_target" in text:
            found.append(f"{path.name}: uses pull_request_target")
        # The runtime token a pull request's build code can read may write cache entries; with no cache consumer
        # anywhere, that reaches nothing (security review of #18, M1).
        # Any action named for a cache (actions/cache, irgaly/xcode-cache, Swatinem/rust-cache, sccache), and a cache
        # input in block or flow style (`cache: pip`, `with: {cache: pip}`) (re-review of #18, L5).
        if re.search(r"(?m)uses:\s*\S*cache\S*@|(?:^|[\s{,])cache(-dependency-path)?:", text):
            found.append(f"{path.name}: uses an Actions cache")
        if re.search(r"pip3? install|python3? -m pip", text):
            found.append(f"{path.name}: installs Python packages")
        for step in re.split(r"(?m)^      - ", text)[1:]:
            if re.search(r"uses: actions/checkout@", step) and "persist-credentials: false" not in step:
                found.append(f"{path.name}: a checkout persists its credentials")
        # This repository is public: its logs and step summaries are too. Claude Code's full output (every message
        # and tool result) or its report would put what it read there (may-app-review.yml's review of private code).
        if re.search(r"(?m)^\s*(show_full_output|display_report):\s*['\"]?[Tt]rue", text):
            found.append(f"{path.name}: prints Claude's full output or report into this public repository's log")
        if re.search(r"plugin_marketplaces:.*https?://", text):
            found.append(f"{path.name}: plugin marketplace is a moving URL, not a pinned checkout")
        for job in re.findall(r"(?m)^  ([\w-]+):\n", text.partition("\njobs:\n")[2]):
            header = job_text(text, job).partition("    steps:\n")[0]
            runs_on = re.search(r"(?m)^    runs-on: (.+)$", header)
            if "toolchain.py jdk" in job_text(text, job) and runs_on and "macos" in runs_on.group(1) and \
                    "inputs.platform == 'android' && 'ubuntu-24.04'" not in runs_on.group(1):
                found.append(f"{path.name}: job {job} installs the linux-only pinned JDK on macOS")
            if re.search(r"(?m)^    environment:", header) and not re.search(r"(?m)^    needs: (admission|\[admission(?:, [\w-]+)+\])$", header):
                found.append(f"{path.name}: protected job {job} does not wait for admission")
    return found


def store_problems(store):
    found = []
    found += stage_problems(store)
    found += layout_problems(store)
    if store.count("Recheck protected destination after Samuel's review") != 3 or \
            store.count("Recheck build environment after Samuel's review") != 2:
        found.append("store-release-draft.yml does not recheck after review")
    if "track: production" in store or "--track production" in store:
        found.append("store-release-draft.yml names the production track")
    if re.search(r"(?m)^(env|defaults):", store):
        found.append("store-release-draft.yml sets workflow-level env or defaults")
    if secrets_in(job_text(store, "admission")):
        found.append("store admission: holds a secret")
    # Admission is active: its gate chooses and checks the environments every later
    # job uses, so it runs exactly the gate, and no admission step may be skipped
    # or allowed to fail.
    _, admission_steps = job_steps(store, "admission")
    if [run_commands(text) for _, text in admission_steps if run_commands(text)] != [[ADMISSION_GATE]] or \
            any(step_condition(text) is not None for _, text in admission_steps) or \
            CONTINUE_ON_ERROR.search(job_text(store, "admission")):
        found.append("store admission: does not run exactly the gate, unconditionally")
    # The gate refuses dry_run: false for a held upload or an upload this stage does
    # not allow, so such a dispatch fails at admission instead of finishing green.
    if "          MAY_DRY_RUN: " + DRY_RUN_ENV + "\n" not in job_text(store, "admission"):
        found.append("store admission: does not pass the dispatch's dry_run to the gate")
    if not re.search(r"(?m)^" + DRY_RUN_INPUT, store.partition("\njobs:\n")[0]):
        found.append("store-release-draft.yml: dry_run is not a required boolean input defaulting to true")
    if not re.search(r"(?m)^" + SIGN_ONLY_INPUT, store.partition("\njobs:\n")[0]):
        found.append("store-release-draft.yml: sign_only is not a required boolean input defaulting to false")
    if "          MAY_SIGN_ONLY: " + SIGN_ONLY_ENV + "\n" not in job_text(store, "admission"):
        found.append("store admission: does not pass the dispatch's sign_only to the gate")
    for job, (order, expected, actions) in STORE_JOBS.items():
        header, steps = job_steps(store, job)
        release = job.endswith("-release") or job == SIGN_ONLY_JOB
        build = job.split("-")[0] + "-build"
        environment = "needs.admission.outputs.environment" if release else "needs.admission.outputs.build_environment"
        if not header:
            found.append(f"store {job}: job is missing")
            continue
        if "    environment: ${{ " + environment + " }}" not in header:
            found.append(f"store {job}: environment is not the one admission checked")
        if release and f"    needs: [admission, {build}]" not in header:
            found.append(f"store {job}: does not run after its own build job")
        if secrets_in(header):
            found.append(f"store {job}: job-level environment holds a secret")
        # Only the handoff download may fail without failing the job: a missing
        # artifact is reported by the decrypt step.
        if CONTINUE_ON_ERROR.search(header) or any(
                CONTINUE_ON_ERROR.search(text) and DOWNLOAD_ARTIFACT not in text for _, text in steps):
            found.append(f"store {job}: a step other than the handoff download may fail without failing the job")
        if any("${{" in text.partition("run:")[2] for _, text in steps):
            found.append(f"store {job}: a run script interpolates an expression into shell")
        names = [name for name, _ in steps]
        if [n for n in names if n in order] != order:
            found.append(f"store {job}: its steps are missing or out of order")
        if {name: secrets_in(text) for name, text in steps if secrets_in(text)} != expected:
            found.append(f"store {job}: a step holds secrets it does not need")
        if set(uses_in(job_text(store, job))) - actions:
            found.append(f"store {job}: uses an action it does not need")
        platform = job.split("-")[0]
        prepare = ('python3 -I -S -B tools/may_release/prepare.py --platform ' + platform +
                   ' --target "$MAY_TARGET" --source-sha "$MAY_SOURCE_SHA"')
        if not release and [run_commands(text) for name, text in steps if name == FETCH] != [[prepare]]:
            found.append(f"store {job}: does not prepare the design system for its own platform and target")
        if job in POSTHOG_BUILD_STEPS and [run_commands(text) for name, text in steps
                                           if name == POSTHOG_BUILD_STEPS[job][0]] != [[POSTHOG_BUILD_STEPS[job][1]]]:
            found.append(f"store {job}: the crash-report key's build step runs something other than the build")
        # Each PostHog host variable: only on its own platform's build step (never at job level, on another step or
        # in another job). Neither name contains the other.
        for host_job, (step, _, host) in POSTHOG_BUILD_STEPS.items():
            allowed_host = job == host_job and [n for n, t in steps if host in t] in ([], [step]) or \
                job == "ios-release" and host == "MAY_POSTHOG_IOS_HOST" and [n for n, t in steps if host in t] == [DSYM_SEND]
            if host in job_text(store, job) and not (allowed_host and host not in header):
                found.append(f"store {job}: reads the PostHog host outside the crash-report key's build step")
        # The dry run must still build, seal, open, sign and verify: only the
        # upload, the loud-failure check and the report are conditional (cleanup
        # always runs).
        for name, text in steps:
            condition = step_condition(text)
            if step_condition_count(text) > 1:
                found.append(f"store {job}: a step has more than one if:")
            if release and name == UPLOADS.get(job):
                # Together these require exactly UPLOAD_IF[job]: for a held upload
                # the guard first, then exactly the dry-run condition; for an
                # active one, exactly the dry-run condition with no guard.
                if INERT in UPLOAD_IF[job]:
                    if condition is None or not condition.startswith("${{ " + INERT + " && "):
                        found.append(f"store {job}: the upload is not held inert ({STAGE})")
                elif INERT in (condition or ""):
                    found.append(f"store {job}: the upload is held inert, but {STAGE} activates it "
                                 "(stage mismatch: change UPLOAD_IF in static_check.py on purpose)")
                if (condition or "").replace(INERT + " && ", "", 1) != DRY_RUN_UPLOAD_IF or \
                        ("          MAY_DRY_RUN: " + DRY_RUN_ENV + "\n") not in text:
                    found.append(f"store {job}: a dry run would run the store upload")
            elif release and name == CONFIRM:
                pass  # loud_failure_problems pins it exactly
            elif job == SIGN_ONLY_JOB and name in (SEAL_SIGNED, PUBLISH_SIGNED, CONFIRM_SIGNED):
                pass  # sign_only_problems pins them exactly
            elif job == "ios-release" and name == NOTES_SEND:
                if condition != NOTES_IF or run_commands(text) != [NOTES_SEND_COMMAND] or \
                        ("          MAY_DRY_RUN: " + DRY_RUN_ENV + "\n") not in text:
                    found.append(f"store {job}: the TestFlight notes are not set only after a successful upload")
            elif job == "ios-release" and name == DSYM_SEND:
                if condition != NOTES_IF or run_commands(text) != [DSYM_COMMAND] or set(env_entries(text)) != {
                        ("MAY_POSTHOG_IOS_SYMBOLS_KEY", "${{ secrets.MAY_POSTHOG_IOS_SYMBOLS_KEY }}"),
                        ("MAY_POSTHOG_IOS_PROJECT_ID", "${{ vars.MAY_POSTHOG_IOS_PROJECT_ID }}"),
                        ("MAY_POSTHOG_IOS_HOST", "${{ vars.MAY_POSTHOG_IOS_HOST }}")}:
                    found.append(f"store {job}: the dSYM upload is not exactly the symbols key's step after a "
                                 "successful upload")
            elif release and name == REPORT:
                if condition != REPORT_IF or not run_commands(text) or not run_commands(text)[0].startswith(
                        "python3 -I -S -B tools/may_release/dry_run.py --platform " + platform + " "):
                    found.append(f"store {job}: the dry run does not report what it would have uploaded")
            elif condition not in (None, "always()") or (condition == "always()" and "cleanup.py" not in text):
                found.append(f"store {job}: a step other than the upload or dry-run report is conditional")
        for name, text in steps:
            if UPLOAD_ARTIFACT in text and "path: ${{ runner.temp }}/may-handoff/handoff.age\n" not in text and \
                    not (job == SIGN_ONLY_JOB and text == PUBLISH_SIGNED_STEP):
                found.append(f"store {job}: uploads something other than the encrypted handoff "
                             "(or, for sign-only, exactly the sealed signed bundle)")
        for name, text in steps:
            if job == SIGN_ONLY_JOB and text == PUBLISH_SIGNED_STEP:
                continue  # pinned exactly, with its own run-attempt-bound name
            if ("upload-artifact@" in text or "download-artifact@" in text) and \
                    not re.search(r"(?m)^          name: may-handoff-(android|ios)-\$\{\{ github\.run_attempt \}\}$", text):
                found.append(f"store {job}: handoff artifact is not bound to this run attempt")
        # Every job, build and release alike: each secrets.X is bound as X, each vars.X as X (X in VARS),
        # and nothing else but the declared inputs and constants.
        if not release:
            all_secrets = set().union(*expected.values())
            if not all(release_env_allowed(n, v, all_secrets, job) for n, v in env_entries(job_text(store, job))):
                found.append(f"store {job}: sets an environment variable it does not declare")
        if release:
            if job in UPLOADS:
                found += loud_failure_problems(store, job, steps)
            found += sign_only_problems(store, job, steps)
            all_secrets = set().union(*expected.values())
            body = job_text(store, job)
            if re.search(r"(?m)^\s+(shell|defaults|working-directory):", body):
                found.append(f"store {job}: overrides the shell, defaults or working directory")
            if not all(release_env_allowed(n, v, all_secrets, job) for n, v in env_entries(body)):
                found.append(f"store {job}: sets an environment variable it does not declare")
            for name, text in steps:
                for command in run_commands(text):
                    if not RELEASE_COMMAND.fullmatch(command):
                        found.append(f"store {job}: runs a command that is not this repository's Python")
            for previous, current in zip(steps, steps[1:]):
                if secrets_in(current[1]) and run_commands(previous[1]) != ["python3 -I -S -B tools/may_release/integrity.py"]:
                    found.append(f"store {job}: a secret step is not preceded by the checkout integrity check")
                if secrets_in(current[1]) and step_condition(previous[1]) is not None:
                    found.append(f"store {job}: the integrity check before a secret step is conditional")
    return found


def loud_failure_problems(store, job, steps):
    """A dispatch with dry_run: false must never end green without uploading.

    Right after the upload step, exactly one CONFIRM step runs confirm_upload.py
    for this platform under exactly CONFIRM_IF (never the guard), reading only the
    upload step's outcome, and the upload step carries the id it reads.
    """
    platform, upload_id = job.split("-")[0], UPLOAD_IDS[job]
    names = [name for name, _ in steps]
    confirms = [text for name, text in steps if name == CONFIRM]
    command = ("python3 -I -S -B tools/may_release/confirm_upload.py --platform " + platform +
               ' --target "$MAY_TARGET" --source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER"')
    uploads = [text for name, text in steps if name == UPLOADS[job]]
    if len(confirms) != 1 or UPLOADS[job] not in names or names.index(CONFIRM) != names.index(UPLOADS[job]) + 1 or \
            step_condition(confirms[0]) != CONFIRM_IF or run_commands(confirms[0]) != [command] or \
            env_entries(confirms[0]) != [("MAY_UPLOAD_OUTCOME", "${{ steps." + upload_id + ".outcome }}")] or \
            len(uploads) != 1 or not re.search(r"(?m)^(?:        )?id: " + upload_id + "$", uploads[0]) or \
            len(re.findall(r"(?m)^\s*(?:-\s+)?id: " + upload_id + "$", job_text(store, job))) != 1:
        return [f"store {job}: a dispatch with dry_run: false could end green without uploading "
                "(the loud-failure check after the upload is missing or changed)"]
    return []


def sign_only_problems(store, job, steps):
    """Sign-only is SIGN_ONLY_JOB alone, which never references a Play secret or variable.

    In that job the three sign-only steps come right after signing, in order: the
    seal step runs sign_only.py with only MAY_SIGN_ONLY and MAY_DRY_RUN; the
    publish step is exactly PUBLISH_SIGNED_STEP (the may-signed folder, 3 days);
    the check runs confirm_upload.py --sign-only under exactly CONFIRM_SIGNED_IF,
    reading only the publish step's outcome; then only the cleanup. No other job
    has a sign-only step.
    """
    names = [name for name, _ in steps]
    texts = dict(steps)
    ours = [n for n in names if n in (SEAL_SIGNED, PUBLISH_SIGNED, CONFIRM_SIGNED)]
    ids = len(re.findall(r"(?m)^\s*(?:-\s+)?id: " + SIGNED_ID + "$", job_text(store, job)))
    if job != SIGN_ONLY_JOB:
        if ours or ids or any("sign_only" in code_lines(text) for _, text in steps):
            return [f"store {job}: has a sign-only step; sign-only runs only in {SIGN_ONLY_JOB}"]
        return []
    found = []
    if re.search(r"MAY_PLAY_|secrets\.MAY_PLAY", code_lines(job_text(store, job))):
        found.append(f"store {job}: references a Play secret or variable; its runner must never receive "
                     "MAY_PLAY_JSON")
    sign = "Sign and verify Android App Bundle"
    tail = ("python3 -I -S -B tools/may_release/{} --target \"$MAY_TARGET\" --source-sha \"$MAY_SOURCE_SHA\" "
            "--build-number \"$MAY_BUILD_NUMBER\"")
    if ours != [SEAL_SIGNED, PUBLISH_SIGNED, CONFIRM_SIGNED] or sign not in names or \
            names[names.index(sign) + 1:] != ours + ["Remove task-owned bundle, keys and logs"] or ids != 1 or \
            step_condition(texts[SEAL_SIGNED]) is not None or \
            run_commands(texts[SEAL_SIGNED]) != [tail.format("sign_only.py")] or \
            env_entries(texts[SEAL_SIGNED]) != [("MAY_SIGN_ONLY", SIGN_ONLY_ENV), ("MAY_DRY_RUN", DRY_RUN_ENV)] or \
            texts[PUBLISH_SIGNED] != PUBLISH_SIGNED_STEP or \
            step_condition(texts[CONFIRM_SIGNED]) != CONFIRM_SIGNED_IF or \
            run_commands(texts[CONFIRM_SIGNED]) != [tail.format("confirm_upload.py --platform android") + " --sign-only"] or \
            env_entries(texts[CONFIRM_SIGNED]) != [("MAY_PUBLISH_OUTCOME", "${{ steps." + SIGNED_ID + ".outcome }}")]:
        found.append(f"store {job}: the sign-only steps are missing or changed (seal, publish exactly the sealed "
                     "bundle for 3 days, then fail unless it was published)")
    return found


def assigned_literal(path, name):
    """The literal value of a module-level `name = ...` in path, or None."""
    value = None
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == [name]:
            try:
                value = ast.literal_eval(node.value)
            except ValueError:
                value = None
    return value


def held_uploads_problems(root, store):
    """gate.py's UPLOADS_HELD must name exactly the platforms whose upload step is held."""
    held = set()
    for job, name in UPLOADS.items():
        for step_name, text in job_steps(store, job)[1]:
            if step_name == name and INERT in (step_condition(text) or ""):
                held.add(job.split("-")[0])
    declared = assigned_literal(root / "tools/may_release/gate.py", "UPLOADS_HELD")
    if not isinstance(declared, set) or declared != held:
        return [f"gate.py: UPLOADS_HELD is not exactly the platforms whose upload is held ({STAGE}), so "
                "admission would admit dry_run: false for a held upload or refuse it for an active one"]
    return []


def upload_track_problems(root):
    """Only the Play internal track is reachable (stage 3: for May and May Playground)."""
    found = []
    tracks = assigned_literal(root / "tools/may_release/store.py", "PLAY_UPLOAD_TRACKS")
    if not isinstance(tracks, dict) or tracks != PLAY_UPLOAD_TRACKS or set(tracks.values()) - {"internal"}:
        found.append(f"store.py: PLAY_UPLOAD_TRACKS is not exactly {STAGE}'s "
                     "(May and May Playground to the Play internal track only)")
    uploader = (root / "tools/may_release/play_upload.py").read_text()
    if assigned_literal(root / "tools/may_release/play_upload.py", "TRACK") != "internal" or \
            uploader.count("/tracks/") != 1 or '/tracks/{TRACK}"' not in uploader:
        found.append("play_upload.py: writes a track other than the Play internal track (TRACK)")
    return found


# The native compile workflow is active for iOS alone (each build): May Playground, the internal target, so its
# design-system pin may differ from Android's (store.design_system_pins). These are the lines that make it so.
COMPILE_IOS_LINES = (
    "        options: [ios]\n",
    "    if: ${{ inputs.platform == 'ios' }}\n    runs-on: macos-15\n",
)
GATE_COMPILE = 'python3 -I -S -B tools/may_release/gate.py --action compile --source-sha "$MAY_SOURCE_SHA"'
PREPARE_IOS = 'python3 -I -S -B tools/may_release/prepare.py --platform ios --target playground --source-sha "$MAY_SOURCE_SHA"'
COMPILE_IOS = "python3 -I -S -B tools/may_release/compile.py --platform ios --target playground"
COMPILE_CLEANUP = ('rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
                   '"$RUNNER_TEMP/may-derived" "$RUNNER_TEMP/may-packages" "$RUNNER_TEMP/may-gradle"')
# Every command the compile workflow may run, each the number of times it does (security review of #16, F1/F2):
# no other step, so nothing prints the private log or runs anything else.
COMPILE_RUNS = [GATE_COMPILE, GATE_COMPILE, PREPARE_IOS, COMPILE_IOS, COMPILE_CLEANUP]
COMPILE_STEP_NAMES = ["Recheck protection after reviewer approval", "Fetch exact private app and pinned design system quietly",
                      "Compile without signing or store access", "Remove private source, logs and products"]
COMPILE_SECRETS = ("MAY_APP_READ_KEY", "MAY_DS_READ_KEY")
COMPILE_ENV = {("GH_TOKEN", "${{ github.token }}"), ("MAY_SOURCE_SHA", "${{ inputs.source_sha }}")} | \
    {(name, "${{ secrets." + name + " }}") for name in COMPILE_SECRETS}
JOB_PERMISSIONS = "    permissions:\n      contents: read\n      actions: read\n"


def compile_workflow_problems(text):
    """The native compile is exactly the active iOS-only May Playground compile: dispatch only, read-only, the two
    source-read keys in the fetch step alone, and nothing run but its four commands."""
    found = []
    if "may-compile-disabled-pending-review" in text or not all(text.count(line) == 1 for line in COMPILE_IOS_LINES) \
            or "toolchain.py jdk" in text or "--platform android" in text:
        found.append("native-compile-draft.yml is not the active iOS-only May Playground compile")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append("native-compile-draft.yml: top-level keys are not exactly name, on, permissions, concurrency, jobs")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\non:\n")[2].partition("\npermissions:")[0]) != ["workflow_dispatch"]:
        found.append("native-compile-draft.yml: is triggered by something other than workflow_dispatch")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "native")] != [1, 1] or \
            text.count("permissions:") != 3:
        found.append("native-compile-draft.yml: permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "native"]:
        found.append("native-compile-draft.yml: jobs are not exactly admission and native")
    # run: may also sit on a step's dash line (`- run: ...`), unnamed (security review of #16, R1).
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != COMPILE_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append("native-compile-draft.yml: runs something other than the gate, the fetch, the compile and the cleanup")
    # Every step, named or not, by the key it starts with: admission is the checkout then the gate; native is the
    # checkout then its four named steps, the last run always.
    steps = {job: job_steps(text, job)[1] for job in ("admission", "native")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [name for name, _ in steps["native"]]
    cleanup = steps["native"][-1][1] if steps["native"] else ""
    if leading != {"admission": ["uses", "id"], "native": ["uses", "name", "name", "name", "name"]} or \
            names != [""] + COMPILE_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            [uses_in(chunk) for _, chunk in steps["admission"] + steps["native"]].count([CHECKOUT]) != 2 or \
            uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append("native-compile-draft.yml: native's steps are not exactly the recheck, fetch, compile and an always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell):", text) or text.count("timeout-minutes:") != 1 or \
            "    timeout-minutes: 90\n" not in job_text(text, "native"):
        found.append("native-compile-draft.yml: sets a shell, defaults or a timeout other than native's 90 minutes")
    fetch = job_text(text, "native").partition("      - name: Fetch exact private app and pinned design system quietly\n")[2] \
        .partition("      - name: ")[0]
    if secrets_in(text) != set(COMPILE_SECRETS) or any(text.count("secrets." + n) != 1 for n in COMPILE_SECRETS) or \
            secrets_in(fetch) != set(COMPILE_SECRETS) or any(e not in COMPILE_ENV for e in env_entries(text)) or \
            re.search(r"(?m)^(    )?env:", text):
        found.append("native-compile-draft.yml: a secret or env entry other than the fetch step's two source-read keys")
    return found


# May's staging computer image (computer-image.yml, computer_image.py). It holds a key that can also manage the staging
# computers' app, in its own environment may-computer-image (always Samuel's review), so the workflow is pinned: dispatch only, read-only, the gate
# twice, then fetch, build and push, each with exactly its own env entries, and an always-run cleanup. The push step
# alone holds the registry key, no other workflow names it, and the build step holds no secret (it runs code from the
# internet). The registry repository is a dispatch input that the workflow never uses in an expression: an env entry
# is printed in this public log.
COMPUTER_IMAGE = "computer-image.yml"
COMPUTER_IMAGE_KEY = "MAY_FLY_COMPUTER_STAGING_TOKEN"
COMPUTER_IMAGE_TOOL = "python3 -I -S -B tools/may_release/computer_image.py "
COMPUTER_IMAGE_CLEANUP = 'rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-private"'
GATE_COMPUTER_IMAGE = ('python3 -I -S -B tools/may_release/gate.py --action computer-image --source-sha '
                       '"$MAY_SOURCE_SHA"')
COMPUTER_IMAGE_SHA = ("MAY_SOURCE_SHA", "${{ inputs.source_sha }}")
COMPUTER_IMAGE_GATE_ENV = [("GH_TOKEN", "${{ github.token }}"), COMPUTER_IMAGE_SHA]
# The image job's steps after its checkout: name, command, env entries.
COMPUTER_IMAGE_STEPS = [
    ("Recheck protection after reviewer approval", GATE_COMPUTER_IMAGE, COMPUTER_IMAGE_GATE_ENV),
    ("Fetch exact private app quietly", COMPUTER_IMAGE_TOOL + 'fetch --source-sha "$MAY_SOURCE_SHA"',
     [COMPUTER_IMAGE_SHA, ("MAY_APP_READ_KEY", "${{ secrets.MAY_APP_READ_KEY }}")]),
    ("Build the image with no credential", COMPUTER_IMAGE_TOOL + 'build --source-sha "$MAY_SOURCE_SHA"',
     [COMPUTER_IMAGE_SHA]),
    ("Push the built image with the registry key", COMPUTER_IMAGE_TOOL + "push",
     [(COMPUTER_IMAGE_KEY, "${{ secrets." + COMPUTER_IMAGE_KEY + " }}")]),
    ("Remove private source, logs and the registry login", COMPUTER_IMAGE_CLEANUP, []),
]
COMPUTER_IMAGE_PRINT_VALUES = {"tag", "digest"}
COMPUTER_IMAGE_EXIT_CLASSES = {"ImageError"}


def computer_image_workflow_problems(text):
    name, found = COMPUTER_IMAGE + ": ", []
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"] or \
            re.findall(r"(?m)^  ([\w-]+):", text.partition("\non:\n")[2].partition("\npermissions:")[0]) != ["workflow_dispatch"]:
        found.append(name + "is not exactly a manual dispatch with no workflow-level env or defaults")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "image")] != [1, 1] or \
            text.count("permissions:") != 3:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    image, steps = job_steps(text, "image")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "image"] or \
            re.findall(r"(?m)^    ([\w-]+):", image) != ["needs", "runs-on", "environment", "timeout-minutes", "permissions"] or \
            "    needs: admission\n    runs-on: ubuntu-24.04\n" \
            "    environment: ${{ needs.admission.outputs.environment }}\n    timeout-minutes: 45\n" not in image:
        found.append(name + "jobs are not exactly admission, then image in the environment admission chose")
    admission_header, admission = job_steps(text, "admission")
    if re.findall(r"(?m)^    ([\w-]+):", admission_header) != ["runs-on", "permissions", "outputs"] or len(admission) != 2 or \
            uses_in(admission[0][1]) != [CHECKOUT] or run_commands(admission[1][1]) != [GATE_COMPUTER_IMAGE] or \
            env_entries("      - " + admission[1][1]) != COMPUTER_IMAGE_GATE_ENV:
        found.append(name + "admission is not exactly the checkout and the gate")
    expected = [step[0] for step in COMPUTER_IMAGE_STEPS]
    if [step[0] for step in steps] != [""] + expected or uses_in(text) != [CHECKOUT, CHECKOUT] or \
            uses_in(steps[0][1]) != [CHECKOUT]:
        found.append(name + "steps are not exactly the recheck, fetch, build, push and cleanup")
    else:
        for (step, command, env), (_, chunk) in zip(COMPUTER_IMAGE_STEPS, steps[1:]):
            keys = ["env", "run"] if env else ["if", "run"]
            if run_commands(chunk) != [command] or env_entries(chunk) != env or \
                    re.findall(r"(?m)^        ([\w-]+):", chunk) != keys:
                found.append(name + "step is not exactly its command and env: " + step)
        if "\n        if: always()\n" not in steps[-1][1]:
            found.append(name + "the cleanup does not always run")
    if len(re.findall(r"(?m)^\s+(?:-\s+)?run:", text)) != len(COMPUTER_IMAGE_STEPS) + 1:
        found.append(name + "runs something other than its pinned commands")
    if "inputs.repository_name" in text or "github.event" in text or "toJSON" in text:
        found.append(name + "puts the registry repository in an expression, which this public log would print")
    return found


def computer_image_key_problems(root):
    """No workflow but computer-image.yml names the registry key, and it names it once."""
    found = []
    for path in sorted((root / ".github/workflows").glob("*.y*ml")):
        if path.read_text().count("secrets." + COMPUTER_IMAGE_KEY) != (path.name == COMPUTER_IMAGE):
            found.append(f"{path.name}: the computer image's registry key is held outside its push step")
    return found


def computer_image_print_problems(root):
    return quiet_tool_problems(root, "computer_image.py", COMPUTER_IMAGE_PRINT_VALUES, COMPUTER_IMAGE_EXIT_CLASSES)


# Compile of an open may-app pull request head (native-compile-pr.yml): the same iOS-only May Playground compile, in its
# own environment, admitted only for the current head of an open pull request against may-app main from may-app
# itself (gate.py --action compile-pr). The pull-request read token is in the two gate steps alone and the source-read
# keys in the fetch step alone, so the compile (which runs the pull request's own build code) is handed neither.
# Admission (no environment) checks inputs and the environment's policy; the pull request is read with --check-pull
# on the environment's runner, where MAY_APP_PR_READ_TOKEN lives (security review of #18, M2).
GATE_COMPILE_PR = ('python3 -I -S -B tools/may_release/gate.py --action compile-pr --source-sha "$MAY_SOURCE_SHA" '
                   '--pr-number "$MAY_PR_NUMBER"')
GATE_CHECK_PULL = GATE_COMPILE_PR + " --check-pull"
PREPARE_IOS_PR = ('python3 -I -S -B tools/may_release/prepare.py --platform ios --target playground --source-sha '
                  '"$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"')
# The compile records its outcome privately (--record-outcome); its job never holds the comment token, since it runs
# the pull request's own build code as the runner (independent review of may-releases #130). It seals its errors with
# no secret to the environment's own age key (MAY_RENDERS_RECIPIENT in may-native-compile-pr, a key pair of its own),
# hands over only that file, and fails when the compile failed. The post job, on a fresh Linux runner, mints the comment
# token, decrypts with the key in one step and posts in another (compile_pr_errors.py); nothing derived from may-app
# reaches this log (compile_pr_errors_print_problems).
COMPILE_IOS_PR_RUNNER = COMPILE_IOS + " --record-outcome"
# With the dispatch's sandbox input, its build runs as mac_sandbox.py's unprivileged user instead (--sandbox, #65;
# compile_sandbox_problems). The input is temporary (coordinator, 31 Oct): false, its default and what every automatic
# dispatch sends, builds as today; true builds sandboxed alone. Once a sandboxed run is green, the sandbox becomes the
# only path and COMPILE_IOS_PR_RUNNER, its step and the input go.
COMPILE_IOS_PR = COMPILE_IOS_PR_RUNNER + " --sandbox"
COMPILE_PR_SANDBOX_INPUT = ("      sandbox:\n"
                            "        description: Temporary (#161) - build as the unprivileged macOS user; the default, "
                            "false, builds as today\n"
                            "        required: false\n        type: boolean\n        default: false\n")
# The Xcode configuration (coordinator, 6 Nov: may-app #1797 is all #if DEBUG, which a Release build never compiles):
# Release unless dispatched Debug, on the two compile steps and the post alone (compile.configuration; a Debug result
# is posted under its own marker, never in place of Release's).
# The macOS label for the native job (coordinator, 23 Dec: GitHub's macos-15 arm64 pool had no capacity for 40 minutes):
# a choice of exactly macos-15, the default, or macos-26, so nothing but those two standard labels can be dispatched.
# The compile's exact-Xcode check (compile.py: /Applications/Xcode_26.3.app) is the same on either.
MAC_RUNNER_INPUT = ("      runner:\n        description: [^\n]+\n        required: false\n        type: choice\n"
                    "        options:\n          - macos-15\n          - macos-26\n        default: macos-15\n")
MAC_RUNNER = "    runs-on: ${{ inputs.runner }}\n"
COMPILE_PR_CONFIG = ("MAY_IOS_CONFIGURATION", "${{ inputs.configuration }}")
COMPILE_PR_CONFIG_INPUT = ("      configuration:\n        description: [^\n]+\n        required: false\n"
                           "        type: choice\n        options:\n          - Release\n          - Debug\n"
                           "        default: Release")
AGE_INSTALL = "python3 -I -S -B tools/may_release/toolchain.py age"
COMPILE_PR_TOOL = "python3 -I -S -B tools/may_release/compile_pr_errors.py "
SEAL_PR = COMPILE_PR_TOOL + 'seal --source-sha "$MAY_SOURCE_SHA"'
VERDICT_PR = COMPILE_PR_TOOL + "verdict"
OPEN_PR = COMPILE_PR_TOOL + 'open --source-sha "$MAY_SOURCE_SHA"'
POST_PR = COMPILE_PR_TOOL + 'post --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"'
COMPILE_PR_CLEANUP = COMPILE_CLEANUP + ' "$RUNNER_TEMP/may-compile-sealed"'
POST_CLEANUP = 'rm -rf -- "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-compile-download"'
COMPILE_RECORD_UPLOAD = (
    "name: Hand over only the sealed record\n"
    "        uses: " + UPLOAD_ARTIFACT + " # v4\n"
    "        with:\n"
    "          name: may-compile-record-${{ github.run_attempt }}\n"
    "          path: ${{ runner.temp }}/may-compile-sealed/compile.age\n"
    "          if-no-files-found: ignore\n"
    "          retention-days: 1\n")
COMPILE_RECORD_DOWNLOAD = (
    "uses: " + DOWNLOAD_ARTIFACT + " # v4\n"
    "        # Nothing to download (no key pair yet, or native stopped before its seal) is reported by the next step.\n"
    "        continue-on-error: true\n"
    "        with:\n"
    "          name: may-compile-record-${{ github.run_attempt }}\n"
    "          path: ${{ runner.temp }}/may-compile-download\n")
COMPILE_PR_RECIPIENT = ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}")
COMPILE_PR_DECRYPT = "MAY_RENDERS_DECRYPT_KEY"
# may-app's Linux Swift checks (swift_checks.py) run first, in their own job: the same recheck and fetch with the same
# secrets bound to the same steps, the checks with none, the post with the comment token alone. native needs it.
SWIFT_RUN = 'python3 -I -S -B tools/may_release/swift_checks.py run --source-sha "$MAY_SOURCE_SHA"'
SWIFT_POST = ('python3 -I -S -B tools/may_release/swift_checks.py post --source-sha "$MAY_SOURCE_SHA" '
              '--pr-number "$MAY_PR_NUMBER"')
SWIFT_CLEANUP = 'rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private"'
COMPILE_PR_RUNS = [GATE_COMPILE_PR, GATE_CHECK_PULL,
                   AGE_INSTALL, PREPARE_IOS_PR, COMPILE_IOS_PR_RUNNER, COMPILE_IOS_PR, SEAL_PR, VERDICT_PR, COMPILE_PR_CLEANUP,
                   GATE_CHECK_PULL, PREPARE_IOS_PR, SWIFT_RUN, SWIFT_POST, SWIFT_CLEANUP,
                   AGE_INSTALL, OPEN_PR, POST_PR, POST_CLEANUP]
PULL_STEP_NAMES = ["Check the pull request head and environment before fetching"]
COMPILE_PR_STEP_NAMES = ["Install pinned age, before any pull request code",
                         "Fetch the pull request head and pinned design system quietly",
                         "Compile without signing, store access or any credential",
                         "Compile as the unprivileged sandbox user, without signing, store access or any credential",
                         "Seal the errors for the post job, with no secret",
                         "Hand over only the sealed record",
                         "Fail if the compile failed",
                         "Remove private source, logs and products"]
POST_STEP_NAMES = ["Install pinned age", "", "Decrypt and check the compile record",
                   "Post the errors on the may-app pull request, never in this log", "Remove the decrypted record"]
COMPILE_PR_CONDITIONS = ["if: ${{ !inputs.sandbox }}", "if: ${{ inputs.sandbox }}", "if: always()", "if: always()",
                         "if: ${{ !cancelled() && needs.admission.result == 'success' && !inputs.sandbox }}",
                         "if: always()"]
SWIFT_STEP_NAMES = ["Check the pull request head and environment before fetching",
                    "Fetch the pull request head and pinned design system quietly",
                    "Run the Swift checks without any credential, printing only pass or fail and a count",
                    "Post the failing Swift checks on the may-app pull request, never in this log",
                    "Remove private source and logs"]
PR_READ_SECRET, PR_COMMENT_SECRET = "MAY_APP_PR_READ_TOKEN", "MAY_APP_PR_COMMENT_TOKEN"
# The native job's result, on the post alone: what it posts when no sealed record reached it (compile_pr_errors.py).
COMPILE_PR_RESULT = ("MAY_NATIVE_RESULT", "${{ needs.native.result }}")
COMPILE_PR_ENV = {("GH_TOKEN", "${{ github.token }}"), ("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"),
                  ("MAY_PR_NUMBER", "${{ inputs.pr_number }}"), COMPILE_PR_RECIPIENT, COMPILE_PR_RESULT,
                  COMPILE_PR_CONFIG} | \
    {(name, "${{ secrets." + name + " }}")
     for name in COMPILE_SECRETS + (PR_READ_SECRET, PR_COMMENT_SECRET, COMPILE_PR_DECRYPT)}


@with_app_tokens("native-compile-pr.yml")
def compile_pr_workflow_problems(text):
    """compile_pr_shape_problems, after the core job: ios-core-pr.yml's own core job exactly (coordinator, 30 Oct:
    #1493 merged with a failing MayCore test the compile alone could not see), so every compile dispatch runs MayCore's
    swift test too, held to everything ios_core_workflow_problems holds that job to, and then taken out."""
    name = "native-compile-pr.yml"
    span, found = job_span(text, "core"), []
    own = unminted("ios-core-pr.yml", (ROOT / ".github/workflows/ios-core-pr.yml").read_text())[0]
    if span is None or job_span(own, "core") is None or \
            text[span[0]:span[1]].strip("\n") != own[slice(*job_span(own, "core"))].strip("\n"):
        found.append(name + ": its core job is not exactly ios-core-pr.yml's core job")
    else:
        text = text[:span[0]] + "\n" + text[span[1]:].lstrip("\n")
    return found + compile_pr_shape_problems(text)


def compile_pr_shape_problems(text):
    """The pull-request compile is exactly: dispatch with a pull request number and its head, read-only, admission, then
    pull and swift-checks, then native, then post, each but admission in the environment admission chose; the PR
    token in each recheck alone (pull's and swift-checks', never native's: native references no App key or token), the
    source-read keys in each fetch alone, nothing on the checks, the compile, its seal or its verdict, the one sealed
    upload, the decrypt key in the post job's open alone and the comment token in each post alone; and nothing run but
    its seventeen commands."""
    name = "native-compile-pr.yml"
    found = []
    if "toolchain.py jdk" in text or "--platform android" in text or text.count("upload-artifact") != 1 or \
            text.count("download-artifact") != 1 or "GITHUB_STEP_SUMMARY" in text or "GITHUB_OUTPUT" in text or \
            MAC_RUNNER not in job_text(text, "native") or text.count("inputs.runner") != 1 or \
            "    runs-on: ubuntu-24.04\n" not in job_text(text, "admission") or \
            "    runs-on: ubuntu-24.04\n" not in job_text(text, "swift-checks") or \
            "    runs-on: ubuntu-24.04\n" not in job_text(text, "post") or \
            COMPILE_RECORD_UPLOAD not in job_text(text, "native") or COMPILE_RECORD_DOWNLOAD not in job_text(text, "post"):
        found.append(name + ": is not the iOS-only May Playground compile with its one sealed record as the only artifact")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + ": top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha", "sandbox", "runner",
                                                              "configuration"] or \
            ("\n" + COMPILE_PR_SANDBOX_INPUT) not in trigger or not re.search("\n" + MAC_RUNNER_INPUT, trigger) or \
            not re.search("\n" + COMPILE_PR_CONFIG_INPUT + r"\Z", trigger) or text.count("inputs.configuration") != 3:
        found.append(name + ": is not dispatched with exactly pr_number, source_sha and the sandbox input, false by "
                     "default")
    if "\nconcurrency:\n  group: may-native-compile-pr-${{ inputs.pr_number }}\n  cancel-in-progress: false\n" not in text or \
            text.count("group:") != 1:
        found.append(name + ": does not run one at a time per pull request in its own concurrency group")
    jobs = ("admission", "pull", "native", "swift-checks", "post")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in jobs] != [1, 1, 1, 1, 1] or \
            text.count("permissions:") != 6:
        found.append(name + ": permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != list(jobs):
        found.append(name + ": jobs are not exactly admission, pull, native, swift-checks and post")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != COMPILE_PR_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + ": runs something other than the gate, age, the fetch, the compile, the seal, the verdict, "
                     "the open, the post and the cleanups")
    steps = {job: job_steps(text, job)[1] for job in jobs}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = {job: [step for step, _ in steps[job]] for job in ("pull", "native", "swift-checks", "post")}
    cleanups = [steps[job][-1][1] if steps[job] else "" for job in ("native", "swift-checks", "post")]
    if leading != {"admission": ["uses", "id"], "pull": ["uses", "name"],
                   "native": ["uses"] + ["name"] * len(COMPILE_PR_STEP_NAMES),
                   "swift-checks": ["uses"] + ["name"] * len(SWIFT_STEP_NAMES),
                   "post": ["uses", "name", "uses", "name", "name", "name"]} or \
            names != {"pull": [""] + PULL_STEP_NAMES, "native": [""] + COMPILE_PR_STEP_NAMES,
                      "swift-checks": [""] + SWIFT_STEP_NAMES, "post": [""] + POST_STEP_NAMES} or \
            any("\n        if: always()\n" not in cleanup for cleanup in cleanups) or \
            uses_in(text) != [CHECKOUT, CHECKOUT, CHECKOUT, UPLOAD_ARTIFACT, CHECKOUT, CHECKOUT, DOWNLOAD_ARTIFACT]:
        found.append(name + ": the jobs' steps are not exactly the recheck, fetch, compile, seal, upload, verdict, open, "
                     "post and an always-run cleanup each")
    if re.findall(r"(?m)^\s+(if: .+)$", text) != COMPILE_PR_CONDITIONS or \
            re.search(r"(?m)^\s*(defaults|shell):", text) or text.count("continue-on-error:") != 1 or \
            text.count("timeout-minutes:") != 4 or "    timeout-minutes: 10\n" not in job_text(text, "pull") or \
            "    timeout-minutes: 55\n" not in job_text(text, "native") or \
            "    timeout-minutes: 20\n" not in job_text(text, "swift-checks") or \
            "    timeout-minutes: 10\n" not in job_text(text, "post"):
        found.append(name + ": sets a shell, defaults, a condition or a timeout other than its own")
    native, swift, poster = job_text(text, "native"), job_text(text, "swift-checks"), job_text(text, "post")
    puller = job_text(text, "pull")
    if any("    environment: ${{ needs.admission.outputs.environment }}\n" not in job
           for job in (puller, native, swift, poster)) or "    needs: admission\n" not in puller or \
            "    needs: [admission, pull, swift-checks]\n" not in native or "    needs: admission\n" not in swift or \
            "    needs: [admission, native]\n" not in poster or \
            re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + ": native's environment is not the one admission chose, after admission")
    by_name, swift_by_name, post_by_name = dict(steps["native"]), dict(steps["swift-checks"]), dict(steps["post"])
    _, fetch, runner_build, sandbox_build, seal, upload, verdict, clean = (by_name.get(n, "")
                                                                          for n in COMPILE_PR_STEP_NAMES)
    build = runner_build + sandbox_build
    recheck = dict(steps["pull"]).get(PULL_STEP_NAMES[0], "")
    swift_recheck, swift_fetch, checks, swift_post, swift_clean = (swift_by_name.get(n, "") for n in SWIFT_STEP_NAMES)
    opener, post, post_clean = (post_by_name.get(n, "") for n in POST_STEP_NAMES[2:])
    later = upload + verdict + clean + swift_clean + post_clean
    # In each job each secret is bound exactly once: the PR token in the pull request check, so never in admission too
    # (review of #18, M2); the comment token in a post alone, never in the job that compiles (review of #130); the
    # decrypt key in the post job's open alone.
    if secrets_in(text) != set(COMPILE_SECRETS) | {PR_READ_SECRET, PR_COMMENT_SECRET, COMPILE_PR_DECRYPT} or \
            any(text.count("secrets." + n) != 2 or native.count("secrets." + n) != 1 for n in COMPILE_SECRETS) or \
            text.count("secrets." + PR_READ_SECRET) != 2 or "secrets." + PR_READ_SECRET in native or \
            "secrets." in native.replace("secrets.MAY_APP_READ_KEY", "").replace("secrets.MAY_DS_READ_KEY", "") or \
            text.count("secrets." + PR_COMMENT_SECRET) != 2 or "secrets." + PR_COMMENT_SECRET in native or \
            text.count("secrets." + COMPILE_PR_DECRYPT) != 1 or \
            any(secrets_in(f) != set(COMPILE_SECRETS) for f in (fetch, swift_fetch)) or \
            any(secrets_in(p) != {PR_COMMENT_SECRET} or "GH_TOKEN" in p for p in (post, swift_post)) or \
            any(secrets_in(r) != {PR_READ_SECRET} for r in (recheck, swift_recheck)) or secrets_in(later) or \
            "env:" in later or secrets_in(build) or \
            any(env_entries(b) != [COMPILE_PR_CONFIG] for b in (runner_build, sandbox_build)) or \
            secrets_in(checks) or secrets_in(seal) or \
            set(env_entries(checks)) != {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}")} or \
            set(env_entries(seal)) != {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), COMPILE_PR_RECIPIENT} or \
            secrets_in(opener) != {COMPILE_PR_DECRYPT} or \
            set(env_entries(opener)) != {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), COMPILE_PR_RECIPIENT,
                                         (COMPILE_PR_DECRYPT, "${{ secrets." + COMPILE_PR_DECRYPT + " }}")} or \
            text.count("vars.MAY_RENDERS_RECIPIENT") != 2 or text.count("needs.native.result") != 1 or \
            set(env_entries(post)) != {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"),
                                       ("MAY_PR_NUMBER", "${{ inputs.pr_number }}"), COMPILE_PR_RESULT, COMPILE_PR_CONFIG,
                                       (PR_COMMENT_SECRET, "${{ secrets." + PR_COMMENT_SECRET + " }}")} or \
            any(e not in COMPILE_PR_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + ": a secret or env entry other than the pull request check's PR token, the fetch step's two "
                     "source-read keys, the seal's public key, the open's decrypt key and the post's comment token and "
                     "native's result")
    if "GITHUB_ENV" in text or "GITHUB_PATH" in text or "${{ inputs." in "\n".join(runs):
        found.append(name + ": carries values to later steps or interpolates inputs into shell")
    return found


# Rehearsal of may-app's tools/release/ios.sh archive-unsigned at an open may-app pull request head
# (ios-archive-rehearsal.yml, ios_rehearsal.py). The same admission, pull request check, fetch and environment as
# native-compile-pr.yml (gate.py --action compile-pr, may-native-compile-pr), so it holds nothing that compile does not:
# the PR read token in the check alone, the two source-read keys in the fetch alone, and no secret on any later step
# (they run, or run after, the pull request's own build code). It is pinned whole: dispatch with exactly pr_number,
# source_sha, target and build_number, read-only, nothing run but its seven commands, and one upload, exactly the
# fixed-shape summary file (never the archive, a folder or a glob), with no step summary or carried value. ios_rehearsal.py
# prints only fixed lines and ios.sh's integer exit status (ios_rehearsal_print_problems).
REHEARSAL = "ios-archive-rehearsal.yml"
REHEARSAL_ARGS = ('--target "$MAY_TARGET" --source-sha "$MAY_SOURCE_SHA" --build-number "$MAY_BUILD_NUMBER" '
                  '--pr-number "$MAY_PR_NUMBER"')
PREPARE_IOS_REHEARSAL = ('python3 -I -S -B tools/may_release/prepare.py --platform ios --target "$MAY_TARGET" '
                         '--source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"')
REHEARSAL_ARCHIVE = "python3 -I -S -B tools/may_release/ios_rehearsal.py archive " + REHEARSAL_ARGS
REHEARSAL_RECORD = "python3 -I -S -B tools/may_release/ios_rehearsal.py record " + REHEARSAL_ARGS
REHEARSAL_VERDICT = "python3 -I -S -B tools/may_release/ios_rehearsal.py verdict " + REHEARSAL_ARGS
REHEARSAL_CLEANUP = ('rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
                     '"$RUNNER_TEMP/may-release" "$RUNNER_TEMP/may-rehearsal" "$RUNNER_TEMP"/may-ios-build.*')
REHEARSAL_RUNS = [GATE_COMPILE_PR, GATE_CHECK_PULL, PREPARE_IOS_REHEARSAL, REHEARSAL_ARCHIVE, REHEARSAL_RECORD,
                  REHEARSAL_VERDICT, REHEARSAL_CLEANUP]
REHEARSAL_PUBLISH = "Publish only the rehearsal summary, never the archive"
REHEARSAL_STEP_NAMES = ["Check the pull request head and environment before fetching",
                        "Fetch the pull request head and pinned design system quietly",
                        "Archive with ios.sh, unsigned, without any credential",
                        "Check the rehearsal summary before publishing it",
                        REHEARSAL_PUBLISH,
                        "Fail unless ios.sh archived and every check passed",
                        "Remove private source, logs, the archive and the summary"]
# The publish step, exactly: the one summary file, bound to the run attempt, kept 7 days.
REHEARSAL_PUBLISH_STEP = (
    "name: " + REHEARSAL_PUBLISH + "\n"
    "        uses: " + UPLOAD_ARTIFACT + " # v4\n"
    "        with:\n"
    "          name: may-ios-archive-rehearsal-${{ github.run_attempt }}\n"
    "          path: ${{ runner.temp }}/may-rehearsal/ios-archive-rehearsal.json\n"
    "          if-no-files-found: error\n"
    "          retention-days: 7\n")
REHEARSAL_INPUTS = {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), ("MAY_PR_NUMBER", "${{ inputs.pr_number }}"),
                    ("MAY_TARGET", "${{ inputs.target }}"), ("MAY_BUILD_NUMBER", "${{ inputs.build_number }}")}
REHEARSAL_ENV = REHEARSAL_INPUTS | {("GH_TOKEN", "${{ github.token }}")} | \
    {(name, "${{ secrets." + name + " }}") for name in COMPILE_SECRETS + (PR_READ_SECRET,)}


@with_app_tokens("ios-archive-rehearsal.yml")
def ios_rehearsal_workflow_problems(text):
    name = REHEARSAL + ": "
    found = []
    if "toolchain.py" in text or "--platform android" in text or "GITHUB_STEP_SUMMARY" in text or \
            "GITHUB_OUTPUT" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text or \
            "    runs-on: macos-15\n" not in job_text(text, "rehearsal") or \
            "    runs-on: ubuntu-24.04\n" not in job_text(text, "admission"):
        found.append(name + "is not the macOS iOS rehearsal with no step summary or carried value")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha", "target", "build_number"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string", "choice", "string"] or \
            "        options: [playground, production]\n" not in trigger:
        found.append(name + "is not dispatched with exactly pr_number, source_sha, target and build_number")
    if "\nconcurrency:\n  group: may-ios-archive-rehearsal\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "rehearsal")] != [1, 1] or \
            text.count("permissions:") != 3:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "rehearsal"]:
        found.append(name + "jobs are not exactly admission and rehearsal")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != REHEARSAL_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the check, the fetch, the archive, the summary check, "
                     "the verdict and the cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "rehearsal")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["rehearsal"]]
    cleanup = steps["rehearsal"][-1][1] if steps["rehearsal"] else ""
    if leading != {"admission": ["uses", "id"], "rehearsal": ["uses"] + ["name"] * len(REHEARSAL_STEP_NAMES)} or \
            names != [""] + REHEARSAL_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            uses_in(text) != [CHECKOUT, CHECKOUT, UPLOAD_ARTIFACT]:
        found.append(name + "rehearsal's steps are not exactly the check, fetch, archive, summary check, publish, "
                     "verdict and an always-run cleanup")
    by_name = dict(steps["rehearsal"])
    check, fetch, build, record, publish, verdict, clean = (by_name.get(n, "") for n in REHEARSAL_STEP_NAMES)
    # One upload, exactly the summary file: never the archive, the private folder, a folder or a glob.
    if text.count("upload-artifact") != 1 or publish != REHEARSAL_PUBLISH_STEP:
        found.append(name + "publishes something other than exactly the rehearsal summary file")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "", 1)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 90\n" not in job_text(text, "rehearsal"):
        found.append(name + "sets a shell, defaults, a condition or a timeout other than rehearsal's 90 minutes")
    job = job_text(text, "rehearsal")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or \
            "    needs: admission\n" not in job or re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "rehearsal's environment is not the one admission chose, after admission")
    # Each secret bound exactly once: the PR token in the pull request check, the read keys in the fetch. The archive
    # (the pull request's own build code), and every step after it, has no secret and no GH_TOKEN; the cleanup no env.
    later = build + record + verdict
    if secrets_in(text) != set(COMPILE_SECRETS) | {PR_READ_SECRET} or \
            any(text.count("secrets." + n) != 1 for n in COMPILE_SECRETS + (PR_READ_SECRET,)) or \
            secrets_in(fetch) != set(COMPILE_SECRETS) or secrets_in(check) != {PR_READ_SECRET} or \
            secrets_in(later + publish + clean) or "GH_TOKEN" in fetch + later or "env:" in clean + publish or \
            any(e not in REHEARSAL_INPUTS for e in env_entries(later)) or \
            any(e not in REHEARSAL_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys "
                     "and the dispatch's inputs")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    return found


REHEARSAL_TOOL = "ios_rehearsal.py"
REHEARSAL_PRINT_VALUES = {"int(status)"}
REHEARSAL_EXIT_CLASSES = {"RehearsalError", "StoreError"}


def ios_rehearsal_print_problems(root):
    return quiet_tool_problems(root, REHEARSAL_TOOL, REHEARSAL_PRINT_VALUES, REHEARSAL_EXIT_CLASSES)


# May Playground's iOS renders (ios-renders.yml, renders.py, publish.py). The render job runs may-app's build and
# snapshot tests, so it holds the PR read token in the pull request check alone and the two source-read keys in the
# fetch alone, and every later step holds no secret and no GitHub token; it hands over one age-encrypted file, kept a
# day. The publish job, a fresh Linux runner that runs no may-app code, binds the decrypt key, the may-renders write key
# and the comment token each in one step. Pinned whole: dispatch with exactly source_sha, pr_number and ds_sha,
# read-only, its own concurrency group, nothing run but its commands, the one encrypted upload, and only the
# conditions named here. renders.py and publish.py print only fixed lines, counts and the dispatch's own inputs.
RENDERS = "ios-renders.yml"
RENDERS_PR = '${MAY_PR_NUMBER:+--pr-number "$MAY_PR_NUMBER"}'
RENDERS_DS = '${MAY_DS_SHA:+--ds-sha "$MAY_DS_SHA"}'
RENDERS_TOOL = 'python3 -I -S -B tools/may_release/renders.py {} --source-sha "$MAY_SOURCE_SHA"'
PUBLISH_TOOL = 'python3 -I -S -B tools/may_release/publish.py {} --source-sha "$MAY_SOURCE_SHA"'
RENDERS_RUNS = [
    'python3 -I -S -B tools/may_release/gate.py --action renders --source-sha "$MAY_SOURCE_SHA" ' + RENDERS_PR + " " +
    RENDERS_DS,
    'python3 -I -S -B tools/may_release/gate.py --action renders --source-sha "$MAY_SOURCE_SHA" --pr-number '
    '"$MAY_PR_NUMBER" ' + RENDERS_DS + " --check-pull",
    "python3 -I -S -B tools/may_release/toolchain.py age",
    'python3 -I -S -B tools/may_release/prepare.py --platform ios --target playground --source-sha "$MAY_SOURCE_SHA" ' +
    RENDERS_PR + " " + RENDERS_DS,
    RENDERS_TOOL.format("run"), RENDERS_TOOL.format("check"), RENDERS_TOOL.format("sheet") + " " + RENDERS_DS,
    RENDERS_TOOL.format("seal"), RENDERS_TOOL.format("verdict"),
    'rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
    '"$RUNNER_TEMP/may-derived" "$RUNNER_TEMP/may-packages" "$RUNNER_TEMP/may-renders-snapshots" '
    '"$RUNNER_TEMP/may-renders-out" "$RUNNER_TEMP/may-renders-sealed"',
    "python3 -I -S -B tools/may_release/toolchain.py age",
    PUBLISH_TOOL.format("open"), PUBLISH_TOOL.format("push") + " " + RENDERS_PR,
    PUBLISH_TOOL.format("comment") + " " + RENDERS_PR,
    'rm -rf -- "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-renders-download" "$RUNNER_TEMP/may-publish-tree" '
    '"$RUNNER_TEMP/may-publish-git"']
RENDERS_UPLOAD = (
    "name: Hand over only the encrypted renders\n"
    "        id: handover\n"
    "        uses: " + UPLOAD_ARTIFACT + " # v4\n"
    "        with:\n"
    "          name: may-ios-renders-${{ github.run_attempt }}\n"
    "          path: ${{ runner.temp }}/may-renders-sealed/renders.age\n"
    "          if-no-files-found: ignore\n"
    "          retention-days: 1\n")
RENDERS_DOWNLOAD = ("name: may-ios-renders-${{ needs.render.outputs.attempt }}\n"
                    "          path: ${{ runner.temp }}/may-renders-download\n")
RENDERS_CONDITIONS = ["if: inputs.pr_number != ''", "if: always()",
                      "if: ${{ !cancelled() && needs.admission.result == 'success' }}", "if: always()"]
RENDERS_DECRYPT, RENDERS_WRITE = "MAY_RENDERS_DECRYPT_KEY", "MAY_APP_RENDERS_WRITE_KEY"
RENDERS_SECRETS = set(COMPILE_SECRETS) | {PR_READ_SECRET, PR_COMMENT_SECRET, RENDERS_DECRYPT, RENDERS_WRITE}
RENDERS_INPUTS = {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), ("MAY_PR_NUMBER", "${{ inputs.pr_number }}"),
                  ("MAY_DS_SHA", "${{ inputs.ds_sha }}")}
RENDERS_RECIPIENT = ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}")
# The render job's outputs (run 41068959429): the attempt whose artifact publish downloads, and the upload's artifact id,
# which the decrypt step is told so that renders handed over but missing fail the run instead of publishing nothing.
RENDERS_OUTPUTS = ("    outputs:\n      attempt: ${{ github.run_attempt }}\n"
                   "      handed: ${{ steps.handover.outputs.artifact-id }}\n    steps:\n")
RENDERS_HANDED = ("MAY_RENDERS_HANDED", "${{ needs.render.outputs.handed }}")
RENDERS_ENV = RENDERS_INPUTS | {("GH_TOKEN", "${{ github.token }}"), RENDERS_RECIPIENT, RENDERS_HANDED} | \
    {(name, "${{ secrets." + name + " }}") for name in RENDERS_SECRETS}


@with_app_tokens("ios-renders.yml")
def renders_workflow_problems(text):
    name = RENDERS + ": "
    found = []
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["source_sha", "pr_number", "ds_sha"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string", "string"]:
        found.append(name + "is not dispatched with exactly source_sha, pr_number and ds_sha")
    if "\nconcurrency:\n  group: may-ios-renders\n  cancel-in-progress: false\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group")
    jobs = ("admission", "render", "publish")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in jobs] != [1, 1, 1] or \
            text.count("permissions:") != 4:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != list(jobs) or \
            [re.findall(r"(?m)^    runs-on: (.+)$", job_text(text, job)) for job in jobs] != \
            [["ubuntu-24.04"], ["macos-15"], ["ubuntu-24.04"]]:
        found.append(name + "jobs are not exactly admission and publish on Linux and render on macOS")
    for job in ("render", "publish"):
        if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job_text(text, job):
            found.append(name + job + "'s environment is not the one admission chose")
    if re.search(r"(?m)^    environment:", job_text(text, "admission")) or \
            "    needs: admission\n" not in job_text(text, "render") or \
            "    needs: [admission, render]\n" not in job_text(text, "publish"):
        found.append(name + "render and publish do not run after admission (and publish after render)")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != RENDERS_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the check, age, the fetch, the renders steps, the "
                     "publish steps and the cleanups")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    if uses_in(text) != [CHECKOUT, CHECKOUT, UPLOAD_ARTIFACT, CHECKOUT, DOWNLOAD_ARTIFACT] or \
            text.count("upload-artifact") != 1 or RENDERS_UPLOAD not in text or RENDERS_DOWNLOAD not in text:
        found.append(name + "hands over something other than exactly the one encrypted renders file")
    conditions = re.findall(r"(?m)^\s+(if: .+)$", text)
    if conditions != RENDERS_CONDITIONS or re.search(r"(?m)^\s*(defaults|shell):", text) or \
            text.count("continue-on-error: true") != 1 or \
            re.findall(r"(?m)^    timeout-minutes: (\d+)$", text) != ["120", "30"]:
        found.append(name + "sets a shell, defaults, a condition or a timeout other than its own")
    steps = {job: dict(job_steps(text, job)[1]) for job in jobs}
    render, publish = steps["render"], steps["publish"]
    check = render.get("Check the pull request head and environment before fetching", "")
    fetch = render.get("Fetch the may-app commit and its design system quietly", "")
    decrypt = publish.get("Decrypt and check the renders", "")
    push = publish.get("Push the run folder to may-renders", "")
    seal = render.get("Encrypt the run folder to the renders public key", "")
    post = publish.get("Link the renders on the may-app pull request", "")
    others = [chunk for job in ("render", "publish") for title, chunk in steps[job].items()
              if chunk not in (check, fetch, decrypt, push, post)]
    if secrets_in(text) != RENDERS_SECRETS or any(text.count("secrets." + n) != 1 for n in RENDERS_SECRETS) or \
            secrets_in(check) != {PR_READ_SECRET} or secrets_in(fetch) != set(COMPILE_SECRETS) or \
            secrets_in(decrypt) != {RENDERS_DECRYPT} or secrets_in(push) != {RENDERS_WRITE} or \
            secrets_in(post) != {PR_COMMENT_SECRET} or any(secrets_in(chunk) for chunk in others) or \
            text.count("GH_TOKEN") != 2 or "GH_TOKEN" in fetch or text.count("vars.") != 2 or \
            RENDERS_RECIPIENT not in env_entries(seal) or RENDERS_RECIPIENT not in env_entries(decrypt) or \
            RENDERS_HANDED not in env_entries(decrypt) or text.count("MAY_RENDERS_HANDED") != 1 or \
            RENDERS_OUTPUTS not in job_text(text, "render") or text.count("outputs:") != 2 or \
            any(e not in RENDERS_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys, "
                     "the decrypt key, the write key, the comment token (each in its one step) and the inputs")
    if "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text:
        found.append(name + "writes a step summary or carries a value between steps")
    return found


RENDERS_PRINT_VALUES = {"len(rendered)", "len(expected)", "modes", "wrong", "others", "android", "rows", "len(stitched)",
                        "not_ios", "len(entries)"}
PUBLISH_PRINT_VALUES = {"folder", "pngs", "len(kept)", "len(removed)", "number", "run", "scenarios", "devices",
                        "uploaded", "kept", "removed", "previews", "diagnostics"}


def renders_print_problems(root):
    return quiet_tool_problems(root, "renders.py", RENDERS_PRINT_VALUES, {"RendersError", "StoreError"}) + \
        quiet_tool_problems(root, "publish.py", PUBLISH_PRINT_VALUES,
                            {"PublishError", "StoreError", "GateDenial", "DsCompileError"})



# May Playground's Android renders (android-renders.yml, android_renders.py, publish.py android-*): the iOS renders'
# shape on Linux. The render job holds the PR read token in the pull request check alone and the two source-read keys in
# the fetch alone; the Gradle test run, the seal and the verdict hold no secret and no GitHub token, and it hands over one
# age-encrypted file, kept a day. The publish job binds the decrypt key, the may-renders write key and the comment token
# each in one step. Dispatched with exactly source_sha and pr_number: the test filter is fixed in android_renders.py,
# never an input, since inputs are public. android_renders.py prints only fixed lines, the outcome word and a count.
ANDROID_RENDERS = "android-renders.yml"
ANDROID_RENDERS_TOOL = 'python3 -I -S -B tools/may_release/android_renders.py {} --source-sha "$MAY_SOURCE_SHA"'
ANDROID_RENDERS_RUNS = [
    'python3 -I -S -B tools/may_release/gate.py --action renders --source-sha "$MAY_SOURCE_SHA" ' + RENDERS_PR,
    'python3 -I -S -B tools/may_release/gate.py --action renders --source-sha "$MAY_SOURCE_SHA" --pr-number '
    '"$MAY_PR_NUMBER" --check-pull',
    "python3 -I -S -B tools/may_release/toolchain.py jdk",
    "python3 -I -S -B tools/may_release/toolchain.py age",
    'python3 -I -S -B tools/may_release/prepare.py --platform android --target playground --source-sha "$MAY_SOURCE_SHA" '
    + RENDERS_PR,
    ANDROID_RENDERS_TOOL.format("run"), ANDROID_RENDERS_TOOL.format("seal"), ANDROID_RENDERS_TOOL.format("verdict"),
    'rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
    '"$RUNNER_TEMP/may-gradle" "$RUNNER_TEMP/may-tools" "$RUNNER_TEMP/may-android-renders-snapshots" '
    '"$RUNNER_TEMP/may-android-renders-out" "$RUNNER_TEMP/may-renders-sealed"',
    "python3 -I -S -B tools/may_release/toolchain.py age",
    PUBLISH_TOOL.format("android-open"), PUBLISH_TOOL.format("android-push") + " " + RENDERS_PR,
    PUBLISH_TOOL.format("android-comment") + " " + RENDERS_PR,
    'rm -rf -- "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-renders-download" "$RUNNER_TEMP/may-publish-tree" '
    '"$RUNNER_TEMP/may-publish-git"']
ANDROID_RENDERS_UPLOAD = RENDERS_UPLOAD.replace("may-ios-renders-", "may-android-renders-")
ANDROID_RENDERS_DOWNLOAD = RENDERS_DOWNLOAD.replace("may-ios-renders-", "may-android-renders-")
ANDROID_RENDERS_SECRETS = set(COMPILE_SECRETS) | {PR_READ_SECRET, PR_COMMENT_SECRET, RENDERS_DECRYPT, RENDERS_WRITE}
ANDROID_RENDERS_TESTS = ("MAY_RENDERS_TESTS", "${{ needs.render.outputs.tests }}")
# The render job's outputs: as the iOS renders', and the tests' outcome word (passed, failed or timeout) for the comment.
ANDROID_RENDERS_OUTPUTS = RENDERS_OUTPUTS.replace("    steps:\n", "      tests: ${{ steps.run.outputs.tests }}\n    steps:\n")
ANDROID_RENDERS_ENV = (RENDERS_INPUTS - {("MAY_DS_SHA", "${{ inputs.ds_sha }}")}) | \
    {("GH_TOKEN", "${{ github.token }}"), RENDERS_RECIPIENT, RENDERS_HANDED, ANDROID_RENDERS_TESTS} | \
    {(name, "${{ secrets." + name + " }}") for name in ANDROID_RENDERS_SECRETS}


@with_app_tokens(ANDROID_RENDERS)
def android_renders_workflow_problems(text):
    name = ANDROID_RENDERS + ": "
    found = []
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["source_sha", "pr_number"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string"]:
        found.append(name + "is not dispatched with exactly source_sha and pr_number")
    if "\nconcurrency:\n  group: may-android-renders\n  cancel-in-progress: false\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group")
    jobs = ("admission", "render", "publish")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in jobs] != [1, 1, 1] or \
            text.count("permissions:") != 4:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != list(jobs) or \
            [re.findall(r"(?m)^    runs-on: (.+)$", job_text(text, job)) for job in jobs] != [["ubuntu-24.04"]] * 3:
        found.append(name + "jobs are not exactly admission, render and publish on Linux")
    for job in ("render", "publish"):
        if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job_text(text, job):
            found.append(name + job + "'s environment is not the one admission chose")
    if re.search(r"(?m)^    environment:", job_text(text, "admission")) or \
            "    needs: admission\n" not in job_text(text, "render") or \
            "    needs: [admission, render]\n" not in job_text(text, "publish"):
        found.append(name + "render and publish do not run after admission (and publish after render)")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != ANDROID_RENDERS_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the check, the JDK, age, the fetch, the renders steps, "
                     "the publish steps and the cleanups")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    if uses_in(text) != [CHECKOUT, CHECKOUT, UPLOAD_ARTIFACT, CHECKOUT, DOWNLOAD_ARTIFACT] or \
            text.count("upload-artifact") != 1 or ANDROID_RENDERS_UPLOAD not in text or \
            ANDROID_RENDERS_DOWNLOAD not in text:
        found.append(name + "hands over something other than exactly the one encrypted renders file")
    conditions = re.findall(r"(?m)^\s+(if: .+)$", text)
    if conditions != RENDERS_CONDITIONS or re.search(r"(?m)^\s*(defaults|shell):", text) or \
            text.count("continue-on-error: true") != 1 or \
            re.findall(r"(?m)^    timeout-minutes: (\d+)$", text) != ["60", "30"]:
        found.append(name + "sets a shell, defaults, a condition or a timeout other than its own")
    steps = {job: dict(job_steps(text, job)[1]) for job in jobs}
    render, publish = steps["render"], steps["publish"]
    check = render.get("Check the pull request head and environment before fetching", "")
    fetch = render.get("Fetch the may-app commit and its design system quietly", "")
    seal = render.get("Encrypt the run folder to the renders public key", "")
    decrypt = publish.get("Decrypt and check the renders", "")
    push = publish.get("Push the run folder to may-renders", "")
    post = publish.get("Link the renders on the may-app pull request", "")
    others = [chunk for job in ("render", "publish") for title, chunk in steps[job].items()
              if chunk not in (check, fetch, decrypt, push, post)]
    if secrets_in(text) != ANDROID_RENDERS_SECRETS or \
            any(text.count("secrets." + n) != 1 for n in ANDROID_RENDERS_SECRETS) or \
            secrets_in(check) != {PR_READ_SECRET} or secrets_in(fetch) != set(COMPILE_SECRETS) or \
            secrets_in(decrypt) != {RENDERS_DECRYPT} or secrets_in(push) != {RENDERS_WRITE} or \
            secrets_in(post) != {PR_COMMENT_SECRET} or any(secrets_in(chunk) for chunk in others) or \
            text.count("GH_TOKEN") != 2 or "GH_TOKEN" in fetch or text.count("vars.") != 2 or \
            RENDERS_RECIPIENT not in env_entries(seal) or RENDERS_RECIPIENT not in env_entries(decrypt) or \
            RENDERS_HANDED not in env_entries(decrypt) or text.count("MAY_RENDERS_HANDED") != 1 or \
            ANDROID_RENDERS_TESTS not in env_entries(post) or text.count("MAY_RENDERS_TESTS") != 1 or \
            ANDROID_RENDERS_OUTPUTS not in job_text(text, "render") or text.count("outputs:") != 2 or \
            any(e not in ANDROID_RENDERS_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys, "
                     "the decrypt key, the write key, the comment token (each in its one step), the outcome word and "
                     "the inputs")
    if "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text:
        found.append(name + "writes a step summary or carries a value between steps")
    return found


ANDROID_RENDERS_PRINT_VALUES = {"word", "int(count)", "int(left)"}


def android_renders_print_problems(root):
    return quiet_tool_problems(root, "android_renders.py", ANDROID_RENDERS_PRINT_VALUES,
                               {"AndroidRendersError", "StoreError"}, {"GITHUB_OUTPUT": "write_output"})

# May Playground's device tests against staging (device-tests.yml, device_tests.py, publish.py device-*). The Android
# job holds the two source-read keys in its fetch alone and the staging sign-in secret in its run step alone; it hands
# over one age-encrypted report, kept a day. The publish job, a fresh Linux runner that runs no may-app code, binds the
# decrypt key and the may-renders write key each in one step. Pinned whole: dispatch with exactly source_sha and
# scenarios plus one nightly schedule, read-only, its own concurrency group, nothing run but its commands, the one
# encrypted upload, and only the conditions named here. device_tests.py prints only scenario ids, verdict words and
# counts. The one-off tidy job (tidy_file_taxes, coordinator, 26 Oct) runs instead of the device jobs and the publish:
# device_tests.py tidy alone, with the sign-in secret and the staging URL in its one step.
DEVICE_TESTS = "device-tests.yml"
DEVICE_TOOL = "python3 -I -S -B tools/may_release/device_tests.py "
KVM_RUN = ("echo 'KERNEL==\"kvm\", GROUP=\"kvm\", MODE=\"0666\", OPTIONS+=\"static_node=kvm\"' | sudo tee "
           "/etc/udev/rules.d/99-kvm4all.rules > /dev/null sudo udevadm control --reload-rules sudo udevadm trigger "
           "--name-match=kvm")
IOS_TOOL = DEVICE_TOOL + "{} --platform ios"
DEVICE_RUNS = [
    'python3 -I -S -B tools/may_release/gate.py --action device-tests --source-sha "$MAY_SOURCE_SHA"',
    # tidy
    DEVICE_TOOL + "tidy",
    # android
    "python3 -I -S -B tools/may_release/toolchain.py age",
    'python3 -I -S -B tools/may_release/prepare.py --platform android --target playground --source-sha "$MAY_SOURCE_SHA"',
    DEVICE_TOOL + "build", "|", DEVICE_TOOL + 'run --scenarios "$MAY_SCENARIOS"', DEVICE_TOOL + "judge",
    DEVICE_TOOL + "previews", DEVICE_TOOL + "prototypes", DEVICE_TOOL + "seal", DEVICE_TOOL + "verdict",
    'rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
    '"$RUNNER_TEMP/may-gradle" "$RUNNER_TEMP/may-avd" "$RUNNER_TEMP/may-maestro" "$RUNNER_TEMP/may-claude" '
    '"$RUNNER_TEMP/may-device-out" "$RUNNER_TEMP/may-device-sealed"',
    # ios
    "python3 -I -S -B tools/may_release/toolchain.py age",
    'python3 -I -S -B tools/may_release/prepare.py --platform ios --target playground --source-sha "$MAY_SOURCE_SHA"',
    IOS_TOOL.format("build"), DEVICE_TOOL + 'run --platform ios --scenarios "$MAY_SCENARIOS"',
    IOS_TOOL.format("judge"), IOS_TOOL.format("previews"), IOS_TOOL.format("seal"), IOS_TOOL.format("verdict"),
    'rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
    '"$RUNNER_TEMP/may-derived" "$RUNNER_TEMP/may-packages" "$RUNNER_TEMP/may-maestro" "$RUNNER_TEMP/may-claude" '
    '"$RUNNER_TEMP/may-device-out" "$RUNNER_TEMP/may-device-sealed"',
    # publish
    "python3 -I -S -B tools/may_release/toolchain.py age",
    "python3 -I -S -B tools/may_release/publish.py device-open", "python3 -I -S -B tools/may_release/publish.py device-push",
    "python3 -I -S -B tools/may_release/publish.py device-release",
    'rm -rf -- "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-device-download" "$RUNNER_TEMP/may-publish-tree" '
    '"$RUNNER_TEMP/may-publish-git"']
DEVICE_UPLOAD = (
    "name: Hand over only the encrypted report\n"
    "        uses: " + UPLOAD_ARTIFACT + " # v4\n"
    "        with:\n"
    "          name: may-device-{0}-${{{{ github.run_attempt }}}}\n"
    "          path: ${{{{ runner.temp }}}}/may-device-sealed/{0}.age\n"
    "          if-no-files-found: ignore\n"
    "          retention-days: 7\n")
DEVICE_DOWNLOAD = ("name: may-device-{}-${{{{ github.run_attempt }}}}\n"
                   "          path: ${{{{ runner.temp }}}}/may-device-download\n")
DEVICE_TIDY, DEVICE_UNTIDY = "if: ${{ inputs.tidy_file_taxes }}", "if: ${{ !inputs.tidy_file_taxes }}"
DEVICE_CONDITIONS = [DEVICE_TIDY, DEVICE_UNTIDY, "if: always()", DEVICE_UNTIDY, "if: always()",
                     "if: ${{ !cancelled() && needs.admission.result == 'success' && !inputs.tidy_file_taxes }}",
                     "if: always()"]
DEVICE_TIDY_INPUT = ("      tidy_file_taxes:\n        description: [^\n]+\n        required: false\n"
                     "        type: boolean\n        default: false\n")
DEVICE_TIDY_STEP = "Remove the leftover note lines from the test account's file taxes task"
# The previews step (the flow board's): optional and bounded in each device job, so the seal always runs after it.
PREVIEW_STEP = ("      - name: Make a 270px preview of each recording, with no secret\n"
                "        # Optional and bounded: the seal and the handover always run after it.\n"
                "        continue-on-error: true\n        timeout-minutes: 8\n"
                "        run: python3 -I -S -B tools/may_release/device_tests.py previews{}\n")
# The flow prototypes' screens (device_prototypes.py): the Android job alone, optional and bounded the same way.
PROTOTYPE_STEP = ("      - name: Render the flow prototypes' expected screens, with no secret and no network\n"
                  "        # Optional and bounded: may-app's stdlib build of this commit's prototypes and the image's Chrome, "
                  "run as a\n        # user of their own with no network; the seal and the handover always run after it.\n"
                  "        continue-on-error: true\n        timeout-minutes: 8\n"
                  "        run: python3 -I -S -B tools/may_release/device_tests.py prototypes\n")
DEVICE_SIGNIN = "MAY_TEST_SIGNIN_SECRET"
DEVICE_RELEASE = "MAY_RENDERS_RELEASE_TOKEN"
# The repository's Claude token (as claude-code-review.yml's): each device job's agent (its scenarios step) and judge
# alone.
DEVICE_CLAUDE = "CLAUDE_CODE_OAUTH_TOKEN"
DEVICE_SECRETS = set(COMPILE_SECRETS) | {DEVICE_SIGNIN, "MAY_RENDERS_DECRYPT_KEY", "MAY_APP_RENDERS_WRITE_KEY", DEVICE_RELEASE,
                                         DEVICE_CLAUDE}
# How often each secret is named: the read keys in each fetch, the sign-in secret in each scenarios step and the tidy
# step, the Claude token in each job's scenarios and judge steps.
DEVICE_SECRET_COUNTS = dict({name: 2 for name in COMPILE_SECRETS}, **{DEVICE_SIGNIN: 3, DEVICE_CLAUDE: 4})
DEVICE_VARS = {("MAY_STAGING_API_URL", "${{ vars.MAY_STAGING_API_URL }}"),
               ("MAY_DEVICE_TESTS_OUTWARD", "${{ vars.MAY_DEVICE_TESTS_OUTWARD }}"),
               ("MAY_DEVICE_TESTS_SKIP", "${{ vars.MAY_DEVICE_TESTS_SKIP }}"),
               ("MAY_DEVICE_TESTS_FRESH", "${{ vars.MAY_DEVICE_TESTS_FRESH }}"),
               ("MAY_DEVICE_TESTS_MODEL", "${{ vars.MAY_DEVICE_TESTS_MODEL }}"),
               ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}")}
# The coordinator's A/B switch for iOS (25 Oct): Reduce Motion in the simulator, in the iOS scenarios step alone; on
# unless dispatched false since 31 Oct, so the nightly run has it too (with it off, iOS taps hung in three runs).
DEVICE_REDUCE_MOTION = ("MAY_IOS_REDUCE_MOTION", "${{ inputs.ios_reduce_motion }}")
DEVICE_REDUCE_MOTION_INPUT = ("      ios_reduce_motion:\n        description: [^\n]+\n        required: false\n"
                              "        type: boolean\n        default: true\n")
# The iOS app's watchdog (may-app #1338), asked for at launch, in the iOS scenarios step alone: on unless dispatched
# false, so the nightly run (no inputs) has it too (coordinator, 26 Oct: runs 40309200520 and 40319309252 showed no
# measurable cost). SwiftUI's change log has its own input, off unless dispatched true (may-app #1302: it brought the
# idle hang back).
DEVICE_DIAGNOSTICS = ("MAY_IOS_DIAGNOSTICS", "${{ inputs.ios_diagnostics }}")
DEVICE_DIAGNOSTICS_INPUT = ("      ios_diagnostics:\n        description: [^\n]+\n        required: false\n"
                            "        type: boolean\n        default: true\n")
DEVICE_LOG_CHANGES = ("MAY_IOS_LOG_CHANGES", "${{ inputs.ios_log_changes }}")
DEVICE_LOG_CHANGES_INPUT = ("      ios_log_changes:\n        description: [^\n]+\n        required: false\n"
                            "        type: boolean\n        default: false\n")
# The loop census (N, 31 Oct): off unless dispatched true, in the iOS scenarios step alone.
DEVICE_LOOP_CENSUS = ("MAY_IOS_LOOP_CENSUS", "${{ inputs.ios_loop_census }}")
DEVICE_LOOP_CENSUS_INPUT = ("      ios_loop_census:\n        description: [^\n]+\n        required: false\n"
                            "        type: boolean\n        default: false\n")
# The notification spike (coordinator, 2 Nov): off unless dispatched true, in the iOS scenarios step, and in the iOS
# build step alone besides (3 Nov: the build step builds the spike's springboard tapper, with no secret, only then).
DEVICE_IOS_BUILD_STEP = "Build May Playground for the simulator without secrets"
DEVICE_NOTIF_SPIKE = ("MAY_IOS_NOTIF_SPIKE", "${{ inputs.ios_notif_spike }}")
DEVICE_NOTIF_SPIKE_INPUT = ("      ios_notif_spike:\n        description: [^\n]+\n        required: false\n"
                            "        type: boolean\n        default: false\n")
# The push-tap spike (coordinator, 3 Nov): off unless dispatched true, in the iOS scenarios step alone.
DEVICE_PUSH_TAP = ("MAY_IOS_PUSH_TAP", "${{ inputs.ios_push_tap }}")
DEVICE_PUSH_TAP_INPUT = ("      ios_push_tap:\n        description: [^\n]+\n        required: false\n"
                         "        type: boolean\n        default: false\n")
# The Android slow-typing control (M and the coordinator, 6 Nov, #1785): off unless dispatched true, in the Android
# scenarios step alone.
DEVICE_SLOW_TYPING = ("MAY_ANDROID_SLOW_TYPING", "${{ inputs.android_slow_typing }}")
DEVICE_SLOW_TYPING_INPUT = ("      android_slow_typing:\n        description: [^\n]+\n        required: false\n"
                            "        type: boolean\n        default: false\n")
DEVICE_ENV = {("MAY_SOURCE_SHA", "${{ inputs.source_sha || 'main' }}"), ("MAY_SCENARIOS", "${{ inputs.scenarios || 'all' }}"),
              ("GH_TOKEN", "${{ github.token }}"), DEVICE_REDUCE_MOTION, DEVICE_DIAGNOSTICS,
              DEVICE_LOG_CHANGES, DEVICE_LOOP_CENSUS, DEVICE_NOTIF_SPIKE, DEVICE_PUSH_TAP, DEVICE_SLOW_TYPING} | DEVICE_VARS | \
    {(name, "${{ secrets." + name + " }}") for name in DEVICE_SECRETS}


@with_app_tokens("device-tests.yml")
def device_tests_workflow_problems(text):
    name = DEVICE_TESTS + ": "
    found = []
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch", "schedule"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["source_sha", "scenarios", "ios_reduce_motion",
                                                             "ios_diagnostics", "ios_log_changes", "ios_loop_census",
                                                             "ios_notif_spike", "ios_push_tap", "android_slow_typing",
                                                             "tidy_file_taxes"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string", "boolean", "boolean", "boolean",
                                                                 "boolean", "boolean", "boolean", "boolean",
                                                                 "boolean"] or \
            not re.search(DEVICE_SLOW_TYPING_INPUT, trigger) or \
            not re.search(DEVICE_REDUCE_MOTION_INPUT, trigger) or not re.search(DEVICE_DIAGNOSTICS_INPUT, trigger) or \
            not re.search(DEVICE_LOG_CHANGES_INPUT, trigger) or not re.search(DEVICE_LOOP_CENSUS_INPUT, trigger) or \
            not re.search(DEVICE_NOTIF_SPIKE_INPUT, trigger) or \
            not re.search(DEVICE_PUSH_TAP_INPUT, trigger) or \
            not re.search(DEVICE_TIDY_INPUT, trigger) or \
            re.findall(r"(?m)^    - cron: (.+)$", trigger) != ['"17 21 * * *"']:
        found.append(name + "is not dispatched with exactly source_sha, scenarios and optional ios_reduce_motion, "
                     "ios_diagnostics, ios_log_changes, ios_loop_census, ios_notif_spike, ios_push_tap and tidy_file_taxes booleans, plus one "
                     "nightly schedule")
    if "\nconcurrency:\n  group: may-device-tests\n  cancel-in-progress: false\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group")
    jobs = ("admission", "android", "ios", "publish")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in jobs] != [1, 1, 1, 1] or \
            "    permissions:\n      contents: read\n    steps:\n" not in job_text(text, "tidy") or \
            text.count("permissions:") != 6:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "tidy", *jobs[1:]] or \
            [re.findall(r"(?m)^    runs-on: (.+)$", job_text(text, job)) for job in ("tidy", *jobs)] != \
            [["ubuntu-24.04"], ["ubuntu-24.04"], ["ubuntu-24.04"], ["macos-15"], ["ubuntu-24.04"]]:
        found.append(name + "jobs are not exactly admission, tidy, android and publish on Linux and ios on macOS")
    for job in ("tidy", "android", "ios", "publish"):
        if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job_text(text, job):
            found.append(name + job + "'s environment is not the one admission chose")
    if re.search(r"(?m)^    environment:", job_text(text, "admission")) or \
            "    needs: admission\n" not in job_text(text, "tidy") or \
            "    needs: admission\n" not in job_text(text, "android") or \
            "    needs: admission\n" not in job_text(text, "ios") or \
            "    needs: [admission, android, ios]\n" not in job_text(text, "publish"):
        found.append(name + "tidy, android and ios do not run after admission (and publish after both devices)")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    kvm = re.sub(r"\s+", " ", text.partition("      - name: Let the emulator use KVM\n        run: |\n")[2]
                 .partition("      - name:")[0]).strip()
    if runs != DEVICE_RUNS or kvm != KVM_RUN or text.count("run: |") != 1 or "Let the emulator use KVM" in \
            job_text(text, "ios"):
        found.append(name + "runs something other than the gate, age, the fetch, the build, KVM, the scenarios, the "
                     "seal, the verdict, the publish steps and the cleanups")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    if uses_in(text) != [CHECKOUT, CHECKOUT, CHECKOUT, UPLOAD_ARTIFACT, CHECKOUT, UPLOAD_ARTIFACT, CHECKOUT,
                         DOWNLOAD_ARTIFACT, DOWNLOAD_ARTIFACT] or text.count("upload-artifact") != 2 or \
            DEVICE_UPLOAD.format("android") not in job_text(text, "android") or \
            DEVICE_UPLOAD.format("ios") not in job_text(text, "ios") or \
            any(DEVICE_DOWNLOAD.format(device) not in job_text(text, "publish") for device in ("android", "ios")):
        found.append(name + "hands over something other than exactly one encrypted report per device")
    if re.findall(r"(?m)^\s+(if: .+)$", text) != DEVICE_CONDITIONS or re.search(r"(?m)^\s*(defaults|shell):", text) or \
            text.count("continue-on-error: true") != 5 or \
            any(PREVIEW_STEP.format(platform) not in job_text(text, job)
                for job, platform in (("android", ""), ("ios", " --platform ios"))) or \
            PROTOTYPE_STEP not in job_text(text, "android") or "device_tests.py prototypes" in job_text(text, "ios") or \
            re.findall(r"(?m)^    timeout-minutes: (\d+)$", text) != ["10", "120", "120", "30"]:
        found.append(name + "sets a shell, defaults, a condition or a timeout other than its own")
    steps = {job: dict(job_steps(text, job)[1]) for job in ("tidy", *jobs)}
    tidy = steps["tidy"].get(DEVICE_TIDY_STEP, "")
    fetch_step, scenarios_step = "Fetch the may-app commit and its design system quietly", \
        "Run the scenarios against staging and record them"
    seal_step = "Encrypt the report to the renders public key"
    fetches = [steps[job].get(fetch_step, "") for job in ("android", "ios")]
    scenarios, ios_scenarios = (steps[job].get(scenarios_step, "") for job in ("android", "ios"))
    seals = [steps[job].get(seal_step, "") for job in ("android", "ios")]
    decrypt = steps["publish"].get("Decrypt and check the reports", "")
    push = steps["publish"].get("Push the run folder to may-renders", "")
    release = steps["publish"].get("Upload the recordings as may-renders release assets", "")
    judge, ios_judge = (steps[job].get("Judge the agent scenarios", "") for job in ("android", "ios"))
    named = (*fetches, scenarios, ios_scenarios, judge, ios_judge, *seals, decrypt, push, release, tidy)
    others = [chunk for job in ("tidy", "android", "ios", "publish") for chunk in steps[job].values()
              if chunk not in named]
    model = ("MAY_DEVICE_TESTS_MODEL", "${{ vars.MAY_DEVICE_TESTS_MODEL }}")
    recipient = ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}")
    staging = ("MAY_STAGING_API_URL", "${{ vars.MAY_STAGING_API_URL }}")
    if secrets_in(text) != DEVICE_SECRETS or \
            any(text.count("secrets." + n) != DEVICE_SECRET_COUNTS.get(n, 1) for n in DEVICE_SECRETS) or \
            any(secrets_in(fetch) != set(COMPILE_SECRETS) for fetch in fetches) or \
            any(secrets_in(chunk) != {DEVICE_SIGNIN, DEVICE_CLAUDE} for chunk in (scenarios, ios_scenarios)) or \
            secrets_in(tidy) != {DEVICE_SIGNIN} or set(env_entries(tidy)) != {
                staging, (DEVICE_SIGNIN, "${{ secrets." + DEVICE_SIGNIN + " }}")} or \
            len(steps["tidy"]) != 2 or text.count("inputs.tidy_file_taxes") != 4 or \
            any(model not in env_entries(chunk) for chunk in (scenarios, judge, ios_scenarios, ios_judge)) or \
            staging not in env_entries(ios_scenarios) or DEVICE_REDUCE_MOTION not in env_entries(ios_scenarios) or \
            text.count("inputs.ios_reduce_motion") != 1 or DEVICE_DIAGNOSTICS not in env_entries(ios_scenarios) or \
            text.count("inputs.ios_diagnostics") != 1 or DEVICE_LOG_CHANGES not in env_entries(ios_scenarios) or \
            text.count("inputs.ios_log_changes") != 1 or DEVICE_LOOP_CENSUS not in env_entries(ios_scenarios) or \
            text.count("inputs.ios_loop_census") != 1 or DEVICE_NOTIF_SPIKE not in env_entries(ios_scenarios) or \
            text.count("inputs.ios_notif_spike") != 2 or \
            DEVICE_PUSH_TAP not in env_entries(ios_scenarios) or text.count("inputs.ios_push_tap") != 1 or \
            DEVICE_SLOW_TYPING not in env_entries(scenarios) or text.count("inputs.android_slow_typing") != 1 or \
            env_entries(steps["ios"].get(DEVICE_IOS_BUILD_STEP, "")) != [DEVICE_NOTIF_SPIKE] or \
            any(env_entries(steps["android"].get(step, "")) for step in steps["android"] if step.startswith("Build")) or \
            secrets_in(decrypt) != {"MAY_RENDERS_DECRYPT_KEY"} or secrets_in(push) != {"MAY_APP_RENDERS_WRITE_KEY"} or \
            any(secrets_in(seal) or recipient not in env_entries(seal) for seal in seals) or \
            any(secrets_in(chunk) or "vars." in chunk for chunk in others) or recipient not in env_entries(decrypt) or \
            text.count("vars.") != 16 or text.count("GH_TOKEN") != 1 or \
            any(e not in DEVICE_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret, variable or env entry other than each fetch's two source-read keys, the sign-in "
                     "secret in each scenarios step and the tidy step, the Claude token in each job's scenarios and judge steps alone, the "
                     "decrypt and write keys and the release token (each in its one step) and the inputs")
    if "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text:
        found.append(name + "writes a step summary or carries a value between steps")
    return found


DEVICE_PRINT_VALUES = {"scenario", "word", "passed", "ui_passed", "failed", "skipped", "ran", "cleaned_count", "platform",
                       "made", "deleted", "kept", "status",
                       "smoke_passed", "stage", "detail", "missing", "anrs", "crashes", "dropped", "revoked",
                       "unrevoked", "waited", "network", "unverified", "tasks", "lines", "mixed", "saved",
                       # The emulator's version and its image's revision (digits and dots, or "unknown"), and, after a
                       # launch failure, its exit status, adb's state word, the host's MB available and OOM kills.
                       "version", "revision", "exited", "adb_state", "available", "kills", "build", "backend", "infra",
                       # Agent stray navigations among the infra verdicts (coordinator, 3 Nov).
                       "strays"}


def device_tests_print_problems(root):
    """device_tests.py, and the agent runner it imports (which prints nothing at all). device_mcp.py is Claude Code's
    stdio server, like review_mcp.py: its stdout is the protocol, read by Claude Code, never this log."""
    return quiet_tool_problems(root, "device_tests.py", DEVICE_PRINT_VALUES,
                               {"DeviceTestsError", "StoreError", "AgentError"}) + \
        quiet_tool_problems(root, "device_agent.py", set(), set()) + \
        quiet_tool_problems(root, "device_prototypes.py", set(), set()) + \
        quiet_tool_problems(root, "device_ios.py", {"ran", "cleaned_count", "scenario", "why", "kept", "stalls",
                                                          "longest", "crashes", "dropped", "drivers", "name",
                                                          "count", "wedged", "loops"}, set()) + \
        quiet_tool_problems(root, "ios_push_tap.py", {"why"}, set())


# May's Android unit suites at an open may-app pull request head (android-unit-pr.yml, android_unit.py). The same
# admission, pull request check, fetch and environment as native-compile-pr.yml (gate.py --action compile-pr,
# may-native-compile-pr), so it holds nothing that compile does not: the PR read token in the check alone, the two
# source-read keys in the fetch alone, the comment token in the post alone (compile_pr_errors.py's model), and no
# secret or GitHub token on the suites' step (it runs the pull request's own build and test code) or the cleanup. It is pinned whole: dispatch with exactly pr_number and source_sha,
# read-only, Linux runners, the pinned JDK installed without carrying a value to later steps (android_unit.py finds it
# by path), nothing run but its seven commands, and no artifact, step summary or carried value. android_unit.py prints
# only fixed lines, a suite's name and verdict from its own words, and integer counts; android_unit_post.py only fixed
# lines, the pull request number and the failing-test count (android_unit_print_problems).
UNIT = "android-unit-pr.yml"
UNIT_JDK = "python3 -I -S -B tools/may_release/toolchain.py jdk"
PREPARE_ANDROID_PR = ('python3 -I -S -B tools/may_release/prepare.py --platform android --target playground --source-sha '
                      '"$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"')
UNIT_RUN = ('python3 -I -S -B tools/may_release/android_unit.py --source-sha "$MAY_SOURCE_SHA" --record-outcome '
            '--core-breakdown "$MAY_CORE_BREAKDOWN"')
UNIT_BREAKDOWN_ENV = ("MAY_CORE_BREAKDOWN", "${{ inputs.core_breakdown }}")
UNIT_BREAKDOWN_INPUT = ("      core_breakdown:\n        description: [^\n]+\n        required: false\n"
                        "        type: boolean\n        default: false$")
UNIT_POST = 'python3 -I -S -B tools/may_release/android_unit_post.py --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"'
UNIT_CLEANUP = ('rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
                '"$RUNNER_TEMP/may-gradle" "$RUNNER_TEMP/may-tools"')
UNIT_RUNS = [GATE_COMPILE_PR, UNIT_JDK, GATE_CHECK_PULL, PREPARE_ANDROID_PR, UNIT_RUN, UNIT_POST, UNIT_CLEANUP]
UNIT_STEP_NAMES = ["Install the pinned, checksum-verified JDK",
                   "Check the pull request head and environment before fetching",
                   "Fetch the pull request head and pinned design system quietly",
                   "Run the unit suites without any credential, printing only pass or fail and counts",
                   "Post the failing tests on the may-app pull request, never in this log",
                   "Remove private source, logs, build outputs and the pinned JDK"]
UNIT_INPUTS = {("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), ("MAY_PR_NUMBER", "${{ inputs.pr_number }}")}
UNIT_ENV = UNIT_INPUTS | {("GH_TOKEN", "${{ github.token }}"), UNIT_BREAKDOWN_ENV} | \
    {(name, "${{ secrets." + name + " }}") for name in COMPILE_SECRETS + (PR_READ_SECRET, PR_COMMENT_SECRET)}
UNIT_SECRETS = COMPILE_SECRETS + (PR_READ_SECRET, PR_COMMENT_SECRET)
# Quoted: unquoted, YAML reads " #" as the start of a comment and the name stops before the number.
UNIT_RUN_NAME = "\nrun-name: 'May Android unit suites for may-app #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'\non:\n"


@with_app_tokens("android-unit-pr.yml")
def android_unit_workflow_problems(text):
    name = UNIT + ": "
    found = []
    if "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or "GITHUB_OUTPUT" in text or "GITHUB_ENV" in text or \
            "GITHUB_PATH" in text or "--export" in text or "--platform ios" in text or \
            [job_text(text, job).count("    runs-on: ubuntu-24.04\n") for job in ("admission", "unit")] != [1, 1] or \
            text.count("runs-on:") != 2:
        found.append(name + "is not the Linux unit-test run with no artifact, step summary or carried value")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "run-name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, run-name, on, permissions, concurrency, jobs")
    if UNIT_RUN_NAME not in text or text.count("run-name:") != 1:
        found.append(name + "run-name is not exactly the pull request number and head SHA (android_ci_schedule.py reads it)")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha", "core_breakdown"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string", "boolean"] or \
            not re.search(UNIT_BREAKDOWN_INPUT, trigger):
        found.append(name + "is not dispatched with exactly pr_number, source_sha and an optional core_breakdown boolean")
    if "\nconcurrency:\n  group: may-android-unit-pr-${{ inputs.pr_number }}\n  cancel-in-progress: false\n" not in text or \
            text.count("group:") != 1:
        found.append(name + "does not run one at a time per pull request in its own concurrency group")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "unit")] != [1, 1] or \
            text.count("permissions:") != 3:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "unit"]:
        found.append(name + "jobs are not exactly admission and unit")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != UNIT_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the JDK install, the check, the fetch, the suites, "
                     "the post and the cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "unit")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["unit"]]
    cleanup = steps["unit"][-1][1] if steps["unit"] else ""
    if leading != {"admission": ["uses", "id"], "unit": ["uses"] + ["name"] * len(UNIT_STEP_NAMES)} or \
            names != [""] + UNIT_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append(name + "unit's steps are not exactly the JDK install, check, fetch, suites, post and an always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "", 1)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 55\n" not in job_text(text, "unit"):
        found.append(name + "sets a shell, defaults, a condition or a timeout other than unit's 55 minutes")
    job = job_text(text, "unit")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or \
            "    needs: admission\n" not in job or re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "unit's environment is not the one admission chose, after admission")
    by_name = dict(steps["unit"])
    jdk, check, fetch, suites, post, clean = (by_name.get(n, "") for n in UNIT_STEP_NAMES)
    # Each secret bound exactly once: the PR token in the pull request check, the read keys in the fetch, the comment
    # token in the post (after the pull request's own build and test code has run). The suites get the source SHA
    # alone; the post the inputs and its token, no GitHub token; the JDK install and the cleanup no env.
    if secrets_in(text) != set(UNIT_SECRETS) or any(text.count("secrets." + n) != 1 for n in UNIT_SECRETS) or \
            secrets_in(fetch) != set(COMPILE_SECRETS) or secrets_in(check) != {PR_READ_SECRET} or \
            secrets_in(post) != {PR_COMMENT_SECRET} or \
            secrets_in(jdk + suites + clean) or "GH_TOKEN" in fetch + suites + post or "env:" in jdk + clean or \
            env_entries(suites) != [("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), UNIT_BREAKDOWN_ENV] or \
            sorted(env_entries(post)) != sorted(UNIT_INPUTS | {(PR_COMMENT_SECRET, "${{ secrets." + PR_COMMENT_SECRET + " }}")}) or \
            any(e not in UNIT_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys, "
                     "the post's comment token and the dispatch's inputs")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    return found


UNIT_TOOL = "android_unit.py"
UNIT_PRINT_VALUES = {"name", "verdict", "int(tests)", "int(failed)", "int(skipped)", "int(index)", "int(count)",
                     "int(case)", "int(cases)", "int(unreadable)"}
UNIT_EXIT_CLASSES = {"UnitTestsError", "StoreError"}


UNIT_POST_TOOL = "android_unit_post.py"
UNIT_POST_PRINT_VALUES = {"number", "int(total)"}
UNIT_POST_EXIT_CLASSES = {"GateDenial", "UnitPostError", "CompilePrError", "DsCompileError", "StoreError"}


# The post's step summary (android_unit_post.summary_lines): fixed words, the suite's own name and integer counts only.
UNIT_SUMMARY_VALUES = {"verdict", "name", "int(counts[0])", "int(counts[1])", "int(counts[2])", "int(failed['total'])",
                       "int(failed['unreadable'])"}


def android_unit_print_problems(root):
    found = quiet_tool_problems(root, UNIT_TOOL, UNIT_PRINT_VALUES, UNIT_EXIT_CLASSES) + \
        quiet_tool_problems(root, UNIT_POST_TOOL, UNIT_POST_PRINT_VALUES, UNIT_POST_EXIT_CLASSES,
                            {"GITHUB_STEP_SUMMARY": "write_summary"})
    tree = ast.parse((root / "tools/may_release" / UNIT_POST_TOOL).read_text())
    lines, writer = function_source(tree, "summary_lines"), function_source(tree, "write_summary")
    values = [ast.unparse(v.value) for n in ast.walk(lines) for v in getattr(n, "values", [])
              if isinstance(n, ast.JoinedStr) and isinstance(v, ast.FormattedValue)] if lines else None
    loop = [n for n in ast.walk(lines) if isinstance(n, ast.For)] if lines else []
    if values is None or not set(values) <= UNIT_SUMMARY_VALUES or \
            [ast.unparse(n.target) + " in " + ast.unparse(n.iter) for n in loop] != ["name in SUITES"] or \
            writer is None or [a.arg for a in writer.args.args] != ["lines"]:
        found.append(UNIT_POST_TOOL + ": the step summary formats something other than fixed words, suite names and counts")
    return found


# May's backend checks at an open may-app pull request head (backend-unit-pr.yml, backend_unit.py, backend_unit_post.py):
# may-app's switched-off backend-ci.yml, run here. The same admission, pull request check, fetch and environment as
# android-unit-pr.yml (gate.py --action compile-pr, may-native-compile-pr; prepare.py's Android pull-request fetch), so
# it holds nothing that lane does not: the PR read token in the check alone, the two source-read keys in the fetch alone,
# the comment token in the post alone, and no secret or GitHub token on the checks' step (it runs the pull request's own
# install scripts, typecheck, migrations and tests) or the cleanup. It is pinned whole: dispatch with exactly pr_number
# and source_sha, read-only, Linux runners, backend-ci.yml's Postgres service exactly (BACKEND_SERVICES: 16.15 by digest,
# trust auth on the runner's loopback, no secret), the pinned Node installed without carrying a value to later steps
# (backend_unit.py finds it by path), nothing run but its nine commands and the result's one test, the backend job split into BACKEND_SHARDS
# matrix shards (each with --shard, backend_unit.SHARDS the same number) with a 45-minute job timeout (the whole suite
# outgrew a 50-minute job by 4 Dec), a result job that fails unless every shard passed, the service's log silenced before any pull request code and checked for statement text at the
# end (GitHub prints it at teardown), and no artifact (backend-ci.yml's log upload is dropped: this repository's artifacts are public), step summary or carried
# value. backend_unit.py prints only fixed lines, a stage's name and verdict from its own words, and integer test counts;
# backend_unit_post.py only fixed lines, the pull request number and two counts (backend_unit_print_problems).
BACKEND = "backend-unit-pr.yml"
BACKEND_NODE = "python3 -I -S -B tools/may_release/toolchain.py node"
BACKEND_RUN = ('python3 -I -S -B tools/may_release/backend_unit.py --source-sha "$MAY_SOURCE_SHA" --shard "$MAY_SHARD" '
               '--record-outcome')
BACKEND_POST = ('python3 -I -S -B tools/may_release/backend_unit_post.py --source-sha "$MAY_SOURCE_SHA" '
                '--pr-number "$MAY_PR_NUMBER" --shard "$MAY_SHARD"')
BACKEND_RESULT = 'test "$MAY_BACKEND_RESULT" = success'
# backend_unit.SHARDS, which static_check also pins (backend_unit_print_problems): the matrix runs shards 1..SHARDS.
BACKEND_SHARDS = 4
BACKEND_MATRIX = ("    strategy:\n      fail-fast: false\n      matrix:\n        shard: [" +
                  ", ".join(str(n) for n in range(1, BACKEND_SHARDS + 1)) + "]\n")
BACKEND_SHARD_ENV = ("MAY_SHARD", "${{ matrix.shard }}")
BACKEND_RESULT_ENV = ("MAY_BACKEND_RESULT", "${{ needs.backend.result }}")
BACKEND_RESULT_JOB = (
    "    needs: [admission, backend]\n"
    "    if: always()\n"
    "    runs-on: ubuntu-24.04\n" + JOB_PERMISSIONS +
    "    steps:\n"
    "      - name: Require every backend shard to have passed\n"
    "        env:\n"
    "          MAY_BACKEND_RESULT: ${{ needs.backend.result }}\n"
    "        run: " + BACKEND_RESULT + "\n")
BACKEND_LOG_GUARD = 'python3 -I -S -B tools/may_release/backend_unit.py --check-service-log "$MAY_PG_CONTAINER"'
BACKEND_CLEANUP = ('rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
                   '"$RUNNER_TEMP/may-npm" "$RUNNER_TEMP/may-tools"')
# Right after the Node install and before the pull request check (so before any pull request code): the Xvfb, xdotool,
# x11-utils and Openbox install for the desktop input test, which drives a real X screen under Openbox and skips without
# them. Pinned whole (BACKEND_APT_STEP): exactly this name and run, with no env, secret, `with`, condition or other key.
# The update may fail on a list the runner image adds (packages.microsoft.com answered 403 on 15 Dec and failed a shard):
# Ubuntu's own lists still update, and the install fails loudly if a package is really missing.
BACKEND_APT_NAME = "Install Xvfb, Xorg with its dummy driver, xrandr, xdotool, x11-utils and Openbox for the real-screen desktop tests"
BACKEND_APT = "(sudo apt-get update || true) && sudo apt-get install -y --no-install-recommends xvfb xserver-xorg-core xserver-xorg-video-dummy x11-xserver-utils xdotool x11-utils openbox"
BACKEND_APT_STEP = "name: " + BACKEND_APT_NAME + "\n        run: " + BACKEND_APT + "\n"
BACKEND_RUNS = [GATE_COMPILE_PR, BACKEND_NODE, BACKEND_APT, GATE_CHECK_PULL, PREPARE_ANDROID_PR, BACKEND_RUN, BACKEND_POST,
                BACKEND_LOG_GUARD, BACKEND_CLEANUP]
BACKEND_STEP_NAMES = ["Install the pinned, checksum-verified Node",
                      BACKEND_APT_NAME,
                      "Check the pull request head and environment before fetching",
                      "Fetch the pull request head and pinned design system quietly",
                      "Run the backend checks without any credential, printing only pass or fail and counts",
                      "Post the backend failures on the may-app pull request, never in this log",
                      "Check the database log holds no statement text, never printing it",
                      "Remove private source, logs, dependencies and the pinned Node"]
BACKEND_ENV = UNIT_INPUTS | {("GH_TOKEN", "${{ github.token }}"), ("MAY_PG_CONTAINER", "${{ job.services.postgres.id }}"),
                             BACKEND_SHARD_ENV, BACKEND_RESULT_ENV} | \
    {(name, "${{ secrets." + name + " }}") for name in UNIT_SECRETS}
BACKEND_RUN_NAME = "\nrun-name: 'May backend checks for may-app #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'\non:\n"
# backend-ci.yml's service container, exactly: Postgres 16.15 by digest, superuser may_admin with trust auth (nothing
# secret), on the runner's loopback, healthy before any step runs.
BACKEND_SERVICES = (
    "    services:\n"
    "      postgres:\n"
    "        image: postgres:16.15@sha256:ca0bd484cb98bf4b24eb1010e73fb3fcbd6714d240fbc1a10eea5b7dbecb641d\n"
    "        env:\n"
    "          POSTGRES_USER: may_admin\n"
    "          POSTGRES_DB: postgres\n"
    "          POSTGRES_HOST_AUTH_METHOD: trust\n"
    "        ports:\n"
    "          - 5432:5432\n"
    "        options: >-\n"
    "          --health-cmd \"pg_isready -h 127.0.0.1 -U may_admin -d postgres\"\n"
    "          --health-interval 2s\n"
    "          --health-timeout 5s\n"
    "          --health-retries 30\n")


@with_app_tokens("backend-unit-pr.yml")
def backend_unit_workflow_problems(text):
    name = BACKEND + ": "
    found = []
    if job_text(text, "backend").count(BACKEND_SERVICES) != 1 or text.count("services:") != 1 or \
            text.count("image:") != 1 or text.count("options:") != 1 or text.count("ports:") != 1:
        found.append(name + "the Postgres service is not exactly backend-ci.yml's 16.15, pinned by digest")
    text = text.replace(BACKEND_SERVICES, "", 1)
    # The result job, exactly: needs every shard, always runs, no checkout, secret or source; checked and set aside.
    result = "".join(line for line in job_text(text, "result").splitlines(True) if not line.lstrip().startswith("#"))
    if result != BACKEND_RESULT_JOB or text.count("    if: always()\n") - text.count("        if: always()\n") != 1:
        found.append(name + "the result job is not exactly the check that every backend shard passed")
    text = text.replace(BACKEND_RESULT_JOB, "    runs-on: ubuntu-24.04\n" + JOB_PERMISSIONS, 1)
    if job_text(text, "backend").count(BACKEND_MATRIX) != 1 or text.count("strategy:") != 1 or \
            text.count("matrix") != 3 or text.count("${{ matrix.shard }}") != 2:
        found.append(name + f"backend is not split into exactly shards 1..{BACKEND_SHARDS}, each given to the checks "
                     "and the post alone")
    text = text.replace(BACKEND_MATRIX, "", 1)
    if "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or "GITHUB_OUTPUT" in text or "GITHUB_ENV" in text or \
            "GITHUB_PATH" in text or "--export" in text or "--platform ios" in text or "toolchain.py jdk" in text or \
            [job_text(text, job).count("    runs-on: ubuntu-24.04\n") for job in ("admission", "backend", "result")] != \
            [1, 1, 1] or text.count("runs-on:") != 3:
        found.append(name + "is not the Linux backend run with no artifact, step summary or carried value")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "run-name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, run-name, on, permissions, concurrency, jobs")
    if BACKEND_RUN_NAME not in text or text.count("run-name:") != 1:
        found.append(name + "run-name is not exactly the pull request number and head SHA (backend_ci_schedule.py reads it)")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string"]:
        found.append(name + "is not dispatched with exactly pr_number and source_sha")
    # One run at a time per pull request (16 Dec): one group for every pull request let a second pending dispatch
    # cancel the first, and kept new heads waiting behind old ones. Each job's Postgres is its own service container.
    if "\nconcurrency:\n  group: may-backend-unit-pr-${{ inputs.pr_number }}\n  cancel-in-progress: false\n" not in text or \
            text.count("group:") != 1:
        found.append(name + "does not run one at a time per pull request in its own concurrency group")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "backend", "result")] != [1, 1, 1] or \
            text.count("permissions:") != 4:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "backend", "result"]:
        found.append(name + "jobs are not exactly admission, backend and result")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != BACKEND_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the Node install, the X screen tools install, the check, the fetch, the backend "
                     "checks, the post, the database log guard, the cleanup and the shards' result")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "backend")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["backend"]]
    cleanup = steps["backend"][-1][1] if steps["backend"] else ""
    if leading != {"admission": ["uses", "id"], "backend": ["uses"] + ["name"] * len(BACKEND_STEP_NAMES)} or \
            names != [""] + BACKEND_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            "\n        if: always()\n" not in (steps["backend"][-2][1] if len(steps["backend"]) > 1 else "") or \
            uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append(name + "backend's steps are not exactly the Node install, the X screen tools install, check, fetch, checks, post, an "
                     "always-run database log guard and an always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "", 2)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 45\n" not in job_text(text, "backend"):
        found.append(name + "sets a shell, defaults, a condition or a timeout other than backend's 45 minutes")
    job = job_text(text, "backend")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or \
            "    needs: admission\n" not in job or re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "backend's environment is not the one admission chose, after admission")
    by_name = dict(steps["backend"])
    node, apt, check, fetch, checks, post, guard, clean = (by_name.get(n, "") for n in BACKEND_STEP_NAMES)
    # Each secret bound exactly once: the PR token in the pull request check, the read keys in the fetch, the comment
    # token in the post (after the pull request's own install scripts and tests have run). The checks get the source
    # SHA alone; the post the inputs and its token, no GitHub token; the Node install and the cleanup no env.
    if secrets_in(text) != set(UNIT_SECRETS) or any(text.count("secrets." + n) != 1 for n in UNIT_SECRETS) or \
            secrets_in(fetch) != set(COMPILE_SECRETS) or secrets_in(check) != {PR_READ_SECRET} or \
            secrets_in(post) != {PR_COMMENT_SECRET} or \
            secrets_in(node + checks + guard + clean) or "GH_TOKEN" in fetch + checks + post + guard or \
            "env:" in node + clean or env_entries(guard) != [("MAY_PG_CONTAINER", "${{ job.services.postgres.id }}")] or \
            env_entries(checks) != [("MAY_SOURCE_SHA", "${{ inputs.source_sha }}"), BACKEND_SHARD_ENV] or \
            sorted(env_entries(post)) != sorted(UNIT_INPUTS | {(PR_COMMENT_SECRET, "${{ secrets." + PR_COMMENT_SECRET + " }}"),
                                                               BACKEND_SHARD_ENV}) or \
            any(e not in BACKEND_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys, "
                     "the post's comment token and the dispatch's inputs")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    # The X screen tools install, exactly BACKEND_APT_STEP and once, between the Node install and the pull request check:
    # any other key on it (env, with, a condition), any other run, a copy or a move is refused.
    backend_names = [step for step, _ in steps["backend"]]
    if apt != BACKEND_APT_STEP or backend_names.count(BACKEND_APT_NAME) != 1 or \
            BACKEND_STEP_NAMES[0] not in backend_names or \
            backend_names.index(BACKEND_APT_NAME) != backend_names.index(BACKEND_STEP_NAMES[0]) + 1:
        found.append(name + "the X screen tools install is not exactly apt-get's xvfb, xdotool, x11-utils and Openbox, "
                     "once, right after the Node install and before the pull request check, with no env, secret or with")
    return found


BACKEND_TOOL = "backend_unit.py"
BACKEND_PRINT_VALUES = {"name", "verdict", "int(tests)", "int(passed)", "int(failed)", "int(skipped)", "int(leaked)"}
BACKEND_EXIT_CLASSES = {"BackendTestsError", "StoreError"}
BACKEND_POST_TOOL = "backend_unit_post.py"
BACKEND_POST_PRINT_VALUES = {"number", "int(total)", "int(errors)"}
BACKEND_POST_EXIT_CLASSES = {"GateDenial", "BackendPostError", "CompilePrError", "DsCompileError", "StoreError"}
# The post's step summary (backend_unit_post.summary_lines): fixed words, the stage's own name and verdict word (WORDS,
# from a recorded verdict read_record checked), and integer counts only.
BACKEND_SUMMARY_VALUES = {"verdict", "name", "WORDS[outcome['stages'][name]]", "int(counts[0])", "int(counts[1])",
                          "int(counts[2])", "int(counts[3])", "int(failed['total'])", "int(failed['typecheck_total'])",
                          "int(shard)", "int(SHARDS)"}


# dsym_upload.py prints only fixed lines, the number of dSYM bundles and the CLI's integer exit status, and never
# exits non-zero (it never fails the release).
DSYM_TOOL = "dsym_upload.py"
DSYM_PRINT_VALUES = {"int(count)", "int(status)"}


def dsym_upload_print_problems(root):
    found = quiet_tool_problems(root, DSYM_TOOL, DSYM_PRINT_VALUES, set())
    tree = ast.parse((root / "tools/may_release" / DSYM_TOOL).read_text())
    if any(isinstance(n, ast.Raise) and isinstance(n.exc, ast.Call) and called_name(n.exc.func) == "SystemExit"
           for n in ast.walk(tree)) or any(isinstance(n, ast.Call) and ast.unparse(n.func) in ("sys.exit", "exit", "quit")
                                           for n in ast.walk(tree)):
        found.append(DSYM_TOOL + ": exits on its own, which could fail the release")
    return found


def backend_unit_print_problems(root):
    found = quiet_tool_problems(root, BACKEND_TOOL, BACKEND_PRINT_VALUES, BACKEND_EXIT_CLASSES) + \
        quiet_tool_problems(root, BACKEND_POST_TOOL, BACKEND_POST_PRINT_VALUES, BACKEND_POST_EXIT_CLASSES,
                            {"GITHUB_STEP_SUMMARY": "write_summary"})
    if assigned_literal(root / "tools/may_release" / BACKEND_TOOL, "SHARDS") != BACKEND_SHARDS:
        found.append(BACKEND_TOOL + f": SHARDS is not {BACKEND_SHARDS}, the shards backend-unit-pr.yml's matrix runs")
    tree = ast.parse((root / "tools/may_release" / BACKEND_POST_TOOL).read_text())
    lines, writer = function_source(tree, "summary_lines"), function_source(tree, "write_summary")
    values = [ast.unparse(v.value) for n in ast.walk(lines) for v in getattr(n, "values", [])
              if isinstance(n, ast.JoinedStr) and isinstance(v, ast.FormattedValue)] if lines else None
    loop = [n for n in ast.walk(lines) if isinstance(n, ast.For)] if lines else []
    words = assigned_literal(root / "tools/may_release" / BACKEND_POST_TOOL, "WORDS")
    if values is None or not set(values) <= BACKEND_SUMMARY_VALUES or \
            [ast.unparse(n.target) + " in " + ast.unparse(n.iter) for n in loop] != ["name in STAGES"] or \
            writer is None or [a.arg for a in writer.args.args] != ["lines"] or \
            not isinstance(words, dict) or not all(isinstance(w, str) for w in words.values()):
        found.append(BACKEND_POST_TOOL + ": the step summary formats something other than fixed words, stage names and "
                     "counts")
    return found



# may-app's MayCore Swift package suite at an open may-app pull request head (ios-core-pr.yml, ios_core.py): the same
# gate, fetch and environment as native-compile-pr.yml's swift-checks (gate.py --action compile-pr, may-native-compile-pr;
# prepare.py's iOS pull-request fetch), so it holds nothing that lane does not: the PR read token in the check alone, the
# two source-read keys in the fetch alone, the comment token in the post alone, and nothing on the run (it builds and
# runs the pull request's own Swift) or the cleanup. Pinned whole: dispatch with exactly pr_number and source_sha,
# read-only, Linux runners, the pinned Swift installed without carrying a value to later steps (ios_core.py finds it by
# path), nothing run but its seven commands, a 35-minute job timeout, and no service, cache, artifact, step summary or
# carried value. ios_core.py prints only fixed lines, a stage's name and verdict, integer counts and the pull request
# number.
IOS_CORE = "ios-core-pr.yml"
IOS_CORE_TOOL = "ios_core.py"
IOS_CORE_SWIFT = "python3 -I -S -B tools/may_release/toolchain.py swift"
IOS_CORE_RUN = 'python3 -I -S -B tools/may_release/ios_core.py run --source-sha "$MAY_SOURCE_SHA"'
IOS_CORE_POST = ('python3 -I -S -B tools/may_release/ios_core.py post --source-sha "$MAY_SOURCE_SHA" '
                 '--pr-number "$MAY_PR_NUMBER"')
IOS_CORE_CLEANUP = ('rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" '
                    '"$RUNNER_TEMP/may-tools"')
IOS_CORE_STEP_NAMES = ["Install the pinned, checksum-verified Swift",
                       "Check the pull request head and environment before fetching",
                       "Fetch the pull request head and pinned design system quietly",
                       "Build and test MayCore without any credential, printing only pass or fail and counts",
                       "Post the MayCore failures on the may-app pull request, never in this log",
                       "Remove private source, logs, build outputs and the pinned Swift"]
IOS_CORE_RUN_NAME = "\nrun-name: 'May iOS core suite for may-app #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'\non:\n"
IOS_CORE_PRINT_VALUES = {"name", "verdict", "int(tests)", "int(skipped)", "int(failures)", "int(total)", "number",
                         "int(listed)", "int(runs)"}
IOS_CORE_EXIT_CLASSES = {"GateDenial", "IosCoreError", "SandboxError", "CompilePrError", "DsCompileError", "StoreError"}


@with_app_tokens("ios-core-pr.yml")
def ios_core_workflow_problems(text):
    name = IOS_CORE + ": "
    found = []
    if "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or "GITHUB_OUTPUT" in text or "GITHUB_ENV" in text or \
            "GITHUB_PATH" in text or "--export" in text or "--platform android" in text or \
            [job_text(text, job).count("    runs-on: ubuntu-24.04\n") for job in ("admission", "core")] != [1, 1] or \
            text.count("runs-on:") != 2:
        found.append(name + "is not the Linux MayCore run with no artifact, step summary or carried value")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "run-name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, run-name, on, permissions, concurrency, jobs")
    if IOS_CORE_RUN_NAME not in text or text.count("run-name:") != 1:
        found.append(name + "run-name is not exactly the pull request number and head SHA")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string"]:
        found.append(name + "is not dispatched with exactly pr_number and source_sha")
    if "\nconcurrency:\n  group: may-ios-core-pr-${{ inputs.pr_number }}\n  cancel-in-progress: false\n" not in text or \
            text.count("group:") != 1:
        found.append(name + "does not run one at a time per pull request in its own concurrency group")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "core")] != [1, 1] or \
            text.count("permissions:") != 3:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "core"]:
        found.append(name + "jobs are not exactly admission and core")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != [GATE_COMPILE_PR, IOS_CORE_SWIFT, GATE_CHECK_PULL, PREPARE_IOS_PR, IOS_CORE_RUN, IOS_CORE_POST,
                IOS_CORE_CLEANUP] or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the Swift install, the check, the fetch, the suite, "
                     "the post and the cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "core")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["core"]]
    cleanup = steps["core"][-1][1] if steps["core"] else ""
    if leading != {"admission": ["uses", "id"], "core": ["uses"] + ["name"] * len(IOS_CORE_STEP_NAMES)} or \
            names != [""] + IOS_CORE_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append(name + "core's steps are not exactly the Swift install, check, fetch, suite, post and an "
                     "always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error|container|services):",
                 text.replace("        if: always()\n", "", 1)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 35\n" not in job_text(text, "core"):
        found.append(name + "sets a shell, defaults, a container, a service, a condition or a timeout other than "
                     "core's 35 minutes")
    job = job_text(text, "core")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or \
            "    needs: admission\n" not in job or re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "core's environment is not the one admission chose, after admission")
    by_name = dict(steps["core"])
    swift, check, fetch, suite, post, clean = (by_name.get(n, "") for n in IOS_CORE_STEP_NAMES)
    allowed = UNIT_INPUTS | {("GH_TOKEN", "${{ github.token }}")} | \
        {(n, "${{ secrets." + n + " }}") for n in UNIT_SECRETS}
    if secrets_in(text) != set(UNIT_SECRETS) or any(text.count("secrets." + n) != 1 for n in UNIT_SECRETS) or \
            secrets_in(fetch) != set(COMPILE_SECRETS) or secrets_in(check) != {PR_READ_SECRET} or \
            secrets_in(post) != {PR_COMMENT_SECRET} or secrets_in(swift + suite + clean) or \
            "GH_TOKEN" in fetch + suite + post or "env:" in swift + clean or \
            env_entries(suite) != [("MAY_SOURCE_SHA", "${{ inputs.source_sha }}")] or \
            sorted(env_entries(post)) != sorted(UNIT_INPUTS | {(PR_COMMENT_SECRET, "${{ secrets." + PR_COMMENT_SECRET + " }}")}) or \
            any(e not in allowed for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys, "
                     "the post's comment token and the dispatch's inputs")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    return found


def ios_core_print_problems(root):
    return quiet_tool_problems(root, IOS_CORE_TOOL, IOS_CORE_PRINT_VALUES, IOS_CORE_EXIT_CLASSES) + \
        sandboxed_tool_problems(root, IOS_CORE_TOOL, SANDBOXED_TOOLS[IOS_CORE_TOOL]) + sandbox_problems(root)


# sandbox.py (reviews of #128): the pull request's own code runs only as a fresh system user, in no group but its own,
# denied cron and at, unable to enter the runner's home or runner temp (checked as itself before anything runs), killed
# as itself round after round until none is left, and removed at the end with its files anywhere on the runner.
SANDBOX_TOOL = "sandbox.py"
SANDBOX_LEFTOVER_DIRS = ("/tmp", "/var/tmp", "/dev/shm", "/run/lock", "/dev/mqueue", "/var/crash", "/var/lib/php/sessions",
                         "/mnt")


# mac_sandbox.py (#65) is its macOS counterpart for the native compile: the same user, made with dscl as a hidden user
# and group of their own (no admin or any other group), killed with /bin/kill, checked with /bin/test, and removed with
# dscl, with its per-user caches under /private/var/folders swept too.
MAC_SANDBOX_TOOL = "mac_sandbox.py"
MAC_SANDBOX_LEFTOVER_DIRS = ("/private/tmp", "/private/var/tmp", "/private/var/folders")
SANDBOXES = {
    SANDBOX_TOOL: {"deny": ("/etc/cron.deny", "/etc/at.deny"), "dirs": SANDBOX_LEFTOVER_DIRS, "bin": "/usr/bin",
                   "home": "'chmod', '0700'",
                   "groups": r"'(-G|--groups|-aG|sudo|wheel|admin)'", "removal": ["admin(['userdel', USER], log)"]},
    MAC_SANDBOX_TOOL: {"deny": ("/usr/lib/cron/cron.deny", "/usr/lib/cron/at.deny"), "dirs": MAC_SANDBOX_LEFTOVER_DIRS,
                       # root:wheel owns its folders; no membership of wheel, admin or any group is given to it.
                       # BSD getopt: "--" before the mode (run 41170609342).
                       "home": "'chmod', '--', '0700'",
                       "bin": "/bin", "groups": r"'(GroupMembership|GroupMembers|-append|-merge|admin|staff|sudo)'",
                       "removal": ["admin(['dscl', '.', '-delete', f'/Users/{USER}'], log)",
                                                  "admin(['dscl', '.', '-delete', f'/Groups/{USER}'], log)"]},
}


def teardown_pinned(tool, function, spec):
    """sandbox.py's teardown is exactly its five statements; mac_sandbox.py's (run 41170609342: it names what it could
    not remove, and looks for no user, files or processes that were never made) kills, sweeps each LEFTOVER_DIRS folder,
    removes the sandbox and deletes the user and the group."""
    body = [ast.unparse(n) for n in function.body[1:] if not isinstance(n, ast.Expr) or
            not isinstance(n.value, ast.Constant)]
    if tool == SANDBOX_TOOL:
        return body == ["stop_all(log, strict=False)", "swept = admin(leftovers(), log) == 0",
                        "admin(['rm', '-rf', '--', str(ROOT)], log)", *spec["removal"], "return swept"]
    text = ast.unparse(function)
    return all(part in text for part in ("stop_all(log, strict=False)", "for folder in LEFTOVER_DIRS",
                                         "admin(leftovers(folder), log) != 0",
                                         "admin(['rm', '-rf', '--', str(ROOT)], log) != 0",
                                         *(r.replace(", log)", ", log) != 0") for r in spec["removal"]),
                                         "return left"))


def sandbox_problems(root, tool=SANDBOX_TOOL):
    spec = SANDBOXES[tool]
    path = root / "tools/may_release" / tool
    tree = ast.parse(path.read_text())
    fns = {name: function_source(tree, name) for name in ("sandboxed", "setup_commands", "setup", "stop_all",
                                                          "teardown", "step", "leftovers")}
    text = {name: ast.unparse(fn) if fn else "" for name, fn in fns.items()}
    dirs = [n for n in tree.body if isinstance(n, ast.Assign) and [getattr(t, "id", None) for t in n.targets]
            == ["LEFTOVER_DIRS"]]
    if assigned_literal(path, "USER") != "may-sandbox" or None in fns.values() or \
            assigned_literal(path, "DENY_FILES") != spec["deny"] or \
            len(dirs) != 1 or [ast.unparse(e).strip("'") for e in dirs[0].value.elts] != [*spec["dirs"], "str(ROOT)"] or \
            "'-xdev', '-user', USER, '-delete'" not in text["leftovers"] or "'/'," in text["leftovers"] or \
            re.search(spec["groups"], text["setup_commands"]) or \
            "'-u', USER" not in text["sandboxed"] or "'-i'" not in text["sandboxed"] or \
            f"'{spec['bin']}/kill', '-KILL', '-1'" not in text["stop_all"] or \
            "'pgrep', '-u', USER" not in text["stop_all"] or "for _ in range(STOP_ROUNDS)" not in text["stop_all"] or \
            "for path in DENY_FILES" not in text["setup"] or f"'{spec['bin']}/test', '!', '-x'" not in text["setup"] or \
            "for path in (home, runner_temp)" not in text["setup"] or spec["home"] not in text["setup"] or \
            not teardown_pinned(tool, fns["teardown"], spec) or \
            "stop_all(log, strict=False)" not in text["step"] or ".kill(" in text["step"] or ".terminate(" in text["step"]:
        return [tool + ": the unprivileged user is not exactly a fresh, groupless, sealed-off user, killed until "
                "none is left and removed with its files"]
    if tool == MAC_SANDBOX_TOOL and ("'chown', '-R', '--', 'root:wheel' if name != 'src'" not in text["setup_commands"] or
                                     "'UserShell', '/usr/bin/false'" not in text["setup_commands"] or
                                     "if ids()" not in text["setup"] and "1 if ids() else 0" not in text["setup"]):
        return [tool + ": the unprivileged user is not exactly a fresh, groupless, sealed-off user, killed until "
                "none is left and removed with its files"]
    return quiet_tool_problems(root, tool, set(), {"SandboxError"})


# Each lane that runs a pull request's own code does so only through sandbox.step on a sandboxed command, each step
# followed by stop_all(log), inside sandbox.setup and a finally that calls sandbox.teardown.
SANDBOXED_TOOLS = {"ios_core.py": {"swift", "sandbox.sandboxed"}, "swift_checks.py": {"sandbox.sandboxed"}}


def sandboxed_tool_problems(root, tool, wrappers, module="sandbox", tree=None):
    """tree, when given, is the part of tool to check (compile_sandbox_problems)."""
    tree = tree or ast.parse((root / "tools/may_release" / tool).read_text())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == module + ".step"]
    blocks = [n.body for n in ast.walk(tree) if hasattr(n, "body") and isinstance(n.body, list)]
    stopped = [i + 1 < len(block) and ast.unparse(block[i + 1]) == "stop_all(log)"
               for block in blocks for i, statement in enumerate(block)
               if not isinstance(statement, (ast.If, ast.For, ast.While, ast.With, ast.Try, ast.FunctionDef,
                                             ast.ClassDef))
               and module + ".step(" in ast.unparse(statement)]
    tries = [n for n in ast.walk(tree) if isinstance(n, ast.Try) and
             any(module + ".teardown(log)" in ast.unparse(x) for x in n.finalbody)]
    others = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) in
              ("subprocess.run", "subprocess.Popen") and not (n.args and isinstance(n.args[0], ast.Call) and
                                                              ast.unparse(n.args[0].func) in wrappers)]
    if not calls or any(not (n.args and isinstance(n.args[0], ast.Call) and ast.unparse(n.args[0].func) in wrappers)
                        for n in calls) or len(stopped) != len(calls) or not all(stopped) or len(tries) != 1 or \
            module + ".setup(" not in ast.unparse(tree) or others:
        return [tool + ": the pull request's code does not run as the sandbox's unprivileged user alone, stopped after "
                "each step"]
    return []


# compile.py --sandbox (#65): build_sandboxed runs XcodeGen and xcodebuild only through mac_sandbox.step, each followed
# by stop_all(log), after mac_sandbox.setup; compile_native's sandbox branch calls it in a try whose finally tears the
# sandbox down, and returns: nothing after it builds as the runner user.
COMPILE_TOOL = "compile.py"


def compile_sandbox_problems(root):
    tree = ast.parse((root / "tools/may_release" / COMPILE_TOOL).read_text())
    build, native = function_source(tree, "build_sandboxed"), function_source(tree, "compile_native")
    branches = [n for n in ast.walk(native) if isinstance(n, ast.If) and ast.unparse(n.test) == "sandbox"] \
        if native else []
    refused = native is not None and any(isinstance(n, ast.If) and ast.unparse(n.test) == "sandbox and (not record)"
                                         for n in ast.walk(native))
    if build is None or len(branches) != 1 or not refused or not isinstance(branches[0].body[-1], ast.Return) or \
            "build_sandboxed(" not in ast.unparse(branches[0]) or "subprocess" in ast.unparse(build) or \
            "run(" in ast.unparse(build) or \
            sandboxed_tool_problems(root, COMPILE_TOOL, {"mac_sandbox.sandboxed"}, "mac_sandbox",
                                    ast.Module(body=[build, *branches[0].body], type_ignores=[])):
        return [COMPILE_TOOL + ": the pull request's code does not run as the sandbox's unprivileged user alone, "
                "stopped after each step"]
    return sandbox_problems(root, MAC_SANDBOX_TOOL)


# backend_unit.py silences the service's log before any pull request code (GitHub prints that log at teardown, and
# Postgres's defaults put failing statements, their detail and context in it): SILENCE_SQL exactly, each setting read
# back (SILENT), as check_toolchain's last call, and check_toolchain before any tool run_checks runs itself.
BACKEND_SILENCE_SQL = ("ALTER SYSTEM SET log_min_messages = 'panic'", "ALTER SYSTEM SET log_min_error_statement = 'panic'",
                       "ALTER SYSTEM SET log_checkpoints = off", "SELECT pg_reload_conf()")
BACKEND_SILENT = {"log_min_messages": "panic", "log_min_error_statement": "panic", "log_checkpoints": "off"}


def backend_unit_silence_problems(root):
    path = root / "tools/may_release" / BACKEND_TOOL
    tree = ast.parse(path.read_text())
    toolchain, silence, checks = (function_source(tree, name) for name in ("check_toolchain", "silence", "run_checks"))
    loops = [ast.unparse(n.iter) for n in ast.walk(silence) if isinstance(n, ast.For)] if silence else []
    first_tool = next((i for i, statement in enumerate(checks.body) if any(
        isinstance(n, ast.Call) and ast.unparse(n.func) in ("quiet", "value") for n in ast.walk(statement))),
        None) if checks else None
    toolchain_at = [i for i, statement in enumerate(checks.body)
                    if ast.unparse(statement) == "check_toolchain(env, logs['toolchain'])"] if checks else []
    if assigned_literal(path, "SILENCE_SQL") != BACKEND_SILENCE_SQL or assigned_literal(path, "SILENT") != BACKEND_SILENT \
            or toolchain is None or ast.unparse(toolchain.body[-1]) != "silence(env, log)" or \
            loops != ["SILENCE_SQL", "SILENT.items()"] or len(toolchain_at) != 1 or first_tool is None or \
            first_tool < toolchain_at[0]:
        return [BACKEND_TOOL + ": the Postgres service's log is not silenced (SILENCE_SQL, read back) before any pull "
                "request code"]
    return []

# May's web checks at an open may-app pull request head (web-tests-pr.yml, web_tests.py, web_tests_post.py): may-app's
# web/ (design system at its web pin, npm ci, vitest, the build), with the same admission, pull request check and
# environment as backend-unit-pr.yml, and its fetch plus --web (prepare.py: the design system at web/design-system.lock).
# It holds nothing that lane does not: the PR read token in the check alone, the two source-read keys in the fetch alone,
# the comment token in the post alone, and no secret or GitHub token on the checks' step (it runs the pull request's
# own install scripts, tests and build) or the cleanup. Pinned whole: dispatch with exactly pr_number and source_sha,
# read-only, Linux runners, no service, the pinned Node, nothing run but its seven commands, a 50-minute job timeout,
# and no artifact, step summary or carried value. web_tests.py prints only fixed lines, a stage's name and verdict
# from its own words, and integer test counts; web_tests_post.py only fixed lines, the pull request number and two
# counts (web_tests_print_problems).
WEB = "web-tests-pr.yml"
PREPARE_WEB_PR = PREPARE_ANDROID_PR + " --web"
WEB_RUN = 'python3 -I -S -B tools/may_release/web_tests.py --source-sha "$MAY_SOURCE_SHA" --record-outcome'
WEB_POST = ('python3 -I -S -B tools/may_release/web_tests_post.py --source-sha "$MAY_SOURCE_SHA" '
            '--pr-number "$MAY_PR_NUMBER"')
WEB_CLEANUP = ('rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" '
               '"$RUNNER_TEMP/may-web-design-system" "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-npm" '
               '"$RUNNER_TEMP/may-tools"')
WEB_RUNS = [GATE_COMPILE_PR + " --web-preview", BACKEND_NODE, GATE_CHECK_PULL + " --web-preview",
            PREPARE_WEB_PR, WEB_RUN, WEB_POST, WEB_CLEANUP]
WEB_STEP_NAMES = ["Install the pinned, checksum-verified Node",
                  "Check the pull request head and environment before fetching",
                  "Fetch the pull request head and the web design-system pin quietly",
                  "Run the web checks without any credential, printing only pass or fail and counts",
                  "Post the web failures on the may-app pull request, never in this log",
                  "Remove private source, logs, dependencies and the pinned Node"]
WEB_ENV = UNIT_INPUTS | {("GH_TOKEN", "${{ github.token }}")} | \
    {(name, "${{ secrets." + name + " }}") for name in UNIT_SECRETS}
WEB_RUN_NAME = "\nrun-name: 'May web checks for may-app #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'\non:\n"


@with_app_tokens("web-tests-pr.yml")
def web_tests_workflow_problems(text):
    name = WEB + ": "
    found = []
    if "services:" in text or "image:" in text or "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or \
            "GITHUB_OUTPUT" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text or "--export" in text or \
            "--platform ios" in text or "toolchain.py jdk" in text or \
            [job_text(text, job).count("    runs-on: ubuntu-24.04\n") for job in ("admission", "web")] != [1, 1] or \
            text.count("runs-on:") != 2:
        found.append(name + "is not the Linux web run with no service, artifact, step summary or carried value")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "run-name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, run-name, on, permissions, concurrency, jobs")
    if WEB_RUN_NAME not in text or text.count("run-name:") != 1:
        found.append(name + "run-name is not exactly the pull request number and head SHA")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string"]:
        found.append(name + "is not dispatched with exactly pr_number and source_sha")
    # One run at a time per pull request (16 Dec), as backend-unit-pr.yml.
    if "\nconcurrency:\n  group: may-web-tests-${{ inputs.pr_number }}\n  cancel-in-progress: false\n" not in text or \
            text.count("group:") != 1:
        found.append(name + "does not run one at a time per pull request in its own concurrency group")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            [job_text(text, job).count(JOB_PERMISSIONS) for job in ("admission", "web")] != [1, 1] or \
            text.count("permissions:") != 3:
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "web"]:
        found.append(name + "jobs are not exactly admission and web")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != WEB_RUNS or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + "runs something other than the gate, the Node install, the check, the fetch, the web "
                     "checks, the post and the cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "web")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["web"]]
    cleanup = steps["web"][-1][1] if steps["web"] else ""
    if leading != {"admission": ["uses", "id"], "web": ["uses"] + ["name"] * len(WEB_STEP_NAMES)} or \
            names != [""] + WEB_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append(name + "web's steps are not exactly the Node install, check, fetch, checks, post and an "
                     "always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "", 1)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 50\n" not in job_text(text, "web"):
        found.append(name + "sets a shell, defaults, a condition or a timeout other than web's 50 minutes")
    job = job_text(text, "web")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or \
            "    needs: admission\n" not in job or re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "web's environment is not the one admission chose, after admission")
    by_name = dict(steps["web"])
    node, check, fetch, checks, post, clean = (by_name.get(n, "") for n in WEB_STEP_NAMES)
    if secrets_in(text) != set(UNIT_SECRETS) or any(text.count("secrets." + n) != 1 for n in UNIT_SECRETS) or \
            secrets_in(fetch) != set(COMPILE_SECRETS) or secrets_in(check) != {PR_READ_SECRET} or \
            secrets_in(post) != {PR_COMMENT_SECRET} or \
            secrets_in(node + checks + clean) or "GH_TOKEN" in fetch + checks + post or \
            "env:" in node + clean or env_entries(checks) != [("MAY_SOURCE_SHA", "${{ inputs.source_sha }}")] or \
            sorted(env_entries(post)) != sorted(UNIT_INPUTS | {(PR_COMMENT_SECRET, "${{ secrets." + PR_COMMENT_SECRET + " }}")}) or \
            any(e not in WEB_ENV for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret or env entry other than the check's PR token, the fetch's two source-read keys, "
                     "the post's comment token and the dispatch's inputs")
    if "${{ inputs." in "\n".join(runs):
        found.append(name + "interpolates inputs into shell")
    return found


WEB_TOOL = "web_tests.py"
WEB_PRINT_VALUES = {"name", "verdict", "int(tests)", "int(passed)", "int(failed)", "int(skipped)"}
WEB_EXIT_CLASSES = {"WebTestsError", "StoreError"}
WEB_POST_TOOL = "web_tests_post.py"
WEB_POST_PRINT_VALUES = {"number", "int(total)", "int(errors)"}
WEB_POST_EXIT_CLASSES = {"GateDenial", "WebPostError", "CompilePrError", "DsCompileError", "StoreError"}
WEB_SUMMARY_VALUES = BACKEND_SUMMARY_VALUES


def web_tests_print_problems(root):
    found = quiet_tool_problems(root, WEB_TOOL, WEB_PRINT_VALUES, WEB_EXIT_CLASSES) + \
        quiet_tool_problems(root, WEB_POST_TOOL, WEB_POST_PRINT_VALUES, WEB_POST_EXIT_CLASSES,
                            {"GITHUB_STEP_SUMMARY": "write_summary"})
    tree = ast.parse((root / "tools/may_release" / WEB_POST_TOOL).read_text())
    lines, writer = function_source(tree, "summary_lines"), function_source(tree, "write_summary")
    values = [ast.unparse(v.value) for n in ast.walk(lines) for v in getattr(n, "values", [])
              if isinstance(n, ast.JoinedStr) and isinstance(v, ast.FormattedValue)] if lines else None
    loop = [n for n in ast.walk(lines) if isinstance(n, ast.For)] if lines else []
    words = assigned_literal(root / "tools/may_release" / WEB_POST_TOOL, "WORDS")
    if values is None or not set(values) <= WEB_SUMMARY_VALUES or \
            [ast.unparse(n.target) + " in " + ast.unparse(n.iter) for n in loop] != ["name in STAGES"] or \
            writer is None or [a.arg for a in writer.args.args] != ["lines"] or \
            not isinstance(words, dict) or not all(isinstance(w, str) for w in words.values()):
        found.append(WEB_POST_TOOL + ": the step summary formats something other than fixed words, stage names and "
                     "counts")
    return found


# The schedules (android-ci-schedule.yml, android_ci_schedule.py; backend-ci-schedule.yml, backend_ci_schedule.py) each
# dispatch their lane's workflow (android-unit-pr.yml, backend-unit-pr.yml) for at most one may-app head a run. Each is
# pinned whole by the same rules (SCHEDULES): the schedule and a bare dispatch as its only triggers, one run at a time,
# admission with no environment then pick in the environment admission chose, actions: write in pick alone, and no step
# holding both credentials: GITHUB_TOKEN in runs and dispatch, the PR read token in pick alone, nothing in the cleanup.
# Each tool's one write is control_dispatch, which refuses any path but its lane's dispatches before it sends anything.
SCHEDULE_CRON = '  schedule:\n    - cron: "*/15 * * * *"\n  workflow_dispatch:\npermissions:'
# The weekly release fires hourly on Thursday and Friday (weekly_release.py decides each time), not every 15 minutes.
SCHEDULE_CRONS = {"weekly-release.yml": '  schedule:\n    - cron: "7 * * * 4,5"\n  workflow_dispatch:\npermissions:'}
SCHEDULE_PICK_PERMISSIONS = "    permissions:\n      contents: read\n      actions: write\n    steps:\n"
SCHEDULE_PRINT_VALUES = {"int(count)", "int(looked)", "int(number)", "sha"}
SCHEDULE_EXIT_CLASSES = {"GateDenial", "ScheduleError"}
# workflow: (its tool, its concurrency group, its carried-state folder, its step names, the lane's run-name as the tool
# formats it, the lane's dispatches endpoint)
SCHEDULES = {
    "android-ci-schedule.yml": (
        "android_ci_schedule.py", "may-android-ci-schedule", "may-android-ci",
        ["List the unit runs of the last 30 days, with no may-app credential",
         "Pick the latest-updated may-app head touching Android with no run yet, with no GitHub token",
         "Dispatch the unit suites for the picked head, with no may-app credential",
         "Remove the carried numbers"],
        "May Android unit suites for may-app #{number} at {sha}", "actions/workflows/android-unit-pr.yml/dispatches"),
    "backend-ci-schedule.yml": (
        "backend_ci_schedule.py", "may-backend-ci-schedule", "may-backend-ci",
        ["List the backend runs of the last 30 days, with no may-app credential",
         "Pick the latest-updated may-app head touching the backend with no run yet, with no GitHub token",
         "Dispatch the backend checks for the picked head, with no may-app credential",
         "Remove the carried numbers"],
        "May backend checks for may-app #{number} at {sha}", "actions/workflows/backend-unit-pr.yml/dispatches"),
    # 15 Dec: web-tests-pr.yml had no schedule, so its checks ran only when someone dispatched them by hand.
    "web-ci-schedule.yml": (
        "web_ci_schedule.py", "may-web-ci-schedule", "may-web-ci",
        ["List the web runs of the last 30 days, with no may-app credential",
         "Pick the latest-updated may-app head touching web or contracts with no run yet, with no GitHub token",
         "Dispatch the web checks for the picked head, with no may-app credential",
         "Remove the carried numbers"],
        "May web checks for may-app #{number} at {sha}", "actions/workflows/web-tests-pr.yml/dispatches"),
    # 16 Dec: ios-core-pr.yml had no schedule either (may-app #1329 broke a MayCore test on main unseen).
    "ios-core-schedule.yml": (
        "ios_core_schedule.py", "may-ios-core-schedule", "may-ios-core-ci",
        ["List the iOS core runs of the last 30 days, with no may-app credential",
         "Pick the latest-updated may-app head touching MayCore or what its tests read with no run yet, with no GitHub token",
         "Dispatch the iOS core suite for the picked head, with no may-app credential",
         "Remove the carried numbers"],
        "May iOS core suite for may-app #{number} at {sha}", "actions/workflows/ios-core-pr.yml/dispatches"),
    "ds-tests-schedule.yml": (
        "ds_tests_schedule.py", "may-ds-tests-schedule", "may-ds-tests-ci",
        ["List the design-system test runs of the last 30 days, with no design-system credential",
         "Pick the oldest may-design-system head with no run yet, with no GitHub token",
         "Dispatch the design-system tests for the picked head, with no design-system credential",
         "Remove the carried numbers"],
        "May DS tests for may-design-system #{number} at {sha}", "actions/workflows/ds-tests-pr.yml/dispatches"),
    # 30 Oct: May Playground's weekly store release, iOS then Android, each still approved by hand.
    "weekly-release.yml": (
        "weekly_release.py", "may-weekly-release", "may-weekly-release",
        ["List the store runs, with no may-app credential",
         "Find this week's cut of may-app main, with no GitHub token",
         "Dispatch the next store build for the cut, with no may-app credential",
         "Remove the carried numbers"],
        "May Playground · {platform} · build {number} at {sha}", "actions/workflows/store-release-draft.yml/dispatches"),
}
# The pull-request read token each schedule's pick holds (may-app's, unless named here).
SCHEDULE_READ_SECRETS = {"ds-tests-schedule.yml": "MAY_DS_PR_READ_TOKEN"}
SCHEDULE = "android-ci-schedule.yml"
SCHEDULE_TOOL = SCHEDULES[SCHEDULE][0]
SCHEDULE_DISPATCH = SCHEDULES[SCHEDULE][5]
BACKEND_SCHEDULE = "backend-ci-schedule.yml"
WEB_SCHEDULE = "web-ci-schedule.yml"
IOS_CORE_SCHEDULE = "ios-core-schedule.yml"
WEEKLY_RELEASE = "weekly-release.yml"


def schedule_workflow_problems(workflow, text):
    tool, group, carried, step_names, _, _ = SCHEDULES[workflow]
    lane = SCHEDULES[workflow][5].split("/")[2]
    name = workflow + ": "
    found = []
    if "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text or \
            [job_text(text, job).count("    runs-on: ubuntu-24.04\n") for job in ("admission", "pick")] != [1, 1] or \
            text.count("runs-on:") != 2:
        found.append(name + "is not the Linux schedule with no artifact, step summary or carried environment")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["schedule", "workflow_dispatch"] or \
            SCHEDULE_CRONS.get(workflow, SCHEDULE_CRON) not in text or \
            text.count("cron:") != 1 or re.search(r"(?m)^    (inputs|types|branches):", trigger):
        found.append(name + ("is not scheduled hourly on Thursday and Friday" if workflow in SCHEDULE_CRONS else
                             "is not scheduled every 15 minutes") + " and dispatched with no input, only")
    if f"\nconcurrency:\n  group: {group}\n  cancel-in-progress: false\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group, never cancelling a run")
    writes = re.findall(r"(?m)^\s+[\w-]+:\s*write\b", text)
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or text.count("permissions:") != 3 or \
            job_text(text, "admission").count(JOB_PERMISSIONS) != 1 or writes != ["      actions: write"] or \
            SCHEDULE_PICK_PERMISSIONS not in job_text(text, "pick"):
        found.append(name + "permissions are not read-only but for actions: write in pick alone")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "pick"]:
        found.append(name + "jobs are not exactly admission and pick")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    expected = [f"python3 -I -S -B tools/may_release/{tool} {step}" for step in ("admit", "runs", "pick", "dispatch")] + \
        [f'rm -rf -- "$RUNNER_TEMP/{carried}"']
    if runs != expected or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + f"runs something other than {tool}'s admit, runs, pick and dispatch, and the cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "pick")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["pick"]]
    cleanup = steps["pick"][-1][1] if steps["pick"] else ""
    if leading != {"admission": ["uses", "id"], "pick": ["uses"] + ["name"] * len(step_names)} or \
            names != [""] + step_names or "\n        if: always()\n" not in cleanup or \
            uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append(name + "pick's steps are not exactly runs, pick, dispatch and an always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "", 1)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 10\n" not in job_text(text, "pick"):
        found.append(name + "sets a shell, defaults, a condition or a timeout other than pick's 10 minutes")
    job = job_text(text, "pick")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or \
            "    needs: admission\n" not in job or re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "pick's environment is not the one admission chose, after admission")
    by_name = dict(steps["pick"])
    listed, picked, dispatched, clean = (by_name.get(n, "") for n in step_names)
    gate = steps["admission"][1][1] if len(steps["admission"]) > 1 else ""
    token = [("GH_TOKEN", "${{ github.token }}")]
    read_secret = SCHEDULE_READ_SECRETS.get(workflow, PR_READ_SECRET)
    if secrets_in(text) != {read_secret} or text.count("secrets." + read_secret) != 1 or \
            env_entries(picked) != [(read_secret, "${{ secrets." + read_secret + " }}")] or \
            env_entries(listed) != token or env_entries(dispatched) != token or env_entries(gate) != token or \
            "env:" in clean or text.count("github.token") != 3 or re.search(r"(?m)^(    )?env:", text) or \
            "${{ inputs." in text:
        found.append(name + "a step holds a credential other than GITHUB_TOKEN in admit, runs and dispatch and the PR "
                     "read token in pick alone")
    if lane not in text.partition("\non:\n")[0]:
        found.append(name + f"does not name the workflow it dispatches ({lane})")
    return found


@with_app_tokens("android-ci-schedule.yml")
def android_ci_schedule_workflow_problems(text):
    return schedule_workflow_problems(SCHEDULE, text)


@with_app_tokens("backend-ci-schedule.yml")
def backend_ci_schedule_workflow_problems(text):
    return schedule_workflow_problems(BACKEND_SCHEDULE, text)


@with_app_tokens("web-ci-schedule.yml")
def web_ci_schedule_workflow_problems(text):
    return schedule_workflow_problems(WEB_SCHEDULE, text)


@with_app_tokens("ios-core-schedule.yml")
def ios_core_schedule_workflow_problems(text):
    return schedule_workflow_problems(IOS_CORE_SCHEDULE, text)


def schedule_tool_problems(root, workflow):
    tool, _, _, _, run_name, dispatch_path = SCHEDULES[workflow]
    lane = dispatch_path.split("/")[2]
    path = root / "tools/may_release" / tool
    found = quiet_tool_problems(root, tool, SCHEDULE_PRINT_VALUES, SCHEDULE_EXIT_CLASSES, {"GITHUB_OUTPUT": "admit"})
    tree = ast.parse(path.read_text())
    if assigned_literal(path, "RUN_NAME") != run_name:
        found.append(tool + f": RUN_NAME is not {lane}'s run-name")
    if assigned_literal(path, "DISPATCH_PATH") != dispatch_path:
        found.append(tool + f": DISPATCH_PATH is not {lane}'s dispatches endpoint")
    # Every request that sends a body or names a method is control_dispatch's, which compares its path first.
    dispatch = function_source(tree, "control_dispatch")
    senders = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and called_name(n.func) == "Request" and
               any(k.arg in ("data", "method") for k in n.keywords)]
    first = dispatch.body[2] if dispatch and len(dispatch.body) > 2 else None
    if dispatch is None or len(senders) != 1 or senders[0] not in list(ast.walk(dispatch)) or \
            not isinstance(first, ast.If) or ast.unparse(first.test) != "path != DISPATCH_PATH" or \
            not isinstance(first.body[0], ast.Raise) or \
            "f'{API}/repos/{CONTROL_REPO}/{DISPATCH_PATH}'" not in ast.unparse(senders[0]) or \
            any(isinstance(n, ast.Call) and called_name(n.func) in ("urlopen", "Request") and n not in list(ast.walk(dispatch))
                and any(k.arg in ("data", "method") for k in n.keywords) for n in ast.walk(tree)):
        found.append(tool + f": a request writes somewhere other than control_dispatch's {lane} dispatch")
    return found


def android_ci_schedule_tool_problems(root):
    return schedule_tool_problems(root, SCHEDULE)


def backend_ci_schedule_tool_problems(root, workflow=BACKEND_SCHEDULE):
    found = schedule_tool_problems(root, workflow)
    # Its may-app reads go through android_ci_schedule.app_get (pinned above), never a reader of its own.
    tree = ast.parse((root / "tools/may_release" / SCHEDULES[workflow][0]).read_text())
    if function_source(tree, "app_get") is not None or "APP_REPO}/" in ast.unparse(tree):
        found.append(SCHEDULES[workflow][0] + ": reads may-app other than through android_ci_schedule.app_get")
    return found


def web_ci_schedule_tool_problems(root):
    return backend_ci_schedule_tool_problems(root, WEB_SCHEDULE)


def ios_core_schedule_tool_problems(root):
    return backend_ci_schedule_tool_problems(root, IOS_CORE_SCHEDULE)


# The checks pump (checks-pump.yml, checks_pump.py; 15 Dec): GitHub starts this repository's scheduled runs only a few
# times a day, so the pump dispatches the pull-request schedules every 15 minutes and then itself. It is pinned whole:
# its cron and a bare dispatch as its only triggers, one run at a time, one job with GITHUB_TOKEN alone and actions:
# write, no environment, secret or pull request code, exactly one run line, and a tool whose one kind of write is
# pump_dispatch, which refuses any path but a schedule's or its own dispatches before it sends anything.
PUMP = "checks-pump.yml"
PUMP_TOOL = "checks_pump.py"
PUMP_SCHEDULES = ("android-ci-schedule.yml", "backend-ci-schedule.yml", "web-ci-schedule.yml", "ios-core-schedule.yml",
                  "ds-tests-schedule.yml")
PUMP_RUN = "python3 -I -S -B tools/may_release/checks_pump.py"


def checks_pump_workflow_problems(text):
    name = PUMP + ": "
    found = []
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["schedule", "workflow_dispatch"] or text.count("cron:") != 1 or \
            re.search(r"(?m)^    (inputs|types|branches):", trigger):
        found.append(name + "is not its cron and a bare dispatch, only")
    if "\nconcurrency:\n  group: may-checks-pump\n  cancel-in-progress: false\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group, never cancelling a run")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["pump"]:
        found.append(name + "jobs are not exactly pump")
    writes = re.findall(r"(?m)^\s+[\w-]+:\s*write\b", text)
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or text.count("permissions:") != 2 or \
            writes != ["      actions: write"]:
        found.append(name + "permissions are not read-only but for the pump's actions: write")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != [PUMP_RUN] or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text) or uses_in(text) != [CHECKOUT]:
        found.append(name + "runs something other than checks_pump.py after the checkout")
    if secrets_in(text) or "secrets." in text or text.count("github.token") != 1 or \
            re.search(r"(?m)^\s*(environment|defaults|shell|if|continue-on-error|services|container):", text) or \
            "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or \
            "${{ inputs." in text or "    timeout-minutes: 350\n" not in text or text.count("timeout-minutes:") != 1 or \
            text.count("runs-on: ubuntu-24.04") != 1:
        found.append(name + "holds something other than GITHUB_TOKEN on one Linux runner for at most 350 minutes")
    return found


def checks_pump_tool_problems(root):
    path = root / "tools/may_release" / PUMP_TOOL
    tree = ast.parse(path.read_text())
    found = quiet_tool_problems(root, PUMP_TOOL, {"int(rounds)", "int(dispatched)", "int(waiting)", "int(refused)"},
                                SCHEDULE_EXIT_CLASSES)
    if assigned_literal(path, "SCHEDULES") != PUMP_SCHEDULES or assigned_literal(path, "PUMP") != PUMP:
        found.append(PUMP_TOOL + ": SCHEDULES or PUMP is not the four pull-request schedules and the pump")
    dispatch = function_source(tree, "pump_dispatch")
    senders = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and called_name(n.func) == "Request" and
               any(k.arg in ("data", "method") for k in n.keywords)]
    first = dispatch.body[1] if dispatch and len(dispatch.body) > 1 else None
    if dispatch is None or len(senders) != 1 or senders[0] not in list(ast.walk(dispatch)) or \
            not isinstance(first, ast.If) or "path not in" not in ast.unparse(first.test) or \
            not isinstance(first.body[0], ast.Raise):
        found.append(PUMP_TOOL + ": a request writes somewhere other than pump_dispatch's checked dispatch")
    return found


# TestFlight beta feedback (testflight-feedback.yml, testflight_feedback.py; coordinator, 27 Oct). Each submission's
# content goes to a private may-app issue and its screenshots to private may-renders, never to this public log, so
# the workflow is pinned whole: hourly and by a bare dispatch alone, one run at a time, read-only permissions,
# admission with no environment then feedback in the one admission chose, no pull request code, and each credential
# in its own step alone: the issues token in known and file, the dedicated App Store Connect key (its ID a variable)
# with the issuer in read, the may-renders deploy key in store, nothing in the cleanup.
FEEDBACK = "testflight-feedback.yml"
FEEDBACK_TOOL = "testflight_feedback.py"
FEEDBACK_CRON = '  schedule:\n    - cron: "41 * * * *"\n  workflow_dispatch:\npermissions:'
FEEDBACK_JOB_PERMISSIONS = "    permissions:\n      contents: read\n    steps:\n"
FEEDBACK_CLEANUP = 'rm -rf -- "$RUNNER_TEMP/may-testflight" "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-publish-git"'
FEEDBACK_STEPS = ["List the submissions already filed, with no App Store Connect key",
                  "Read new feedback from App Store Connect, with no GitHub token",
                  "Store the screenshots in may-renders, with its deploy key alone",
                  "File each new submission as a may-app issue, never in this log",
                  "Remove the feedback"]
FEEDBACK_ENV = {
    FEEDBACK_STEPS[0]: [("MAY_APP_ISSUES_TOKEN", "${{ secrets.MAY_APP_ISSUES_TOKEN }}")],
    FEEDBACK_STEPS[1]: [("MAY_ASC_FEEDBACK_KEY_BASE64", "${{ secrets.MAY_ASC_FEEDBACK_KEY_BASE64 }}"),
                        ("MAY_ASC_FEEDBACK_KEY_ID", "${{ vars.MAY_ASC_FEEDBACK_KEY_ID }}"),
                        ("MAY_ASC_ISSUER_ID", "${{ secrets.MAY_ASC_ISSUER_ID }}")],
    FEEDBACK_STEPS[2]: [("MAY_APP_RENDERS_WRITE_KEY", "${{ secrets.MAY_APP_RENDERS_WRITE_KEY }}")],
    FEEDBACK_STEPS[3]: [("MAY_APP_ISSUES_TOKEN", "${{ secrets.MAY_APP_ISSUES_TOKEN }}")],
    FEEDBACK_STEPS[4]: [],
}
FEEDBACK_PRINT_VALUES = {"len(ids)", "len(found)", "len(records)", "len(found) - len(records)", "skipped_images", "count",
                         "filed"}
FEEDBACK_EXIT_CLASSES = {"GateDenial", "FeedbackError", "DsCompileError", "PublishError", "StoreError"}
FEEDBACK_CALLS = (("GET", r"/repos/May-Assistant/may-app/issues\?labels=testflight-feedback&state=all&per_page=100"
                          r"&page=(?:[1-9]|10)"),
                  ("POST", r"/repos/May-Assistant/may-app/issues"))


@with_app_tokens(FEEDBACK)
def testflight_feedback_workflow_problems(text):
    name, found = FEEDBACK + ": ", []
    if "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text or \
            [job_text(text, job).count("    runs-on: ubuntu-24.04\n") for job in ("admission", "feedback")] != [1, 1] or \
            text.count("runs-on:") != 2:
        found.append(name + "is not the Linux feedback lane with no artifact, step summary or carried environment")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["schedule", "workflow_dispatch"] or FEEDBACK_CRON not in text or \
            text.count("cron:") != 1 or re.search(r"(?m)^    (inputs|types|branches):", trigger) or "${{ inputs." in text:
        found.append(name + "is not hourly at :41 and dispatched with no input, only")
    if "\nconcurrency:\n  group: may-testflight-feedback\n  cancel-in-progress: false\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group, never cancelling a run")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or text.count("permissions:") != 3 or \
            job_text(text, "admission").count(JOB_PERMISSIONS) != 1 or \
            FEEDBACK_JOB_PERMISSIONS not in job_text(text, "feedback") or re.search(r"(?m)^\s+[\w-]+:\s*write\b", text):
        found.append(name + "permissions are not read-only everywhere")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "feedback"]:
        found.append(name + "jobs are not exactly admission and feedback")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    expected = [f"python3 -I -S -B tools/may_release/{FEEDBACK_TOOL} {step}"
                for step in ("admit", "known", "read", "store", "file")] + [FEEDBACK_CLEANUP]
    if runs != expected or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + f"runs something other than {FEEDBACK_TOOL}'s admit, known, read, store and file, and the "
                     "cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "feedback")}
    names = [step for step, _ in steps["feedback"]]
    cleanup = steps["feedback"][-1][1] if steps["feedback"] else ""
    if names != [""] + FEEDBACK_STEPS or "\n        if: always()\n" not in cleanup or uses_in(text) != [CHECKOUT, CHECKOUT]:
        found.append(name + "feedback's steps are not exactly known, read, store, file and an always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "", 1)) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 15\n" not in job_text(text, "feedback"):
        found.append(name + "sets a shell, defaults, a condition or a timeout other than feedback's 15 minutes")
    job = job_text(text, "feedback")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or "    needs: admission\n" not in job or \
            re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + "feedback's environment is not the one admission chose, after admission")
    by_name = dict(steps["feedback"])
    gate = steps["admission"][1][1] if len(steps["admission"]) > 1 else ""
    if any(env_entries(by_name.get(step, "")) != entries for step, entries in FEEDBACK_ENV.items()) or \
            env_entries(gate) != [("GH_TOKEN", "${{ github.token }}")] or text.count("github.token") != 1 or \
            secrets_in(text) != {"MAY_APP_ISSUES_TOKEN", "MAY_ASC_FEEDBACK_KEY_BASE64", "MAY_ASC_ISSUER_ID",
                                 "MAY_APP_RENDERS_WRITE_KEY"} or text.count("vars.") != 1 or \
            re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a step holds a credential other than its own: the issues token in known and file, the "
                     "feedback key and issuer in read, the may-renders write key in store")
    return found


def testflight_feedback_tool_problems(root):
    path = root / "tools/may_release" / FEEDBACK_TOOL
    found = quiet_tool_problems(root, FEEDBACK_TOOL, FEEDBACK_PRINT_VALUES, FEEDBACK_EXIT_CLASSES, {"GITHUB_OUTPUT": "admit"})
    if assigned_literal(path, "ALLOWED_CALLS") != FEEDBACK_CALLS:
        found.append(FEEDBACK_TOOL + ": its GitHub calls are not exactly the label's issues and a new issue")
    if assigned_literal(path, "RELEASE_KEY_ID") != "23VX669FGY" or \
            "key_id == RELEASE_KEY_ID" not in ast.unparse(function_source(ast.parse(path.read_text()), "asc_key") or ast.Pass()):
        found.append(FEEDBACK_TOOL + ": it does not refuse the release key (23VX669FGY) as its feedback key")
    tree = ast.parse(path.read_text())
    if any(isinstance(n, ast.Constant) and n.value in ("DELETE", "PATCH", "PUT") for n in ast.walk(tree)):
        found.append(FEEDBACK_TOOL + ": it names a method that deletes or changes feedback or an issue")
    return found


# The design system's own suites at a may-design-system pull request head (ds-tests-pr.yml, ds_tests.py; Samuel, 28
# Oct), dispatched by ds-tests-schedule.yml (ds_tests_schedule.py, pinned with the other schedules above).
# may-design-system is private and this repository public, so the workflow is pinned whole, job by job and step by
# step: dispatch with exactly pr_number and source_sha, read-only permissions, admission then pull, swift and android
# in the environment admission chose (may-ds-renders), the read token minted in pull alone and the comment token in post
# alone, the read key in each suite's fetch alone and nothing else secret in the suites' jobs, each suite's only upload
# its sealed record (one day), the decrypt key in open alone, and no step summary or carried value. ds_tests.py prints
# only fixed lines, its inputs and counts.
DS_TESTS = "ds-tests-pr.yml"
DS_TESTS_SCHEDULE = "ds-tests-schedule.yml"
DS_TESTS_TOOL = "ds_tests.py"
_DSI = {"sha": ("MAY_DS_SHA", "${{ inputs.source_sha }}"), "pr": ("MAY_DS_PR", "${{ inputs.pr_number }}")}
_DS_GATE = 'python3 -I -S -B tools/may_release/gate.py --action ds-compile --source-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"'
_DS_FETCH = ("Fetch the exact design-system commit quietly", None,
             [_DSI["sha"], _DSI["pr"], ("MAY_DS_READ_KEY", "${{ secrets.MAY_DS_READ_KEY }}")],
             'python3 -I -S -B tools/may_release/ds_compile.py fetch --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"')
_DS_AGE = ("Install pinned age, before any pull request code", None, [],
           "python3 -I -S -B tools/may_release/toolchain.py age")


def _ds_suite_steps(suite, title, extra, cleanup):
    return extra + [_DS_AGE, _DS_FETCH,
                    (f"Run the {title} suite without any credential, printing only pass or fail and counts", None,
                     [_DSI["sha"]], f'python3 -I -S -B tools/may_release/ds_tests.py {suite} --ds-sha "$MAY_DS_SHA"'),
                    (f"Seal the {title} record for the post job, with no secret", None,
                     [_DSI["sha"], ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}")],
                     f'python3 -I -S -B tools/may_release/ds_tests.py seal --suite {suite} --ds-sha "$MAY_DS_SHA"'),
                    (f"Hand over only the sealed {title} record", UPLOAD_ARTIFACT, [], None),
                    (f"Fail if the {title} suite did not pass", None, [],
                     f"python3 -I -S -B tools/may_release/ds_tests.py verdict --suite {suite}"),
                    (cleanup[0], None, [], cleanup[1])]


# The suites, each in its own job with its sealed record (tokens and web: coordinator, 30 Oct, with the pinned Node), and
# each job's result as the post job reads it.
_DS_SUITES = ("swift", "android", "tokens", "web", "prototype")
_DS_RESULTS = [(f"MAY_{suite.upper()}_RESULT", f"${{{{ needs.{suite}.result }}}}") for suite in _DS_SUITES]
# The early job (coordinator, 22 Dec): the suites with no Mac, posted as soon as they end, Swift shown still running.
_DS_EARLY = tuple(suite for suite in _DS_SUITES if suite != "swift")
_DS_OPEN = ("Decrypt and check the suite records", None,
            [_DSI["sha"], ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}"),
             ("MAY_RENDERS_DECRYPT_KEY", "${{ secrets.MAY_RENDERS_DECRYPT_KEY }}")],
            'python3 -I -S -B tools/may_release/ds_tests.py open --ds-sha "$MAY_DS_SHA"')
_DS_REMOVE_RECORDS = ("Remove the decrypted records", None, [],
                      'rm -rf -- "$RUNNER_TEMP/may-ds-private" "$RUNNER_TEMP/may-ds-tests-download" "$RUNNER_TEMP/may-tools"')
_DS_NODE = ("Install the pinned, checksum-verified Node", None, [], "python3 -I -S -B tools/may_release/toolchain.py node")
_DS_NODE_CLEANUP = ("Remove the design-system checkout, logs, npm cache and the pinned Node",
                    'rm -rf -- "$RUNNER_TEMP/may-ds-source" "$RUNNER_TEMP/may-ds-private" "$RUNNER_TEMP/may-ds-npm" '
                    '"$RUNNER_TEMP/may-ds-tests-sealed" "$RUNNER_TEMP/may-tools"')


# job: (runs-on, needs, timeout, [(step name, uses, env entries, run)]) after the checkout (and, in pull and post, the
# mint, which unminted takes out first).
DS_TESTS_JOBS = {
    "admission": ("ubuntu-24.04", None, None, [("", None, [("GH_TOKEN", "${{ github.token }}"), _DSI["sha"], _DSI["pr"]],
                                                _DS_GATE)]),
    "pull": ("ubuntu-24.04", "admission", 10, [
        ("Check the design-system pull request head and environment before fetching", None,
         [("GH_TOKEN", "${{ github.token }}"), ("MAY_DS_PR_READ_TOKEN", "${{ secrets.MAY_DS_PR_READ_TOKEN }}"), _DSI["sha"],
          _DSI["pr"]], _DS_GATE + " --check-pull")]),
    "swift": ("macos-15", "[admission, pull]", 75, _ds_suite_steps("swift", "Swift", [], (
        "Remove the design-system checkout, logs and products",
        'rm -rf -- "$RUNNER_TEMP/may-ds-source" "$RUNNER_TEMP/may-ds-private" "$RUNNER_TEMP/may-ds-tests-derived" '
        '"$RUNNER_TEMP/may-ds-packages" "$RUNNER_TEMP/may-ds-tests-sealed" "$RUNNER_TEMP/may-tools"'))),
    "android": ("ubuntu-24.04", "[admission, pull]", 75, _ds_suite_steps("android", "Android", [
        ("Install the pinned, checksum-verified JDK", None, [], "python3 -I -S -B tools/may_release/toolchain.py jdk")], (
        "Remove the design-system checkout, logs, Gradle home and the pinned JDK",
        'rm -rf -- "$RUNNER_TEMP/may-ds-source" "$RUNNER_TEMP/may-ds-private" "$RUNNER_TEMP/may-ds-gradle" '
        '"$RUNNER_TEMP/may-ds-tests-sealed" "$RUNNER_TEMP/may-tools"'))),
    "tokens": ("ubuntu-24.04", "[admission, pull]", 20, _ds_suite_steps("tokens", "tokens", [_DS_NODE], _DS_NODE_CLEANUP)),
    "web": ("ubuntu-24.04", "[admission, pull]", 30, _ds_suite_steps("web", "web", [_DS_NODE], _DS_NODE_CLEANUP)),
    "prototype": ("ubuntu-24.04", "[admission, pull]", 30, _ds_suite_steps("prototype", "prototype", [_DS_NODE],
                                                                           _DS_NODE_CLEANUP)),
    "early": ("ubuntu-24.04", "[admission, android, tokens, web, prototype]", 10, [
        ("Install pinned age", None, [], "python3 -I -S -B tools/may_release/toolchain.py age"),
        *[("", DOWNLOAD_ARTIFACT, [], None)] * len(_DS_EARLY),
        _DS_OPEN,
        ("Post the finished suites' results on the design-system pull request, never in this log", None,
         [_DSI["sha"], _DSI["pr"], ("MAY_DS_PR_COMMENT_TOKEN", "${{ secrets.MAY_DS_PR_COMMENT_TOKEN }}"),
          *[r for r in _DS_RESULTS if r[0] != "MAY_SWIFT_RESULT"]],
         'python3 -I -S -B tools/may_release/ds_tests.py post --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR" --early'),
        _DS_REMOVE_RECORDS]),
    "post": ("ubuntu-24.04", "[admission, swift, android, tokens, web, prototype, early]", 10, [
        ("Install pinned age", None, [], "python3 -I -S -B tools/may_release/toolchain.py age"),
        *[("", DOWNLOAD_ARTIFACT, [], None)] * len(_DS_SUITES),
        _DS_OPEN,
        ("Set the may-ds-tests commit status on the design-system head, with counts alone", None,
         [_DSI["sha"], ("MAY_DS_STATUS_TOKEN", "${{ secrets.MAY_DS_STATUS_TOKEN }}"), *_DS_RESULTS],
         'python3 -I -S -B tools/may_release/ds_tests.py status --ds-sha "$MAY_DS_SHA"'),
        ("Post every suite's result on the design-system pull request, never in this log", None,
         [_DSI["sha"], _DSI["pr"], ("MAY_DS_PR_COMMENT_TOKEN", "${{ secrets.MAY_DS_PR_COMMENT_TOKEN }}"), *_DS_RESULTS],
         'python3 -I -S -B tools/may_release/ds_tests.py post --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"'),
        _DS_REMOVE_RECORDS]),
}
DS_TESTS_PRINT_VALUES = {"suite", "verdict", "total", "failed", "skipped", "len(found)", "number", "state",
                         "'passed' if passed else 'failed'"}
DS_TESTS_EXIT_CLASSES = {"GateDenial", "DsTestsError", "DsCompileError", "StoreError"}


@with_app_tokens(DS_TESTS)
def ds_tests_workflow_problems(text):
    name, found = DS_TESTS + ": ", []
    if "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text or "--export" in text:
        found.append(name + "writes a step summary or carries an environment")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "run-name", "on", "permissions", "concurrency", "jobs"] or \
            "\nrun-name: 'May DS tests for may-design-system #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'\n" \
            not in text:
        found.append(name + "top-level keys or run-name are not exactly as ds_tests_schedule.py reads them")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number", "source_sha"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string"]:
        found.append(name + "is not dispatched with exactly pr_number and source_sha")
    if "\nconcurrency:\n  group: may-ds-tests-${{ inputs.pr_number }}\n  cancel-in-progress: false\n" not in text or \
            text.count("group:") != 1:
        found.append(name + "does not run one at a time per pull request in its own concurrency group, never cancelling a run")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r"(?m)^\s+[\w-]+:\s*write\b", text) or \
            any(job_text(text, job).count(JOB_PERMISSIONS) != 1 for job in DS_TESTS_JOBS):
        found.append(name + "permissions are not read-only everywhere")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != list(DS_TESTS_JOBS):
        found.append(name + "jobs are not exactly admission, pull, swift, android, tokens, web, prototype, early and post")
    for job, (runner, needs, timeout, expected) in DS_TESTS_JOBS.items():
        header, steps = job_steps(text, job)
        body = job_text(text, job)
        if f"    runs-on: {runner}\n" not in header or \
                (needs is None) != ("    needs:" not in header) or (needs and f"    needs: {needs}\n" not in header) or \
                (timeout is None) != ("timeout-minutes:" not in header) or \
                (timeout and f"    timeout-minutes: {timeout}\n" not in header) or \
                (job != "admission") != ("    environment: ${{ needs.admission.outputs.environment }}\n" in header) or \
                (job == "admission" and re.search(r"(?m)^    environment:", header)):
            found.append(name + f"job {job}'s runner, needs, timeout or environment is not as pinned")
        condition = "    if: ${{ !cancelled() && needs.admission.result == 'success' }}\n"
        if (job in ("early", "post")) != (condition in header) or \
                re.search(r"(?m)^    if:", header.replace(condition, "")):
            found.append(name + f"job {job} runs on a condition other than post's (its suites finished)")
        if not steps or uses_in(steps[0][1]) != [CHECKOUT] or "persist-credentials: false" not in steps[0][1]:
            found.append(name + f"job {job} does not start with the pinned checkout, without credentials")
            continue
        actual = [(step, (uses_in(chunk) or [None])[0], env_entries(chunk), (run_commands(chunk) or [None])[0])
                  for step, chunk in steps[1:]]
        if actual != expected:
            found.append(name + f"job {job}'s steps, their environments or commands are not exactly as pinned")
        for step, chunk in steps[1:]:
            cond = step_condition(chunk)
            if cond not in (None, "always()") or (cond == "always()") != step.startswith("Remove "):
                found.append(name + f"job {job} has a step condition other than the cleanup's always()")
            if "continue-on-error" in chunk and DOWNLOAD_ARTIFACT not in chunk:
                found.append(name + f"job {job} lets a step other than a download fail quietly")
    for suite in _DS_SUITES:
        upload = next((c for s, c in job_steps(text, suite)[1] if UPLOAD_ARTIFACT in c), "")
        if f"          name: may-ds-tests-{suite}-${{{{ github.run_attempt }}}}\n" not in upload or \
                f"          path: ${{{{ runner.temp }}}}/may-ds-tests-sealed/{suite}.age\n" not in upload or \
                "          retention-days: 1\n" not in upload or "          if-no-files-found: ignore\n" not in upload:
            found.append(name + f"{suite}'s upload is not its sealed record alone, kept one day")
    for job, suites in (("early", _DS_EARLY), ("post", _DS_SUITES)):
        downloads = [c for s, c in job_steps(text, job)[1] if DOWNLOAD_ARTIFACT in c]
        if len(downloads) != len(suites) or [bool(re.search(
                rf"name: may-ds-tests-{s}-\$\{{\{{ github.run_attempt \}}\}}\n.*may-ds-tests-download/{s}\n", c, re.S))
                for s, c in zip(suites, downloads)] != [True] * len(suites):
            found.append(name + f"{job} does not download exactly the suites' sealed records")
    if text.count(UPLOAD_ARTIFACT) != len(_DS_SUITES) or text.count(DOWNLOAD_ARTIFACT) != len(_DS_SUITES) + len(_DS_EARLY):
        found.append(name + "post does not download exactly the suites' sealed records")
    if secrets_in(text) != {"MAY_DS_PR_READ_TOKEN", "MAY_DS_READ_KEY", "MAY_RENDERS_DECRYPT_KEY", "MAY_DS_PR_COMMENT_TOKEN",
                            "MAY_DS_STATUS_TOKEN"} \
            or text.count("secrets.MAY_DS_READ_KEY") != len(_DS_SUITES) or re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret is held outside its one step")
    return found


def testflight_notes_problems(root):
    """testflight_notes.py prints fixed lines and counts alone (never a title), and writes nothing to App Store
    Connect but a build's beta localization."""
    found = quiet_tool_problems(root, "testflight_notes.py", {"count", "number", "lines"},
                                {"StoreError", "ScheduleError"})
    tree = ast.parse((root / "tools/may_release/testflight_notes.py").read_text())
    sender = function_source(tree, "asc_send")
    if sender is None or not ast.unparse(sender.body[1]).startswith("if not (method == 'POST' and url == ASC_API + "
                                                                    "LOCALIZATIONS"):
        found.append("testflight_notes.py: asc_send does not check it writes only a beta localization, first")
    return found


@with_app_tokens("weekly-release.yml")
def weekly_release_workflow_problems(text):
    return schedule_workflow_problems(WEEKLY_RELEASE, text)


def weekly_release_tool_problems(root):
    found = schedule_tool_problems(root, WEEKLY_RELEASE)
    # Its may-app reads go through android_ci_schedule.app_get, never a reader of its own, and its one dispatch is for
    # TARGET alone, never a dry run's opposite or another app (the inputs are checked again in control_dispatch).
    path = root / "tools/may_release" / SCHEDULES[WEEKLY_RELEASE][0]
    tree = ast.parse(path.read_text())
    if function_source(tree, "app_get") is not None or "APP_REPO}/" in ast.unparse(tree):
        found.append(SCHEDULES[WEEKLY_RELEASE][0] + ": reads may-app other than through android_ci_schedule.app_get")
    if assigned_literal(path, "TARGET") != "playground" or \
            assigned_literal(path, "RUNS_PATH") != "actions/workflows/store-release-draft.yml/runs":
        found.append(SCHEDULES[WEEKLY_RELEASE][0] + ": TARGET is not May Playground, or it reads other runs")
    return found


@with_app_tokens(DS_TESTS_SCHEDULE)
def ds_tests_schedule_workflow_problems(text):
    return schedule_workflow_problems(DS_TESTS_SCHEDULE, text)


def ds_tests_schedule_tool_problems(root):
    found = schedule_tool_problems(root, DS_TESTS_SCHEDULE)
    path = root / "tools/may_release" / SCHEDULES[DS_TESTS_SCHEDULE][0]
    tree = ast.parse(path.read_text())
    reader = function_source(tree, "ds_get")
    if reader is None or "APP_REPO" in ast.unparse(tree) or "DS_REPO}/{path}" not in ast.unparse(reader) or \
            not ast.unparse(reader.body[1]).startswith("if not re.fullmatch("):
        found.append(SCHEDULES[DS_TESTS_SCHEDULE][0] + ": reads something other than may-design-system's open pull "
                     "requests, through ds_get")
    return found


def ds_tests_print_problems(root):
    found = quiet_tool_problems(root, DS_TESTS_TOOL, DS_TESTS_PRINT_VALUES, DS_TESTS_EXIT_CLASSES)
    path = root / "tools/may_release" / DS_TESTS_TOOL
    if assigned_literal(path, "MARKER") != "may-ds-tests" or assigned_literal(path, "MAX_RECORD") != 262144:
        found.append(DS_TESTS_TOOL + ": its marker or sealed record size is not as pinned")
    if assigned_literal(path, "SUITES") != _DS_SUITES or \
            assigned_literal(path, "TOKEN_CHECKS") != (("tools/generate-tokens.mjs", "--check"),
                                                       ("tools/generate-agent-marks.mjs", "--check")) or \
            assigned_literal(path, "WEB_STEPS") != (("npm ci", ("npm", "ci", "--no-audit", "--no-fund")),
                                                    ("npm test", ("npm", "test")),
                                                    ("npm run typecheck", ("npm", "run", "typecheck")),
                                                    ("npm run build", ("npm", "run", "build"))) or \
            assigned_literal(path, "PROTOTYPE_STEPS") != (
                ("npm --prefix prototype ci", ("npm", "--prefix", "prototype", "ci", "--no-audit", "--no-fund")),
                ("npm --prefix prototype test", ("npm", "--prefix", "prototype", "test"))):
        found.append(DS_TESTS_TOOL + ": its suites, or the tokens, web and prototype commands, are not the ones the "
                     "workflow runs")
    tree = ast.parse(path.read_text())
    post = function_source(tree, "post")
    # Coordinator, 3 Nov: the head's comment is posted or edited in place, an edit only of a comment this pull
    # request's own pages listed (editing), and only the comment app's own comments count (comment_author).
    if post is None or "post_or_update(editing(call_api, edit), DS_REPO" not in ast.unparse(post) or \
            "comment_author(os.environ)" not in ast.unparse(post) or \
            "validate_ds_pull_request" not in ast.unparse(post) or \
            (editing := function_source(tree, "editing")) is None or \
            "EDIT.fullmatch(path)" not in ast.unparse(editing) or "not in listed" not in ast.unparse(editing):
        found.append(DS_TESTS_TOOL + ": post does not read the pull request again before posting or editing this "
                     "head's own comment on it")
    if assigned_literal(path, "STATUS_CALL") != r"/repos/May-Assistant/may-design-system/statuses/[0-9a-f]{40}" or \
            assigned_literal(path, "CONTEXT") != "may-ds-tests":
        found.append(DS_TESTS_TOOL + ": its status call or context is not as pinned")
    return found


# Swift compile of a may-design-system pull request head (ds-swift-compile.yml, gate.py --action ds-compile, ds_compile.py).
# may-design-system is private and this repository public, so the workflow is pinned whole, job by job and step by step:
# dispatch with exactly ds_sha and ds_pr, read-only permissions, admission then pull, native and post in the environment
# admission chose (may-ds-renders), the read token minted in pull alone and the comment token in post alone, the read
# key in native's fetch alone and nothing else secret in native (it runs the design system's code), its only upload
# its sealed record (one day), the decrypt key in open alone, and no step summary or carried value. ds_compile.py prints
# only fixed lines, the inputs and the error count (ds_compile_print_problems).
DS_COMPILE = "ds-swift-compile.yml"
_DCI = {"sha": ("MAY_DS_SHA", "${{ inputs.ds_sha }}"), "pr": ("MAY_DS_PR", "${{ inputs.ds_pr }}")}
GATE_DS = 'python3 -I -S -B tools/may_release/gate.py --action ds-compile --source-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"'
DS_COMPILE_SECRETS = {"MAY_DS_PR_READ_TOKEN", "MAY_DS_READ_KEY", "MAY_RENDERS_DECRYPT_KEY", "MAY_DS_PR_COMMENT_TOKEN"}
# job: (runs-on, needs, timeout, [(step name, uses, env entries, run)]) after the checkout (and, in pull and post, the
# mint, which unminted takes out first).
DS_COMPILE_JOBS = {
    "admission": ("ubuntu-24.04", None, None, [("", None, [("GH_TOKEN", "${{ github.token }}"), _DCI["sha"], _DCI["pr"]],
                                                GATE_DS)]),
    "pull": ("ubuntu-24.04", "admission", 10, [
        ("Check the design-system pull request head and environment before fetching", None,
         [("GH_TOKEN", "${{ github.token }}"), ("MAY_DS_PR_READ_TOKEN", "${{ secrets.MAY_DS_PR_READ_TOKEN }}"),
          _DCI["sha"], _DCI["pr"]], GATE_DS + " --check-pull")]),
    "native": ("macos-15", "[admission, pull]", 55, [
        ("Install pinned age, before any pull request code", None, [],
         "python3 -I -S -B tools/may_release/toolchain.py age"),
        ("Fetch the exact design-system commit quietly", None,
         [_DCI["sha"], _DCI["pr"], ("MAY_DS_READ_KEY", "${{ secrets.MAY_DS_READ_KEY }}")],
         'python3 -I -S -B tools/may_release/ds_compile.py fetch --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"'),
        ("Compile the Swift package without signing or any credential", None, [],
         "python3 -I -S -B tools/may_release/ds_compile.py compile"),
        ("Seal the errors for the post job, with no secret", None,
         [_DCI["sha"], ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}")],
         'python3 -I -S -B tools/may_release/ds_compile.py seal --ds-sha "$MAY_DS_SHA"'),
        ("Hand over only the sealed record", UPLOAD_ARTIFACT, [], None),
        ("Fail if the compile failed", None, [], "python3 -I -S -B tools/may_release/ds_compile.py verdict"),
        ("Remove the design-system checkout, logs and products", None, [],
         'rm -rf -- "$RUNNER_TEMP/may-ds-source" "$RUNNER_TEMP/may-ds-private" "$RUNNER_TEMP/may-ds-derived" '
         '"$RUNNER_TEMP/may-ds-packages" "$RUNNER_TEMP/may-ds-compile-sealed" "$RUNNER_TEMP/may-tools"')]),
    "post": ("ubuntu-24.04", "[admission, native]", 10, [
        ("Install pinned age", None, [], "python3 -I -S -B tools/may_release/toolchain.py age"),
        ("", DOWNLOAD_ARTIFACT, [], None),
        ("Decrypt and check the compile record", None,
         [_DCI["sha"], ("MAY_RENDERS_RECIPIENT", "${{ vars.MAY_RENDERS_RECIPIENT }}"),
          ("MAY_RENDERS_DECRYPT_KEY", "${{ secrets.MAY_RENDERS_DECRYPT_KEY }}")],
         'python3 -I -S -B tools/may_release/ds_compile.py open --ds-sha "$MAY_DS_SHA"'),
        ("Post the errors on the design-system pull request, never in this log", None,
         [_DCI["sha"], _DCI["pr"], ("MAY_NATIVE_RESULT", "${{ needs.native.result }}"),
          ("MAY_DS_PR_COMMENT_TOKEN", "${{ secrets.MAY_DS_PR_COMMENT_TOKEN }}")],
         'python3 -I -S -B tools/may_release/ds_compile.py post --ds-sha "$MAY_DS_SHA" --pr-number "$MAY_DS_PR"'),
        ("Remove the decrypted record", None, [],
         'rm -rf -- "$RUNNER_TEMP/may-ds-private" "$RUNNER_TEMP/may-ds-compile-download" "$RUNNER_TEMP/may-tools"')]),
}


@with_app_tokens("ds-swift-compile.yml")
def ds_compile_workflow_problems(text):
    name, found = DS_COMPILE + ": ", []
    if "GITHUB_STEP_SUMMARY" in text or "GITHUB_ENV" in text or "GITHUB_PATH" in text or "--export" in text:
        found.append(name + "writes a step summary or carries an environment")
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + "top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["ds_sha", "ds_pr"] or \
            re.findall(r"(?m)^        type: (\w+)$", trigger) != ["string", "string"]:
        found.append(name + "is not dispatched with exactly ds_sha and ds_pr")
    if "\nconcurrency:\n  group: may-ds-swift-compile\n" not in text:
        found.append(name + "does not run one at a time in its own concurrency group")
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r"(?m)^\s+[\w-]+:\s*write\b", text) or \
            any(job_text(text, job).count(JOB_PERMISSIONS) != 1 for job in DS_COMPILE_JOBS):
        found.append(name + "permissions are not exactly read-only (contents, and actions in each job)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != list(DS_COMPILE_JOBS):
        found.append(name + "jobs are not exactly admission, pull, native and post")
    for job, (runner, needs, timeout, expected) in DS_COMPILE_JOBS.items():
        header, steps = job_steps(text, job)
        if f"    runs-on: {runner}\n" not in header or \
                (needs is None) != ("    needs:" not in header) or (needs and f"    needs: {needs}\n" not in header) or \
                (timeout is None) != ("timeout-minutes:" not in header) or \
                (timeout and f"    timeout-minutes: {timeout}\n" not in header) or \
                (job != "admission") != ("    environment: ${{ needs.admission.outputs.environment }}\n" in header) or \
                (job == "admission" and re.search(r"(?m)^    environment:", header)):
            found.append(name + f"job {job}'s runner, needs, timeout or environment is not as pinned")
        condition = "    if: ${{ !cancelled() && needs.admission.result == 'success' }}\n"
        if (job == "post") != (condition in header) or re.search(r"(?m)^    if:", header.replace(condition, "")):
            found.append(name + f"job {job} runs on a condition other than post's (the compile finished)")
        if not steps or uses_in(steps[0][1]) != [CHECKOUT] or "persist-credentials: false" not in steps[0][1]:
            found.append(name + f"job {job} does not start with the pinned checkout, without credentials")
            continue
        actual = [(step, (uses_in(chunk) or [None])[0], env_entries(chunk), (run_commands(chunk) or [None])[0])
                  for step, chunk in steps[1:]]
        if actual != expected:
            found.append(name + f"job {job}'s steps, their environments or commands are not exactly as pinned")
        for step, chunk in steps[1:]:
            cond = step_condition(chunk)
            if cond not in (None, "always()") or (cond == "always()") != step.startswith("Remove "):
                found.append(name + f"job {job} has a step condition other than the cleanup's always()")
            if "continue-on-error" in chunk and DOWNLOAD_ARTIFACT not in chunk:
                found.append(name + f"job {job} lets a step other than the download fail quietly")
    upload = next((c for s_, c in job_steps(text, "native")[1] if UPLOAD_ARTIFACT in c), "")
    if "          name: may-ds-compile-record-${{ github.run_attempt }}\n" not in upload or \
            "          path: ${{ runner.temp }}/may-ds-compile-sealed/compile.age\n" not in upload or \
            "          retention-days: 1\n" not in upload or "          if-no-files-found: ignore\n" not in upload:
        found.append(name + "native's upload is not its sealed record alone, kept one day")
    download = next((c for s_, c in job_steps(text, "post")[1] if DOWNLOAD_ARTIFACT in c), "")
    if "          name: may-ds-compile-record-${{ github.run_attempt }}\n" not in download or \
            "          path: ${{ runner.temp }}/may-ds-compile-download\n" not in download or \
            text.count(UPLOAD_ARTIFACT) != 1 or text.count(DOWNLOAD_ARTIFACT) != 1:
        found.append(name + "post does not download exactly the sealed record")
    if secrets_in(text) != DS_COMPILE_SECRETS or any(text.count("secrets." + n) != 1 for n in DS_COMPILE_SECRETS) or \
            re.search(r"(?m)^(    )?env:", text):
        found.append(name + "a secret is held outside its one step")
    return found


# ds_compile.py runs in this public repository's log. These rules are a lint against accidents (a debugging print, a
# subprocess left writing to the job's log, an exception message built from a path), not a proof that nothing can
# leak: Python has more ways to write to a descriptor than any list here. Each print() is one literal, or an f-string
# whose only values are the pull request number, int(total) (the error count) and the pinned Xcode version; print is
# never aliased or rebound; every subprocess call names where its stdout and stderr go (never inherited); an exit
# carries a literal, or a literal plus a printed error's own literal message; and the ways round these (sys.stdout,
# getattr and other dynamic lookups, os.system and friends, descriptor 1 or 2, debuggers, logging) are refused.
DS_PRINT_VALUES = {"number", "int(total)", "XCODE"}
# Calls that start a process (as subprocess.<name>, or by these names: compile_ds's injectable `run` defaults to
# subprocess.run).
DS_PROCESS_CALLS = {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
# The only subprocess attributes ds_compile.py may use other than calling it directly.
DS_SUBPROCESS_NAMES = {"DEVNULL", "STDOUT", "SubprocessError", "TimeoutExpired", "CompletedProcess"}
DS_DYNAMIC = {"getattr", "setattr", "delattr", "vars", "globals", "locals", "eval", "exec", "compile", "__import__",
              "breakpoint", "input", "help"}
DS_OS_CALLS = {"system", "popen", "fdopen", "dup", "dup2", "write", "_exit", "openpty", "forkpty", "startfile"}
DS_QUIET_MODULES = {"logging", "warnings", "traceback", "faulthandler", "pdb", "pprint", "code", "pty", "cgitb", "ctypes",
                    "builtins", "io"}
DS_EXIT_CLASSES = {"GateDenial", "DsCompileError", "StoreError"}
# compile_pr_errors.py (native-compile-pr.yml's post) is held to the same rules: it prints only the pull request
# number, int(total) and the pinned Xcode version, and exits with its own, ds_compile's or the store's fixed messages.
COMPILE_PR_ERRORS = "compile_pr_errors.py"
COMPILE_PR_PRINT_VALUES = {"number", "int(total)", "XCODE", "int(listed)", "int(failed)"}
COMPILE_PR_EXIT_CLASSES = {"GateDenial", "CompilePrError", "DsCompileError", "StoreError"}


def ds_process_streams_ok(call):
    """capture_output=True, or both stdout= and stderr= given and neither None (a file, DEVNULL or STDOUT)."""
    keywords = {k.arg: k.value for k in call.keywords if k.arg}
    if any(k.arg is None for k in call.keywords):
        return False
    capture = keywords.get("capture_output")
    if isinstance(capture, ast.Constant) and capture.value is True:
        return True
    return all(name in keywords and not (isinstance(keywords[name], ast.Constant) and keywords[name].value is None)
               for name in ("stdout", "stderr"))


def ds_exit_ok(argument, handlers, classes=DS_EXIT_CLASSES):
    """A literal, or "literal" + <name>.args[0] where <name> is bound by an `except` of the printed error classes."""
    if argument is None or isinstance(argument, ast.Constant) and isinstance(argument.value, (str, int)):
        return True
    if isinstance(argument, ast.BinOp) and isinstance(argument.op, ast.Add) and \
            isinstance(argument.left, ast.Constant) and isinstance(argument.left.value, str):
        right = argument.right
        if ast.unparse(right).endswith(".args[0]") and isinstance(right, ast.Subscript) and \
                isinstance(right.value, ast.Attribute) and isinstance(right.value.value, ast.Name):
            name = right.value.value.id
            for handler in handlers:
                types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
                if handler.name == name and types and all(called_name(t) in classes for t in types):
                    return True
    return False


def ds_compile_print_problems(root):
    return quiet_tool_problems(root, "ds_compile.py", DS_PRINT_VALUES, DS_EXIT_CLASSES)


def compile_pr_errors_print_problems(root):
    return quiet_tool_problems(root, COMPILE_PR_ERRORS, COMPILE_PR_PRINT_VALUES, COMPILE_PR_EXIT_CLASSES)


# swift_checks.py (native-compile-pr.yml's swift-checks job) prints only fixed lines, the pull request number and the
# number of failing checks, like compile_pr_errors.py.
SWIFT_CHECKS = "swift_checks.py"
SWIFT_CHECKS_PRINT_VALUES = {"number", "int(total)", "int(problems)"}
SWIFT_CHECKS_EXIT_CLASSES = {"GateDenial", "SwiftChecksError", "SandboxError", "CompilePrError", "DsCompileError", "StoreError"}


def swift_checks_print_problems(root):
    return quiet_tool_problems(root, SWIFT_CHECKS, SWIFT_CHECKS_PRINT_VALUES, SWIFT_CHECKS_EXIT_CLASSES) + \
        sandboxed_tool_problems(root, SWIFT_CHECKS, SANDBOXED_TOOLS[SWIFT_CHECKS])


def quiet_tool_problems(root, filename, print_values, exit_classes, files=None):
    """The output lint above, for one tool that handles private source in this public log. files names, for each
    GitHub Actions file a tool may write (GITHUB_OUTPUT, GITHUB_STEP_SUMMARY), the one function that may name it."""
    path = root / "tools/may_release" / filename
    tree = ast.parse(path.read_text())
    found = []
    parents, handlers = {}, {}
    for node in ast.walk(tree):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def enclosing_handlers(node):
        chain = []
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.ExceptHandler):
                chain.append(node)
        return chain

    def flag(node, what):
        found.append(f"{filename}:{getattr(node, 'lineno', 0)}: {what}")

    def in_function(node, name):
        while node in parents:
            node = parents[node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                return node.name == name and node in tree.body
        return False

    for node in ast.walk(tree):
        parent = parents.get(node)
        if isinstance(node, ast.Call) and called_name(node.func) == "print":
            ok = not node.keywords and len(node.args) == 1 and (
                (isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)) or
                (isinstance(node.args[0], ast.JoinedStr) and all(
                    isinstance(v, ast.Constant) or (isinstance(v, ast.FormattedValue) and ast.unparse(v.value) in print_values
                                                    and v.format_spec is None)
                    for v in node.args[0].values)))
            if not ok:
                flag(node, "prints something other than a fixed line, the pull request number and the error count")
        # print only ever as the callee of a call, never passed, stored or rebound.
        if isinstance(node, ast.Name) and node.id == "print" and not (isinstance(parent, ast.Call) and parent.func is node) \
                or "print" in bound_names(node):
            flag(node, "aliases or rebinds print")
        if isinstance(node, ast.Call) and called_name(node.func) in DS_PROCESS_CALLS and not ds_process_streams_ok(node):
            flag(node, "runs a subprocess that may inherit this log (give stdout= and stderr=, or capture_output=True)")
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "subprocess" and \
                node.attr not in DS_SUBPROCESS_NAMES and not (isinstance(parent, ast.Call) and parent.func is node) and \
                not (node.attr == "run" and isinstance(parent, ast.arguments) and
                     any(d is node and a.arg == "run" for a, d in zip(parent.args[len(parent.args) - len(parent.defaults):],
                                                                      parent.defaults))):
            flag(node, "references subprocess other than by a direct call")
        if isinstance(node, ast.ImportFrom) and node.module == "subprocess" and \
                any(a.name not in DS_SUBPROCESS_NAMES for a in node.names):
            flag(node, "references subprocess other than by a direct call")
        exits = None
        if isinstance(node, ast.Raise) and node.exc is not None:
            if isinstance(node.exc, ast.Call) and called_name(node.exc.func) == "SystemExit":
                exits = node.exc.args[0] if node.exc.args else None
                if node.exc.keywords or len(node.exc.args) > 1:
                    exits = ast.Name("not-a-literal")
            elif called_name(node.exc) == "SystemExit" and not isinstance(node.exc, ast.Call):
                exits = None
        if isinstance(node, ast.Call) and (ast.unparse(node.func) in ("sys.exit", "exit", "quit")):
            exits = node.args[0] if node.args else None
            if node.keywords or len(node.args) > 1:
                exits = ast.Name("not-a-literal")
        if exits is not None and not ds_exit_ok(exits, enclosing_handlers(node), exit_classes):
            flag(node, "exits with a message that is not a fixed literal")
        if isinstance(node, ast.Attribute) and node.attr in ("stdout", "stderr", "__stdout__", "__stderr__", "__displayhook__",
                                                             "displayhook", "excepthook") and \
                isinstance(node.value, ast.Name) and node.value.id == "sys" or \
                isinstance(node, ast.alias) and node.name in ("stdout", "stderr", "__stdout__", "__stderr__") or \
                isinstance(node, ast.Constant) and isinstance(node.value, str) and \
                re.search(r"/dev/(stdout|stderr|tty|fd/|pts)|/proc/self/fd", node.value):
            flag(node, "writes to stdout or stderr other than by a pinned print")
        if isinstance(node, ast.Name) and node.id in DS_DYNAMIC and isinstance(node.ctx, ast.Load):
            flag(node, "uses a dynamic lookup or interpreter hook (getattr, eval, breakpoint and the like)")
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os" and \
                (node.attr in DS_OS_CALLS or node.attr.startswith(("spawn", "exec", "posix_spawn"))) or \
                isinstance(node, ast.ImportFrom) and node.module == "os":
            flag(node, "uses an os call that runs a shell or writes to a descriptor")
        if isinstance(node, ast.Call) and called_name(node.func) == "open" and node.args and \
                not (isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)) and \
                not isinstance(node.func, ast.Attribute):
            flag(node, "opens something other than a named file (a descriptor such as 1 or 2)")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and \
                re.search(r"GITHUB_(STEP_SUMMARY|OUTPUT|ENV|PATH)|::(error|warning|notice|debug|group)", node.value) and \
                not (node.value in (files or {}) and in_function(node, files[node.value])):
            flag(node, "writes a GitHub Actions file or workflow command")
        if isinstance(node, (ast.Import, ast.ImportFrom)) and any(a.name.split(".")[0] in DS_QUIET_MODULES for a in node.names) or \
                isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in DS_QUIET_MODULES:
            flag(node, "imports a module that writes to stdout or stderr")
    return found


# Claude code review of a may-app pull request (may-app-review.yml, review.py, review_mcp.py). may-app is private and
# this repository public, so the review's output stays in files (review.py) and the workflow is pinned whole: dispatch
# with a pull request number only, read-only permissions, admission then the review in the environment admission
# chose, three pinned checkouts (this repository, the claude-code plugin commit claude-code-review.yml uses), the
# 15-minute schedule as the only other trigger (review.py picks at most one pull request a run; Samuel, 17 Oct), one run
# at a time and never cancelled, the
# review token in the fetch and review steps alone, the Claude token in the review step alone, nothing run but
# review.py's four steps and an always-run cleanup, and no claude-code-action, artifact, summary or carried value.
REVIEW_GATE = 'python3 -I -S -B tools/may_release/review.py admit --pr-number "$MAY_PR_NUMBER"'
REVIEW_FETCH = 'python3 -I -S -B tools/may_release/review.py fetch --pr-number "$MAY_PR_NUMBER"'
REVIEW_INSTALL = "python3 -I -S -B tools/may_release/review.py install"
REVIEW_RUN = 'python3 -I -S -B tools/may_release/review.py review --pr-number "$MAY_PR_NUMBER"'
REVIEW_CLEANUP = 'rm -rf -- "$RUNNER_TEMP/may-review" /tmp/may-review-view'
REVIEW_RUNS = [REVIEW_GATE, REVIEW_FETCH, REVIEW_INSTALL, REVIEW_RUN, REVIEW_CLEANUP]
# may-ds-review.yml (coordinator, 30 Oct) is the same workflow for a may-design-system pull request: its own
# concurrency group and review token, and each of review.py's steps with --target ds.
DS_REVIEW_RUNS = [run + " --target ds" for run in REVIEW_RUNS[:-1]] + [REVIEW_CLEANUP]
REVIEW_SCHEDULE = '  schedule:\n    - cron: "*/15 * * * *"'
REVIEW_STEP_NAMES = ["Check the pull request and fetch its head quietly",
                     "Install the pinned Claude Code release, checked against its sha512",
                     "Review and post on the pull request, with nothing from the review in this log",
                     "Remove private source, transcripts and the review's output"]
REVIEW_TOKEN, REVIEW_CLAUDE_TOKEN = "MAY_APP_REVIEW_TOKEN", "MAY_REVIEW_CLAUDE_TOKEN"
REVIEW_PLUGIN_CHECKOUT = ("        with:\n          repository: anthropics/claude-code\n"
                          "          ref: 0d7f14dd352fa67affd4e172eb1b6f524dbd709e\n          path: .claude-marketplace/claude-code\n"
                          "          fetch-depth: 1\n          persist-credentials: false\n")
# Each review workflow: (its concurrency group, its review token, its run lines).
REVIEW_FLAVOURS = {"may-app-review.yml": ("may-app-review", REVIEW_TOKEN, REVIEW_RUNS),
                   "may-ds-review.yml": ("may-ds-review", "MAY_DS_REVIEW_TOKEN", DS_REVIEW_RUNS)}


@with_app_tokens("may-app-review.yml")
def review_workflow_problems(text):
    return review_shape_problems(text, "may-app-review.yml")


@with_app_tokens("may-ds-review.yml")
def ds_review_workflow_problems(text):
    return review_shape_problems(text, "may-ds-review.yml")


def review_shape_problems(text, name):
    group, review_token, review_runs = REVIEW_FLAVOURS[name]
    review_env = {("GH_TOKEN", "${{ github.token }}"), ("MAY_PR_NUMBER", "${{ inputs.pr_number }}"),
                  (review_token, "${{ secrets." + review_token + " }}"),
                  (REVIEW_CLAUDE_TOKEN, "${{ secrets." + REVIEW_CLAUDE_TOKEN + " }}")}
    found = []
    if re.findall(r"(?m)^([\w-]+):", text) != ["name", "on", "permissions", "concurrency", "jobs"]:
        found.append(name + ": top-level keys are not exactly name, on, permissions, concurrency, jobs")
    trigger = text.partition("\non:\n")[2].partition("\npermissions:")[0]
    if re.findall(r"(?m)^  ([\w-]+):", trigger) != ["workflow_dispatch", "schedule"] or \
            re.findall(r"(?m)^      ([\w-]+):", trigger) != ["pr_number"] or \
            not re.search(r"(?m)^        type: string$", trigger) or REVIEW_SCHEDULE not in trigger or trigger.count("cron:") != 1:
        found.append(name + ": is not dispatched with exactly a pr_number, and scheduled every 15 minutes, only")
    if f"\nconcurrency:\n  group: {group}\n  cancel-in-progress: false\n" not in text:
        found.append(name + ": does not run one at a time in its own concurrency group, never cancelling a run")
    # Only admission reads the environment's policy (actions: read); review has contents: read alone (review of #21, M3).
    if "\npermissions:\n  contents: read\nconcurrency:" not in text or re.search(r":\s*write\b", text) or \
            job_text(text, "admission").count(JOB_PERMISSIONS) != 1 or text.count("permissions:") != 3 or \
            not re.search(r"(?m)^    permissions:\n      contents: read\n    steps:\n", job_text(text, "review")):
        found.append(name + ": permissions are not exactly read-only (contents; actions in admission alone)")
    if re.findall(r"(?m)^  ([\w-]+):", text.partition("\njobs:\n")[2]) != ["admission", "review"]:
        found.append(name + ": jobs are not exactly admission and review")
    if "    runs-on: ubuntu-24.04\n" not in job_text(text, "admission") or "    runs-on: ubuntu-24.04\n" not in job_text(text, "review"):
        found.append(name + ": a job runs somewhere other than ubuntu-24.04")
    runs = [re.sub(r"\s+", " ", r).strip() for r in re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", text)]
    if runs != review_runs or re.search(r"(?m)^\s+(?:-\s+)?run: *[|>]", text):
        found.append(name + ": runs something other than review.py's admit, fetch, install and review, and the cleanup")
    steps = {job: job_steps(text, job)[1] for job in ("admission", "review")}
    leading = {job: [chunk.split(":", 1)[0] for _, chunk in found_steps] for job, found_steps in steps.items()}
    names = [step for step, _ in steps["review"]]
    cleanup = steps["review"][-1][1] if steps["review"] else ""
    plugin = steps["review"][1][1] if len(steps["review"]) > 1 else ""
    if leading != {"admission": ["uses", "id"], "review": ["uses", "uses", "name", "name", "name", "name"]} or \
            names != ["", ""] + REVIEW_STEP_NAMES or "\n        if: always()\n" not in cleanup or \
            uses_in(text) != [CHECKOUT, CHECKOUT, CHECKOUT] or REVIEW_PLUGIN_CHECKOUT not in plugin:
        found.append(name + ": review's steps are not exactly the two checkouts (the pinned plugin commit), fetch, install, "
                     "review and an always-run cleanup")
    if re.search(r"(?m)^\s*(defaults|shell|if|continue-on-error):", text.replace("        if: always()\n", "")) or \
            text.count("timeout-minutes:") != 1 or "    timeout-minutes: 60\n" not in job_text(text, "review"):
        found.append(name + ": sets a shell, defaults, a condition or a timeout other than review's 60 minutes")
    job = job_text(text, "review")
    if "    environment: ${{ needs.admission.outputs.environment }}\n" not in job or "    needs: admission\n" not in job or \
            re.search(r"(?m)^    environment:", job_text(text, "admission")):
        found.append(name + ": review's environment is not the one admission chose, after admission")
    by_name = dict(steps["review"])
    fetch, install = by_name.get(REVIEW_STEP_NAMES[0], ""), by_name.get(REVIEW_STEP_NAMES[1], "")
    run, cleanup = by_name.get(REVIEW_STEP_NAMES[2], ""), by_name.get(REVIEW_STEP_NAMES[3], "")
    if secrets_in(text) != {review_token, REVIEW_CLAUDE_TOKEN} or text.count("secrets." + review_token) != 2 or \
            text.count("secrets." + REVIEW_CLAUDE_TOKEN) != 1 or secrets_in(fetch) != {review_token} or \
            secrets_in(run) != {review_token, REVIEW_CLAUDE_TOKEN} or "env:" in install or "env:" in cleanup or \
            any(e not in review_env for e in env_entries(text)) or re.search(r"(?m)^(    )?env:", text) or \
            "GH_TOKEN" in job:
        found.append(name + ": a secret or env entry other than the review token in fetch and review and the Claude token in review")
    if "claude-code-action" in text or "upload-artifact" in text or "GITHUB_STEP_SUMMARY" in text or \
            "GITHUB_ENV" in text or "GITHUB_PATH" in text or "${{ inputs." in "\n".join(runs):
        found.append(name + ": uses claude-code-action, an artifact or a step summary, carries values, or interpolates inputs into shell")
    return found


# What the review's model may use (review.py), pinned (security review of #21, H1): the comment tools, subagents and
# Read of the view alone; no shell, gh, Grep, Glob or web; reads of /proc, /sys and /home (the runner, $RUNNER_TEMP)
# denied; Claude Code's environment built with no GitHub token; the review token handed to the comment server only
# as a file path; and the checkout never a working directory or a source of CLAUDE.md.
REVIEW_VIEW = "/tmp/may-review-view"
REVIEW_ALLOWED = {"mcp__github_inline_comment__create_inline_comment", "mcp__github_inline_comment__create_summary_comment",
                  "Agent", "Task", "Read(/" + REVIEW_VIEW + "/**)"}
REVIEW_MUST_DENY = {"Bash", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Grep", "Glob",
                    "Read(//proc/**)", "Read(//sys/**)", "Read(//home/**)", "Read(//root/**)", "Read(//etc/**)"}


def function_source(tree, name):
    found = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name]
    return found[0] if len(found) == 1 else None


def review_tool_problems(root):
    found = []
    path = root / "tools/may_release/review.py"
    allowed, denied = assigned_literal(path, "ALLOWED_TOOLS"), assigned_literal(path, "DENIED_TOOLS")
    if not isinstance(allowed, str) or set(allowed.split(",")) != REVIEW_ALLOWED or len(allowed.split(",")) != len(REVIEW_ALLOWED):
        found.append("review.py: ALLOWED_TOOLS is not exactly the comment tools, subagents and Read of the view")
    if not isinstance(denied, str) or not REVIEW_MUST_DENY <= set(denied.split(",")):
        found.append("review.py: DENIED_TOOLS does not deny the shell, Grep, Glob, writes, the web and reads of /proc, /sys and /home")
    tree = ast.parse(path.read_text())
    view = [node for node in tree.body if isinstance(node, ast.Assign) and [getattr(t, "id", None) for t in node.targets] == ["VIEW"]]
    if len(view) != 1 or ast.unparse(view[0].value) != f"Path('{REVIEW_VIEW}')":
        found.append("review.py: VIEW is not " + REVIEW_VIEW)
    env = function_source(tree, "claude_env")
    if env is None or [a.arg for a in env.args.args] != ["root", "claude_token"] or \
            any(isinstance(n, ast.Constant) and isinstance(n.value, str) and ("GH_" in n.value or "GITHUB" in n.value or "MAY_" in n.value)
                for n in ast.walk(env)) or "CLAUDE_CODE_DISABLE_CLAUDE_MDS" not in ast.unparse(env):
        found.append("review.py: claude_env takes something besides the Claude token, names a GitHub or May variable, "
                     "or loads CLAUDE.md files")
    config = function_source(tree, "mcp_config")
    if config is None or [a.arg for a in config.args.args] != ["number", "head", "posted", "token_file"] or \
            any(isinstance(n, ast.Constant) and isinstance(n.value, str) and "TOKEN" in n.value and n.value != "MAY_REVIEW_TOKEN_FILE"
                for n in ast.walk(config)):
        found.append("review.py: the comment server is handed something besides the token file's path")
    run, command = function_source(tree, "review"), function_source(tree, "claude_command")
    if run is None or command is None or "cwd=view / 'work'" not in ast.unparse(run) or "--add-dir" in ast.unparse(command):
        found.append("review.py: Claude Code runs somewhere other than the view's empty work directory, or with --add-dir")
    # The token file goes as soon as Claude Code exits, however it exits (re-review of #21, optional).
    removed = [t for t in ast.walk(run) if isinstance(t, ast.Try) and
               any("secret.unlink(missing_ok=True)" == ast.unparse(s) for s in t.finalbody)] if run else []
    if not removed:
        found.append("review.py: the review's token file is not removed in a finally once Claude Code exits")
    return found


# May Mac workflows: the same admission, pull request check and exact fetch as native-compile-pr.yml. Both run
# pinned XcodeGen through macos_app.py with no secret. Only the test build uploads the app, encrypted, after encryption
# succeeded; both hand failures to a fresh post job as one encrypted file. The two are pinned in full below, section by
# section (comments and blank lines aside), after with_app_tokens removes and checks their token mints.
MACOS_WORKFLOWS = {
    "macos-app-pr.yml": r'''name: May Mac app at a may-app pull request head (compile, unit tests; pass or fail and counts only)
run-name: 'May Mac app for may-app #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'
on:
  workflow_dispatch:
    inputs:
      pr_number:
        description: Open May-Assistant/may-app pull request against main or another may-app branch it is stacked on (not from a fork)
        required: true
        type: string
      source_sha:
        description: That pull request's current 40-character head commit
        required: true
        type: string
      runner:
        description: macOS label - macos-15 (the default) or macos-26 when macos-15 has no capacity
        required: false
        type: choice
        options:
          - macos-15
          - macos-26
        default: macos-15
permissions:
  contents: read
concurrency:
  group: may-macos-app-pr-${{ inputs.pr_number }}
  cancel-in-progress: false
jobs:
  admission:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
      actions: read
    outputs:
      environment: ${{ steps.gate.outputs.environment }}
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - id: gate
        env:
          GH_TOKEN: ${{ github.token }}
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
        run: python3 -I -S -B tools/may_release/gate.py --action compile-pr --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
  pull:
    needs: admission
    runs-on: ubuntu-24.04
    environment: ${{ needs.admission.outputs.environment }}
    timeout-minutes: 10
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Check the pull request head and environment before fetching
        env:
          GH_TOKEN: ${{ github.token }}
          MAY_APP_PR_READ_TOKEN: ${{ secrets.MAY_APP_PR_READ_TOKEN }}
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
        run: python3 -I -S -B tools/may_release/gate.py --action compile-pr --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER" --check-pull
  native:
    needs: [admission, pull]
    runs-on: ${{ inputs.runner }}
    environment: ${{ needs.admission.outputs.environment }}
    timeout-minutes: 55
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install pinned age
        run: python3 -I -S -B tools/may_release/toolchain.py age
      - name: Fetch the pull request head quietly
        env:
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_APP_READ_KEY: ${{ secrets.MAY_APP_READ_KEY }}
          MAY_DS_READ_KEY: ${{ secrets.MAY_DS_READ_KEY }}
        run: python3 -I -S -B tools/may_release/prepare.py --platform ios --target playground --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Install pinned XcodeGen, generate and compile the Mac project, and run its tests
        run: python3 -I -S -B tools/may_release/macos_app.py test
      - name: Seal the errors for the private may-app pull request
        id: seal-errors
        if: ${{ failure() }}
        env:
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_RENDERS_RECIPIENT: ${{ vars.MAY_RENDERS_RECIPIENT }}
        run: python3 -I -S -B tools/may_release/macos_errors.py seal --mode test --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Upload only the encrypted errors
        if: ${{ failure() && steps.seal-errors.outcome == 'success' }}
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4
        with:
          name: may-macos-errors-${{ github.run_attempt }}
          path: ${{ runner.temp }}/may-macos-errors-sealed/macos-errors.age
          if-no-files-found: error
          retention-days: 1
      - name: Remove private source, logs and products
        if: always()
        run: rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-derived" "$RUNNER_TEMP/may-packages" "$RUNNER_TEMP/may-macos-app" "$RUNNER_TEMP/may-macos-errors-sealed" "$RUNNER_TEMP/may-tools"
  post:
    needs: [admission, native]
    if: ${{ !cancelled() && needs.admission.result == 'success' && needs.native.result == 'failure' }}
    runs-on: ubuntu-24.04
    environment: ${{ needs.admission.outputs.environment }}
    timeout-minutes: 10
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install pinned age
        run: python3 -I -S -B tools/may_release/toolchain.py age
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4
        continue-on-error: true
        with:
          name: may-macos-errors-${{ github.run_attempt }}
          path: ${{ runner.temp }}/may-macos-errors-download
      - name: Decrypt and check the compile record
        env:
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_RENDERS_RECIPIENT: ${{ vars.MAY_RENDERS_RECIPIENT }}
          MAY_RENDERS_DECRYPT_KEY: ${{ secrets.MAY_RENDERS_DECRYPT_KEY }}
        run: python3 -I -S -B tools/may_release/macos_errors.py open --mode test --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Post the errors on the may-app pull request, never in this log
        env:
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_APP_PR_COMMENT_TOKEN: ${{ secrets.MAY_APP_PR_COMMENT_TOKEN }}
        run: python3 -I -S -B tools/may_release/macos_errors.py post --mode test --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Remove the decrypted record
        if: always()
        run: rm -rf -- "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-macos-errors-download" "$RUNNER_TEMP/may-tools"
''',
    "macos-test-build.yml": r'''name: May Mac unsigned staging test build (ad-hoc Release .app zip)
run-name: 'May Mac test build for may-app #${{ inputs.pr_number }} at ${{ inputs.source_sha }}'
on:
  workflow_dispatch:
    inputs:
      pr_number:
        description: Open May-Assistant/may-app pull request against main or another may-app branch it is stacked on (not from a fork)
        required: true
        type: string
      source_sha:
        description: That pull request's current 40-character head commit
        required: true
        type: string
      runner:
        description: macOS label - macos-15 (the default) or macos-26 when macos-15 has no capacity
        required: false
        type: choice
        options:
          - macos-15
          - macos-26
        default: macos-15
permissions:
  contents: read
concurrency:
  group: may-macos-test-build-${{ inputs.pr_number }}
  cancel-in-progress: false
jobs:
  admission:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
      actions: read
    outputs:
      environment: ${{ steps.gate.outputs.environment }}
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - id: gate
        env:
          GH_TOKEN: ${{ github.token }}
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
        run: python3 -I -S -B tools/may_release/gate.py --action compile-pr --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
  pull:
    needs: admission
    runs-on: ubuntu-24.04
    environment: ${{ needs.admission.outputs.environment }}
    timeout-minutes: 10
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Check the pull request head and environment before fetching
        env:
          GH_TOKEN: ${{ github.token }}
          MAY_APP_PR_READ_TOKEN: ${{ secrets.MAY_APP_PR_READ_TOKEN }}
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
        run: python3 -I -S -B tools/may_release/gate.py --action compile-pr --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER" --check-pull
      - name: Require the test build public encryption key before using a Mac
        run: python3 -I -S -B tools/may_release/macos_app.py check-recipient
  native:
    needs: [admission, pull]
    runs-on: ${{ inputs.runner }}
    environment: ${{ needs.admission.outputs.environment }}
    timeout-minutes: 55
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install pinned age
        run: python3 -I -S -B tools/may_release/toolchain.py age
      - name: Fetch the pull request head quietly
        env:
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_APP_READ_KEY: ${{ secrets.MAY_APP_READ_KEY }}
          MAY_DS_READ_KEY: ${{ secrets.MAY_DS_READ_KEY }}
        run: python3 -I -S -B tools/may_release/prepare.py --platform ios --target playground --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Install pinned XcodeGen, generate the project, and privately package the Mac app
        run: python3 -I -S -B tools/may_release/macos_app.py archive
      - name: Encrypt the Mac app to the committed public key, with no secret
        id: encrypt
        run: python3 -I -S -B tools/may_release/macos_app.py encrypt
      - name: Upload only the encrypted Mac app
        if: ${{ success() && steps.encrypt.outcome == 'success' }}
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4
        with:
          name: may-mac-staging-${{ inputs.source_sha }}
          path: ${{ runner.temp }}/may-macos-app/May-mac-staging.zip.age
          if-no-files-found: error
          retention-days: 3
      - name: Seal the errors for the private may-app pull request
        id: seal-errors
        if: ${{ failure() }}
        env:
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_RENDERS_RECIPIENT: ${{ vars.MAY_RENDERS_RECIPIENT }}
        run: python3 -I -S -B tools/may_release/macos_errors.py seal --mode archive --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Upload only the encrypted errors
        if: ${{ failure() && steps.seal-errors.outcome == 'success' }}
        uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4
        with:
          name: may-macos-errors-${{ github.run_attempt }}
          path: ${{ runner.temp }}/may-macos-errors-sealed/macos-errors.age
          if-no-files-found: error
          retention-days: 1
      - name: Remove private source, logs and products
        if: always()
        run: rm -rf -- "$RUNNER_TEMP/may-source" "$RUNNER_TEMP/may-design-system" "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-derived" "$RUNNER_TEMP/may-packages" "$RUNNER_TEMP/may-macos-app" "$RUNNER_TEMP/may-macos-errors-sealed" "$RUNNER_TEMP/may-tools"
  post:
    needs: [admission, native]
    if: ${{ !cancelled() && needs.admission.result == 'success' && needs.native.result == 'failure' }}
    runs-on: ubuntu-24.04
    environment: ${{ needs.admission.outputs.environment }}
    timeout-minutes: 10
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4
        with:
          persist-credentials: false
      - name: Install pinned age
        run: python3 -I -S -B tools/may_release/toolchain.py age
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4
        continue-on-error: true
        with:
          name: may-macos-errors-${{ github.run_attempt }}
          path: ${{ runner.temp }}/may-macos-errors-download
      - name: Decrypt and check the compile record
        env:
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_RENDERS_RECIPIENT: ${{ vars.MAY_RENDERS_RECIPIENT }}
          MAY_RENDERS_DECRYPT_KEY: ${{ secrets.MAY_RENDERS_DECRYPT_KEY }}
        run: python3 -I -S -B tools/may_release/macos_errors.py open --mode archive --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Post the errors on the may-app pull request, never in this log
        env:
          MAY_SOURCE_SHA: ${{ inputs.source_sha }}
          MAY_PR_NUMBER: ${{ inputs.pr_number }}
          MAY_APP_PR_COMMENT_TOKEN: ${{ secrets.MAY_APP_PR_COMMENT_TOKEN }}
        run: python3 -I -S -B tools/may_release/macos_errors.py post --mode archive --source-sha "$MAY_SOURCE_SHA" --pr-number "$MAY_PR_NUMBER"
      - name: Remove the decrypted record
        if: always()
        run: rm -rf -- "$RUNNER_TEMP/may-private" "$RUNNER_TEMP/may-macos-errors-download" "$RUNNER_TEMP/may-tools"
''',
}

MACOS_TEST_RECIPIENT = "age1j9m6k4d6nxwj392s92ejak6hlym7qtvcf8tdenw2uw44l4h7cp0quw9qa5"

def macos_clean(text):
    return "\n".join(line for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")) + "\n"


# All expressions in the native job are checked, including indexed and whole-object secret access.
# The only exception is the exact initial fetch of private source with two read-only deploy keys,
# before any app code runs, as in native-compile-pr.yml. This public repository cannot transfer private source
# between jobs without encrypting it, and a job with no credential could not decrypt or fetch that source.
MACOS_CREDENTIAL = re.compile(
    r"(?i)\bsecrets\b|\bGITHUB_TOKEN\b|\bACTIONS_RUNTIME_TOKEN\b|\bACTIONS_ID_TOKEN_REQUEST_TOKEN\b"
    r"|\bgithub\s*(?:\.\s*token|\[)|\bneeds\s*(?:\.|\[)")


def macos_build_secret_problems(text, filename):
    text = macos_clean(text)
    header, steps = job_steps(text, "native")
    wanted = [chunk for name, chunk in job_steps(MACOS_WORKFLOWS[filename], "native")[1]
              if name == "Fetch the pull request head quietly"]
    problems = []
    environment = "    environment: " + "$" + "{{ needs.admission.outputs.environment }}"
    header = "\n".join(line if line != environment else "" for line in header.splitlines())
    if MACOS_CREDENTIAL.search(text.partition("\njobs:\n")[0]) or MACOS_CREDENTIAL.search(header):
        problems.append(filename + ": native build job settings reference a secret or another job's output")
    fetched = False
    building = False
    for name, chunk in steps:
        if "macos_app.py" in chunk:
            building = True
        if not MACOS_CREDENTIAL.search(chunk):
            continue
        if not building and not fetched and name == "Fetch the pull request head quietly" and [chunk] == wanted:
            fetched = True
            continue
        problems.append(filename + ": native build job references a secret outside its initial private source fetch")
    return problems


def macos_workflow_problems(text, filename):
    text = macos_clean(text)
    expected = MACOS_WORKFLOWS[filename]
    name = filename + ": "
    found = list(macos_build_secret_problems(text, filename))
    prefix = lambda value: value.partition("\njobs:\n")[0]
    jobs = lambda value: re.findall(r"(?m)^  (.+):\s*$", value.partition("\njobs:\n")[2])

    if prefix(text) != prefix(expected):
        found.append(name + "is not exactly the read-only manual dispatch with its Mac runner choices and concurrency group")
    if jobs(text) != jobs(expected):
        found.append(name + "jobs are not exactly admission, pull, native and post")
    if any(job_steps(text, job)[0] != job_steps(expected, job)[0] for job in jobs(expected)):
        found.append(name + "a job's runner, dependencies, permissions, environment, condition or timeout differs")
    if uses_in(text) != uses_in(expected):
        found.append(name + "actions are not exactly the pinned checkout and artifact actions")

    def artifact(chunk):
        return "upload-artifact@" in chunk or "download-artifact@" in chunk

    for job in jobs(expected):
        actual_steps = [chunk for _, chunk in job_steps(text, job)[1]]
        wanted_steps = [chunk for _, chunk in job_steps(expected, job)[1]]
        if [chunk for chunk in actual_steps if artifact(chunk)] != [chunk for chunk in wanted_steps if artifact(chunk)]:
            found.append(name + job + " does not transfer exactly the encrypted files under their conditions and retention")
        if job == "admission" and actual_steps != wanted_steps:
            found.append(name + "admission does not run exactly the admission gate")
        if job == "pull" and actual_steps != wanted_steps:
            found.append(name + "pull does not check exactly the pull request head and any required encryption public key")
        if job == "native":
            build = lambda steps: [chunk for chunk in steps if not artifact(chunk)]
            if build(actual_steps) != build(wanted_steps):
                found.append(name + "native does not exactly install, fetch the selected commit, build without secrets, "
                             "encrypt, seal failures and always clean up")
        if job == "post" and actual_steps != wanted_steps:
            found.append(name + "post is not exactly the separate job that posts errors to the private pull request")
    if secrets_in(text) != secrets_in(expected) or env_entries(text) != env_entries(expected):
        found.append(name + "secrets or environment entries differ from those of their own steps")
    commands = lambda value: re.findall(r"(?m)^\s+(?:-\s+)?run:[ \t]*(.*)$", value)
    if commands(text) != commands(expected):
        found.append(name + "commands differ from the pinned Mac workflow commands")
    if any(token in text for token in ("GITHUB_STEP_SUMMARY", "GITHUB_ENV", "GITHUB_PATH", "GITHUB_OUTPUT")):
        found.append(name + "writes a step summary or carries a value between steps")
    # The per-section checks above split artifact steps from other steps; keep their combined order as well.
    for job in jobs(expected):
        if [chunk for _, chunk in job_steps(text, job)[1]] != [chunk for _, chunk in job_steps(expected, job)[1]]:
            if not any(item.startswith(name + job + " ") for item in found):
                found.append(name + job + " steps are out of order")
    if text != expected and not found:
        found.append(name + "has content outside its workflow steps")
    return found


@with_app_tokens("macos-app-pr.yml")
def macos_app_pr_workflow_problems(text):
    return macos_workflow_problems(text, "macos-app-pr.yml")


@with_app_tokens("macos-test-build.yml")
def macos_test_build_workflow_problems(text):
    return macos_workflow_problems(text, "macos-test-build.yml")


def macos_public_key_ok(root):
    key = root / "tools/may_release/artifact_keys/may-mac-test.age.pub"
    try:
        return key.is_file() and not key.is_symlink() and key.read_text().strip() == MACOS_TEST_RECIPIENT
    except (OSError, UnicodeError):
        return False


def macos_control_problems(root):
    found = []
    for filename, check in (("macos-app-pr.yml", macos_app_pr_workflow_problems),
                            ("macos-test-build.yml", macos_test_build_workflow_problems)):
        path = root / ".github/workflows" / filename
        if not path.is_file():
            found.append(filename + ": workflow is missing")
        else:
            found += check(path.read_text())
    if not macos_public_key_ok(root):
        found.append("macos-test-build.yml: Mac test build public key is missing or differs from the committed public key")
    return found



def control_problems(root):
    found = []
    if assigned_literal(root / "tools/may_release/gate.py", "NO_REVIEWER_ACTIONS") != {"compile-pr", "ds-compile", "renders",
                                                                                     "device-tests"}:
        found.append("gate.py: NO_REVIEWER_ACTIONS is not exactly {\"compile-pr\", \"ds-compile\", \"renders\", "
                     "\"device-tests\"}: only the two compile-only lanes, the iOS renders and the device tests may run "
                     "without Samuel's review")
    if assigned_literal(root / "tools/may_release/gate.py", "REVIEWER_OPTIONAL_ACTIONS") != {"compile", "ios", "android"}:
        found.append("gate.py: REVIEWER_OPTIONAL_ACTIONS is not exactly {\"compile\", \"ios\", \"android\"}: only the "
                     "internal store uploads and their build may run with or without Samuel's review; the computer "
                     "image always needs it")
    flows = root / ".github/workflows"
    check = (flows / "control-check.yml").read_text()
    compile_workflow = (flows / "native-compile-draft.yml").read_text()
    store = (flows / "store-release-draft.yml").read_text()
    if not ("pull_request:" in check and "permissions:\n  contents: read" in check and "secrets." not in check):
        found.append("control-check.yml is not a read-only, no-secret PR check")
    found += compile_workflow_problems(compile_workflow)
    found += computer_image_workflow_problems((flows / COMPUTER_IMAGE).read_text())
    found += computer_image_key_problems(root)
    found += computer_image_print_problems(root)
    found += compile_pr_workflow_problems((flows / "native-compile-pr.yml").read_text())
    found += review_workflow_problems((flows / "may-app-review.yml").read_text())
    found += ds_review_workflow_problems((flows / "may-ds-review.yml").read_text())
    found += review_tool_problems(root)
    found += ds_compile_workflow_problems((flows / DS_COMPILE).read_text())
    found += ds_compile_print_problems(root)
    found += compile_pr_errors_print_problems(root)
    found += swift_checks_print_problems(root)
    found += ios_rehearsal_workflow_problems((flows / REHEARSAL).read_text())
    found += ios_rehearsal_print_problems(root)
    found += android_unit_workflow_problems((flows / UNIT).read_text())
    found += android_unit_print_problems(root)
    found += android_ci_schedule_workflow_problems((flows / SCHEDULE).read_text())
    found += android_ci_schedule_tool_problems(root)
    found += backend_unit_workflow_problems((flows / BACKEND).read_text())
    found += backend_unit_print_problems(root)
    found += dsym_upload_print_problems(root)
    found += backend_unit_silence_problems(root)
    found += web_tests_workflow_problems((flows / WEB).read_text())
    found += web_tests_print_problems(root)
    found += ios_core_workflow_problems((flows / IOS_CORE).read_text())
    found += ios_core_print_problems(root)
    found += compile_sandbox_problems(root)
    found += backend_ci_schedule_workflow_problems((flows / BACKEND_SCHEDULE).read_text())
    found += backend_ci_schedule_tool_problems(root)
    found += web_ci_schedule_workflow_problems((flows / WEB_SCHEDULE).read_text())
    found += web_ci_schedule_tool_problems(root)
    found += ios_core_schedule_workflow_problems((flows / IOS_CORE_SCHEDULE).read_text())
    found += ios_core_schedule_tool_problems(root)
    found += checks_pump_workflow_problems((flows / PUMP).read_text())
    found += checks_pump_tool_problems(root)
    found += renders_workflow_problems((flows / RENDERS).read_text())
    found += renders_print_problems(root)
    found += android_renders_workflow_problems((flows / ANDROID_RENDERS).read_text())
    found += android_renders_print_problems(root)
    found += device_tests_workflow_problems((flows / DEVICE_TESTS).read_text())
    found += device_tests_print_problems(root)
    found += testflight_feedback_workflow_problems((flows / FEEDBACK).read_text())
    found += testflight_feedback_tool_problems(root)
    found += ds_tests_workflow_problems((flows / DS_TESTS).read_text())
    found += ds_tests_print_problems(root)
    found += ds_tests_schedule_workflow_problems((flows / DS_TESTS_SCHEDULE).read_text())
    found += ds_tests_schedule_tool_problems(root)
    found += weekly_release_workflow_problems((flows / WEEKLY_RELEASE).read_text())
    found += weekly_release_tool_problems(root)
    found += testflight_notes_problems(root)
    found += macos_control_problems(root)
    for name, text in (("native-compile-draft.yml", compile_workflow), ("store-release-draft.yml", store)):
        if "environment: ${{ needs.admission.outputs." not in text:
            found.append(f"{name}: protected environment is not chosen by admission")
    if "upload-artifact" in compile_workflow:
        found.append("native-compile-draft.yml: publishes an artifact")
    if "Recheck protection after reviewer approval" not in compile_workflow:
        found.append("native-compile-draft.yml does not recheck after review")
    if "--source-sha '${{ inputs.source_sha }}'" in compile_workflow or "--platform '${{ inputs.platform }}'" in compile_workflow:
        found.append("native-compile-draft.yml interpolates inputs into shell")
    return found + store_problems(store) + held_uploads_problems(root, store) + upload_track_problems(root)


def printed_error_classes(trees):
    """PRINTED_ERRORS plus every class, in any module, that derives from one."""
    names, changed = set(PRINTED_ERRORS), True
    while changed:
        changed = False
        for tree in trees.values():
            for node in ast.walk(tree):
                if isinstance(node, ast.ClassDef) and node.name not in names and any(
                        (isinstance(b, ast.Name) and b.id in names) or
                        (isinstance(b, ast.Attribute) and b.attr in names) for b in node.bases):
                    names.add(node.name)
                    changed = True
    return names


def called_name(func):
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def one_literal(call):
    return not call.keywords and len(call.args) == 1 and \
        isinstance(call.args[0], ast.Constant) and isinstance(call.args[0].value, str)


def bound_names(node):
    """The names a node binds, in every binding form Python has."""
    if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
        return [node.id]
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.arg):
        return [node.arg]
    if isinstance(node, ast.alias):
        return [node.asname or node.name.split(".")[0]]
    if isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
        return [node.name] if node.name else []
    if isinstance(node, ast.MatchMapping):
        return [node.rest] if node.rest else []
    if isinstance(node, (ast.Global, ast.Nonlocal)):
        return list(node.names)
    return []


def status_error_problems(trees):
    """The pinned PlayStatusError: one class, exactly STATUS_ERROR_SOURCE, nothing rebound under it."""
    found = []
    pinned = ast.dump(ast.parse(STATUS_ERROR_SOURCE).body[0])
    classes = [(path, node) for path, tree in trees.items() for node in ast.walk(tree)
               if isinstance(node, ast.ClassDef) and node.name == STATUS_ERROR]
    if len(classes) != 1 or classes[0][0].name != "play_upload.py" or \
            classes[0][1] not in trees[classes[0][0]].body:
        found.append(f"play_upload.py: {STATUS_ERROR} must be defined exactly once, at its top level")
    for path, node in classes:
        if ast.dump(node) != pinned:
            found.append(f"{path.name}:{node.lineno}: {STATUS_ERROR} differs from STATUS_ERROR_SOURCE "
                         "(printed error message is not pinned)")
    for path, tree in trees.items():
        if path.name != "play_upload.py":
            continue
        for node in ast.walk(tree):
            for name in bound_names(node):
                if name in PROTECTED_NAMES and not (
                        (name == STATUS_ERROR and (path, node) in classes) or
                        (name == "StoreError" and isinstance(node, ast.alias) and node.asname is None)):
                    found.append(f"{path.name}:{getattr(node, 'lineno', 0)}: rebinds {name}, "
                                 f"which the pinned {STATUS_ERROR} relies on")
            if isinstance(node, ast.ImportFrom) and any(alias.name == "StoreError" for alias in node.names) \
                    and (node.module != "store" or node.level):
                found.append(f"{path.name}:{node.lineno}: StoreError must come from store")
            used = [node.id] if isinstance(node, ast.Name) else \
                [alias.name.split(".")[0] for alias in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) \
                else [node.attr] if isinstance(node, ast.Attribute) else []
            for name in used:
                if name in FORBIDDEN_NAMES:
                    found.append(f"{path.name}:{node.lineno}: uses {name}, a way round the {STATUS_ERROR} pin")
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)) and (
                    node.attr == "args" or (isinstance(node.value, ast.Name) and node.value.id == STATUS_ERROR)):
                found.append(f"{path.name}:{node.lineno}: printed error message is assigned directly (.args or a class attribute)")
    return found


def message_problems(root):
    found = []
    trees = {path: ast.parse(path.read_text(), str(path))
             for path in sorted((root / "tools/may_release").glob("*.py")) if not path.name.startswith("test_")}
    printed = printed_error_classes(trees)
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and called_name(node.func) in printed and not one_literal(node):
                if not (path.name == "play_upload.py" and isinstance(node.func, ast.Name) and
                        node.func.id == STATUS_ERROR and not node.keywords and len(node.args) == 1 and
                        isinstance(node.args[0], ast.Attribute) and node.args[0].attr == "status_code" and
                        isinstance(node.args[0].value, ast.Name)):
                    found.append(f"{path.name}:{node.lineno}: printed error message is not one string literal")
            if isinstance(node, ast.ClassDef) and node.name in printed and node.name != STATUS_ERROR:
                # A printed error's own constructor sets its message too. (The status
                # error's constructor is pinned whole by status_error_problems.)
                for call in ast.walk(node):
                    if isinstance(call, ast.Call) and called_name(call.func) == "__init__" and not one_literal(call):
                        found.append(f"{path.name}:{call.lineno}: printed error message is not one string literal")
            if isinstance(node, ast.Raise) and node.exc is not None and not isinstance(node.exc, ast.Call) \
                    and called_name(node.exc) in printed:
                found.append(f"{path.name}:{node.lineno}: printed error raised without a message")
    return found + status_error_problems(trees)


def problems(root=ROOT):
    return workflow_problems(root) + control_problems(root) + message_problems(root)


if __name__ == "__main__":
    failures = problems()
    for failure in failures:
        print("Static check failed: " + failure)
    if failures:
        sys.exit(1)
    print("May store workflow is at activation stage 4 (Android uploads to the Play internal track and iOS uploads "
          "to internal TestFlight, for May and May Playground, May production sign-only in its own job with no Play "
          "secret, each checked loudly), the native compile workflow compiles iOS May Playground only, and the no-secret controls are "
          "structurally present")
