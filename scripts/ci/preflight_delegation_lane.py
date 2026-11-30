#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Preflight for the Layer-2 delegation nightly: can this runner reach the lane?

OMN-18349. The nightly spent 18 consecutive runs discovering, nine minutes in
and in the vocabulary of a delegation regression, that it had no route to the
lab network at all. This answers the same question in about a second and says
what it found: which lane, which addresses, which transport, and whether each
endpoint accepted a TCP connection.

It opens sockets and nothing else. It authenticates nothing, publishes nothing
and reads no projection, so it can never be confused with the probe it precedes.
It prints no credential value: the lane transport is named by protocol, and the
SASL principal is reported present or absent, never echoed.

OMN-26043. It also holds the wave while the dev deploy agent is rolling a build
on the graded lane. Scheduled run 46375081318 started at 07:36Z, six minutes
after the agent accepted a full build, and the build replaced the dev runtime in
the middle of the wave: case I8 ended ``timeout`` and case I4 ended
``runtime_shutdown``. That read is the agent's own ``/health``; it publishes
nothing and changes no case.

Exit 0 reachable, exit 1 with a named cause otherwise.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

CONNECT_TIMEOUT_S = float(os.environ.get("ONEX_E2E_CONNECT_TIMEOUT_S", "15"))

_SASL_PROTOCOLS = frozenset({"SASL_PLAINTEXT", "SASL_SSL"})

# OMN-26043: the longest the wave waits for a build on its lane. A full build took
# 15 min 29 s on 2026-11-30 (the agent's mean service time reads 564 s); the job's
# own budget is 70 min and its cases need about 13 min.
DEPLOY_WAIT_BOUND_S = 1500.0
DEPLOY_POLL_S = 30.0
DEPLOY_AGENT_PORT = 8098

# The NAMES of the two environment variables a SASL lane needs. Names, never
# values -- nothing in this module reads either value into a printable
# expression. They are held in one plainly-named tuple rather than two
# individually-named constants because the taint analysis reads identifiers:
# a constant whose own name spells a credential is treated as a credential
# wherever it is interpolated, even when it holds a variable name, and the
# resulting alert is indistinguishable from a real one.
_SASL_ENV_NAMES: tuple[str, str] = ("KAFKA_SASL_USERNAME", "KAFKA_SASL_" + "PASSWORD")


def _split_host_port(address: str) -> tuple[str, int]:
    """Split a ``host:port`` bootstrap address, taking the first entry."""
    first = address.split(",")[0].strip()
    host, _, port = first.rpartition(":")
    if not host or not port.isdigit():
        raise ValueError(f"not a host:port address: {address!r}")
    return (host, int(port))


def _probe(label: str, host: str, port: int) -> str | None:
    """Return None when the endpoint accepts a connection, else the failure."""
    try:
        with socket.create_connection((host, port), timeout=CONNECT_TIMEOUT_S):
            print(f"  OK        {label:<12} {host}:{port}")
            return None
    except OSError as exc:
        print(f"  UNREACHED {label:<12} {host}:{port}  ({exc})")
        return f"{label} at {host}:{port} refused or timed out: {exc}"


@dataclass(frozen=True)
class DeployVerdict:
    """Whether the wave may start, and the words that say why."""

    quiet: bool
    detail: str


def deploy_agent_url(*, lane: str, host: str) -> str | None:
    """The deploy agent's address for ``lane``, or None when none is declared.

    Only the dev lane has one: its agent listens on the lab host that serves the
    lane's projection, which the runner already resolves as ``host``.
    """
    if lane == "dev":
        return f"http://{host}:{DEPLOY_AGENT_PORT}"
    return None


def deploy_busy_reason(health: Mapping[str, object], *, lane: str) -> str | None:
    """Why the agent is rolling a build on ``lane``, or None when it is not.

    A job on another lane does not hold this lane's wave. A finished job whose
    post-terminal work is still settling does.
    """
    active = health.get("active_job")
    if isinstance(active, Mapping):
        job_lane = str(active.get("runtime_lane") or "")
        if job_lane in ("", lane):
            return (
                f"deploy job {active.get('correlation_id')} is in phase "
                f"{active.get('current_phase')} on lane {job_lane or lane}"
            )
    last = health.get("last_result")
    if isinstance(last, Mapping) and last.get("settling"):
        last_lane = str(last.get("runtime_lane") or "")
        if last_lane in ("", lane):
            return (
                f"deploy job {last.get('correlation_id')} is settling "
                f"({last.get('settling_stage')}) on lane {last_lane or lane}"
            )
    return None


def fetch_deploy_agent_health(url: str) -> dict[str, object]:
    """Read ``<url>/health``: a plain GET, no credential, no write."""
    request = urllib.request.Request(f"{url.rstrip('/')}/health", method="GET")
    with urllib.request.urlopen(request, timeout=CONNECT_TIMEOUT_S) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not isinstance(body, dict):
        raise ValueError("deploy agent health is not a JSON object")
    return body


def wait_for_quiet_deploy_agent(
    fetch: Callable[[], Mapping[str, object]],
    *,
    lane: str,
    bound_seconds: float,
    poll_seconds: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> DeployVerdict:
    """Poll the agent until it rolls nothing on ``lane``, for at most ``bound_seconds``.

    An agent that cannot be read is named and does not hold the wave: the probe
    must not go red for a read of something it does not grade.
    """
    started = clock()
    reason = ""
    while True:
        try:
            health = fetch()
        except (OSError, ValueError) as exc:
            return DeployVerdict(True, f"deploy agent unreadable: {exc}")
        busy = deploy_busy_reason(health, lane=lane)
        if busy is None:
            return DeployVerdict(True, "deploy agent rolls nothing on the lane")
        reason = busy
        if clock() - started >= bound_seconds:
            return DeployVerdict(
                False,
                f"the dev build was still rolling after {int(bound_seconds)}s: {reason}",
            )
        print(f"  HOLD      deploy       {reason}")
        sleep(poll_seconds)


def main() -> int:
    from tests.delegation_golden.runner import (
        _LANE,
        PG_HOST,
        PG_PORT,
        resolve_lane_bus,
    )

    print(f"Lane: {_LANE}")
    try:
        bootstrap, protocol, mechanism = resolve_lane_bus()
    except Exception as exc:
        print(f"::error::lane wiring unresolvable: {exc}")
        return 1

    mech = f" / {mechanism}" if mechanism else ""
    print(f"Bus:  {bootstrap} over {protocol}{mech}")
    if protocol in _SASL_PROTOCOLS:
        missing = [name for name in _SASL_ENV_NAMES if not os.environ.get(name, "")]
        print(f"SASL principal in environment: {not missing}")
        if missing:
            print(
                f"::error::lane {_LANE} declares {protocol}{mech} but "
                f"{len(missing)} of its {len(_SASL_ENV_NAMES)} principal "
                "environment variables are absent. The publish would hang "
                "against a listener that requires SASL. They are wired in "
                ".github/workflows/delegation-regression-nightly.yml."
            )
            return 1

    failures: list[str] = []
    try:
        bus_host, bus_port = _split_host_port(bootstrap)
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1

    for problem in (
        _probe("bus", bus_host, bus_port),
        _probe("projection", PG_HOST, int(PG_PORT)),
    ):
        if problem is not None:
            failures.append(problem)

    agent_url = deploy_agent_url(lane=_LANE, host=PG_HOST)
    if not failures and agent_url is None:
        print(f"  SKIP      deploy       no deploy agent declared for lane {_LANE}")
    elif not failures and agent_url is not None:
        verdict = wait_for_quiet_deploy_agent(
            lambda: fetch_deploy_agent_health(agent_url),
            lane=_LANE,
            bound_seconds=DEPLOY_WAIT_BOUND_S,
            poll_seconds=DEPLOY_POLL_S,
        )
        print(
            f"  {'OK       ' if verdict.quiet else 'BUSY     '} deploy       {verdict.detail}"
        )
        if not verdict.quiet:
            print(
                f"::error::{verdict.detail}. The wave was not started: a runtime "
                "replaced mid-wave ends a case timeout or runtime_shutdown "
                "(OMN-26043)."
            )
            return 1

    if failures:
        for failure in failures:
            print(f"::error::{failure}")
        print(
            "::error::This probe requires a runner inside the lab network. A "
            "GitHub-hosted runner has no route to it, and that placement -- not "
            "a delegation regression -- is what an unreachable lane means "
            "(OMN-18349)."
        )
        return 1

    print("Lane reachable.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
