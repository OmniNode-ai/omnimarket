# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Settings, state and events of one code finding round (OMN-28236)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Severity = Literal["loses_data_or_answers", "will_break", "untidy"]
# What puts an entry on the list: a deterministic reading or a hand check. Two model
# readings alone are a lead, kept apart from the list.
Basis = Literal["hand", "reading", "models"]
SweepParser = Literal[
    "compliance", "bus_model_seam", "dependency_health", "duplication"
]


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelFindingRepo(_Frozen):
    """One repository the agent may read, and where its copy is refreshed from."""

    name: str = Field(pattern=r"^[A-Za-z0-9_.-]+$")
    visibility: Literal["public", "private"]
    source: str = Field(min_length=1, description="Path or anonymous URL to fetch.")
    source_refspec: str = Field(min_length=1)
    ref: str = Field(min_length=1, description="The ref the round reads.")
    review: bool = Field(description="False: searched for uses, never reviewed.")


class ModelSweepSpec(_Frozen):
    """One existing sweep, run as declared. ``{python}``, ``{code_root}`` and
    ``{repo_path}`` and ``{repo}`` are filled in per run."""

    id: str
    parser: SweepParser
    argv: tuple[str, ...] = Field(min_length=1)
    include_types: tuple[str, ...] = ()
    proves: bool = Field(
        default=False,
        description="A deterministic reading: its claims go on the list; a model only "
        "explains and ranks them.",
    )


class ModelLeadSpec(_Frozen):
    """Places a script cannot judge: lines handed to the agent to read."""

    id: str
    pattern: str
    pathspecs: tuple[str, ...] = Field(min_length=1)


class ModelFindingModel(_Frozen):
    model_id: str
    base_url: str
    locality: Literal["lab", "cloud"]
    timeout_seconds: float = Field(gt=0)


class ModelRoundLimits(_Frozen):
    max_runs_per_day: int = Field(ge=1)
    quiet_start_hour: int = Field(ge=0, le=23)
    quiet_end_hour: int = Field(ge=0, le=23)
    max_model_seconds: float = Field(gt=0)
    max_candidates: int = Field(ge=1)
    max_leads: int = Field(ge=0)
    max_consecutive_failures: int = Field(ge=1)
    max_model_errors: int = Field(ge=1)
    sweep_timeout_seconds: int = Field(ge=1)


class ModelRoundSettings(_Frozen):
    """The round's settings, from the file the command line names."""

    agent: str = Field(min_length=1)
    brief: str = Field(min_length=1, description="What this agent looks for.")
    code_root: str
    state_dir: str
    python: str
    repos: tuple[ModelFindingRepo, ...] = Field(min_length=1)
    sweeps: tuple[ModelSweepSpec, ...] = ()
    leads: tuple[ModelLeadSpec, ...] = ()
    judge: ModelFindingModel
    second_reader: ModelFindingModel
    limits: ModelRoundLimits
    bus_lane: str | None = Field(
        description="Lane the events are published on; null keeps them in the outbox."
    )
    bus_workspace_root: str | None = Field(
        default=None, description="Workspace holding the lane declaration."
    )
    alarm_lane: str | None = Field(
        default=None,
        description="Lane whose lab alarm delivery hears that the agent stopped itself; "
        "null keeps the alarm in the outbox.",
    )


class ModelCodeFindingRoundRequested(_Frozen):
    """Command: run one round now, within the declared limits."""

    correlation_id: str
    ignore_quiet_hours: bool = False
    repo: str | None = None


class ModelPlace(_Frozen):
    path: str
    line: int = Field(ge=1)


class ModelCandidate(_Frozen):
    """A sweep result or a lead: a claim nobody has read yet."""

    repo: str
    check_id: str
    symbol: str
    detail: str
    places: tuple[ModelPlace, ...]
    read_at: str = Field(
        default="", description="Commit a stored reading was taken at; empty if live."
    )
    proven: bool = False


class ModelEvidence(_Frozen):
    path: str
    line: int = Field(ge=1)
    quote: str


class ModelCodeFinding(_Frozen):
    """One entry of the list."""

    key: str
    repo: str
    commit: str
    check_id: str
    agent: str
    path: str
    line: int
    sentence: str
    breaks: str
    severity: Severity
    evidence: tuple[ModelEvidence, ...]
    second_reader: str
    covered_by_tickets: tuple[str, ...]
    covered_by_branches: tuple[str, ...]
    tracker_searched: bool
    status: Literal["open", "closed", "refuted"]
    first_seen: str
    closed_at_commit: str | None = None
    basis: Basis = "models"
    symbol: str = ""


class ModelFindingAnswer(_Frozen):
    """What one model sent back."""

    raw_output: str = ""
    latency_ms: int = 0
    error: str = ""


class ModelRoundState(BaseModel):
    """What one agent keeps between rounds."""

    model_config = ConfigDict(extra="forbid")

    day: str = ""
    runs_today: int = 0
    consecutive_failures: int = 0
    halted: bool = False
    next_repo: int = 0
    findings: dict[str, ModelCodeFinding] = Field(default_factory=dict)
    refused: dict[str, str] = Field(default_factory=dict)
    refused_total: int = 0
    dismissed: dict[str, str] = Field(default_factory=dict)
    halt_reason: str = ""
    alarm_raised: bool = False


class ModelCodeFindingRoundResult(_Frozen):
    """Terminal event of one round."""

    correlation_id: str
    agent: str
    status: Literal["completed", "skipped", "refused", "failed", "halted"]
    reason: str = ""
    repo: str = ""
    commit: str = ""
    candidates: int = 0
    judged: int = 0
    added: int = 0
    refused: int = 0
    dismissed: int = 0
    unread: int = 0
    closed: int = 0
    open_total: int = 0
    model_seconds: float = 0.0
    sweeps_failed: tuple[str, ...] = ()
    published: str = ""
    refused_total: int = 0
    leads_total: int = 0
