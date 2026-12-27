# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command line of the beta board: ``build`` computes the board, ``publish`` serves it, ``run`` does both."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.nodes.node_beta_board_effect.handlers.handler_beta_board import (
    HandlerBetaBoard,
)
from omnimarket.nodes.node_beta_board_effect.models.model_beta_board import (
    ModelBetaBoardRequest,
)
from omnimarket.nodes.node_source_read_cache_effect.handlers.cached_source_reader_factory import (
    build_cached_source_reader,
)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="beta_board")
    ap.add_argument(
        "stage", nargs="?", default="run", choices=("build", "publish", "run")
    )
    ap.add_argument("--home", "--omni-home", dest="home", help="the registry home")
    ap.add_argument(
        "--state-dir",
        help="the module tick's evidence directory: the result is also written there as last-run.json",
    )
    args = ap.parse_args(argv)
    cache = build_cached_source_reader()
    try:
        result = HandlerBetaBoard(cache=cache).handle(
            ModelBetaBoardRequest(stage=args.stage, home=args.home)
        )
    except (OSError, NodeOverlayError, ValidationError) as exc:
        sys.stderr.write(
            f"REFUSED beta-board {args.stage}: {type(exc).__name__}: {exc}\n"
        )
        return 2
    finally:
        cache.close()
    report = result.model_dump_json(indent=1) + "\n"
    if args.state_dir:
        evidence = Path(args.state_dir) / "last-run.json"
        evidence.parent.mkdir(parents=True, exist_ok=True)
        evidence.write_text(report, "utf-8")
    sys.stdout.write(report)
    return 0 if result.ok else 2
