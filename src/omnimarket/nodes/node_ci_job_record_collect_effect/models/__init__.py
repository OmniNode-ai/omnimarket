# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input and output of one collection tick."""

from __future__ import annotations

from importlib.resources import files
from typing import Literal

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_DEFAULTS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_ci_job_record_collect_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["settings"]["defaults"]


class ModelCiRunnerPool(BaseModel):
    """One declared runner pool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = Field(min_length=1)
    pool: str = Field(min_length=1)
    #: Full match of the pool's container names.
    container_pattern: str = Field(min_length=1)
    #: How many of its containers the host runs; fewer is reported missing.
    expected_containers: int = Field(default=0, ge=0)


class ModelCiRunnerPoolCoverage(BaseModel):
    """What one tick read of one declared pool."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str
    pool: str
    status: Literal["read", "missing", "unread"]
    containers_found: int
    expected_containers: int
    #: Why the pool is not ``read``; empty when it is.
    reason: str = ""


class ModelCiJobCollectRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    #: Read and judge, but write nothing and send nothing.
    probe: bool = False
    #: A job cut longer ago than this is stored and not alarmed, so a first tick does not post history.
    alarm_max_age_hours: int = Field(default=_DEFAULTS["alarm_max_age_hours"], ge=1)
    #: The bound on each docker or git read.
    read_timeout_seconds: float = Field(default=_DEFAULTS["read_timeout_seconds"], gt=0)
    #: The declared runner pools; when empty, the runtime's ONEX_CI_RUNNER_POOLS setting declares them.
    runner_pools: tuple[ModelCiRunnerPool, ...] = ()
    #: This host's name among the pools'; when absent, the hosts whose pools have a container here.
    host: str | None = None


class ModelDeclaredLimit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    minutes: int | None
    source: str


class ModelCiJobLimitFinding(BaseModel):
    """A job whose declared limit is below the one its collected records compute."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    job: str
    declared_limit_minutes: int
    computed_limit_minutes: int
    #: Successful and cut runs the computed limit comes from.
    sampled_runs: int
    #: Of those, the runs cut at their limit.
    censored_runs: int


class ModelCiJobLimitConflict(BaseModel):
    """A job whose newest records end together and declare different limits, so none of them sizes it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str
    job: str
    end: AwareDatetime
    declared_limit_minutes: tuple[int, ...]


class ModelCiJobCollectResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    ran_at: AwareDatetime
    #: Finished jobs parsed by this tick.
    read: int
    stored: int
    unfinished: int
    #: Logs this tick could not read or parse; each is tried again.
    unreadable: tuple[str, ...]
    unknown_limit: int
    limit_hits: int
    alarms_raised: int
    alarms_failed: int
    #: Unseen logs this tick did not reach within its read budget; a later tick reads them.
    deferred: int = 0
    #: Recent limit hits this tick did not deliver within its alarm budget; a later tick delivers them.
    alarms_deferred: int = 0
    #: Over every stored record and this tick's reads, by repository then job.
    declared_below_computed: tuple[ModelCiJobLimitFinding, ...] = ()
    #: Records refused because a record of their identity holds other content; the stored one is kept.
    conflicts: tuple[str, ...] = ()
    #: Jobs that size nothing because their newest records disagree on the declared limit.
    limit_conflicts: tuple[ModelCiJobLimitConflict, ...] = ()
    #: Refused finished logs, counted by reason.
    refused_by_reason: dict[str, int] = Field(default_factory=dict)
    #: One entry per declared host and pool.
    pool_coverage: tuple[ModelCiRunnerPoolCoverage, ...] = ()
    #: True only when every declared pool was read.
    coverage_complete: bool = False
    #: The host's containers could not be listed, so no log was read.
    listing_failed: bool = False


__all__ = [
    "ModelCiJobCollectRequest",
    "ModelCiJobCollectResult",
    "ModelCiJobLimitConflict",
    "ModelCiJobLimitFinding",
    "ModelCiRunnerPool",
    "ModelCiRunnerPoolCoverage",
    "ModelDeclaredLimit",
]
