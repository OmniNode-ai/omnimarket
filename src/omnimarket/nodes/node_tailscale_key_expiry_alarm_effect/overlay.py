# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Role and alert-channel settings for the scheduled host unit, read from the settings store (OMN-26026)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.node_overlay_reader import load_structured_overlay

NODE_NAME = "node_tailscale_key_expiry_alarm_effect"


class ModelKeyExpiryOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    schema_version: int = Field(default=1, ge=1)
    owner: str = Field(pattern=r"^[a-z][a-z0-9-]+$")
    watching_host: str = Field(default="watching-host", pattern=r"^[a-z][a-z0-9-]+$")
    # Delivery rides node_lab_alarm_deliver_effect, whose own settings name the channel; this path is kept as a
    # declared setting and is not read by the tick.
    channel_library: Path | None = None
    host_aliases: dict[str, tuple[str, ...]] = Field(default_factory=dict)


def load_overlay() -> ModelKeyExpiryOverlay:
    return load_structured_overlay(NODE_NAME, ModelKeyExpiryOverlay)
