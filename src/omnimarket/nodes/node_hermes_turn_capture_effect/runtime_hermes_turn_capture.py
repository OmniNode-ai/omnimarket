# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host-local CLI that publishes a Hermes agent's finished turns (OMN-28251)."""

import argparse
import socket
import sys

from pydantic import ValidationError

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.handlers.node_timeouts_reader import load_node_timeouts
from omnimarket.nodes.node_hermes_turn_capture_effect.handlers.adapter_io import (
    FileCursorStore,
    KafkaTurnPublisher,
    SqliteHermesStore,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.handlers.handler_hermes_turn_capture import (
    HandlerHermesTurnCapture,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_capture import (
    ModelEventBusDeclaration,
    ModelHermesTurnCaptureCommand,
)


def publish_topic() -> str:
    """The contract is the only authority for the publication topic."""
    event_bus = load_packaged_contract_section(
        "node_hermes_turn_capture_effect", "event_bus"
    )
    return str(ModelEventBusDeclaration.model_validate(event_bus).publish_topics[0])


def main(argv: list[str] | None = None) -> int:
    """Publish the finished turns and print the counts and event IDs as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store-path", required=True)
    parser.add_argument("--state-path", required=True)
    parser.add_argument("--host", default=socket.gethostname())
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--bus-lane",
        required=True,
        help="Publish to this bus lane's declared broker with the host's identity.",
    )
    args = parser.parse_args(argv)
    try:
        command = ModelHermesTurnCaptureCommand(
            store_path=args.store_path,
            state_path=args.state_path,
            host=args.host,
            dry_run=args.dry_run,
        )
    except ValidationError:
        parser.error("store-path, state-path and host must be non-blank")

    timeouts = load_node_timeouts("node_hermes_turn_capture_effect")
    publisher = KafkaTurnPublisher(bus_lane=args.bus_lane)
    handler = HandlerHermesTurnCapture(
        store=SqliteHermesStore(
            busy_timeout_seconds=timeouts.get("store_busy_seconds")
        ),
        cursors=FileCursorStore(),
        publisher=publisher,
        topic=publish_topic(),
    )
    try:
        try:
            result = handler.handle(command)
        finally:
            publisher.close()
        sys.stdout.write(result.model_dump_json() + "\n")
    except Exception as exc:
        # Driver errors may embed connection credentials or conversation text,
        # so only the exception's type is reported.
        sys.stderr.write(f"Hermes turn capture failed: {type(exc).__name__}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
