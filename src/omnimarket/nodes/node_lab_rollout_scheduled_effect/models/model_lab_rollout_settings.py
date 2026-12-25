# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings of the lab rollout scheduled effect: its cadence, the namespace it rolls and the age that raises an alarm."""

from __future__ import annotations

from pydantic import ConfigDict, Field

from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleDeclaration,
)


class ModelLabRolloutSettings(ModelScheduleDeclaration):
    """The cadence, the rollout namespace, the maximum image age and the namespaces whose CronJob pins are watched. The registry address, hosts and credentials are not here: the ports read them from the settings store."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    namespace: str = Field(min_length=1)
    max_age_hours: int = Field(default=24, ge=1)
    pin_namespaces: tuple[str, ...] = ()
    pin_alarm_repeat_seconds: int = Field(default=3600, ge=1)
    merged_not_running_max_age_hours: int = Field(default=6, ge=1)
    runtime_merged_not_running_max_age_hours: int | None = Field(default=None, ge=1)
    """Unbound leaves the runtime Deployment unwatched; the contract's config binds it."""
    runtime_deployment: str = ""
    runtime_paths: tuple[str, ...] = ()


__all__: list[str] = ["ModelLabRolloutSettings"]
