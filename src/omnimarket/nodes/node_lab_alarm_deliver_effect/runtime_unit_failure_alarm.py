# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host command of a unit's end: one delivery request to this node, over the host's bus login (OMN-28112).

A systemd user unit runs it with the unit's result. A failed run publishes an ALARM whose subject is
``host/unit`` and whose condition is the contract's failed condition, or its finding condition for an exit the
contract declares as a unit reporting a finding. A successful run publishes, for each of the two conditions, an OK
that ends this subject's episode alone, with its recovery notice. The delivery owns the episode, the repeat
interval, the ledger row, the owner route and the post, so this command holds no channel credential and no state.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.models.model_unit_failure_alarm import (
    ModelUnitFailureAlarmConfig,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    load_unit_failure_alarm,
)

EXIT_NOT_PUBLISHED = 1
_SUCCESS = "success"
_EXIT_RESULT = "exit-code"


class ProtocolSend(Protocol):
    async def __call__(
        self, *, topic: str, key: str, value: bytes, lane: str, root: Path
    ) -> None: ...


async def _send_on_lane(
    *, topic: str, key: str, value: bytes, lane: str, root: Path
) -> None:
    async with open_lane_bus(
        bus="kafka", lane=lane, kafka_bootstrap=None, root=root
    ) as bus:
        await bus.publish(topic, key.encode("utf-8"), value)


def build_requests(
    *,
    config: ModelUnitFailureAlarmConfig,
    unit: str,
    host: str,
    result: str,
    exit_code: str,
    exit_status: str,
) -> tuple[ModelLabAlarmDeliveryRequest, ...]:
    """The delivery requests one unit end amounts to."""
    subject = f"{host}/{unit}"
    reading = f"result={result} exit_code={exit_code} exit_status={exit_status}"
    if result == _SUCCESS:
        return tuple(
            ModelLabAlarmDeliveryRequest(
                correlation_id=str(uuid.uuid4()),
                condition=condition,
                outcome=EnumDeliveryCondition.OK,
                cleared_subjects=(subject,),
                recovery_detail=f"{condition}: {unit} on {host} ran successfully",
                evidence=reading,
            )
            for condition in (config.failed_condition, config.finding_condition)
        )
    finding = result == _EXIT_RESULT and any(
        item.unit == unit and str(item.status) == exit_status
        for item in config.finding_exits
    )
    condition = config.finding_condition if finding else config.failed_condition
    said = (
        f"{unit} on {host} exited to report a finding, its run is not broken"
        if finding
        else f"{unit} on {host} failed"
    )
    return (
        ModelLabAlarmDeliveryRequest(
            correlation_id=str(uuid.uuid4()),
            condition=condition,
            outcome=EnumDeliveryCondition.ALARM,
            alarms=(
                ModelLabAlarm(
                    condition=condition, subject=subject, detail=f"{said}: {reading}"
                ),
            ),
            evidence=reading,
        ),
    )


def _envelope(topic: str, request: ModelLabAlarmDeliveryRequest) -> bytes:
    return (
        ModelEventEnvelope[dict[str, object]](
            payload=request.model_dump(mode="json"),
            correlation_id=uuid.UUID(request.correlation_id),
            event_type=event_type_for(topic),
        )
        .model_dump_json()
        .encode("utf-8")
    )


async def _publish(
    send: ProtocolSend,
    topic: str,
    requests: Sequence[ModelLabAlarmDeliveryRequest],
    *,
    lane: str,
    root: Path,
    key: str,
) -> None:
    for request in requests:
        await send(
            topic=topic,
            key=key,
            value=_envelope(topic, request),
            lane=lane,
            root=root,
        )


def main(
    argv: Sequence[str] | None = None, *, send: ProtocolSend = _send_on_lane
) -> int:
    parser = argparse.ArgumentParser(prog="onex-unit-failure-alarm")
    parser.add_argument("--unit", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--result", required=True, help="systemd's service result")
    parser.add_argument("--exit-code", default="unread")
    parser.add_argument("--exit-status", default="unread")
    parser.add_argument("--bus-lane", required=True)
    parser.add_argument("--workspace-root", required=True, type=Path)
    args = parser.parse_args(argv)
    topic, config = load_unit_failure_alarm()
    requests = build_requests(
        config=config,
        unit=args.unit,
        host=args.host,
        result=args.result,
        exit_code=args.exit_code,
        exit_status=args.exit_status,
    )
    try:
        asyncio.run(
            _publish(
                send,
                topic,
                requests,
                lane=args.bus_lane,
                root=args.workspace_root,
                key=f"{args.host}/{args.unit}",
            )
        )
    except Exception as exc:  # any bus failure is one named line and a non-zero exit
        sys.stderr.write(
            f"unit-failure-alarm NOT PUBLISHED {args.host}/{args.unit}: "
            f"{type(exc).__name__}: {exc}\n"
        )
        return EXIT_NOT_PUBLISHED
    sys.stdout.write(
        f"unit-failure-alarm published {args.host}/{args.unit} "
        f"{','.join(f'{r.condition}={r.outcome.value}' for r in requests)}\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
