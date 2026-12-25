# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_delegation_deploy_wait_effect``.

Reads the dev deploy agent's ``/health`` and holds until it has no job on the graded
lane. Only the dev lane has an agent, on the lab host that serves the lane's
projection (``--host``); any other lane is skipped by name. The lane and host are
arguments, never environment reads: the runner resolves both once and the workflow
passes them on.

Exit codes: 0 the wave may start (or the lane has no agent); 1 the build was still
rolling at the bound; 3 the dev lane named no host.

Usage: ``--lane <lane> [--host <host>] [--bound-seconds N] [--poll-seconds N]``.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from collections.abc import Mapping, Sequence

from omnimarket.nodes.node_delegation_deploy_wait_effect.handlers.handler_deploy_wait import (
    HandlerDeployWait,
)
from omnimarket.nodes.node_delegation_deploy_wait_effect.models.model_deploy_wait import (
    ModelDeployWaitRequest,
)

DEPLOY_WAIT_BOUND_S = 1500.0
DEPLOY_POLL_S = 30.0
DEPLOY_AGENT_PORT = 8098
CONNECT_TIMEOUT_S = 15.0


def deploy_agent_url(*, lane: str, host: str) -> str | None:
    """The deploy agent's address for ``lane``, or None when none is declared."""
    return f"http://{host}:{DEPLOY_AGENT_PORT}" if lane == "dev" else None


def fetch_deploy_agent_health(url: str, timeout_s: float) -> Mapping[str, object]:
    """Read ``<url>/health``: a plain GET, no credential, no write."""
    request = urllib.request.Request(f"{url.rstrip('/')}/health", method="GET")
    with urllib.request.urlopen(request, timeout=timeout_s) as response:
        body = json.loads(response.read().decode("utf-8"))
    if not isinstance(body, dict):
        raise ValueError("deploy agent health is not a JSON object")
    return body


def _say(line: str) -> None:
    sys.stdout.write(f"{line}\n")
    sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_delegation_deploy_wait_effect")
    parser.add_argument("--lane", required=True)
    parser.add_argument("--host", default="")
    parser.add_argument("--bound-seconds", type=float, default=DEPLOY_WAIT_BOUND_S)
    parser.add_argument("--poll-seconds", type=float, default=DEPLOY_POLL_S)
    args = parser.parse_args(argv)
    lane = args.lane
    host = args.host.strip()
    if lane == "dev" and not host:
        _say("::error::the dev lane needs --host, the lab host that serves its agent")
        return 3
    url = deploy_agent_url(lane=lane, host=host)
    if url is None:
        _say(f"  SKIP      deploy       no deploy agent declared for lane {lane}")
        return 0
    handler = HandlerDeployWait(
        lambda: fetch_deploy_agent_health(url, CONNECT_TIMEOUT_S),
        on_hold=lambda reason: _say(f"  HOLD      deploy       {reason}"),
    )
    verdict = handler.handle(
        ModelDeployWaitRequest(
            lane=lane,
            bound_seconds=args.bound_seconds,
            poll_seconds=args.poll_seconds,
        )
    )
    _say(
        f"  {'OK       ' if verdict.quiet else 'BUSY     '} deploy       {verdict.detail}"
    )
    if not verdict.quiet:
        _say(
            f"::error::{verdict.detail}. The wave was not started: a runtime "
            "replaced mid-wave ends a case timeout or runtime_shutdown (OMN-26043)."
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
