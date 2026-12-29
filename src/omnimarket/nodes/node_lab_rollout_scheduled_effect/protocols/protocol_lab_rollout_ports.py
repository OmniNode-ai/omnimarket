# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ports of the lab rollout scheduled effect (OMN-27589).

Every address, host and credential behind a port comes from the settings store; none is written in this repository.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from omnimarket.models.lab_rollout.model_lab_rollout_decision import (
    ModelRoll,
    ModelWorkloadImage,
)
from omnimarket.nodes.node_lab_rollout_scheduled_effect.models import (
    ModelCronJobPin,
    ModelDeploymentReadiness,
    ModelFailedRollAlarm,
    ModelFailedRollAlarmRequest,
    ModelFailedRollAlarmResult,
    ModelLabBranchPin,
    ModelLabRollWait,
    ModelMergedChange,
    ModelPinAlarm,
    ModelProvenBuild,
    ModelRolloutCheck,
    ModelRolloutStatusRow,
    ModelSchemaBackupRequest,
    ModelSchemaBackupResult,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractContextManager
    from uuid import UUID

    from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_branch_image import (
        BranchImageBuilder,
    )
    from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_build_evidence import (
        BuildEvidence,
    )
    from omnimarket.nodes.node_lab_rollout_scheduled_effect.adapters.adapter_lab_rollout_ports import (
        ModelRuntimeContainer,
    )


class ProtocolRegistryTagReader(Protocol):
    def read_tags(self) -> tuple[str, ...]: ...


class ProtocolWorkloadReader(Protocol):
    def read_images(self, namespace: str) -> tuple[ModelWorkloadImage, ...]: ...

    def read_readiness(
        self, namespace: str
    ) -> tuple[ModelDeploymentReadiness, ...]: ...

    def read_runtime_containers(
        self, namespace: str
    ) -> tuple[ModelRuntimeContainer, ...]: ...


class ProtocolRolloutApplier(Protocol):
    def apply(self, roll: ModelRoll, factory_image: str | None = None) -> None: ...

    def roll_back(self, roll: ModelRoll) -> None: ...


class ProtocolCronJobPinReader(Protocol):
    def read_pins(self, namespace: str) -> tuple[ModelCronJobPin, ...]: ...


class ProtocolImageCommit(Protocol):
    """The omnimarket commit an image holds; raises when it cannot be read."""

    def read_commit(self, image: str, tag: str) -> str: ...


class ProtocolMergedHistory(Protocol):
    """The oldest merged change to a node that a commit lacks; raises when the history cannot be read."""

    def oldest_missing(self, commit: str, node: str) -> ModelMergedChange | None: ...

    def missing_under(
        self, commit: str, paths: tuple[str, ...]
    ) -> tuple[ModelMergedChange, ...]:
        """Every merged change under the paths that the commit lacks, oldest first."""
        ...

    def holds(self, commit: str, wanted: str) -> bool:
        """True when ``commit`` holds ``wanted``; raises when they cannot be compared."""
        ...


class ProtocolFactoryImage(Protocol):
    """The factory image of one build: its reference, or why there is none to pass to the apply."""

    def resolve(self, tag: str) -> tuple[str | None, str]: ...


class ProtocolPinAlarmHold(Protocol):
    """The last old-pin alarm, kept between runs."""

    def read(self) -> ModelPinAlarm | None: ...

    def write(self, alarm: ModelPinAlarm | None) -> None: ...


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


class ProtocolRollWait(Protocol):
    """The recorded roll hold; none is ``None`` and a record that does not load raises."""

    def read(self) -> ModelLabRollWait | None: ...

    def clear(self) -> None: ...


class ProtocolProvenBuild(Protocol):
    """The newest build a namespace passed its check on, kept between runs; none recorded is ``None`` (OMN-28156)."""

    def read(self) -> ModelProvenBuild | None: ...

    def write(self, build: ModelProvenBuild) -> None: ...


class ProtocolFailedRollAlarmState(Protocol):
    """The failed-roll alarm kept between runs; none recorded is an empty one."""

    def read(self) -> ModelFailedRollAlarm: ...

    def write(self, alarm: ModelFailedRollAlarm | None) -> None: ...


class ProtocolFailedRollAlarm(Protocol):
    def handle(
        self, request: ModelFailedRollAlarmRequest
    ) -> ModelFailedRollAlarmResult: ...


class ProtocolSchemaBackupGate(Protocol):
    def handle(self, request: ModelSchemaBackupRequest) -> ModelSchemaBackupResult: ...


@dataclass(frozen=True)
class LabRolloutPorts:
    """The five ports one run uses, and what a host that starts a fresh process per run keeps between them.

    ``proven`` is where this namespace records the build it passed its check on. ``follows`` is another namespace's
    record: when it is set, no build newer than the recorded one is a candidate.
    """

    registry: ProtocolRegistryTagReader
    workloads: ProtocolWorkloadReader
    applier: ProtocolRolloutApplier
    check: ProtocolRolloutCheck
    status: ProtocolStatusWriter
    hold: ProtocolRollHold | None = None
    pin: ProtocolBranchPin | None = None
    proven: ProtocolProvenBuild | None = None
    follows: ProtocolProvenBuild | None = None
    pins: ProtocolCronJobPinReader | None = None
    factory: ProtocolFactoryImage | None = None
    pin_alarm: ProtocolPinAlarmHold | None = None
    alarm: ProtocolFailedRollAlarm | None = None
    image_commits: ProtocolImageCommit | None = None
    history: ProtocolMergedHistory | None = None
    lag_alarm: ProtocolPinAlarmHold | None = None
    runtime_lag_alarm: ProtocolPinAlarmHold | None = None
    wait: ProtocolRollWait | None = None
    backup_gate: ProtocolSchemaBackupGate | None = None
    backup_alarm: ProtocolPinAlarmHold | None = None


__all__: list[str] = [
    "LabRolloutPorts",
    "ProtocolBranchPin",
    "ProtocolCronJobPinReader",
    "ProtocolFactoryImage",
    "ProtocolFailedRollAlarm",
    "ProtocolFailedRollAlarmState",
    "ProtocolImageCommit",
    "ProtocolMergedHistory",
    "ProtocolPinAlarmHold",
    "ProtocolProvenBuild",
    "ProtocolRegistryTagReader",
    "ProtocolRollHold",
    "ProtocolRollWait",
    "ProtocolRolloutApplier",
    "ProtocolRolloutCheck",
    "ProtocolSchemaBackupGate",
    "ProtocolStatusWriter",
    "ProtocolWorkloadReader",
]


class ProtocolBuildRegistry(Protocol):
    """The registry reads of a branch build; the transport is bound by the container."""

    def tags(self, repository: str) -> tuple[str, ...]: ...

    def manifest_digest(
        self,
        repository: str,
        ref: str,
        *,
        expected_head: str | None = None,
        require_base: bool = False,
    ) -> str: ...


@dataclass(frozen=True)
class LabBranchBuildPorts:
    """Only the ports needed for an image build, with no cluster writer."""

    builder: BranchImageBuilder
    registry: ProtocolBuildRegistry
    newest_base_tag: Callable[[], str]
    lock: Callable[[], AbstractContextManager[None]]
    evidence: Callable[[UUID], BuildEvidence]
    destination: str
    repository: str
    prefix: str
    timeout: int
