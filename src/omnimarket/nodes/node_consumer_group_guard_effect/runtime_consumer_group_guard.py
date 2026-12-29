# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Operator and tick entry point: print the census, reap long-Empty per-call groups when a state directory is given (OMN-21818), exit 1 when the Empty-group count is over the contract threshold.

uv run python -m omnimarket.nodes.node_consumer_group_guard_effect --bus-lane dev

The host installer runs it as a registry module tick, which passes ``--omni-home`` and
``--state-dir`` and names the bus lane in ``ONEX_CONSUMER_GROUP_GUARD_BUS_LANE``. With a
state directory, every run writes ``census.json`` and only a run within the threshold
writes ``last-run.json``: the liveness watch reads that heartbeat, so a bus over the
threshold, or a census that could not be read, stops it and raises the alarm.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from omnimarket.models.consumer_group_guard import (
    ModelConsumerGroupCensus,
    ModelConsumerGroupGuardRequest,
    ModelConsumerGroupReapRequest,
)
from omnimarket.nodes.node_consumer_group_guard_effect.handlers.handler_consumer_group_guard import (
    HandlerConsumerGroupGuardEffect,
    record,
)
from omnimarket.nodes.node_consumer_group_guard_effect.handlers.handler_group_reaper import (
    HandlerConsumerGroupReaper,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver_route import (
    HandlerLabAlarmDeliverRoute,
)
from omnimarket.nodes.node_projection_lag_alarm_compute.handlers.handler_projection_lag_alarm import (
    HandlerProjectionLagAlarm,
)

BUS_LANE_VARIABLE = "ONEX_CONSUMER_GROUP_GUARD_BUS_LANE"


def reap(
    census: ModelConsumerGroupCensus, bus_lane: str, state_dir: Path
) -> ModelConsumerGroupCensus:
    """Reap long-Empty per-call groups after a readable census; the census keeps its pre-reap count."""
    if census.error:
        return census
    result = asyncio.run(
        HandlerConsumerGroupReaper().handle(
            ModelConsumerGroupReapRequest(bus_lane=bus_lane, state_dir=str(state_dir))
        )
    )
    return census.model_copy(
        update={"groups_reaped": result.groups_reaped, "reap_detail": result.detail}
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bus-lane", default=os.environ.get(BUS_LANE_VARIABLE))
    # Passed by the registry module tick; the census needs no registry path.
    parser.add_argument("--omni-home")
    parser.add_argument("--state-dir", type=Path)
    args = parser.parse_args(argv)
    if not args.bus_lane:
        parser.error("a bus lane is required: give --bus-lane")
    census = asyncio.run(
        HandlerConsumerGroupGuardEffect().handle(
            ModelConsumerGroupGuardRequest(bus_lane=args.bus_lane)
        )
    )
    if args.state_dir is not None:
        census = HandlerConsumerGroupGuardEffect().watch_progress(
            census,
            args.state_dir,
            HandlerProjectionLagAlarm(),
            HandlerLabAlarmDeliverRoute(),
        )
        census = reap(census, args.bus_lane, args.state_dir)
        record(census, args.state_dir)
    sys.stdout.write(census.model_dump_json(indent=2) + "\n")
    return int(census.status != "OK")


__all__ = ["BUS_LANE_VARIABLE", "main", "record"]
