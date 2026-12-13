# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Trigger, overlay settings and result of the install-silence alert effect (OMN-26658)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PositiveInt

from omnimarket.models.hook_install_emission import (
    ModelHookInstallAlert,
    ModelHookInstallRequiredKind,
)
from omnimarket.models.hook_install_emission.model_hook_install_emission import (
    Tool,
)


class EnumSilenceOutcome(StrEnum):
    QUIET = "quiet"
    ALERTED = "alerted"
    UNREADABLE = "unreadable"
    THROTTLED = "throttled"


class ModelHookInstallSilenceTrigger(BaseModel):
    """A heartbeat carries the trigger; foreign payload fields are ignored."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    correlation_id: UUID | None = None


class ModelOwnedInstall(BaseModel):
    """One install on a machine we own: the host, the tool and the names the host reports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    tool: Tool
    host_aliases: tuple[str, ...] = ()


class ModelHookInstallSilenceSettings(BaseModel):
    """The settings in force: the contract's defaults with each value the settings store holds laid over them.

    ``installs`` defaults to none (the machines we own are a deployment decision, set in the store); with none declared
    the effect judges nothing.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    installs: tuple[ModelOwnedInstall, ...] = ()
    required_kinds: tuple[ModelHookInstallRequiredKind, ...] = Field(min_length=1)
    lookback_minutes: PositiveInt
    quiet_minutes: PositiveInt
    check_interval_seconds: PositiveInt


class ModelHookInstallSilenceOverlay(BaseModel):
    """The document the settings store keeps for this node: each key optional, an absent key keeps the contract's default."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    installs: tuple[ModelOwnedInstall, ...] | None = None
    required_kinds: tuple[ModelHookInstallRequiredKind, ...] | None = Field(
        default=None, min_length=1
    )
    lookback_minutes: PositiveInt | None = None
    quiet_minutes: PositiveInt | None = None
    check_interval_seconds: PositiveInt | None = None


class ModelHookInstallSilenceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    outcome: EnumSilenceOutcome
    alerts: tuple[ModelHookInstallAlert, ...] = ()
    alert_text: str = ""
    reason: str = ""
    alarm_outcome: str = ""
