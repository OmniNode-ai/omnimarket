# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the closer observes of the expected workloads, and the verdict on it (OMN-26906, AC5).

A count that was not read is None, never zero. An image whose labels were not read carries the reason.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelImageRead(BaseModel):
    """One image reference the pods run, and the labels of each runnable manifest behind its digest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    image: str
    labels: tuple[dict[str, str], ...] = ()
    reason: str = ""


class ModelImageLabelsReadRequest(BaseModel):
    """One ``repository@digest`` to read, where the registry is and how long one answer is waited for."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_address: str
    timeout_seconds: int
    image: str


class ModelPodRead(BaseModel):
    """One serving pod of a workload: whether it is of the current ReplicaSet, and its image per container."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pod_id: str
    current: bool
    images: dict[str, str]


class ModelWorkloadRead(BaseModel):
    """One expected workload as the cluster listed it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deployment: str
    containers: tuple[str, ...]
    found: bool
    generation_wanted: int | None = None
    generation_observed: int | None = None
    copies_wanted: int | None = None
    copies_updated: int | None = None
    copies_ready: int | None = None
    pods: tuple[ModelPodRead, ...] = ()


class ModelRunningBuildReadRequest(BaseModel):
    """What the reading needs beside the settings store's records."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    timeout_seconds: int
    registry_setting_name: str
    registry_setting_folder: str


class ModelRunningBuildObservation(BaseModel):
    """One reading of the expected workloads, with the set of serving facts read before and after the labels."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unread: str = ""
    workloads: tuple[ModelWorkloadRead, ...] = ()
    images: tuple[ModelImageRead, ...] = ()
    first_read: tuple[str, ...] = ()
    second_read: tuple[str, ...] = ()
    # Serving the same repository and not in the settings record; named for the reader, it changes no verdict.
    unrecorded: tuple[str, ...] = ()
    # The labels the receipts of the running build are made from: those of one image the pods run.
    labels: dict[str, str] | None = None


class ModelImageCommit(BaseModel):
    """The source commit of one image for one repository, or why none was read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    commit: str = ""
    reason: str = ""


class ModelRunningBuildDecisionRequest(BaseModel):
    """The observation, the commit of each image, and whether each commit contains the merge (None: not read)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    observation: ModelRunningBuildObservation
    commits: dict[str, ModelImageCommit]
    contains: dict[str, bool | None]


class ModelRunningBuildVerdict(BaseModel):
    """Running, or held with one line per reason in the order of the expected workloads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    running: bool
    reasons: tuple[str, ...] = ()


__all__ = [
    "ModelImageCommit",
    "ModelImageRead",
    "ModelPodRead",
    "ModelRunningBuildDecisionRequest",
    "ModelRunningBuildObservation",
    "ModelRunningBuildReadRequest",
    "ModelRunningBuildVerdict",
    "ModelWorkloadRead",
]
