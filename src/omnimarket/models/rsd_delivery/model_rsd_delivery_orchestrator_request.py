# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve roles independently from observed state."""

from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
    ModelRsdDeliveryReducerRequest,
    Text,
)
from omnimarket.models.rsd_delivery.model_work_window import ModelWorkWindow


class ModelRsdDeliveryOrchestratorRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)
    delivery: ModelRsdDeliveryReducerRequest
    owners: dict[Text, Text]
    work: ModelWorkWindow | None = None

    @model_validator(mode="after")
    def separate_reader(self) -> Self:
        reader = self.delivery.independent_reader.casefold()
        if any(
            self.owners.get(role, "").casefold() == reader
            for role in ("repair_owner", "rollout_owner")
        ):
            raise ValueError(
                "the independent reader cannot be the repair or rollout owner"
            )
        if "independent_reader" in self.owners:
            raise ValueError("reader is already assigned on the delivery")
        return self
