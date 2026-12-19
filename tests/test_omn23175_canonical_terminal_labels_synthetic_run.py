# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23175: the canonical terminal labels a synthetic run itself, so R8 does not wait on the second terminal.

Recorded on the dev lane, 2026-12-16: the synthetic run 142425f0 had its canonical
delegation-completed terminal at 09:33:01Z and its delegate-skill terminal at 09:33:04Z. The
delegate-skill terminal was written to delegation_events at 09:40:06Z, 422 s after it was emitted,
with the consumer about 57 records behind on the single partition of
``onex.evt.omnimarket.delegate-skill-completed.v1``. The canonical terminal carries the same
typed provenance (traffic class synthetic, source surface readiness_probe) but its writer path
never stamped ``data_source``, so the row was born ``real``, read organic on the Runs list and was
counted in the tenant totals for those 422 s, past the 240 s wait of scenario R8.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import PROJECTION_TENANT_SLUG
from tests.unit.projection.test_delegation_data_source_experiment_omn19448 import (
    recording_runner,
)

RECORDED_LAG_SECONDS = 422
R8_WAIT_SECONDS = 240

SYNTHETIC = {
    "source": "claude-code",
    "traffic_class": "synthetic",
    "source_surface": "readiness_probe",
}
ORGANIC = {"source": "claude-code", "traffic_class": "organic"}


def canonical_completed(provenance: dict[str, str] | None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "_event_type": "onex.evt.omnibase-infra.delegation-completed.v1",
        "correlation_id": str(uuid4()),
        "tenant_id": PROJECTION_TENANT_SLUG,
        "task_type": "summarization",
        "model_used": "served-model-y",
        "quality_passed": True,
        "operational_outcome": "completed",
        "content_verdict": "usable",
        "cumulative_attempt_cost": 0.0,
        "final_attempt_cost": 0.0,
        "prompt_tokens": 319,
        "completion_tokens": 154,
        "cost_tier_name": "local_qwen",
        "timestamp": "2099-01-01T00:00:00+00:00",
        "_envelope": {"metadata": {"tags": {"data_source": "real"}}},
    }
    if provenance is not None:
        payload["provenance"] = provenance
    return payload


def test_recorded_lag_is_past_the_r8_wait() -> None:
    assert RECORDED_LAG_SECONDS > R8_WAIT_SECONDS


@pytest.mark.asyncio
async def test_canonical_terminal_with_synthetic_provenance_writes_experiment() -> None:
    runner, rows = recording_runner()
    payload = canonical_completed(SYNTHETIC)
    cid = payload["correlation_id"]
    assert await runner.project_event(
        runner._topic_delegation_completed,
        payload,
        MessageMeta(partition=0, offset=0, fallback_id=cid),
    )
    assert len(rows) == 1
    assert rows[0]["data_source"] == "experiment"


@pytest.mark.asyncio
@pytest.mark.parametrize("provenance", [None, ORGANIC], ids=["none", "organic"])
async def test_canonical_terminal_without_synthetic_provenance_writes_no_label(
    provenance: dict[str, str] | None,
) -> None:
    runner, rows = recording_runner()
    payload = canonical_completed(provenance)
    cid = payload["correlation_id"]
    assert await runner.project_event(
        runner._topic_delegation_completed,
        payload,
        MessageMeta(partition=0, offset=0, fallback_id=cid),
    )
    assert len(rows) == 1
    assert "data_source" not in rows[0]
