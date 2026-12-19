# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed probe job spec of a plugin install (OMN-25600).

The probe lane placed right after an install needs the repository and the exact commit of the tree under test; a spec
without either is refused by name before any lane is placed. The placement wait is a bound read from the node's own config.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

#: The ref of a probe job spec is a full lowercase commit sha.
PROBE_REF_PATTERN = r"^[0-9a-f]{40}$"


class ModelInstallProbeSpecConfig(BaseModel):
    """The node's own config: how long the installer waits for a probe still placing (contract.yaml `config`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    placement_wait_s: float = Field(default=900.0, gt=0)


class ModelInstallProbeSpecInput(BaseModel):
    """What the installer knows of the probe it is about to place."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str
    ref: str
    tree: str
    lane: str
    ticket: str


class ModelInstallProbeSpec(BaseModel):
    """The job spec, or the names of the parts it lacks."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    accepted: bool
    refused_by: tuple[str, ...] = ()
    reason: str = ""
    repo: str
    ref: str
    lane: str
    ticket: str
    placement_wait_s: float


__all__: list[str] = [
    "PROBE_REF_PATTERN",
    "ModelInstallProbeSpec",
    "ModelInstallProbeSpecConfig",
    "ModelInstallProbeSpecInput",
]
