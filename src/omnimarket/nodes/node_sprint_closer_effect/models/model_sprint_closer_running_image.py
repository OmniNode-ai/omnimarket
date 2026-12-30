# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``sprint_closer_running_image`` record of the settings store (OMN-26906).

Where the closer reads the running build: the namespace, the cluster command and the workloads expected there.
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

_LABEL = r"[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?"
DnsLabel = Annotated[str, StringConstraints(strict=True, pattern=rf"^{_LABEL}$")]
DnsSubdomain = Annotated[
    str,
    StringConstraints(strict=True, max_length=253, pattern=rf"^{_LABEL}(\.{_LABEL})*$"),
]
# One word that names a command: no path, no flag, no space, no login.
CommandWord = Annotated[
    str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
]


class ModelExpectedWorkload(BaseModel):
    """One workload expected in the namespace, with the containers it serves. ``deployment`` is its name."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    kind: Literal["Deployment", "StatefulSet", "Job"] = "Deployment"
    deployment: DnsSubdomain
    # Lax only so that the stored JSON list reads as a tuple; each name stays strict.
    containers: tuple[DnsLabel, ...] = Field(min_length=1, strict=False)

    @field_validator("containers")
    @classmethod
    def _containers_once(cls, names: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(names)) != len(names):
            raise ValueError("a container is named once in a deployment")
        return names


class ModelSprintCloserRunningImage(BaseModel):
    """The record. Every field is required; no file holds a value."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    namespace: DnsLabel
    cluster_command: CommandWord
    expected_workloads: tuple[ModelExpectedWorkload, ...] = Field(
        min_length=1, strict=False
    )

    @field_validator("expected_workloads")
    @classmethod
    def _deployments_once(
        cls, workloads: tuple[ModelExpectedWorkload, ...]
    ) -> tuple[ModelExpectedWorkload, ...]:
        if len({(w.kind, w.deployment) for w in workloads}) != len(workloads):
            raise ValueError("a workload is named once for its kind")
        return workloads


__all__ = ["ModelExpectedWorkload", "ModelSprintCloserRunningImage"]
