# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the lab-fill unit's settable work sources through (OMN-27693).

The store holds only what an operator set, never the unit's overlay: ``work_sources.integration_rows`` (the
floor_integration_rows snapshot topic, its age bound and read window) and the removal of
``work_sources.integration_ledger`` (set to null). The tick lays both over the overlay file's ``work_sources``;
the unit's other facts stay in the file. No value is a secret.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_work_sources import (
    ModelLabFillProjectionSource,
)


class ModelLabFillWorkSourcesSetting(BaseModel):
    """The work-source keys the store may hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    integration_rows: ModelLabFillProjectionSource | None = None
    # Only null: the ledger file of one host is retired, so the store can remove it and never declare it.
    integration_ledger: None = None


class ModelLabFillSettingsOverlay(BaseModel):
    """What the store holds of node_lab_fill_effect."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    work_sources: ModelLabFillWorkSourcesSetting = Field(
        default_factory=ModelLabFillWorkSourcesSetting
    )


__all__: list[str] = [
    "ModelLabFillSettingsOverlay",
    "ModelLabFillWorkSourcesSetting",
]
