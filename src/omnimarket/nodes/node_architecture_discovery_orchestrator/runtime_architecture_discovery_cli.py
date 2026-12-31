"""Thin bus caller for interactive and scheduled architecture discovery."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from omnibase_core.cli.cli_run_node import publish_and_poll

from omnimarket.handlers.bus_binding.node_broker import (
    NodeBrokerResolutionError,
    resolve_dialable_broker,
)
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.model_operating_limits import ModelCommandTimeoutSeconds

from .handlers.handler_architecture_discovery import discovery_request, load_contract
from .models.model_discovery_result import ModelDiscoveryResult

NODE = "node_architecture_discovery_orchestrator"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument(
        "--workspace", default=os.environ.get("ONEX_ARCHITECTURE_DISCOVERY_WORKSPACE")
    )
    parser.add_argument(
        "--overlay",
        default=os.environ.get("ONEX_ARCHITECTURE_DISCOVERY_OVERLAY"),
        help="YAML file of the operator-private facts (substrate_probe_url, registry_dir)",
    )
    parser.add_argument("--write-state", action="store_true")
    parser.add_argument("--profiles", default="[]", help="JSON profile array")
    parser.add_argument("--fence", action="append", default=[])
    parser.add_argument("--timeout", type=int)
    args = parser.parse_args(argv)
    if not args.workspace:
        parser.error("--workspace or ONEX_ARCHITECTURE_DISCOVERY_WORKSPACE is required")
    if not args.overlay:
        parser.error("--overlay or ONEX_ARCHITECTURE_DISCOVERY_OVERLAY is required")
    try:
        if args.timeout is None:
            args.timeout = read_limits(
                "architecture_discovery_command_limits", ModelCommandTimeoutSeconds
            ).timeout_s
        broker = resolve_dialable_broker(NODE)
    except (LimitsUnreadError, NodeBrokerResolutionError) as exc:
        parser.error(str(exc))
    request = discovery_request(
        Path(args.overlay).read_text(encoding="utf-8"),
        args.date,
        args.workspace,
        args.write_state,
        args.profiles,
        args.fence,
    )
    contract = load_contract()
    payload = request.model_dump(mode="json", by_alias=True, exclude={"correlation_id"})
    response = publish_and_poll(
        node_id=NODE,
        payload=payload,
        timeout=args.timeout,
        bootstrap_servers=broker.bootstrap_servers or "",
        command_topic=contract.runtime_dispatch["command_topic"],
        response_topic=contract.terminal_event,
        inject_payload_correlation_id=True,
        client_security=broker.client_security(),
    )
    if response is None:
        raise TimeoutError("no architecture discovery terminal before the deadline")
    result = ModelDiscoveryResult.model_validate(response.get("payload", response))
    sys.stdout.write(json.dumps(result.legacy_payload(), ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
