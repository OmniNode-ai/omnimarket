# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared sections of the orchestrator contract."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_rsd_delivery_orchestrator_result import (
    ModelDeliveryAction,
)


class ModelStepBinding(BaseModel):
    """Core validates the graph but skips the payload of step_config."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    node: Literal["node_rsd_delivery_reducer"]
    operation: Literal["reduce_rsd_delivery"]


class ModelWorkPolicy(BaseModel):
    """Which states wait, need the lab or need a job, and the rank order."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    observation_only: list[str]
    requires_lab: list[str]
    requires_job: list[str]
    resume_on: dict[str, str]
    priority: list[int]


class ModelRsdDeliveryPlan(BaseModel):
    """One action per open state, and the work policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    next_actions: dict[str, ModelDeliveryAction]
    work_policy: ModelWorkPolicy
