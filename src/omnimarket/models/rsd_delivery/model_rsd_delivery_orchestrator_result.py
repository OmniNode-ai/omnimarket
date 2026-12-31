# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One proposal, or no next action at a terminal state."""

from typing import Literal

from pydantic import BaseModel, ConfigDict

from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import Text
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_result import (
    ModelRsdDeliveryReducerResult,
)
from omnimarket.models.rsd_delivery.model_work_window import ModelWorkDecision


class ModelDeliveryAction(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    owner: Text
    command: Text
    description: Text


class ModelRsdDeliveryOrchestratorResult(ModelRsdDeliveryReducerResult):
    next_action: ModelDeliveryAction | None
    action_key: str | None
    dispatched: Literal[False] = False
    work_decision: ModelWorkDecision | None = None
