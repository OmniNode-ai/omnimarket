# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex work-ledger-runtime append``: the lane ledger CLI that sends to node_work_ledger_runtime_append_effect (OMN-27843).

The command goes to the topic that node's contract subscribes to, and the receipt is read from the two topics its
contract publishes (the receipt and the command failure); no topic string is spelled here. The runtime's own broker login
is the writer, so this command takes no principal. Exit codes follow ``onex work-ledger append``: the receipt's own code,
70 for an errored append, 75 for no answer in time, 69 for no bus.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import click
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.scm.scm_cli import _open_bus
from omnimarket.lab_work.cli import _with_bus_options
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    HandlerCommandLimits as Limits,
)
from omnimarket.work_ledger_bus.bus import (
    ModelWorkLedgerAppendTopics,
    WorkLedgerAppendCaller,
    node_contract,
)

RUNTIME_NODE = "node_work_ledger_runtime_append_effect"
EXIT_ERRORED = 70
EXIT_NO_ANSWER = 75
EXIT_BUS = 69


def load_runtime_topics() -> ModelWorkLedgerAppendTopics:
    """The runtime node's command topic and its two terminals, all from its contract."""
    contract = node_contract(RUNTIME_NODE)
    subscribed = contract["event_bus"]["subscribe_topics"]
    if len(subscribed) != 1:
        raise ValueError(
            f"{RUNTIME_NODE}: expected one subscribed command topic, found {len(subscribed)}"
        )
    published = {
        entry["event_type"]: entry["topic"] for entry in contract["published_events"]
    }
    failure = published["ModelWorkLedgerAppendCommandFailure"]
    return ModelWorkLedgerAppendTopics(
        writer_command_topic_template="{principal}",
        writer_principal_pattern=".+",
        command=subscribed[0],
        success=published["ModelWorkLedgerAppendReceipt"],
        failure=failure,
        terminal_refused=failure,
    )


class WorkLedgerRuntimeAppendCaller(WorkLedgerAppendCaller):
    """The append caller aimed at the runtime node's own command topic instead of a writer topic."""

    def __init__(
        self,
        bus: ProtocolLabRunBus,
        *,
        topics: ModelWorkLedgerAppendTopics | None = None,
    ) -> None:
        resolved = topics or load_runtime_topics()
        super().__init__(bus, topics=resolved, principal="runtime")
        self._command_topic = resolved.command


@click.group("work-ledger-runtime")
@click.pass_context
def work_ledger_runtime_group(ctx: click.Context) -> None:
    """Send ledger rows to the runtime-hosted append node."""
    ctx.ensure_object(dict)


def _append(
    *,
    lane: str,
    host: str,
    request_id: uuid.UUID,
    rows_file: str,
    timeout_s: float,
    **bus_fields: Any,
) -> None:
    bus_opts = {
        name: bus_fields.pop(name)
        for name in ("omnibase_path", "bus", "bus_lane", "kafka_bootstrap")
    }
    try:
        with click.open_file(rows_file, "r", encoding="utf-8") as source:
            rows = source.read()
        request = ModelWorkLedgerAppendRequest(
            request_id=request_id,
            rows=rows,
            requested_by_lane=lane,
            requesting_host=host,
            requested_at=datetime.now(UTC),
        )
    except (OSError, ValidationError) as exc:
        raise click.ClickException(str(exc)) from exc

    async def call() -> Any:
        async with _open_bus(bus_opts) as opened:
            caller = WorkLedgerRuntimeAppendCaller(opened)
            try:
                return await caller.append(request, timeout_s=timeout_s)
            finally:
                await caller.stop()

    try:
        receipt = asyncio.run(call())
    except TimeoutError:
        click.echo(json.dumps({"status": "pending", "request_id": str(request_id)}))
        sys.exit(EXIT_NO_ANSWER)
    except LabRunBusError as exc:
        click.echo(f"bus: {exc}", err=True)
        sys.exit(EXIT_BUS)
    click.echo(receipt.model_dump_json())
    if receipt.status is EnumWorkLedgerAppendStatus.ERROR:
        sys.exit(EXIT_ERRORED)
    sys.exit(receipt.exit_code)


def _append_command() -> click.Command:
    decorated = _with_bus_options(_append)
    for option in (
        click.option("--lane", required=True, help="Requesting lane (attribution)."),
        click.option("--host", required=True, help="Requesting host (attribution)."),
        click.option("--request-id", required=True, type=click.UUID),
        click.option(
            "--rows-file",
            default="-",
            type=click.Path(dir_okay=False, allow_dash=True, path_type=Path),
        ),
        click.option(
            "--timeout-s",
            type=click.FloatRange(min=0, min_open=True),
            default=Limits.runtime_append,
        ),
    ):
        decorated = option(decorated)
    return click.command(
        "append",
        help="Send exact rows to the runtime's append node, print one JSON receipt and exit with the outcome.",
    )(decorated)


work_ledger_runtime_group.add_command(_append_command())


if __name__ == "__main__":
    work_ledger_runtime_group()
