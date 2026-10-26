# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local entry point for the placement effect."""

from pathlib import Path

from .handlers import HandlerLandingPlacement


class NodeLandingPlacementEffect(HandlerLandingPlacement):
    contract_path = Path(__file__).with_name("contract.yaml")
