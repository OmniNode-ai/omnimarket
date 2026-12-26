# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Command line of the host retention node: ``run`` one pass."""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Never, Protocol

import yaml
from pydantic import ValidationError

from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
    RefusalError,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_retention import (
    ModelHostRetentionRequest,
    ModelHostRetentionResult,
)

EXIT_REFUSED = 2
EXIT_INDETERMINATE = 3
NODE = "node_host_retention_effect"
CONTRACT_FILE = Path(__file__).with_name("contract.yaml")


class ProtocolAlarmPublisher(Protocol):
    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool: ...


def failure_topic() -> str:
    """The alarm path the contract declares: its runtime_dispatch failure terminal event, never a default."""
    contract = yaml.safe_load(CONTRACT_FILE.read_text(encoding="utf-8"))
    topic = (
        (contract or {})
        .get("runtime_dispatch", {})
        .get("terminal_events", {})
        .get("failure")
    )
    if not isinstance(topic, str) or not topic.strip():
        raise ValueError("the contract declares no failure terminal event")
    return topic


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError(f"unknown argument: {message}")


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="node_host_retention_effect", description=__doc__)
    commands = parser.add_subparsers(
        dest="command", required=True, parser_class=_Parser
    )
    run = commands.add_parser("run")
    run.add_argument("--host", required=True, help="the host's name in the overlay")
    run.add_argument(
        "--overlay-file",
        default="",
        help="the overlay file (default: the environment pin)",
    )
    run.add_argument("--dry-run", action="store_true")
    run.add_argument(
        "--class",
        dest="classes",
        action="append",
        default=[],
        choices=(
            "lane_scratch",
            "lane_results",
            "runner_work",
            "uv_cache",
            "pre_commit_store",
            "superseded_cache",
            "mypy_cache",
        ),
        help="restrict which classes run",
    )
    return parser


def main(
    argv: Sequence[str], *, publisher: ProtocolAlarmPublisher | None = None
) -> int:
    try:
        args = _parser().parse_args(list(argv))
    except ValueError as exc:
        sys.stderr.write(f"INDETERMINATE: {exc}\n")
        return EXIT_INDETERMINATE
    try:
        if args.command == "run":
            return _run(args, publisher or DeclaredBrokerPublisher(NODE))
        return EXIT_INDETERMINATE
    except (
        NodeOverlayError,
        ValidationError,
        RefusalError,
        ValueError,
        OSError,
        yaml.YAMLError,
    ) as exc:
        sys.stderr.write(f"INDETERMINATE: {type(exc).__name__}: {exc}\n")
        return EXIT_INDETERMINATE


def _run(args: argparse.Namespace, publisher: ProtocolAlarmPublisher) -> int:
    result = HandlerHostRetention().handle(
        ModelHostRetentionRequest(
            host_name=args.host,
            overlay_file=args.overlay_file,
            dry_run=args.dry_run,
            classes=tuple(args.classes),
        )
    )
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    if result.status == "refused":
        return EXIT_REFUSED
    if result.status == "failed" or result.errors:
        _raise_alarm(result, publisher)
        return EXIT_INDETERMINATE
    return 0


def _raise_alarm(
    result: ModelHostRetentionResult, publisher: ProtocolAlarmPublisher
) -> None:
    """Put the failed tick on the contract's declared failure topic; a refused delivery is said on stderr, never swallowed."""
    payload = result.model_dump(mode="json")
    delivered = False
    try:
        delivered = publisher.publish(
            topic=failure_topic(),
            event_type="host_retention_failed",
            payload=payload,
            event_id=str(uuid.uuid4()),
            partition_key=result.host,
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.stderr.write(f"ALARM-UNDELIVERED {type(exc).__name__}: {exc}\n")
        return
    if not delivered:
        sys.stderr.write("ALARM-UNDELIVERED the bus refused the failure event\n")
