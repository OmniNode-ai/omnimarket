# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node's command line: print the compact-start lines after the caller's prefix (OMN-27699).

The session-start goal hook runs
``python -m omnimarket.nodes.node_compact_live_state_effect --prefix <p> --active-work-path <path>
--lane <lane>``, passing the two inputs from its environment as they are (an empty value is
unset and is printed by the variable name the contract declares). Exit 0 on every outcome the
handler can name.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from importlib import resources
from typing import Any

import yaml

from omnimarket.nodes.node_compact_live_state_effect.handlers.handler_compact_live_state import (
    HandlerCompactLiveState,
)
from omnimarket.nodes.node_compact_live_state_effect.models.model_compact_live_state import (
    ModelCompactLiveStateRequest,
    ModelCompactLiveStateSettings,
)

NODE = "node_compact_live_state_effect"


def load_contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    loaded = yaml.safe_load(text)
    if not isinstance(loaded, dict):
        raise ValueError(f"{NODE} contract is not a mapping")
    return loaded


def main(argv: Sequence[str] | None = None) -> int:
    """Print the lines after ``--prefix``."""
    parser = argparse.ArgumentParser(prog=NODE)
    parser.add_argument("--prefix", required=True, help="the hook's line prefix")
    parser.add_argument(
        "--active-work-path", required=True, help="the active-work list; empty is unset"
    )
    parser.add_argument(
        "--lane", required=True, help="the lane whose inbox to read; empty is unset"
    )
    args = parser.parse_args(argv)
    request = ModelCompactLiveStateRequest(
        settings=ModelCompactLiveStateSettings.from_contract(load_contract()),
        active_work_path=args.active_work_path,
        orchestrator_lane=args.lane,
        now=datetime.now(UTC),
    )
    handler = HandlerCompactLiveState()
    sys.stdout.write(handler.handle(request).render(args.prefix))
    return 0
