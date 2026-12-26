# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input and output of one collection tick."""

from __future__ import annotations

from importlib.resources import files

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

_DEFAULTS = yaml.safe_load(
    (
        files("omnimarket.nodes.node_ci_job_record_collect_effect") / "contract.yaml"
    ).read_text(encoding="utf-8")
)["settings"]["defaults"]


class ModelCiJobCollectRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    #: Read and judge, but write nothing and send nothing.
    probe: bool = False
    #: A job cut longer ago than this is stored and not alarmed, so a first tick does not post history.
    alarm_max_age_hours: int = Field(default=_DEFAULTS["alarm_max_age_hours"], ge=1)
    #: The bound on each docker or git read.
    read_timeout_seconds: float = Field(default=_DEFAULTS["read_timeout_seconds"], gt=0)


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


__all__ = [
    "ModelCiJobCollectRequest",
    "ModelCiJobCollectResult",
    "ModelCiJobLimitFinding",
    "ModelDeclaredLimit",
]
