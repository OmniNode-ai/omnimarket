# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Rows observed, the answers frozen over them, and the counts after the join (OMN-28584).

An input row holds no class, no original stop and no truth: those join the frozen answers only.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.model_rsd_recorded_contract import ModelRsdRecordedContract
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    ModelStartPapers,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")


class EnumCheck(StrEnum):
    DISPATCH = "dispatch"
    CONTROL = "control"
    RENDER = "render"
    LOCAL_SCOPE = "local_scope"
    LOCAL_EVIDENCE = "local_evidence"
    BASE_CONTROL = "base_control"


class EnumPhase(StrEnum):
    DISPATCH = "dispatch"
    FIRST_RENDER = "first_render"
    CORRECTION = "correction"
    AFTER_EDIT = "after_edit"


class EnumSignal(StrEnum):
    """What a check's codes amount to, before any truth is joined."""

    FLAG_STOP = "flag_stop"
    FLAG_WARN = "flag_warn"
    CLEAR = "clear"
    EXEMPT = "exempt"
    NOT_JUDGED = "not_judged"
    NOT_SCORABLE = "not_scorable"


class EnumColumn(StrEnum):
    CAUGHT = "caught"
    MISSED = "missed"
    WOULD_STOP_GOOD = "would_stop_good"
    WARNED_GOOD = "warned_good"
    RIGHTLY_CLEAR = "rightly_clear"
    EXEMPT = "exempt"
    NOT_JUDGED = "not_judged"
    NOT_SCORABLE = "not_scorable"
    TRUTH_UNKNOWN = "truth_unknown"


class EnumTruth(StrEnum):
    FAULT = "fault"
    CLEAN = "clean"
    UNKNOWN = "unknown"


class ModelNarrowerApproval(BaseModel):
    model_config = _FROZEN

    reason: str
    superseding_revision: str


class ModelDispatchRecord(BaseModel):
    """Four separate facts read at the dispatch; an unread one is null and is never filled in."""

    model_config = _FROZEN

    ticket_revision: str | None = None
    submitted_labels: tuple[str, ...] | None = None
    effective_labels: tuple[str, ...] | None = None
    continued_head: str | None = None
    narrower_approval: ModelNarrowerApproval | None = None


class ModelControlExecution(BaseModel):
    """How many tests of one control's command ran and failed at the base."""

    model_config = _FROZEN

    label: str
    command: str
    tests_executed: int | None = Field(default=None, ge=0)
    tests_failed: int | None = Field(default=None, ge=0)
    preservation: bool = False


class ModelRenderRecord(BaseModel):
    model_config = _FROZEN

    ticket_id: str
    deliverable: str
    digest: str
    text: str
    declared_complete: bool = False
    after_edit: bool = False


class ModelObservedRow(BaseModel):
    model_config = _FROZEN

    row_id: str = Field(min_length=1)
    papers: ModelStartPapers | None = None
    dispatch: ModelDispatchRecord | None = None
    executions: tuple[ModelControlExecution, ...] = ()
    renders: tuple[ModelRenderRecord, ...] = ()
    recorded: ModelRsdRecordedContract | None = None
    recorded_phase: EnumPhase = EnumPhase.DISPATCH


class ModelManifestEntry(BaseModel):
    model_config = _FROZEN

    row_id: str = Field(min_length=1)
    input_digest: str


class ModelObserveRequest(BaseModel):
    """The manifest was frozen outside; rows are raw so their digest is over what was given."""

    model_config = _FROZEN

    manifest: tuple[ModelManifestEntry, ...]
    rows: tuple[dict[str, Any], ...]


class ModelAnswer(BaseModel):
    model_config = _FROZEN

    row_id: str
    input_digest: str
    check: EnumCheck
    phase: EnumPhase
    signal: EnumSignal
    codes: tuple[str, ...]
    facts: dict[str, str] = Field(default_factory=dict)


class ModelAnswers(BaseModel):
    model_config = _FROZEN

    answers: tuple[ModelAnswer, ...]
    answers_sha256: str


class ModelTruthEntry(BaseModel):
    """With no phase the entry is about the start: it never speaks for a later phase."""

    model_config = _FROZEN

    check: EnumCheck
    value: EnumTruth
    phase: EnumPhase | None = None


class ModelJoinedRow(BaseModel):
    model_config = _FROZEN

    row_id: str = Field(min_length=1)
    job_class: str = Field(min_length=1)
    original_stop: str | None = None
    truth: tuple[ModelTruthEntry, ...] = ()


class ModelScoreRequest(BaseModel):
    model_config = _FROZEN

    manifest: tuple[ModelManifestEntry, ...]
    answers: ModelAnswers
    joined: tuple[ModelJoinedRow, ...]


class ModelScoredRow(BaseModel):
    model_config = _FROZEN

    row_id: str
    job_class: str
    check: EnumCheck
    phase: EnumPhase
    column: EnumColumn
    codes: tuple[str, ...]
    original_stop: str | None


class ModelGroupCount(BaseModel):
    """One check, class and phase. ``eligible`` is what the columns are counted out of."""

    model_config = _FROZEN

    check: EnumCheck
    job_class: str
    phase: EnumPhase
    eligible: int
    distinct_inputs: int
    columns: dict[EnumColumn, int]
    stopped_by: dict[str, int]


class ModelCodeCount(BaseModel):
    model_config = _FROZEN

    check: EnumCheck
    job_class: str
    phase: EnumPhase
    code: str
    rows: int
    distinct_inputs: int


class ModelScore(BaseModel):
    model_config = _FROZEN

    rows_total: int
    distinct_inputs_total: int
    groups: tuple[ModelGroupCount, ...]
    codes: tuple[ModelCodeCount, ...]
    rows: tuple[ModelScoredRow, ...]
    real_stops: Literal[0] = 0
