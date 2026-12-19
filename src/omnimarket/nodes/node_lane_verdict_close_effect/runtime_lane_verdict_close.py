# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the lane verdict close on this host: `sweep --since <time>` closes and records, `probe` judges and writes nothing.

Every setting is a command-line argument of the caller (the host installer's unit), so the node reads no environment
of its own: the ledger file, the ledger append command, the host name, the lane the writes are made under and the
directory that holds the canonical clones.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, cast

from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_lane_verdict_close_effect.adapters import (
    ScmCliPrLiveRead,
    ScmCliPrWrites,
)
from omnimarket.nodes.node_lane_verdict_close_effect.handlers.handler_lane_verdict_close import (
    HandlerLaneVerdictClose,
)
from omnimarket.nodes.node_lane_verdict_close_effect.models import (
    ModelLaneVerdictCloseCommand,
    ProtocolPrLiveRead,
    ProtocolPrWrites,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    LedgerRouteError,
    build_appender,
    build_row_source,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelFileLedgerReadRoute,
    ModelLedgerAppendRoute,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

_LEDGER_ENV = "LEDGER_FILE"
_APPEND_ENV = "LEDGER_APPEND_COMMAND"
_NAME_ENV = "LEDGER_HOST_ID"


def _key(protocol: object) -> type[Any]:
    """The protocol as the container's lookup key; it is never instantiated."""
    return cast("type[Any]", protocol)


def build_container(arguments: argparse.Namespace, write: bool) -> ModelONEXContainer:
    """The container holding the ledger, the live PR read and (when writing) the appender and the PR writes."""
    environ = {
        _LEDGER_ENV: arguments.ledger_file,
        _APPEND_ENV: arguments.append_command,
        _NAME_ENV: arguments.host_name,
    }
    container = ModelONEXContainer()
    registry = container.service_registry

    async def register() -> None:
        await registry.register_instance(
            _key(ProtocolLedgerRowSource),
            build_row_source(
                ModelFileLedgerReadRoute(
                    route="file",
                    path_env=_LEDGER_ENV,
                    archive_subdir="archive",
                    timeout_seconds=60,
                    row_limit=200000,
                ),
                environ,
            ),
        )
        if write:
            await registry.register_instance(
                _key(ProtocolReadingAppender),
                build_appender(
                    ModelLedgerAppendRoute(
                        command_env=_APPEND_ENV,
                        host_env=_NAME_ENV,
                        timeout_seconds=90,
                    ),
                    arguments.lane,
                    environ,
                ),
            )
            await registry.register_instance(
                _key(ProtocolPrWrites),
                ScmCliPrWrites(arguments.lane, arguments.clones_root, arguments.owner),
            )
        await registry.register_instance(
            _key(ProtocolPrLiveRead),
            ScmCliPrLiveRead(arguments.clones_root, arguments.owner),
        )

    asyncio.run(register())
    return container


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lane_verdict_close_effect")
    parser.add_argument("verb", choices=("sweep", "probe"))
    parser.add_argument("--since", required=True)
    parser.add_argument("--ledger-file", required=True)
    parser.add_argument("--append-command", required=True)
    parser.add_argument("--host-name", required=True)
    parser.add_argument("--lane", required=True)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--clones-root", required=True)
    parser.add_argument("--correlation-id")
    arguments = parser.parse_args(argv)
    write = arguments.verb == "sweep"
    try:
        since = datetime.fromisoformat(
            arguments.since.replace("Z", "+00:00")
        ).astimezone(UTC)
        handler = HandlerLaneVerdictClose(build_container(arguments, write))
    except (LedgerRouteError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE {type(exc).__name__}: {exc}\n")
        return 3
    try:
        result = handler.handle(
            ModelLaneVerdictCloseCommand(
                correlation_id=arguments.correlation_id or str(uuid.uuid4()),
                since=since,
                now=datetime.now(UTC),
                lane=arguments.lane,
                write=write,
            )
        )
    except ValueError as exc:
        sys.stderr.write(f"INDETERMINATE {type(exc).__name__}: {exc}\n")
        return 3
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status == "completed" else 1


__all__ = ["build_container", "main"]
