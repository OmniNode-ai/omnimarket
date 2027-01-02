# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the changed-path-live check."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.models.model_lab_prejudge_result import ModelLabPrejudgeResult
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_judge_verdict import (
    EnumJudgeVerdict,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_use_outcome import (
    EnumUseOutcome,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_substitute_receipt import (
    HEAD_PATTERN,
    ModelSubstituteReceipt,
)


class ModelChangedPathLiveRequest(BaseModel):
    """The input of the changed-path-live check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., min_length=1)
    pr_number: int = Field(..., ge=1)
    head: str = Field(..., pattern=HEAD_PATTERN)
    changed_paths: tuple[str, ...] = Field(..., min_length=1)
    base_changed_path_live: bool | None = None
    contract_local_nodes: tuple[str, ...] = ()
    probe: str | None = None
    head_contracts: Mapping[str, Mapping[str, Any]] | None = Field(
        default=None,
        description="Node name to parsed contract.yaml at the head, for the answer given before a runtime is taken.",
    )
    substitute_receipts: tuple[ModelSubstituteReceipt, ...] = ()

    @model_validator(mode="after")
    def _one_source_of_the_base_verdict(self) -> ModelChangedPathLiveRequest:
        sources = (self.probe, self.base_changed_path_live, self.head_contracts)
        if sum(source is not None for source in sources) != 1:
            raise ValueError(
                "give exactly one of probe, base_changed_path_live and head_contracts"
            )
        if self.probe is not None and self.contract_local_nodes:
            raise ValueError("contract_local_nodes are read from the probe")
        return self


class ModelMatchedEntry(BaseModel):
    """One entry of the not-applicable declaration that matched a changed node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(..., min_length=1)
    runs_by: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)
    substitute_how: str = Field(..., min_length=1)
    host_classes: tuple[str, ...] = ()
    focused_tests: bool = False


class ModelFoundProof(BaseModel):
    """One substitute receipt that matched a changed node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(..., min_length=1)
    receipt_id: str = Field(..., min_length=1)
    host: str = Field(..., min_length=1)
    host_class: str = Field(..., min_length=1)
    command: str = Field(..., min_length=1)
    finished_at: str = Field(..., min_length=1)
    log_path: str = Field(..., min_length=1)


class ModelNotApplicableUse(BaseModel):
    """The not-applicable use: which nodes, receipts and outcome."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repo: str = Field(..., min_length=1)
    pr_number: int = Field(..., ge=1)
    head: str = Field(..., min_length=1)
    class_id: str = Field(..., min_length=1)
    outcome: EnumUseOutcome
    nodes: tuple[str, ...] = ()
    receipt_ids: tuple[str, ...] = ()


class ModelChangedPathLiveResult(BaseModel):
    """The result of the changed-path-live check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumJudgeVerdict
    ok: bool
    class_id: str | None = None
    matched_entries: tuple[ModelMatchedEntry, ...] = ()
    substitute_proofs: tuple[ModelFoundProof, ...] = ()
    missing_proof_nodes: tuple[str, ...] = ()
    unmatched_nodes: tuple[str, ...] = ()
    evidence: str = Field(..., min_length=1)
    notes: tuple[str, ...] = ()
    owed_after_deploy: tuple[str, ...] = ()
    use: ModelNotApplicableUse | None = None
    prejudge: ModelLabPrejudgeResult | None = None
