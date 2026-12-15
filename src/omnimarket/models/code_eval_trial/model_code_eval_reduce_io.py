# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input and output of the code eval trial reducer (OMN-23627).

Exemplar: ``nodes/node_pr_landing_reducer/models`` (the stored row plus one
message to the next row plus emissions). A message is one of five kinds,
discriminated by ``kind``. Time and the free hosts travel in the input: the
reducer reads no clock and no capacity.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_eval_engine import EnumEvalEngine
from omnimarket.enums.enum_eval_unscorable_reason import EnumEvalUnscorableReason
from omnimarket.models.code_eval_trial.model_code_eval_run_closed import (
    ModelCodeEvalRunClosed,
)
from omnimarket.models.code_eval_trial.model_code_eval_run_nudge import (
    ModelCodeEvalRunNudge,
)
from omnimarket.models.code_eval_trial.model_code_eval_run_request import (
    ModelCodeEvalRunRequest,
)
from omnimarket.models.code_eval_trial.model_code_eval_run_row import (
    ModelCodeEvalRunRow,
    ModelCodeEvalSettings,
)
from omnimarket.models.enum_code_score import (
    EnumCodeScoreSource,
    EnumCodeScoreVerdict,
)
from omnimarket.models.eval_item.model_eval_item_traced import ModelEvalCheckTrace
from omnimarket.models.model_factor_arm import EnumArmLabel


class ModelResolvedTask(BaseModel):
    """One candidate after the run leg read it: admitted with its band, or excluded with a reason."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_key: str = Field(min_length=1)
    band: str = ""
    excluded_reason: str | None = None
    held_diff_sha256: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$")


class ModelRunRequestedMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["run_requested"] = "run_requested"
    request: ModelCodeEvalRunRequest
    tasks: tuple[ModelResolvedTask, ...]
    settings: ModelCodeEvalSettings
    digest: str


class ModelUnitAnsweredMessage(BaseModel):
    """The work unit's receipt, reduced to what rule 2's table reads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["unit_answered"] = "unit_answered"
    unit_id: str
    status: Literal["completed", "timed_out", "refused", "infra_error"]
    exit_code: int | None = None
    diff: str = ""
    diff_truncated: bool = False
    #: The loop result's status; None when the receipt carried no code_edit_result.
    loop_status: str | None = None
    #: The try ran into a limit of the harness (the loop's turn cap or wall budget); a unit killed at its
    #: wall clock is read from ``status`` (OMN-26661). Such a try is "not finished", never a failed answer.
    limit_stopped: bool = False
    duration_s: float = Field(default=0.0, ge=0)
    #: The model revision the endpoint reported for the try's turns; empty when it reported none.
    model_revision: str = ""


class ModelUnitFailedMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["unit_failed"] = "unit_failed"
    unit_id: str


class ModelScoreAnsweredMessage(BaseModel):
    """A score for a specific assignment and ordinal, including any infrastructure retry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["score_answered"] = "score_answered"
    correlation_id: UUID
    context_arm: str
    replicate: int = Field(default=0, ge=0)
    attempt: int = Field(default=0, ge=0)
    draft_diff_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    task_key: str
    model_arm: str = ""
    try_ordinal: int = Field(default=1, ge=1)
    verdict: EnumCodeScoreVerdict
    source: EnumCodeScoreSource | None = None
    #: Each check's command, exit code and whole output, for the try's trace.
    checks: tuple[ModelEvalCheckTrace, ...] = ()


class ModelNudgeMessage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["nudge"] = "nudge"
    nudge: ModelCodeEvalRunNudge


ModelCodeEvalMessage = Annotated[
    ModelRunRequestedMessage
    | ModelUnitAnsweredMessage
    | ModelUnitFailedMessage
    | ModelScoreAnsweredMessage
    | ModelNudgeMessage,
    Field(discriminator="kind"),
]


class ModelCodeEvalReduceInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row: ModelCodeEvalRunRow | None = None
    message: ModelCodeEvalMessage
    now: datetime
    free_hosts: tuple[str, ...] = ()


class ModelScoreToSend(BaseModel):
    """A score request to send; an empty model_arm is a task's control."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_key: str
    model_arm: str = ""
    context_arm: EnumArmLabel | Literal["held"]
    replicate: int = Field(default=0, ge=0)
    attempt: int = Field(default=0, ge=0)
    try_ordinal: int
    draft_diff: str = ""
    timed_out_with_diff: bool = False


class ModelUnitToPlace(BaseModel):
    """A try placed on a free host; the orchestrator sends the work unit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_id: str
    task_key: str
    model: str
    backend_id: str
    try_ordinal: int
    host: str


class ModelVerdictRow(BaseModel):
    """One verdict to publish as its context-ROI row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    task_key: str
    model_arm: str = ""
    try_ordinal: int
    is_control: bool
    context_arm: EnumArmLabel = EnumArmLabel.OFF
    context_pack_hash: str = ""
    replicate: int = Field(default=0, ge=0)
    engine: EnumEvalEngine | None = None
    verdict: EnumCodeScoreVerdict
    source: EnumCodeScoreSource | None = None
    band: str = ""
    loop_status: str = ""
    duration_s: float = 0.0
    timed_out_with_diff: bool = False
    #: The revision the endpoint reported for this try (empty: none, or a control).
    model_revision: str = ""
    #: The typed cause the driver named for an unscorable try (revision_unobserved, registration_mismatch).
    reason: EnumEvalUnscorableReason | None = None
    #: The diff this try produced and each check's whole output: what the trace keeps.
    draft_diff: str = ""
    checks: tuple[ModelEvalCheckTrace, ...] = ()
    #: Infrastructure retries spent before this attempt (0: the first attempt of its ordinal).
    attempt: int = 0
    #: This attempt was infrastructure-unscorable and is scored or generated again: it gets a trace, no result row.
    superseded: bool = False


class ModelCodeEvalReduceOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    row: ModelCodeEvalRunRow | None
    #: The transition taken, or the reason the message was dropped (the row is then unchanged).
    transition: str
    dropped: bool = False
    score_requests: tuple[ModelScoreToSend, ...] = ()
    unit_requests: tuple[ModelUnitToPlace, ...] = ()
    verdict_rows: tuple[ModelVerdictRow, ...] = ()
    closed: ModelCodeEvalRunClosed | None = None
    #: True when the row differs from the stored one (so a write is needed).
    row_changed: bool = False


__all__ = [
    "ModelCodeEvalMessage",
    "ModelCodeEvalReduceInput",
    "ModelCodeEvalReduceOutput",
    "ModelNudgeMessage",
    "ModelResolvedTask",
    "ModelRunRequestedMessage",
    "ModelScoreAnsweredMessage",
    "ModelScoreToSend",
    "ModelUnitAnsweredMessage",
    "ModelUnitFailedMessage",
    "ModelUnitToPlace",
    "ModelVerdictRow",
]
