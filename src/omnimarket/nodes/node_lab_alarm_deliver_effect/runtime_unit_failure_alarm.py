# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host command of a unit's end: one delivery request to this node, over the host's bus login (OMN-28112).

A systemd user unit runs it with the unit's result. A failed run publishes an ALARM whose subject is
``host/unit#cause`` and whose condition is the contract's failed condition, with the run's first error line, or
``host/unit`` under its finding condition for an exit the contract declares as a unit reporting a finding. A
successful run publishes, for each of the two conditions, an OK that ends this unit's episodes alone, with its
recovery notice. The delivery owns the episode, the count of repeats, the ledger row, the owner and the post, so
this command holds no channel credential. It keeps one record on its host: the open item per failed unit and cause,
which the host's owner dispatch turns into one repair lane, and where each unit's log ended.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.delegated_test_loop.lab_run_bus import event_type_for
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.models.model_drift_open_item import ModelDriftOpenItem
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.unit_failure_host import (
    FileUnitFailureRecord,
    SystemdUnitLog,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_unit_failure_reading import (
    HandlerUnitFailureReading,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.models.model_unit_failure_alarm import (
    ModelUnitEnd,
    ModelUnitFailureAlarmConfig,
    ModelUnitFailureReading,
    ModelUnitLog,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    load_unit_failure_alarm,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import ProtocolUnitLog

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
    reading_of_run: ModelUnitFailureReading,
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
                cleared_scopes=(f"{subject}#",),
                recovery_detail=f"{condition}: {unit} on {host} ran successfully",
                evidence=reading,
            )
            for condition in (config.failed_condition, config.finding_condition)
        )
    finding = _is_finding(config, unit, result, exit_status)
    detail = reading
    if not finding:
        subject = f"{subject}#{reading_of_run.cause}"
        detail = f"{reading}; error: {reading_of_run.error_line or 'no line read'}"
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
                    condition=condition, subject=subject, detail=f"{said}: {detail}"
                ),
            ),
            evidence=reading,
        ),
    )


def _is_finding(
    config: ModelUnitFailureAlarmConfig, unit: str, result: str, exit_status: str
) -> bool:
    return result == _EXIT_RESULT and any(
        item.unit == unit and str(item.status) == exit_status
        for item in config.finding_exits
    )


def record_unit_end(
    *,
    config: ModelUnitFailureAlarmConfig,
    unit: str,
    host: str,
    result: str,
    exit_status: str,
    invocation_id: str,
    error_log: Path | None,
    root: Path,
    unit_log: ProtocolUnitLog,
    judge_with: HandlerUnitFailureReading,
    now: datetime,
) -> ModelUnitFailureReading:
    """Read the ended run and keep the host's record of it. A record that cannot be kept does not hold the alarm."""
    succeeded = result == _SUCCESS

    def read(mark: int | None) -> ModelUnitLog:
        return unit_log.read(
            unit=unit,
            error_log=error_log,
            invocation_id="" if succeeded else invocation_id,
            mark=mark,
            tail_bytes=config.log_tail_bytes,
        )

    def judge(
        log: ModelUnitLog, open_items: tuple[ModelDriftOpenItem, ...]
    ) -> ModelUnitFailureReading:
        return judge_with.handle(
            ModelUnitEnd(
                config=config,
                host=host,
                unit=unit,
                succeeded=succeeded,
                finding=_is_finding(config, unit, result, exit_status),
                exit_status=exit_status,
                log_text=log.text,
                bounded=log.bounded,
                open_items=open_items,
                now=now.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
        )

    try:
        with FileUnitFailureRecord(root / config.open_items_path).held() as document:
            mark: dict[str, Any] = document["marks"].get(unit, {})
            # The same run reported twice reads the same lines: from where that run started.
            same_run = bool(invocation_id) and mark.get("invocation") == invocation_id
            start = mark.get("start" if same_run else "end")
            log = read(start)
            reading = judge(
                log,
                tuple(ModelDriftOpenItem(host=host, **row) for row in document["open"]),
            )
            document["host"] = host
            document["open"] = [
                item.model_dump(exclude={"host"}) for item in reading.open_items
            ]
            if log.size is not None:
                document["marks"][unit] = {
                    "start": start,
                    "end": log.size,
                    "invocation": invocation_id,
                }
            return reading
    except (OSError, TypeError, ValueError) as exc:
        sys.stderr.write(
            f"unit-failure-alarm record NOT KEPT {host}/{unit}: {type(exc).__name__}: {exc}\n"
        )
        return judge(read(None), ())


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
    argv: Sequence[str] | None = None,
    *,
    send: ProtocolSend = _send_on_lane,
    unit_log: ProtocolUnitLog | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="onex-unit-failure-alarm")
    parser.add_argument("--unit", required=True)
    parser.add_argument("--host", required=True)
    parser.add_argument("--result", required=True, help="systemd's service result")
    parser.add_argument("--exit-code", default="unread")
    parser.add_argument("--exit-status", default="unread")
    parser.add_argument("--bus-lane", required=True)
    parser.add_argument("--workspace-root", required=True, type=Path)
    parser.add_argument(
        "--error-log", type=Path, help="default: the unit file's StandardError file"
    )
    parser.add_argument("--invocation-id", default="", help="systemd's invocation id")
    args = parser.parse_args(argv)
    for name in ("unit", "host"):
        if not getattr(args, name).strip():
            parser.error(f"--{name} is empty")
    topic, config = load_unit_failure_alarm()
    judge_with = HandlerUnitFailureReading()
    reading = record_unit_end(
        config=config,
        unit=args.unit,
        host=args.host,
        result=args.result,
        exit_status=args.exit_status,
        invocation_id=args.invocation_id,
        error_log=args.error_log,
        root=args.workspace_root,
        unit_log=unit_log or SystemdUnitLog(config.read_timeout_seconds),
        judge_with=judge_with,
        now=datetime.now(UTC),
    )
    requests = build_requests(
        config=config,
        unit=args.unit,
        host=args.host,
        result=args.result,
        exit_code=args.exit_code,
        exit_status=args.exit_status,
        reading_of_run=reading,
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
