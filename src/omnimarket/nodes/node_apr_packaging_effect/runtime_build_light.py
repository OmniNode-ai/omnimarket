# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build an isolated APR installation from a matched pair of upstream release wheels.

Supply the full Market wheel and its matching customer wheel. The default release pin
comes from packages/omninode-onex/pyproject.toml. Release 0.4.324 lacks the APR payload
and is refused. The builder copies verified nodes and preserves the customer launcher.
"""

import argparse
import subprocess
import sys
from pathlib import Path
from zipfile import BadZipFile

from omnimarket.nodes.node_apr_packaging_effect.handlers.handler_build_light import (
    HandlerBuildAprWheel,
)
from omnimarket.nodes.node_apr_packaging_effect.models.model_apr_packaging import (
    ModelBuildRequest,
)

RELEASE_CONFIG = (
    Path(__file__).resolve().parents[4] / "packages/omninode-onex/pyproject.toml"
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("market", type=Path)
    parser.add_argument("customer", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--release-config",
        type=Path,
        default=RELEASE_CONFIG,
        help="customer release pyproject.toml (defaults to packages/omninode-onex/pyproject.toml)",
    )
    args = parser.parse_args()
    try:
        result = HandlerBuildAprWheel().handle(
            ModelBuildRequest(
                market=args.market,
                customer=args.customer,
                release_config=args.release_config,
                output_dir=args.out,
            )
        )
        sys.stdout.write(f"{result.wheel}\n")
    except (
        ValueError,
        OSError,
        KeyError,
        BadZipFile,
        subprocess.CalledProcessError,
    ) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
