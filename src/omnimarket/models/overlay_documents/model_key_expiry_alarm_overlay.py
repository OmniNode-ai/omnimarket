# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Model the settings store validates the Tailscale key-expiry alarm's settings through (OMN-26026).

Every key is optional in the stored document: the node refuses a tick that has no owner, and names it. The owner is a role
name, the channel is a path, and the aliases are lab host names mapped to tailnet names; no value is a secret.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelKeyExpiryAlarmOverlay(BaseModel):
    """The alarm's settings, as the settings store holds them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: int = Field(default=1, ge=1)
    owner: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]+$")
    channel_library: str | None = Field(default=None, min_length=1)
    host_aliases: dict[str, tuple[str, ...]] | None = None
    watching_host: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9-]+$")


__all__: list[str] = ["ModelKeyExpiryAlarmOverlay"]
