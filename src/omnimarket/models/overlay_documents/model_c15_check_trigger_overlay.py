# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the C15 check trigger (``node_c15_check_trigger_effect``), read from the settings store.

``probe_url`` is the endpoint the C15 probe calls, ``tenant`` the tenant it acts as and ``terminal_bootstrap_servers`` the
broker the canary publishes its delegate request on and reads the terminal from; they were the unit's ``ONEX_C15_PROBE_URL``,
``ONEX_C15_TENANT`` and ``ONEX_C15_TERMINAL_BOOTSTRAP_SERVERS`` environment values. None holds a secret (a broker address
names a host, never a login). Every key is optional in the document so the first set creates the record; the tick refuses to
publish a check while any is absent, because a command with no broker is read by the consumer as a canary that was never
configured, and a tick that sent it would report a failure of the lane that is a gap in the setting.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.bus_binding.model_node_event_bus import ModelNodeEventBus

C15_CHECK_TRIGGER_OVERLAY_ID = "node_c15_check_trigger_effect"


class ModelC15CheckTriggerOverlay(BaseModel):
    """The C15 check trigger settings document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_bus: ModelNodeEventBus | None = None
    probe_url: str | None = Field(default=None, pattern=r"^https?://\S+$")
    tenant: str | None = Field(default=None, min_length=1, pattern=r"^\S+$")
    terminal_bootstrap_servers: str | None = Field(
        default=None, min_length=1, pattern=r"^[^\s,]+(,[^\s,]+)*$"
    )


__all__ = ["C15_CHECK_TRIGGER_OVERLAY_ID", "ModelC15CheckTriggerOverlay"]
