# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hosts the capture silence watch expects to hear from (OMN-28247), read from the settings store.

The watch (node_capture_silence_watch_effect) alarms a listed host however long it has been silent, and by name when it
has never sent. There is no packaged list: an unset or unreadable setting ends the run failed.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

CAPTURE_SILENCE_EXPECTED_HOSTS_OVERLAY_ID = "capture_silence_expected_hosts"

_HostName = Annotated[str, Field(pattern=r"^[^\s]+$")]


class ModelCaptureSilenceExpectedHostsOverlay(BaseModel):
    """Each name is a value of the hook event ``host`` column."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal[1] = 1
    expected_hosts: tuple[_HostName, ...] = Field(..., min_length=1)


__all__ = [
    "CAPTURE_SILENCE_EXPECTED_HOSTS_OVERLAY_ID",
    "ModelCaptureSilenceExpectedHostsOverlay",
]
