# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay of node_delegation_check_transition_effect, read from the settings store's overlay home.

Found at ``<root>/node_delegation_check_transition_effect/overlay.yaml`` under a root named in ``ONEX_SKILL_OVERLAY_ROOTS``, or
the file ``ONEX_DELEGATION_CHECK_REGRESSION_OVERLAY`` names. The overlay is an override: the package declares the node's defaults in
``overlay.defaults.yaml`` and the node reads them when no overlay is served (OMN-26619). A served overlay that is broken refuses
and is never replaced by the defaults. ``overlay.example.yaml`` shows the shape of a deployment's own document.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayNotFoundError,
    load_structured_overlay,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionSettings,
)

OVERLAY_ID = "node_delegation_check_transition_effect"
OVERLAY_FILE_ENV = "ONEX_DELEGATION_CHECK_REGRESSION_OVERLAY"
DEFAULTS_FILE = Path(__file__).parent / "overlay.defaults.yaml"


def load_settings(environ: Mapping[str, str] | None = None) -> ModelRegressionSettings:
    """The served overlay; with none served, the defaults the package declares."""
    try:
        return load_structured_overlay(
            OVERLAY_ID, ModelRegressionSettings, environ, file_env=OVERLAY_FILE_ENV
        )
    except NodeOverlayNotFoundError:
        return ModelRegressionSettings.model_validate(
            yaml.safe_load(DEFAULTS_FILE.read_text(encoding="utf-8"))
        )


__all__ = ["DEFAULTS_FILE", "OVERLAY_FILE_ENV", "OVERLAY_ID", "load_settings"]
