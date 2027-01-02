# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lane_verdict_close_effect <verb> --since <stamp>``.

``close``  judge every superseded TERMINAL since the stamp, close what the rule allows, write the STATUS rows.
``probe``  the same judgement with no claim, comment, close or row; names what ``close`` would close.

Each verb prints the result as one JSON object. Exit 0 the run completed, 1 it failed, 3 a deployment fact is
missing (no ledger path, no append command, no registry root).
"""

from __future__ import annotations

import argparse
import shlex
import sys
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_lane_verdict_close_effect.handlers.handler_lane_verdict_close import (
    HandlerLaneVerdictClose,
)
from omnimarket.nodes.node_lane_verdict_close_effect.models import (
    ModelLaneVerdictCloseCommand,
    ProtocolLaneVerdictCloseSettings,
    ProtocolPrScm,
)
from omnimarket.nodes.node_lane_verdict_close_effect.scm_adapter import OnexScmGateway
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
    CommandLedgerRowSource,
    LedgerRouteError,
    process_environment,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelAppendOutcome,
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)


def _required(name: str) -> str:
    value = process_environment().get(name, "").strip()
    if not value:
        raise ValueError(f"{name} is not set")
    return value


class _NoAppender:
    """The probe's appender: it writes nothing."""

    def append(self, rows: str, request_id: str) -> ModelAppendOutcome:
        return ModelAppendOutcome(status="refused", message="probe writes no row")


class _Settings:
    def __init__(self, lane: str) -> None:
        self.lane = lane

    def now(self) -> datetime:
        return datetime.now(UTC)


class _Services:
    """A container of the five ports the handler resolves, keyed by protocol."""

    def __init__(self, services: dict[Any, Any]) -> None:
        self._services = services

    def get_service(self, protocol_type: Any, service_name: str | None = None) -> Any:
        return self._services[protocol_type]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lane_verdict_close_effect")
    parser.add_argument("verb", choices=("close", "probe"))
    parser.add_argument("--since", required=True)
    parser.add_argument("--lane", required=True)
    parser.add_argument("--correlation-id")
    parser.add_argument("--read-wait", type=int, default=120)
    parser.add_argument("--append-wait", type=int, default=90)
    parser.add_argument("--row-limit", type=int, default=20000)
    arguments = parser.parse_args(argv)
    write = arguments.verb == "close"
    try:
        home = Path(_required("OMNI_HOME"))
        appender: ProtocolReadingAppender = (
            CommandLedgerAppender(
                shlex.split(_required("ONEX_LEDGER_BUS_APPEND_COMMAND")),
                arguments.lane,
                _required("ONEX_LEDGER_HOST_NAME"),
                arguments.append_wait,
            )
            if write
            else _NoAppender()
        )
        handler = HandlerLaneVerdictClose(
            _Services(
                {
                    ProtocolLedgerRowSource: CommandLedgerRowSource(
                        shlex.split(_required("ONEX_LEDGER_BUS_READ_COMMAND")),
                        arguments.read_wait,
                        arguments.row_limit,
                    ),
                    ProtocolReadingAppender: appender,
                    ProtocolPrScm: OnexScmGateway(
                        onex=str(home / "omnibase_infra" / "scripts" / "onex"),
                        claim_cli=str(
                            home / "omniclaude" / "scripts" / "pr_claim_registry_cli.py"
                        ),
                        registry_root=home,
                        lane=arguments.lane,
                    ),
                    ProtocolLaneVerdictCloseSettings: _Settings(arguments.lane),
                }
            )
        )
        result = handler.handle(
            ModelLaneVerdictCloseCommand(
                correlation_id=arguments.correlation_id or str(uuid.uuid4()),
                since=datetime.fromisoformat(
                    arguments.since.replace("Z", "+00:00")
                ).astimezone(UTC),
                write=write,
            )
        )
    except (LedgerRouteError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE {type(exc).__name__}: {exc}\n")
        return 3
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.status == "completed" else 1


__all__ = ["main"]
