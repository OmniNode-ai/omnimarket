# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_criterion_reading_publish_effect < reading.json``: record one lab reading.

Exit 0 when the reading was published, 1 when it was refused or the bus did not take it, 65 when stdin is not a
reading. The broker is the lane's (``--bus-lane``, default dev) unless ``--kafka-bootstrap`` names one.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from importlib import resources
from typing import Any

import yaml
from pydantic import ValidationError

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.criterion_reading import (
    ModelCriterionReadingPublishCommand,
    ModelCriterionReadingPublishResult,
    ModelCriterionReadingRequest,
)
from omnimarket.nodes.node_criterion_reading_publish_effect.handlers.handler_criterion_reading_publish import (
    CriterionReadingRefusedError,
    HandlerCriterionReadingPublish,
)
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerRowsReader,
)

NODE = "node_criterion_reading_publish_effect"


def _contract_runtime() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text)["runtime"])


async def record(
    request: ModelCriterionReadingRequest,
    ledger: ProtocolLedgerRowsReader,
    bus: Any,
    handler: HandlerCriterionReadingPublish,
) -> ModelCriterionReadingPublishResult:
    """Read the reader lane's rows, have the handler decide, publish the event."""
    runtime = _contract_runtime()

    def answer(published: bool, reason: str = "") -> ModelCriterionReadingPublishResult:
        assert request.correlation_id is not None  # the request model always names one
        return ModelCriterionReadingPublishResult(
            published=published,
            ticket_id=request.ticket_id,
            label=request.label,
            correlation_id=request.correlation_id,
            reason=reason[:500],
        )

    try:
        rows = await asyncio.to_thread(
            ledger.rows,
            reader=runtime["ledger_reader"],
            window_hours=int(runtime["ledger_window_hours"]),
            lanes=(request.reader_lane,),
        )
    except LedgerReadError as exc:
        return answer(False, f"work_record_unread: {exc}")
    try:
        event = handler.handle(
            ModelCriterionReadingPublishCommand(request=request, lane_rows=rows)
        )
    except CriterionReadingRefusedError as exc:
        return answer(False, str(exc))
    key = f"{request.ticket_id}:{request.label}".encode()
    try:
        await bus.publish(runtime["event_topic"], key, event.model_dump_json().encode())
    except Exception as exc:
        return answer(False, f"publish_failed: {type(exc).__name__}")
    return answer(True)


async def _publish(
    request: ModelCriterionReadingRequest, lane: str, bootstrap: str | None
) -> ModelCriterionReadingPublishResult:
    environ = process_environment()
    handler = HandlerCriterionReadingPublish()
    async with open_lane_bus(
        bus="kafka",
        lane=None if bootstrap else lane,
        kafka_bootstrap=bootstrap,
        root=workspace_root(environ),
    ) as bus:
        return await record(request, SubprocessLedgerRowsReader(environ), bus, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=NODE, description=__doc__)
    parser.add_argument("--bus-lane", default="dev")
    parser.add_argument("--kafka-bootstrap", default="")
    args = parser.parse_args(argv)
    try:
        request = ModelCriterionReadingRequest.model_validate_json(sys.stdin.read())
    except ValidationError as exc:
        sys.stderr.write(f"not a complete lab reading: {exc}\n")
        return 65
    result = asyncio.run(_publish(request, args.bus_lane, args.kafka_bootstrap or None))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.published else 1


__all__ = ["main", "record"]
