# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed request and result of the morning tick's verdict on one fire (OMN-20689).

The tick wrapper no longer decides ``completed`` from a child's exit code alone. Each
workflow names its verdict reader in the reader table; the request carries the table row
and the evidence that reader needs, already read from disk by the caller, and the result is
the phase, exit and notice the wrapper receipts.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

ReaderKind = Literal[
    "workflow-result-file",
    "node-json-receipt",
    "status-line",
    "tick-result-json",
    "adoption-log",
    "exit-code",
]
FileState = Literal["absent", "unreadable", "read"]


class ModelVerdictReader(BaseModel):
    """One row of the reader table: how a workflow's verdict is read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ReaderKind
    reason: str = ""
    node_name: str = ""
    line_prefix: str = ""
    ok_statuses: tuple[str, ...] = ()
    degraded_statuses: tuple[str, ...] = ()


class ModelVerdictPolicy(BaseModel):
    """The reader table plus the exit codes and markers the verdict uses."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    readers: dict[str, ModelVerdictReader]
    degraded_exit: int = 70
    invalid_exit: int = 65
    refused_exit: int = 78
    truncated_marker: str = "WORKFLOW_RESULT_TRUNCATED"
    log_failure_prefixes: tuple[str, ...] = ()


class ModelTickEvidence(BaseModel):
    """What the caller read from disk for the declared reader (the handler reads no file)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    result_file_state: FileState = "absent"
    result_file_failed_header: bool = False
    truncated_marker_seen: bool = False
    receipt: dict[str, object] | None = None
    run_date: str = ""
    status_line: str | None = None
    tick_result_state: FileState = "absent"
    tick_result_phase: str = ""
    tick_result_class: str = ""
    adoption_lines: tuple[str, ...] = ()
    log_failure_line: str = ""


class ModelTickVerdictRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow: str
    phase: str
    exit: int
    selftest: bool = False
    policy: ModelVerdictPolicy
    evidence: ModelTickEvidence = Field(default_factory=ModelTickEvidence)


class ModelTickVerdictResult(BaseModel):
    """The verdict: the wrapper records phase and exit and writes the notice line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phase: str
    exit: int
    reader: str
    degraded_class: str = ""
    result_channel: str = "n/a"
    result_truncated: bool = False
    notice_line: str = ""
    refused: bool = False


class ModelTickVerdictRunRequest(BaseModel):
    """One fire as the tick driver names it: the facts and where its evidence sits on disk."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    workflow: str
    phase: str = "completed"
    exit: int = 0
    selftest: bool = False
    run_log: str
    run_date: str = ""
    fire_id: str = ""
    result_file: str | None = None
    tick_result_file: str | None = None
