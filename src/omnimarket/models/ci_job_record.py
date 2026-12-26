# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One finished CI job, as collected from a runner's worker log (OMN-28197).

Shared: the collector writes it, and any node that judges or sizes limits reads it.
"""

from __future__ import annotations

from importlib.resources import files

import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

#: A job cancelled this close before its limit still counts as cut at it: the server's clock starts the job
#: slightly before the worker writes its first line.
LIMIT_TOLERANCE_SECONDS: int = yaml.safe_load(
    (files("omnimarket.models") / "contract.yaml").read_text(encoding="utf-8")
)["ci_job_record"]["limit_tolerance_seconds"]


class ModelCiJobRecord(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    repository: str = Field(min_length=1)
    #: The job's key in its workflow file.
    job: str = Field(min_length=1)
    start: AwareDatetime
    end: AwareDatetime
    #: ``success``, ``failure``, ``cancelled`` or ``skipped``.
    conclusion: str = Field(min_length=1)
    #: None when the workflow's limit could not be read.
    declared_limit_minutes: int | None = Field(default=None, ge=1)
    #: ``workflow_at_sha``, ``workflow_at_default`` or ``unknown``.
    limit_source: str = "unknown"
    #: When the runner received the cancellation, if it did.
    cancelled_at: AwareDatetime | None = None
    run_id: str = Field(min_length=1)
    run_attempt: str = "1"
    #: The job's id on the run (the check run id).
    job_id: str = Field(min_length=1)
    display_name: str = ""

    @property
    def ended_at_declared_limit(self) -> bool:
        if self.conclusion != "cancelled" or self.declared_limit_minutes is None:
            return False
        ran = ((self.cancelled_at or self.end) - self.start).total_seconds()
        return ran >= self.declared_limit_minutes * 60 - LIMIT_TOLERANCE_SECONDS
