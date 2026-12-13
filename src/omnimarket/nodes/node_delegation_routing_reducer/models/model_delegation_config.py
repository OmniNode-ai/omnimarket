# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 OmniNode Team
"""Compatibility import for shared delegation routing config DTOs."""

from collections.abc import Sequence

from omnimarket.handlers.routing.backend_placement import apply_backend_placements
from omnimarket.models.delegation.model_delegation_backend_placement import (
    ModelPlacedDelegationBackend,
)
from omnimarket.models.delegation.wire import (
    ModelDelegationConfig,
    parse_delegation_config_yaml,
    parse_delegation_config_yaml_reporting_unoffered,
)

# OMN-19215: the lane delegate path (the in-process ``onex delegate`` caller)
# reads the code budget overlay files for a packaged local rung's window; the
# customer runtime keeps the store-only read (OMN-27465).
_lane_overlay_files: bool = False


def allow_lane_overlay_files() -> None:
    """Let this process read overlay files for the packaged local rungs' windows."""
    global _lane_overlay_files
    if _lane_overlay_files:
        return
    _lane_overlay_files = True
    # The loaded ladder was parsed store-only; drop it so the next read reparses.
    from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
        handler_delegation_routing,
    )

    handler_delegation_routing._config = None  # noqa: SLF001


def lane_overlay_files_allowed() -> bool:
    """Whether :func:`allow_lane_overlay_files` was called in this process."""
    return _lane_overlay_files


def parse_placed_delegation_config(
    yaml_text: str, placed: Sequence[ModelPlacedDelegationBackend]
) -> ModelDelegationConfig:
    """Parse the ladder for this process and mirror the placed backends into it."""
    parsed, unoffered = parse_delegation_config_yaml_reporting_unoffered(
        yaml_text, files=_lane_overlay_files
    )
    return apply_backend_placements(parsed, placed, unoffered_rungs=unoffered)


__all__: list[str] = [
    "ModelDelegationConfig",
    "allow_lane_overlay_files",
    "lane_overlay_files_allowed",
    "parse_delegation_config_yaml",
    "parse_delegation_config_yaml_reporting_unoffered",
    "parse_placed_delegation_config",
]
