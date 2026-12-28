# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Records of the two decisions of the prior-delivery look (OMN-28678); frame written by node_node_frame_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from omnimarket.enums.enum_prior_delivery_look import (
    EnumPriorDeliveryContractState,
    EnumPriorDeliveryLabelState,
    EnumPriorDeliveryReason,
    EnumPriorDeliveryVerdict,
)


class ModelPriorDeliveryBase(BaseModel):
    """One (repository, base) a line names for its target repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    base: str


class ModelPriorDeliveryQuote(BaseModel):
    """One criterion line quoted in a waiting line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    statement: str


class ModelPriorDeliveryContract(BaseModel):
    """The contract at the pinned commit, as read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    state: EnumPriorDeliveryContractState
    path: str
    commit: str | None
    sha256: str | None
    text: str | None
    unavailable: str | None


class ModelPriorDeliveryAnswer(BaseModel):
    """The shared comparison's answer for one label."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    state: EnumPriorDeliveryLabelState
    reason: str
    binding_ids: tuple[str, ...]


class ModelPriorDeliveryBoundLabel(BaseModel):
    """One label of a finding with its binding ids and quoted statement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str
    binding_ids: tuple[str, ...]
    statement: str


class ModelPriorDeliveryVerdict(BaseModel):
    """The finding of a line, or why there is none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: EnumPriorDeliveryVerdict
    reason: EnumPriorDeliveryReason | None
    detail: str
    bound: tuple[ModelPriorDeliveryBoundLabel, ...]


class ModelPriorDeliveryFindingComputeRequest(BaseModel):
    """The declared input of the finding decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ticket: str
    bases: tuple[ModelPriorDeliveryBase, ...]
    proves: tuple[str, ...]
    appends: tuple[str, ...]
    quotes: tuple[ModelPriorDeliveryQuote, ...]
    contract: ModelPriorDeliveryContract
    answers: tuple[ModelPriorDeliveryAnswer, ...]


class ModelPriorDeliveryFindingComputeResult(BaseModel):
    """The declared output of the finding decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    judge_line: ModelPriorDeliveryVerdict


class ModelPriorDeliveryCandidate(BaseModel):
    """One waiting line as the choice of the next line sees it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_id: str
    position: int
    text_digest: str
    code: bool
    commit_key: str | None


class ModelPriorDeliveryCompletedKey(BaseModel):
    """The key of a completed record: line, text digest, commit or 'no base'."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_id: str
    text_digest: str
    commit_key: str


class ModelPriorDeliveryPlace(BaseModel):
    """Where a pass stopped: the line and its place in the queue's order."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    line_id: str
    position: int


class ModelPriorDeliveryNextLineComputeRequest(BaseModel):
    """The declared input of the next-line decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: tuple[ModelPriorDeliveryCandidate, ...]
    completed: tuple[ModelPriorDeliveryCompletedKey, ...]
    place: ModelPriorDeliveryPlace | None
    looked: tuple[str, ...]


class ModelPriorDeliveryNextLineComputeResult(BaseModel):
    """The declared output of the next-line decision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    next_line: ModelPriorDeliveryPlace | None
