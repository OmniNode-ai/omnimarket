# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings record that names the hosts the unit sweep may install on (OMN-28581)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelHostUnitsReachOverlay(BaseModel):
    """``install_hosts`` are lab host table row names; every other host is only reported."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    install_hosts: tuple[str, ...] = Field(min_length=1)
