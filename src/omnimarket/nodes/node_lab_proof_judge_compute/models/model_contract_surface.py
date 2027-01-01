# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the contract-declared lab proof surface (OMN-28118).

A node's contract says where it runs and what proves it, in a ``lab_proof_surface`` block. The lab proof judge reads
the block from the probe's text and the contract-surface command refuses a node whose contract leaves the question open.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_node_trigger import ModelNodeStartReading
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_runs_by import EnumRunsBy
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_surface_kind import (
    EnumSurfaceKind,
)

SURFACE_KEY = "lab_proof_surface"
CALLER_OWED_KEY = "caller_owed"


class ModelCallerOwed(BaseModel):
    """The ``caller_owed`` block of a node contract: the ticket criterion that will add the node's caller."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str = Field(..., pattern=r"^OMN-[0-9]+$")
    criterion: str = Field(..., pattern=r"^AC[0-9]+$")


class ModelSurfaceSubstituteProof(BaseModel):
    """How a node is proven instead of running in the lab runtime."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    how: str = Field(..., min_length=1)
    host_classes: tuple[str, ...] = Field(..., min_length=1)
    focused_tests: bool = Field(
        default=False,
        description="The node's tests that the proving run runs at the head are the proof owed before landing.",
    )
    after_deploy: str | None = Field(
        default=None,
        min_length=1,
        description="A reading that only a deployed node gives; it stays owed when the change lands.",
    )


class ModelContractLabSurface(BaseModel):
    """The ``lab_proof_surface`` block of a node contract: where the node runs outside the runtime, and what proves it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    runs_by: EnumRunsBy
    reason: str = Field(..., min_length=1)
    substitute_proof: ModelSurfaceSubstituteProof


class ModelDeclaredSurface(BaseModel):
    """One node's contract-declared surface, as the probe prints it and the judge reads it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(..., min_length=1)
    surface: ModelContractLabSurface


class ModelNodeContractDocument(BaseModel):
    """One node's parsed ``contract.yaml``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(..., min_length=1)
    document: Mapping[str, Any]
    named_topics: frozenset[str] = Field(
        default=frozenset(),
        description="The node's command topics that a publisher, schedule, unit or workflow step outside it names.",
    )
    start: ModelNodeStartReading = Field(
        default_factory=ModelNodeStartReading,
        description="What was read of the start the contract declares (OMN-28363).",
    )


class ModelContractSurfaceRequest(BaseModel):
    """The input of the contract-surface check: the contracts of the nodes a change touches."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contracts: tuple[ModelNodeContractDocument, ...]


class ModelContractSurfaceVerdict(BaseModel):
    """What one node's contract says about where the lab can see it run."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str
    kind: EnumSurfaceKind
    detail: str


class ModelContractSurfaceResult(BaseModel):
    """The contract-surface check's answer: ``ok`` unless a node's surface is undetermined or it has no caller."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    verdicts: tuple[ModelContractSurfaceVerdict, ...]
