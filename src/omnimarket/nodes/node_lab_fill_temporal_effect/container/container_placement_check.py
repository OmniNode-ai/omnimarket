# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Construct the placement check handler with what one queue load reads on this host."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.placement_check import (
    HandlerPlacementCheck,
)

__all__ = ["create_handler_placement_check"]


def create_handler_placement_check(
    *,
    argv: tuple[str, ...],
    child_env: Mapping[str, str],
    watcher_state: Path,
    clone_root: Path,
    git_timeout_seconds: int,
    time_limit_seconds: int,
    umbrella: Callable[[str], bool],
    now: Callable[[], datetime],
) -> HandlerPlacementCheck:
    """Build the node handler with its bound dependencies."""
    return HandlerPlacementCheck(
        argv=argv,
        child_env=child_env,
        watcher_state=watcher_state,
        clone_root=clone_root,
        git_timeout_seconds=git_timeout_seconds,
        time_limit_seconds=time_limit_seconds,
        umbrella=umbrella,
        now=now,
    )
