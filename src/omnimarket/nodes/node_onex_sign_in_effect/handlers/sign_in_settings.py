# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads the sign-in node's settings from its own contract (OMN-27282).

The launcher and ``onex cloud delegate`` take their two settings from
``contract.yaml`` (``config.sign_in``), never from a literal in code or an ad hoc
environment variable: whether local commands need a cloud sign-in, and the name of
the one environment variable that carries an API key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import yaml

from omnimarket.nodes.node_onex_sign_in_effect.models.model_sign_in_settings import (
    ModelSignInSettings,
)

__all__ = ["CONTRACT_PATH", "read_sign_in_settings"]

CONTRACT_PATH: Final[Path] = Path(__file__).resolve().parents[1] / "contract.yaml"


def read_sign_in_settings() -> ModelSignInSettings:
    """The settings the contract declares; raises when the block is missing or malformed."""
    document = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    return ModelSignInSettings.model_validate(document["config"]["sign_in"])
