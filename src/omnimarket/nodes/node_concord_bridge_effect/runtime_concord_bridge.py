# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_concord_bridge_effect.runtime_concord_bridge``: write the bridge's files."""

from __future__ import annotations

import argparse
import json
import sys

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.nodes.node_concord_bridge_effect.handlers.handler_concord_bridge import (
    HandlerConcordBridge,
)
from omnimarket.nodes.node_concord_bridge_effect.models.model_concord_bridge_request import (
    ModelConcordBridgeRequest,
)


def main(
    argv: list[str] | None = None, handler: HandlerConcordBridge | None = None
) -> int:
    parser = argparse.ArgumentParser(prog="runtime_concord_bridge")
    parser.add_argument(
        "--operation",
        required=True,
        choices=("render", "account-request", "account-kubeconfig"),
    )
    parser.add_argument("--output-dir", required=True)
    parser.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="KEY=JSON",
        help="a setting for this run only; it wins over the store and the contract",
    )
    parser.add_argument("--certificate")
    parser.add_argument("--certificate-authority")
    parser.add_argument("--server")
    args = parser.parse_args(argv)
    overrides = {}
    for pair in args.set:
        key, _, value = pair.partition("=")
        try:
            overrides[key] = json.loads(value)
        except ValueError:
            overrides[key] = value
    try:
        handler = handler or HandlerConcordBridge()
        result = handler.handle(
            ModelConcordBridgeRequest(
                operation=args.operation,
                output_dir=args.output_dir,
                overrides=overrides,
                certificate=args.certificate,
                certificate_authority=args.certificate_authority,
                server=args.server,
            )
        )
    except NodeOverlayError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
