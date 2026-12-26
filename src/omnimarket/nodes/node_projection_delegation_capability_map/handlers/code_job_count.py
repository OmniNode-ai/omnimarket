# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One ended code job as a row, and the count of its model and size band (OMN-28279).

The row is keyed by the job's correlation id, so a second reading of the same
event inserts nothing and no count moves. The band of a job is the token band of
the ``code_generation`` task class over its expected answer tokens; a job that
declared no size is ``unknown``.
"""

from __future__ import annotations

from omnimarket.inference.task_class_authority import load_task_class_authority
from omnimarket.models.delegation.model_size_band import EnumSizeBand
from omnimarket.models.model_code_job_event import ModelCodeJobEnded

UNKNOWN = "unknown"

INSERT_CODE_JOB = """
    INSERT INTO public.delegation_capability_code_jobs (
        tenant_id, correlation_id, model_key, backend_id, size_band, outcome,
        status, size_of_work, limit_used, number_of_parts, observed_at
    )
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11)
    ON CONFLICT (tenant_id, correlation_id) DO NOTHING
    RETURNING correlation_id
"""

COUNT_CODE_JOBS = """
    SELECT count(*) FILTER (WHERE outcome = 'passed') AS passed,
           count(*) FILTER (WHERE outcome = 'failed') AS failed,
           count(*) FILTER (WHERE outcome = 'cut_off') AS cut_off
    FROM public.delegation_capability_code_jobs
    WHERE tenant_id = $1 AND model_key = $2 AND size_band = $3
"""


def code_job_size_band(size_of_work: int | None) -> str:
    """S, M or L by the contract's token edges, or ``unknown`` with no size."""
    if size_of_work is None:
        return UNKNOWN
    resolved = load_task_class_authority().size_band_thresholds_for("code_generation")
    if resolved is None:
        return UNKNOWN
    edges = resolved[0].tokens
    if size_of_work <= edges.s_max:
        return EnumSizeBand.S.value
    if size_of_work <= edges.m_max:
        return EnumSizeBand.M.value
    return EnumSizeBand.L.value


def served_model(event: ModelCodeJobEnded) -> str:
    """The model that answered, or ``unknown`` for a job no model answered."""
    return event.model_key or UNKNOWN
