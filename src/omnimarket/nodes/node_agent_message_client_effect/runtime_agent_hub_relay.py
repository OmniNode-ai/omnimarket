# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Agent Hub relay of a lab host, run by its registry_module_tick unit (agent-message-relay-systemd).

The unit runs this module as a long-running service: it starts ``onex agent-message relay-agent-hub`` with
``--interval``, so one process keeps the loopback Agent Hub room and the agent message topic joined until it is stopped.
Everything the relay needs comes from the unit's environment (the unit's own settings plus the host-owned environment
file), never from a typed command line: ``ONEX_AGENT_HUB_URL``, ``ONEX_AGENT_HUB_TOKEN_FILE``, ``ONEX_AGENT_HUB_BUS_TO``
and ``ONEX_AGENT_HUB_THREAD`` are required, ``ONEX_AGENT_HUB_INTERVAL`` (seconds, default 5) and
``ONEX_AGENT_MESSAGE_BUS_LANE`` (default ``dev``) are optional, and the registered relay sender is ``$ONEX_LANE``. The
relay cursors live in ``<state dir>/relay-state.json``. A missing required variable ends the run with exit 2 naming each,
so the unit's ``Restart=on-failure`` shows it. A hub that refuses connections is not a failure: the relay waits inside
the one process, doubling the wait from the interval up to 300 seconds and saying so on stderr, then resumes from its
cursor (OMN-27631). ``--probe`` names the missing variables without reading a file or the bus.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping

REQUIRED_ENVIRONMENT = (
    "ONEX_AGENT_HUB_URL",
    "ONEX_AGENT_HUB_TOKEN_FILE",
    "ONEX_AGENT_HUB_BUS_TO",
    "ONEX_AGENT_HUB_THREAD",
)
DEFAULT_INTERVAL = "5"
DEFAULT_BUS_LANE = "dev"
STATE_FILE_NAME = "relay-state.json"


def missing_environment(environ: Mapping[str, str]) -> list[str]:
    """The required variables the environment leaves empty, sorted."""
    return sorted(
        name for name in REQUIRED_ENVIRONMENT if not environ.get(name, "").strip()
    )


def relay_argv(environ: Mapping[str, str], state_dir: str) -> list[str]:
    """The ``onex agent-message`` arguments of the long-running relay."""
    missing = missing_environment(environ)
    if missing:
        raise ValueError(f"missing {', '.join(missing)}")
    if not state_dir:
        raise ValueError("missing --state-dir")
    interval = environ.get("ONEX_AGENT_HUB_INTERVAL", "").strip() or DEFAULT_INTERVAL
    if float(interval) <= 0:
        raise ValueError("ONEX_AGENT_HUB_INTERVAL must be above 0")
    bus_lane = (
        environ.get("ONEX_AGENT_MESSAGE_BUS_LANE", "").strip() or DEFAULT_BUS_LANE
    )
    return [
        "relay-agent-hub",
        "--hub-url",
        environ["ONEX_AGENT_HUB_URL"],
        "--hub-token-file",
        environ["ONEX_AGENT_HUB_TOKEN_FILE"],
        "--bus-to",
        environ["ONEX_AGENT_HUB_BUS_TO"],
        "--thread",
        environ["ONEX_AGENT_HUB_THREAD"],
        "--state-file",
        os.path.join(state_dir, STATE_FILE_NAME),
        "--interval",
        interval,
        "--bus-lane",
        bus_lane,
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="runtime_agent_hub_relay")
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--omni-home", dest="registry_root", default="")
    parser.add_argument("--state-dir", default="")
    args = parser.parse_args(argv)
    if args.probe:
        from omnimarket.nodes.node_agent_message_client_effect.cli import (
            agent_message_group,
        )

        sys.stdout.write(
            json.dumps({"probe": "ok", "missing": missing_environment(os.environ)})
            + "\n"
        )
        return 0
    try:
        relay = relay_argv(os.environ, args.state_dir)
    except ValueError as refusal:
        sys.stderr.write(f"refused: relay: {refusal}\n")
        return 2
    from omnimarket.nodes.node_agent_message_client_effect.cli import (
        agent_message_group,
    )

    try:
        agent_message_group(
            args=relay, prog_name="onex agent-message", standalone_mode=True
        )
    except SystemExit as ended:
        return (
            ended.code
            if isinstance(ended.code, int)
            else (0 if ended.code is None else 1)
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
