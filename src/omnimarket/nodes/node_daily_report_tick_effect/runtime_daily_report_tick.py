# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one daily report tick from a host timer unit (OMN-27562).

The host installer's ``registry_module_tick`` runs
``python -m omnimarket.nodes.node_daily_report_tick_effect.runtime_daily_report_tick --omni-home <root> --state-dir <evidence dir>``.
After today's report is written the tick sends it to node_daily_report_check_compute on the command topic the contract
declares (OMN-27843). ``last-run.json`` is written only by a tick that finished, so a stale file is the fault. Exit codes: 0 done, 2 usage or
unreadable input.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import yaml
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.nodes.node_daily_report_tick_effect.handlers.handler_daily_report_check_request import (
    PUBLISHER_PROTOCOL,
    TOPIC_PROTOCOL,
    HandlerDailyReportCheckRequest,
)
from omnimarket.nodes.node_daily_report_tick_effect.handlers.handler_daily_report_tick import (
    HandlerDailyReportTick,
    write_atomic,
)
from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportCheckRequestSend,
    ModelDailyReportTickRequest,
)
from omnimarket.nodes.node_daily_report_tick_effect.protocols.protocol_daily_report_check_publisher import (
    ProtocolDailyReportCheckPublisher,
)

NODE = "node_daily_report_tick_effect"
NODE_PACKAGE = f"omnimarket.nodes.{NODE}"
CHECK_OPERATION = "request_daily_report_check"

EVIDENCE_FILE = "last-run.json"


class _CheckTopic:
    def __init__(self, topic: str) -> None:
        self.topic = topic


def command_topic(contract_text: str | None = None) -> str:
    """The one check command topic the packaged contract declares; no declaration is an error, never a default."""
    text = (
        contract_text
        if contract_text is not None
        else resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
    )
    contract = yaml.safe_load(text) or {}
    topics = [
        str(entry["command_topic"])
        for entry in contract.get("command_sends") or []
        if entry.get("operation") == CHECK_OPERATION
    ]
    if len(topics) != 1 or not topics[0].strip():
        raise ValueError(
            f"{NODE} contract: expected one {CHECK_OPERATION} command_sends entry, found {len(topics)}"
        )
    return topics[0]


async def check_container(
    publisher: ProtocolDailyReportCheckPublisher, topic: str
) -> ModelONEXContainer:
    """The container the check handler reads its publisher and its command topic from."""
    container = ModelONEXContainer()
    registry = container.service_registry
    await registry.register_instance(PUBLISHER_PROTOCOL, publisher)
    await registry.register_instance(TOPIC_PROTOCOL, _CheckTopic(topic))
    return container


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="onex-daily-report-tick")
    parser.add_argument("--omni-home", dest="registry_root", default=None)
    parser.add_argument("--state-dir", help="Where last-run.json is written")
    parser.add_argument("--now", help="UTC timestamp used instead of the clock")
    parser.add_argument("--reports-dir")
    parser.add_argument("--dry-run", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    publisher: ProtocolDailyReportCheckPublisher | None = None,
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.registry_root:
        parser.error("--omni-home is required")
    handler = HandlerDailyReportTick()
    result = handler.handle(
        ModelDailyReportTickRequest(
            registry_root=args.registry_root,
            now=args.now,
            dry_run=args.dry_run,
            reports_dir=args.reports_dir,
        )
    )
    if result.log_line:
        sys.stdout.write(result.log_line + "\n")
    if result.error_message:
        sys.stderr.write(f"daily-report: {result.error_message}\n")
    check_requested = False
    if result.state == "OK" and result.report_text and not args.dry_run:
        # The reports are written; a refused check command is read from the evidence and stderr, and never fails the tick.
        check_handler = HandlerDailyReportCheckRequest(
            asyncio.run(
                check_container(
                    publisher or DeclaredBrokerPublisher(NODE), command_topic()
                )
            )
        )
        sent = check_handler.handle(
            ModelDailyReportCheckRequestSend(text=result.report_text)
        )
        check_requested = sent.published
        if not sent.published:
            sys.stderr.write(f"daily-report: check not requested: {sent.reason}\n")
    if result.state == "OK" and args.state_dir and not args.dry_run:
        evidence = {
            "state": result.state,
            "date": result.date,
            "written": result.written,
            "check_requested": check_requested,
            "written_at": args.now or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        Path(args.state_dir).mkdir(parents=True, exist_ok=True)
        write_atomic(
            Path(args.state_dir) / EVIDENCE_FILE, json.dumps(evidence, indent=2) + "\n"
        )
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
