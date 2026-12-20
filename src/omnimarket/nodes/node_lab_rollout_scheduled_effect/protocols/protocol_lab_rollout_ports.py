# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ports of the lab rollout scheduled effect (OMN-27589).

Every address, host and credential behind a port comes from the settings store; none is written in this repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelRoll,
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelDeploymentReadiness,
    ModelLabBranchPin,
    ModelRolloutCheck,
    ModelRolloutStatusRow,
)


class ProtocolRegistryTagReader(Protocol):
    def read_tags(self) -> tuple[str, ...]: ...


class ProtocolWorkloadReader(Protocol):
    def read_images(self, namespace: str) -> tuple[ModelWorkloadImage, ...]: ...

    def read_readiness(
        self, namespace: str
    ) -> tuple[ModelDeploymentReadiness, ...]: ...


class ProtocolRolloutApplier(Protocol):
    def apply(self, roll: ModelRoll) -> None: ...

    def roll_back(self, roll: ModelRoll) -> None: ...


class ProtocolRolloutCheck(Protocol):
    def check(self, namespace: str) -> ModelRolloutCheck: ...


class ProtocolStatusWriter(Protocol):
    def write(self, row: ModelRolloutStatusRow) -> None: ...


class ProtocolRollHold(Protocol):
    """The roll a run applied that left workloads outside the overlay on the old tag, kept between runs (OMN-27834)."""

    def read(self) -> ModelRoll | None: ...

    def write(self, roll: ModelRoll | None) -> None: ...


class ProtocolBranchPin(Protocol):
    """The branch a branch deploy pinned the namespace to, kept between runs; no pin is ``None``."""

    def read(self) -> ModelLabBranchPin | None: ...

    def write(self, pin: ModelLabBranchPin | None) -> None: ...


@dataclass(frozen=True)
class LabRolloutPorts:
    """The five ports one run uses, and the hold and branch pin a host that starts a fresh process per run keeps between them."""

    registry: ProtocolRegistryTagReader
    workloads: ProtocolWorkloadReader
    applier: ProtocolRolloutApplier
    check: ProtocolRolloutCheck
    status: ProtocolStatusWriter
    hold: ProtocolRollHold | None = None
    pin: ProtocolBranchPin | None = None


__all__: list[str] = [
    "LabRolloutPorts",
    "ProtocolBranchPin",
    "ProtocolRegistryTagReader",
    "ProtocolRollHold",
    "ProtocolRolloutApplier",
    "ProtocolRolloutCheck",
    "ProtocolStatusWriter",
    "ProtocolWorkloadReader",
]
