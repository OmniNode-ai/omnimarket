# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_host_drift_check_effect: the limit units each lab host carries (OMN-28045).

Found at ``<root>/node_host_drift_check_effect/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``.
The package ships ``overlay.example.yaml`` (synthetic values). Nothing here has a default.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.handlers.node_overlay_reader import load_structured_overlay
from omnimarket.models.model_host_profile import ModelHostLimitUnits

NODE_NAME = "node_host_drift_check_effect"


def load_limit_units(environ: Mapping[str, str] | None = None) -> ModelHostLimitUnits:
    return load_structured_overlay(NODE_NAME, ModelHostLimitUnits, environ)


__all__ = ["NODE_NAME", "load_limit_units"]
