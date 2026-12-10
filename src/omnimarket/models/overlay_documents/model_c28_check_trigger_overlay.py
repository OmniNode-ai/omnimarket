# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the C28 check trigger (``node_c28_check_trigger_effect``), read from the settings store.

``compose_project`` names the compose project of the lane the probe reads and ``base_url`` that lane's runtime URL;
they were the unit's ``ONEX_C28_COMPOSE_PROJECT`` and ``ONEX_C28_BASE_URL`` environment values. Neither holds a
secret. Every key is optional in the document so the first set creates the record.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.bus_binding.model_node_event_bus import ModelNodeEventBus

C28_CHECK_TRIGGER_OVERLAY_ID = "node_c28_check_trigger_effect"


class ModelC28CheckTriggerOverlay(BaseModel):
    """The C28 check trigger settings document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_bus: ModelNodeEventBus | None = None
    compose_project: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_.-]*$")
    base_url: str | None = Field(default=None, pattern=r"^https?://\S+$")


__all__ = ["C28_CHECK_TRIGGER_OVERLAY_ID", "ModelC28CheckTriggerOverlay"]
