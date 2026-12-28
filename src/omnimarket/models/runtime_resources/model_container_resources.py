# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One container's requests, limits and declared need, as a node contract declares them (OMN-28035, OMN-28109).

The shape is omnibase_core's ``ModelContractRuntimeResources``. The core tag this package pins predates that model;
when the pin moves to a tag that holds it, these classes are replaced by core's.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

CpuQuantity = Annotated[
    str, StringConstraints(pattern=r"^([0-9]+m|[0-9]+(\.[0-9]+)?)$")
]
MemoryQuantity = Annotated[
    str, StringConstraints(pattern=r"^[0-9]+(\.[0-9]+)?(Ki|Mi|Gi|Ti|k|M|G|T)?$")
]
ContainerName = Annotated[
    str, StringConstraints(pattern=r"^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$")
]

_MEMORY_UNITS = {
    "Ki": 1024,
    "Mi": 1024**2,
    "Gi": 1024**3,
    "Ti": 1024**4,
    "k": 1000,
    "M": 1000**2,
    "G": 1000**3,
    "T": 1000**4,
}


def _cpu(quantity: str) -> Decimal:
    if quantity.endswith("m"):
        return Decimal(quantity[:-1]) / 1000
    return Decimal(quantity)


def _memory(quantity: str) -> Decimal:
    for unit, factor in _MEMORY_UNITS.items():
        if quantity.endswith(unit):
            return Decimal(quantity[: -len(unit)]) * factor
    return Decimal(quantity)


class ModelResourceQuantities(BaseModel):
    """A CPU and a memory quantity; either may be unset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    cpu: CpuQuantity | None = None
    memory: MemoryQuantity | None = None


class ModelContainerResources(BaseModel):
    """What is rendered for one container, and the measured need a limit may not go under."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    requests: ModelResourceQuantities = Field(default_factory=ModelResourceQuantities)
    limits: ModelResourceQuantities = Field(default_factory=ModelResourceQuantities)
    need: ModelResourceQuantities = Field(default_factory=ModelResourceQuantities)

    @model_validator(mode="after")
    def _bounds_agree(self) -> Self:
        for resource, measure in (("cpu", _cpu), ("memory", _memory)):
            request = getattr(self.requests, resource)
            limit = getattr(self.limits, resource)
            need = getattr(self.need, resource)
            if limit is None:
                continue
            if request is not None and measure(request) > measure(limit):
                raise ValueError(
                    f"{resource} request {request} is above its limit {limit}"
                )
            if need is not None and measure(limit) < measure(need):
                raise ValueError(
                    f"{resource} limit {limit} is below the declared need {need}"
                )
        return self


class ModelNodeResources(BaseModel):
    """A node contract's ``runtime_resources`` block: one entry per container of the node's workload."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # OMN-25856: the workload is rendered only when the settings store holds an entry for the node.
    store_record_required: bool = False
    containers: dict[ContainerName, ModelContainerResources] = Field(min_length=1)


__all__ = ["ModelContainerResources", "ModelNodeResources", "ModelResourceQuantities"]
