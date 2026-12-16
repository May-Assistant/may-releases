"""May's checks pump (checks-pump.yml): every 15 minutes, dispatch each pull-request schedule, so may-app and
may-design-system heads get their checks without waiting on GitHub's own schedule.

Why: the schedules (android-ci-schedule.yml, backend-ci-schedule.yml, web-ci-schedule.yml, ios-core-schedule.yml,
ds-tests-schedule.yml) are set to every 15 minutes, but GitHub starts this repository's scheduled runs only one to three times a day (each
schedule's run list, Dec 2026), and each run checks one head. GitHub does start a run that this repository's own
GITHUB_TOKEN dispatches, so the pump dispatches each schedule itself and then, before its job's time runs out,
dispatches the pump again. Its own cron is only the restart if that chain ever breaks.

The pump chooses nothing and reads no may-app or design-system data: each schedule it dispatches admits, picks and
dispatches its one head exactly as on its own cron. Its one credential is GITHUB_TOKEN (actions: write), and its only
writes are a bare dispatch, on main with no inputs, of one of SCHEDULES or of the pump itself; pump_dispatch refuses
any other path or payload before anything is sent. A schedule whose last run is still queued or running is not
dispatched again that round (a second pending run in its concurrency group would only replace the first). Every line
it prints is fixed apart from counts.
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

# Run as `python3 -I -S -B`: the script folder is not on sys.path, so append it after the standard library.
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from android_ci_schedule import API, BUSY, ScheduleError, check_run
from gate import CONTROL_REPO, GateDenial

SCHEDULES = ("android-ci-schedule.yml", "backend-ci-schedule.yml", "web-ci-schedule.yml", "ios-core-schedule.yml",
             "ds-tests-schedule.yml")
PUMP = "checks-pump.yml"
# 15 minutes between rounds, the schedules' own cron; the job's timeout (checks-pump.yml) is 350 minutes, so the
# pump hands on to its next run at 330, well inside it.
EVERY, FOR = 15 * 60, 330 * 60


def dispatch_path(workflow):
    return f"actions/workflows/{workflow}/dispatches"


def runs_path(workflow):
    return f"actions/workflows/{workflow}/runs?per_page=1"


def pump_get(path, token, opener=None):
    """One read of this repository's Actions API, a schedule's latest run only: (status, body). Never printed."""
    if path not in {runs_path(workflow) for workflow in SCHEDULES}:
        raise ScheduleError("The pump reads nothing but a schedule's latest run")
    request = urllib.request.Request(f"{API}/repos/{CONTROL_REPO}/{path}", headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=30) as response:
            return response.status, response.read(1024 * 1024)
    except urllib.error.HTTPError as error:
        return error.code, b""
    except (urllib.error.URLError, TimeoutError):
        return 0, b""


def pump_dispatch(path, token, payload, opener=None):
    """The pump's one kind of write: a bare dispatch, on main with no inputs, of a schedule or of the pump itself.
    Any other path or payload is refused before anything is sent. Returns the status."""
    if path not in {dispatch_path(workflow) for workflow in SCHEDULES + (PUMP,)}:
        raise ScheduleError("The pump writes nothing but a schedule's or its own dispatch")
    if payload != {"ref": "main"}:
        raise ScheduleError("The dispatch is not exactly main with no inputs")
    request = urllib.request.Request(f"{API}/repos/{CONTROL_REPO}/{path}", data=json.dumps(payload).encode(),
                                     method="POST", headers={
                                         "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json",
                                         "Content-Type": "application/json", "X-GitHub-Api-Version": "2022-11-28"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=30) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, TimeoutError):
        return 0


def busy(workflow, token, get=pump_get):
    """Whether the schedule's latest run is still queued or running. An unreadable answer counts as busy: that
    schedule waits for the next round rather than risk replacing a pending run."""
    status, body = get(runs_path(workflow), token)
    if status != 200:
        return True
    try:
        runs = json.loads(body).get("workflow_runs")
    except (ValueError, AttributeError):
        return True
    if not isinstance(runs, list):
        return True
    return bool(runs) and isinstance(runs[0], dict) and runs[0].get("status") in BUSY


def round_once(token, get=pump_get, post=pump_dispatch):
    """(dispatched, waiting, refused) counts for one round over SCHEDULES."""
    dispatched = waiting = refused = 0
    for workflow in SCHEDULES:
        if busy(workflow, token, get):
            waiting += 1
            continue
        if post(dispatch_path(workflow), token, {"ref": "main"}) in (200, 204):
            dispatched += 1
        else:
            refused += 1
    return dispatched, waiting, refused


def pump(token, every=EVERY, last=FOR, clock=time.monotonic, sleep=time.sleep, get=pump_get, post=pump_dispatch):
    start = clock()
    rounds = 0
    while True:
        dispatched, waiting, refused = round_once(token, get, post)
        rounds += 1
        print(f"May checks pump: round {int(rounds)}, {int(dispatched)} schedules dispatched, {int(waiting)} still "
              f"running, {int(refused)} refused")
        if clock() - start + every > last:
            break
        sleep(every)
    if post(dispatch_path(PUMP), token, {"ref": "main"}) not in (200, 204):
        raise ScheduleError("The pump could not dispatch its next run; its cron restarts it")
    print(f"May checks pump: {int(rounds)} rounds done; the next pump run is dispatched")


def main():
    parser = argparse.ArgumentParser()
    parser.parse_args()
    check_run()
    token = os.environ.get("GH_TOKEN")
    if not token:
        raise GateDenial("GitHub metadata token unavailable")
    pump(token)


if __name__ == "__main__":
    try:
        main()
    except GateDenial as denial:
        raise SystemExit("May checks pump denied: " + denial.args[0]) from None
    except ScheduleError as error:
        raise SystemExit("May checks pump stopped: " + error.args[0]) from None
    except Exception:
        raise SystemExit("May checks pump stopped; its cron restarts it") from None
