# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record of the lane refresh tick's read binding (OMN-17541)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.models.node_overlays.model_projection_read_binding_overlay import (
    SecretRef as DatabaseReference,
)


class ModelLaneReadBindingSetting(BaseModel):
    """``env:<NAME>`` or ``settings:<field>`` naming the database the receipts are read from; never a URL. A null reference means the setting is taken back and the runtime's projection read binding is used."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_database_ref: DatabaseReference | None
