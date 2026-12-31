# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex mcp-adapter generate``: send one MCP adapter generate request to node_mcp_adapter_generate_compute (OMN-27843).

The command topic and the terminal topic are the node's own contract's: ``runtime_dispatch.command_topic`` and
``terminal_event``. The CLI publishes the typed request in an event envelope and waits for the one terminal event that
names it, then prints the generated package as one JSON line; the node writes no files and neither does this command.

Exit codes: 0 generated, 1 refused, 69 bus unavailable, 75 no terminal.
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from importlib import resources
from typing import Any

import click
import yaml
from omnibase_infra.errors import InfraConnectionError
from pydantic import ValidationError

from omnimarket.delegated_test_loop.lane_bus import LabRunBusError
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.scm.scm_cli import _open_bus
from omnimarket.lab_work.cli import _with_bus_options
from omnimarket.models.scm import ModelScmTerminal, ModelScmTopics
from omnimarket.nodes.node_mcp_adapter_generate_compute.models.model_mcp_adapter_generate_request import (
    ModelMcpAdapterGenerateRequest,
)
from omnimarket.nodes.node_overlay_store_read_effect import (
    mcp_timeout,
)

EXIT_REFUSED = 1
EXIT_BUS = 69
EXIT_NO_TERMINAL = 75
NODE_PACKAGE = "omnimarket.nodes.node_mcp_adapter_generate_compute"


def load_topics() -> ModelScmTopics:
    """The command topic and the one terminal topic the node's contract declares."""
    contract = yaml.safe_load(
        resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    return ModelScmTopics(
        command=contract["runtime_dispatch"]["command_topic"],
        success=contract["terminal_event"],
    )


@click.group("mcp-adapter")
@click.pass_context
def mcp_adapter_group(ctx: click.Context) -> None:
    """Generate MCP adapter nodes over the event bus."""
    ctx.ensure_object(dict)


def _answer(payload: dict[str, object]) -> None:
    click.echo(json.dumps(payload, sort_keys=False))


def _request_from(
    source: str, correlation_id: uuid.UUID
) -> ModelMcpAdapterGenerateRequest:
    try:
        with click.open_file(source, "r", encoding="utf-8") as handle:
            body: Any = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        raise click.UsageError(f"unreadable request file: {exc}") from exc
    if not isinstance(body, dict):
        raise click.UsageError("the request file holds one JSON object")
    try:
        return ModelMcpAdapterGenerateRequest.model_validate(
            {**body, "correlation_id": str(correlation_id)}
        )
    except ValidationError as exc:
        raise click.UsageError(str(exc)) from exc


def _generate(*, request_file: str, timeout_s: float, **bus_fields: Any) -> None:
    bus_opts = {
        name: bus_fields.pop(name)
        for name in ("omnibase_path", "bus", "bus_lane", "kafka_bootstrap")
    }
    correlation_id = uuid.uuid4()
    request = _request_from(request_file, correlation_id)

    async def call() -> ModelScmTerminal:
        async with _open_bus(bus_opts) as opened:
            return await ScmBusCaller(opened).call_topics(
                topics=load_topics(),
                request=request,
                correlation_id=correlation_id,
                timeout_s=timeout_s,
            )

    try:
        terminal = asyncio.run(call())
    except TimeoutError:
        _answer({"status": "no_terminal", "correlation_id": str(correlation_id)})
        sys.exit(EXIT_NO_TERMINAL)
    except (LabRunBusError, InfraConnectionError) as exc:
        _answer(
            {
                "status": "bus_unavailable",
                "correlation_id": str(correlation_id),
                "detail": type(exc).__name__,
            }
        )
        sys.exit(EXIT_BUS)
    if terminal.failed or "node_name" not in terminal.payload:
        _answer(
            {
                "status": "refused",
                "correlation_id": str(correlation_id),
                "detail": json.dumps(terminal.payload, sort_keys=True)[-2000:],
            }
        )
        sys.exit(EXIT_REFUSED)
    listed = terminal.payload.get("files", [])
    files = listed if isinstance(listed, list) else []
    _answer(
        {
            "status": "generated",
            "correlation_id": str(correlation_id),
            "node_name": terminal.payload["node_name"],
            "files": [entry["path"] for entry in files if isinstance(entry, dict)],
        }
    )
    sys.exit(0)


def _generate_command() -> click.Command:
    decorated = _with_bus_options(_generate)
    for option in (
        click.option(
            "--request-file",
            required=True,
            help="JSON of the service description: service_name, command_topic_prefix, event_topic_prefix, tools, "
            "and optionally transport and access_classes. '-' reads standard input.",
        ),
        click.option(
            "--timeout-s",
            default=mcp_timeout,
            type=click.FloatRange(min=0.1),
        ),
    ):
        decorated = option(decorated)
    return click.command(
        "generate",
        help="Generate one effect node from a sample MCP service description, over the bus.",
    )(decorated)


mcp_adapter_group.add_command(_generate_command())


if __name__ == "__main__":
    mcp_adapter_group()
