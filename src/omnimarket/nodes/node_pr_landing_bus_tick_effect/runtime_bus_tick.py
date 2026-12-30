# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the landing bus tick on a host, or one request for a tick (OMN-19998).

    python -m omnimarket.nodes.node_pr_landing_bus_tick_effect             # a pass: serve the open requests
    python -m omnimarket.nodes.node_pr_landing_bus_tick_effect --request   # ask for one tick

A pass reads the overlay (<root>/node_pr_landing_bus_tick_effect/overlay.yaml under
ONEX_SKILL_OVERLAY_ROOTS, or the file ONEX_LANDING_BUS_TICK_OVERLAY_FILE names), reads this scope's
unanswered requests from the bus and hands each to the handler: the host that takes the lease serves
the tick, every other host leaves it. Every host runs the same pass with the same overlay; none of
them is the tick's host. A request is published the same way from any machine that can reach the bus.

With a draft_steps section in the overlay the pass also gives a served tick its hands (OMN-27838): the heal
node for a conflicting join, the lab prover node for the whole test run and the Lab line.

Exit 0: every request was served or left to its lease holder, or none was open. Exit 1: a tick this
host held the lease for ended in the typed failed event. Exit 3: the overlay could not be read, it
enables act mode, the host has no name, or the bus could not be read; nothing was served.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.models.landing_bus_tick import (
    EnumBusTickStatus,
    ModelLandingBusTickResult,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_bus_tick import (
    MODE,
    HandlerPrLandingBusTick,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.handler_pr_landing_draft_steps import (
    HandlerPrLandingDraftSteps,
    ProtocolContractHeal,
    ProtocolLabProverStep,
    ProtocolLabStateReader,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
    ProtocolTopicLog,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.models.model_bus_tick_overlay import (
    OVERLAY_ID,
    EnumBusTickBackend,
    ModelBusTickDraftStepsOverlay,
    ModelBusTickOverlay,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.runtime_pr_landing_heal import (
    heal_container,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.handlers.handler_pr_landing_lab_prover import (
    DetachedLabProverPort,
    HandlerPrLandingLabProver,
    LabProverPort,
)

PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
OVERLAY_FILE_ENV = "ONEX_LANDING_BUS_TICK_OVERLAY_FILE"
REQUEST_HOST = "request"


def load_bus_tick_overlay(*, explicit: object | None = None) -> ModelBusTickOverlay:
    """Read the overlay; a missing or invalid one refuses naming the fields it lacks."""
    try:
        return load_structured_overlay(
            OVERLAY_ID,
            ModelBusTickOverlay,
            explicit=explicit,
            file_env=OVERLAY_FILE_ENV,
        )
    except NodeOverlayError as exc:
        raise ValueError(str(exc)) from None


def build_log(overlay: ModelBusTickOverlay) -> ProtocolTopicLog:
    if overlay.backend is EnumBusTickBackend.INMEMORY:
        return InMemoryTopicLog()
    from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.lane_topic_log import (
        LaneTopicLog,
    )

    return LaneTopicLog(
        bus_lane=overlay.bus_lane,
        workspace_root=overlay.workspace_root,
        bootstrap_servers=overlay.bootstrap_servers,
        timeout_seconds=overlay.read_timeout_seconds,
    )


async def _draft_box(
    settings: ModelBusTickDraftStepsOverlay,
) -> ModelONEXContainer:
    """This host's nodes and ports for the draft-step hand-over."""
    lab = DetachedLabProverPort(
        Path(settings.lab_root).expanduser(),
        settings.prover_argv,
        kill_wait_seconds=settings.kill_wait_seconds,
    )
    box = await heal_container(Path(settings.repos_root).expanduser())
    register: Any = box.service_registry.register_instance
    await register(LabProverPort, lab)
    await register(ProtocolLabStateReader, lab)
    await register(ProtocolContractHeal, HandlerPrLandingHeal(box))
    await register(ProtocolLabProverStep, HandlerPrLandingLabProver(box))
    return box


def run_once(
    overlay: ModelBusTickOverlay,
    *,
    log: ProtocolTopicLog | None = None,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> tuple[int, dict[str, object]]:
    """One pass: the exit code and the line it prints."""
    if overlay.act_enabled:
        return 3, {
            "status": "act_refused",
            "detail": "this runtime runs observe mode only and never constructs a writer",
        }
    source = os.environ if environ is None else environ
    host = source.get(overlay.host_env, "").strip()
    if not host:
        return 3, {
            "status": "overlay_refused",
            "detail": f"the host identity variable {overlay.host_env} is unset or empty",
        }
    handler = HandlerPrLandingBusTick(
        overlay=overlay,
        host=host,
        log=log if log is not None else build_log(overlay),
        clock=clock,
    )
    hands = (
        None
        if overlay.draft_steps is None
        else HandlerPrLandingDraftSteps(asyncio.run(_draft_box(overlay.draft_steps)))
    )
    results: list[ModelLandingBusTickResult] = []
    try:
        for request in handler.unanswered():
            results.append(handler.serve(request, hands=hands))
    except (
        Exception
    ) as exc:  # the bus could not be read or written, or the lease log is unreadable
        return 3, {
            "status": "bus_unread",
            "host": host,
            "detail": type(exc).__name__,
            "reason": str(exc)[:200],
            "ticks": [HandlerPrLandingBusTick.tick_line(result) for result in results],
        }
    count = {
        status: sum(result.status is status for result in results)
        for status in EnumBusTickStatus
    }
    failed = count[EnumBusTickStatus.FAILED]
    completed = count[EnumBusTickStatus.COMPLETED]
    line: dict[str, object] = {
        "status": (
            "no_requests"
            if not results
            else "failed"
            if failed
            else "served"
            if completed
            else "left"
        ),
        "mode": MODE,
        "host": host,
        "scope": overlay.scope,
        "requests": len(results),
        "completed": completed,
        "failed": failed,
        "lease_held": count[EnumBusTickStatus.LEASE_HELD],
        "lease_refused": count[EnumBusTickStatus.LEASE_REFUSED],
        "ticks": [HandlerPrLandingBusTick.tick_line(result) for result in results],
    }
    return (1 if failed else 0), line


def request_once(
    overlay: ModelBusTickOverlay,
    *,
    requested_by: str,
    log: ProtocolTopicLog | None = None,
    clock: Callable[[], datetime] | None = None,
) -> dict[str, object]:
    """Publish one request for a tick of the overlay's scope; the line it prints."""
    handler = HandlerPrLandingBusTick(
        overlay=overlay,
        host=REQUEST_HOST,
        log=log if log is not None else build_log(overlay),
        clock=clock,
    )
    request = handler.request(requested_by)
    return {
        "status": "requested",
        "correlation_id": str(request.correlation_id),
        "scope": request.scope,
        "requested_at": request.requested_at.isoformat(),
        "requested_by": request.requested_by,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_pr_landing_bus_tick_effect",
        description="One pass of the landing bus tick on this host, or one request for a tick",
    )
    parser.add_argument(
        PROBE_FLAG,
        action="store_true",
        help="Start check: exit 0 and print one status line without loading an overlay or reading the bus",
    )
    parser.add_argument(
        "--request",
        action="store_true",
        help="Publish one request for a tick of the overlay's scope and exit; serves nothing",
    )
    parser.add_argument(
        "--requested-by",
        default="operator",
        help="Who asks, recorded on the request (with --request)",
    )
    add_tick_arguments(parser)
    return parser


def main(argv: list[str] | None = None) -> int:
    """--probe exits 0 after one status line; a pass writes last-run.json, the unit heartbeat."""
    args = _parser().parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return 0
    code: int
    line: dict[str, object]
    try:
        overlay = load_bus_tick_overlay()
    except ValueError as exc:
        code, line = 3, {"status": "overlay_refused", "detail": str(exc)}
    else:
        if args.request:
            try:
                code, line = 0, request_once(overlay, requested_by=args.requested_by)
            except Exception as exc:  # the bus refused the request
                code, line = (
                    3,
                    {
                        "status": "bus_unread",
                        "detail": type(exc).__name__,
                        "reason": str(exc)[:200],
                    },
                )
            sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
            return code
        code, line = run_once(overlay)
    write_tick_heartbeat(args.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


__all__: list[str] = [
    "OVERLAY_FILE_ENV",
    "build_log",
    "load_bus_tick_overlay",
    "main",
    "request_once",
    "run_once",
]

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
