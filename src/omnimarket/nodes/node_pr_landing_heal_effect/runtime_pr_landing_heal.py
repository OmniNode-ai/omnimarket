# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one contract heal pass: a JSON request on stdin, the result on stdout.

The heal reads and pushes from the canonical clones under ``--repos-root``; the git time limits are the contract's.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    NODE_PACKAGE,
    HandlerPrLandingHeal,
    heal_container,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelPrLandingHealRequest,
)

__all__ = ["NODE_PACKAGE", "heal_container", "main"]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="onex-pr-landing-heal")
    parser.add_argument("--repos-root", required=True, type=Path)
    args = parser.parse_args(argv)
    request = ModelPrLandingHealRequest.model_validate_json(sys.stdin.read())
    handler = HandlerPrLandingHeal(asyncio.run(heal_container(args.repos_root)))
    sys.stdout.write(handler.handle(request).model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
