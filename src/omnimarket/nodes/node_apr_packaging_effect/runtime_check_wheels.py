# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Offline verification for the full, customer, and lightweight APR wheels.

This checks wheel metadata and payloads only. It does not install packages,
resolve dependencies, import modules, or contact an index.


Compare the slim wheel with both upstream wheels offline. Verification covers sources,
entry points, dependency pins, form assets and compressed size.
"""

import argparse
import sys
from pathlib import Path

from packaging.requirements import InvalidRequirement

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_check_wheels import (
    HandlerCheckAprWheels,
    VerificationError,
)
from omnimarket.nodes.node_apr_packaging_effect.models.model_apr_packaging import (
    ModelCheckRequest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--full-market", required=True, type=Path, help="full omnimarket wheel"
    )
    parser.add_argument(
        "--customer-onex", required=True, type=Path, help="customer omninode-onex wheel"
    )
    parser.add_argument(
        "--slim-apr", required=True, type=Path, help="proposed omninode-apr wheel"
    )
    args = parser.parse_args(argv)
    try:
        result = HandlerCheckAprWheels().handle(
            ModelCheckRequest(
                market=args.full_market, customer=args.customer_onex, slim=args.slim_apr
            )
        )
    except (VerificationError, InvalidRequirement) as exc:
        sys.stderr.write(f"wheel verification failed: {exc}\n")
        return 1
    sys.stdout.write(
        "wheel verification passed\n"
        f"versions: omnimarket={result.full_version}, "
        f"omninode-onex={result.customer_version}, "
        f"omninode-apr={result.slim_version}\n"
        f"compressed size: full={result.full_size} bytes, "
        f"slim={result.slim_size} bytes\n"
        f"slim payload: {result.namespace_file_count} omnimarket files, "
        f"{result.node_entry_point_count} node entries, "
        f"{result.cli_entry_point_count} CLI entries\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
