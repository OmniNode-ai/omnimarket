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
    lane_overlay_files_allowed,
    parse_delegation_config_yaml,
    parse_delegation_config_yaml_reporting_unoffered,
)


def parse_placed_delegation_config(
    yaml_text: str, placed: Sequence[ModelPlacedDelegationBackend]
) -> ModelDelegationConfig:
    """Parse the ladder for this process and mirror the placed backends into it."""
    parsed, unoffered = parse_delegation_config_yaml_reporting_unoffered(
        yaml_text, files=lane_overlay_files_allowed()
    )
    return apply_backend_placements(parsed, placed, unoffered_rungs=unoffered)


__all__: list[str] = [
    "ModelDelegationConfig",
    "parse_delegation_config_yaml",
    "parse_delegation_config_yaml_reporting_unoffered",
    "parse_placed_delegation_config",
]
