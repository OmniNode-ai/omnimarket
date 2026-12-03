# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Render an APR installer with OmniMarket's official renderer from a matched wheel set.

Supply the customer installer JSON and the published SHA-256 of the full Market wheel.
The renderer verifies the digest and wheel set before using that release to write a new
installer.
"""

import argparse
import sys
from pathlib import Path

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_render_installer import (
    HandlerRenderAprInstaller,
)
from omnimarket.nodes.node_apr_packaging_effect.models.model_apr_packaging import (
    ModelRenderRequest,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-market", required=True, type=Path)
    parser.add_argument("--customer-onex", required=True, type=Path)
    parser.add_argument("--slim-apr", required=True, type=Path)
    parser.add_argument("--customer-installer-json", required=True, type=Path)
    parser.add_argument("--full-market-sha256", required=True)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = HandlerRenderAprInstaller().handle(
            ModelRenderRequest(
                market=args.full_market,
                customer=args.customer_onex,
                slim=args.slim_apr,
                installer_json=args.customer_installer_json,
                market_sha256=args.full_market_sha256,
                output=args.out,
            )
        )
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"installer render failed: {exc}\n")
        return 1
    sys.stdout.write(f"{result.installer}  sha256={result.sha256}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
