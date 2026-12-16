#!/usr/bin/env python3
"""Keep Pulsar's message queue consumers alive and the information page's status current.

Pulsar's queue consumers stop for good when RabbitMQ refuses the login or the vhost, typically because
the cluster was built before Galaxy's admins created the account. The process keeps running, so systemd
sees nothing wrong, and Pulsar does not reconnect once the account exists. This script looks at the log
of the service's current run only (its systemd invocation id):

* consumers stopped, RabbitMQ refused the login or vhost: ``waiting_for_mq``, restart Pulsar
* consumers stopped for another reason:                   ``failed`` with the log lines, restart Pulsar
* RabbitMQ unreachable (Pulsar retried within --window):  ``failed``, no restart (Pulsar retries itself)
* service inactive or failed:                             ``failed``, left alone (stopped on purpose or by systemd)
* service (re)starting, or its current run unknown:       nothing changes
* otherwise:                                              ``running``

The state goes into the ``pulsar_service``, ``pulsar_service_message`` and ``pulsar_service_checked``
lines of byoc-connection.yml, which the information page reads; the message holds only details (log
lines), the page explains the states. A systemd timer runs this every minute; a restart happens only for
a run at least ``--restart-after`` seconds old, so Pulsar is restarted at most that often. After a
restart that connects, the new run's log is clean, so it is not restarted again. ``--report`` prints the state as JSON and
changes nothing (used by the role during the cluster build).

Standard library only; runs as root.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone

CONSUMER_STOPPED = "consumer quitting in problematic fashion"
# AccessRefused: no such user or wrong password; NotAllowed: the user has no access to the vhost yet
NOT_ACTIVE_YET = ("ACCESS_REFUSED", "NOT_ALLOWED")
RETRYING = "will retry"  # Pulsar's warning for each failed reconnect to an unreachable RabbitMQ
DOWN = ("inactive", "failed")
OWN_KEYS = ("pulsar_service:", "pulsar_service_message:", "pulsar_service_checked:")
LOG_LINES = 20


def run(*args: str) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, check=False).stdout
    except OSError:
        return ""


def secret(secrets_file: str) -> str:
    """The RabbitMQ password from byoc-secrets.yml ("password: ..."), to keep it out of the page."""
    try:
        with open(secrets_file) as f:
            for line in f:
                if line.startswith("password:"):
                    value = line.split(":", 1)[1].strip()
                    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                        value = value[1:-1]
                    return value
    except OSError:
        pass
    return ""


def mask(text: str, password: str) -> str:
    return text.replace(password, "********") if password else text


def state_of(unit: str, password: str, window: str) -> tuple[str, str, bool] | None:
    """Returns (state, message, restart), or None when nothing can be said now."""
    active = run("systemctl", "is-active", unit).strip()
    if active in DOWN:
        return "failed", f"{unit} is {active}", False
    if active != "active":  # activating (e.g. a systemd auto-restart), reloading, deactivating
        return None
    invocation = run("systemctl", "show", "-p", "InvocationID", "--value", unit).strip()
    if not invocation:
        return None
    query = ("journalctl", f"_SYSTEMD_INVOCATION_ID={invocation}", "-o", "cat", "--no-pager")
    log = run(*query)
    lines = log.strip().splitlines()
    if CONSUMER_STOPPED in log:
        refused = [line.strip() for line in lines if any(code in line for code in NOT_ACTIVE_YET)]
        if refused:
            return "waiting_for_mq", mask(refused[-1], password), True
        return "failed", mask("\n".join(lines[-LOG_LINES:]), password), True
    retries = [line.strip() for line in run(*query, "--since", f"-{window}").splitlines() if RETRYING in line]
    if retries:
        return "failed", mask(retries[-1], password), False
    return "running", "", False


def run_age(unit: str) -> float:
    """Seconds since the unit's current run became active; very large when unknown."""
    started = run("systemctl", "show", "-p", "ActiveEnterTimestampMonotonic", "--value", unit).strip()
    try:
        return time.monotonic() - int(started) / 1e6
    except ValueError:
        return float("inf")


def write_state(summary: str, state: str, message: str) -> None:
    """Replace the pulsar_service lines, keep everything else, then swap the file in atomically so that
    readers never see it half written. Owner and mode are copied from the old file."""
    with open(summary) as f:
        lines = [line for line in f if not line.startswith(OWN_KEYS)]
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines.append(f"pulsar_service: {state}\n")
    if message:
        lines.append(f"pulsar_service_message: {json.dumps(message)}\n")
    checked = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines.append(f'pulsar_service_checked: "{checked}"\n')
    old = os.stat(summary)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(summary)), prefix=".byoc-connection.")
    try:
        with os.fdopen(fd, "w") as f:
            f.writelines(lines)
        os.chmod(tmp, old.st_mode & 0o7777)
        if os.geteuid() == 0:
            os.chown(tmp, old.st_uid, old.st_gid)
        os.replace(tmp, summary)
    except BaseException:
        os.unlink(tmp)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--unit", default="pulsar.service")
    parser.add_argument("--summary", default="/opt/pulsar/byoc-connection.yml")
    parser.add_argument("--secrets", default="/opt/pulsar/byoc-secrets.yml")
    parser.add_argument("--window", default="5min", help="how far back a reconnect retry counts (journalctl --since)")
    parser.add_argument(
        "--restart-after",
        type=int,
        default=300,
        help="restart only a Pulsar run at least this many seconds old (the check itself can run more often)",
    )
    parser.add_argument("--report", action="store_true", help="print the state as JSON, change nothing")
    args = parser.parse_args()

    result = state_of(args.unit, secret(args.secrets), args.window)
    if args.report:
        state, message = result[:2] if result else ("not checked", "")
        print(json.dumps({"state": state, "message": message}))
        return
    if result is None:
        return
    state, message, restart = result
    write_state(args.summary, state, message)
    if restart and run_age(args.unit) >= args.restart_after:
        run("systemctl", "restart", args.unit)


if __name__ == "__main__":
    main()
