# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored number of records a node works on at once (OMN-25856).

The runtime reads this document when it attaches a contract's consumers: one entry
per contract name, in the shape of the contract key ``consume_concurrency``. A
contract with no entry keeps the number of its own contract. The numbers live in
the settings store; none stands here.
"""

from __future__ import annotations

from typing import Annotated

from omnibase_infra.runtime.auto_wiring.models.model_consume_concurrency import (
    ModelConsumeConcurrency,
)
from pydantic import Field, RootModel, StringConstraints, model_validator

ContractName = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*$")]


class ModelConsumeConcurrencyEntry(ModelConsumeConcurrency):
    """One contract's bound, within the limits of the runtime's own model."""

    @model_validator(mode="before")
    @classmethod
    def _names_its_bound(cls, data: object) -> object:
        """Refuse an entry without the field: the runtime skips such an entry."""
        if isinstance(data, dict) and "max_in_flight_records" not in data:
            raise ValueError("an entry must set max_in_flight_records")
        return data


class ModelConsumeConcurrencyOverlay(
    RootModel[dict[ContractName, ModelConsumeConcurrencyEntry]]
):
    """The whole document: contract name to bound, at least one entry."""

    root: dict[ContractName, ModelConsumeConcurrencyEntry] = Field(min_length=1)


__all__ = ["ModelConsumeConcurrencyEntry", "ModelConsumeConcurrencyOverlay"]
