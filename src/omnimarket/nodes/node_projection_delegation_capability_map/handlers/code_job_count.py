# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One ended code job as a row, and the count of its model and size band (OMN-28279).

The row is keyed by the job's correlation id, so a second reading of the same
event inserts nothing and no count moves. The band of a job is the token band of
the ``code_generation`` task class over its expected answer tokens; a job that
declared no size is ``unknown``.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from omnimarket.inference.task_class_authority import load_task_class_authority
from omnimarket.models.delegation.model_size_band import EnumSizeBand
from omnimarket.models.model_code_job_event import (
    EnumCodeJobEnd,
    EnumCodeJobFinalTests,
    ModelCodeJobEnded,
)
from omnimarket.models.model_delegated_code_edit import EnumCodeEditStatus

UNKNOWN = "unknown"

INSERT_CODE_JOB = """
    INSERT INTO public.delegation_capability_code_jobs (
        tenant_id, correlation_id, model_key, backend_id, size_band, outcome,
        status, size_of_work, limit_used, number_of_parts, observed_at,
        final_tests
    )
    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12)
    ON CONFLICT (tenant_id, correlation_id) DO NOTHING
    RETURNING correlation_id
"""

SELECT_CODE_JOB = """
    SELECT model_key, backend_id, size_band, outcome, status, size_of_work,
           limit_used, number_of_parts, observed_at, final_tests
    FROM public.delegation_capability_code_jobs
    WHERE tenant_id = $1 AND correlation_id = $2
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


def contradiction(event: ModelCodeJobEnded) -> str | None:
    """Why the event disagrees with itself, else None."""
    expected = {
        EnumCodeEditStatus.ACCEPTED: EnumCodeJobEnd.PASSED,
        EnumCodeEditStatus.CUT_OFF: EnumCodeJobEnd.CUT_OFF,
    }.get(event.status, EnumCodeJobEnd.FAILED)
    if event.end is not expected:
        return f"end {event.end.value} does not follow from status {event.status.value}"
    accepted = event.status is EnumCodeEditStatus.ACCEPTED
    if event.final_tests is not None and accepted != (
        event.final_tests is EnumCodeJobFinalTests.PASSED
    ):
        return (
            f"final_tests {event.final_tests.value} does not follow from "
            f"status {event.status.value}"
        )
    return None


def _as_instant(value: object) -> object:
    """A stored instant, whether the store returns it typed or as text."""
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def differs_from_stored(
    stored: Mapping[str, object], event: ModelCodeJobEnded
) -> list[str]:
    """The stored columns a second event of one job disagrees with.

    ``size_band`` is left out: it follows the thresholds of the day it was written.
    """
    given: dict[str, object] = {
        "model_key": served_model(event),
        "backend_id": event.backend_id,
        "outcome": event.end.value,
        "status": event.status.value,
        "size_of_work": event.size_of_work,
        "limit_used": None if event.limit_used == "unknown" else event.limit_used,
        "number_of_parts": event.number_of_parts,
        "final_tests": event.final_tests.value if event.final_tests else None,
    }
    differing = [name for name, value in given.items() if stored[name] != value]
    if _as_instant(stored["observed_at"]) != event.observed_at:
        differing.append("observed_at")
    return differing
