# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a pool through the placement node; configuration refusal is retryable."""

import argparse
import json
import sys

from omnimarket.handlers.node_overlay_reader import NodeOverlayError

from . import ModelLandingPlacementRequest, NodeLandingPlacementEffect


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--pool", action="store_true", help="read host rows without probing"
    )
    args = parser.parse_args()
    try:
        result = NodeLandingPlacementEffect().handle(
            ModelLandingPlacementRequest(probe=not args.pool)
        )
    except NodeOverlayError as exc:
        sys.stderr.write(str(exc) + "\n")
        return 75
    if args.pool:
        sys.stdout.write(
            json.dumps(
                [host.model_dump(mode="json") for host in result.hosts], default=sorted
            )
            + "\n"
        )
    else:
        sys.stdout.write(
            json.dumps([reading.verdict for reading in result.readings]) + "\n"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
