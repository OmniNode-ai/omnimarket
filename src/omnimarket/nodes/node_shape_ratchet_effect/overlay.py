# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The policy the composition root hands to the node shape ratchet (OMN-27106)."""

from __future__ import annotations

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_shape_ratchet_effect.models import ModelShapeRatchetPolicy

NODE_NAME = "node_shape_ratchet_effect"


def load_policy() -> ModelShapeRatchetPolicy:
    """The ``config.shape_ratchet`` block of the node's contract."""
    section = load_packaged_contract_section(NODE_NAME, "config")
    if not isinstance(section, dict) or "shape_ratchet" not in section:
        raise ValueError(f"{NODE_NAME}: contract has no config.shape_ratchet section")
    return ModelShapeRatchetPolicy.model_validate(section["shape_ratchet"])
