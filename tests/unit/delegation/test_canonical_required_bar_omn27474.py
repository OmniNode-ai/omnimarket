# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-27474 r6 AC27 (G3): a cloud run's required quality bar reaches its delegation_events row.

Measured on dev.dash.omninode.ai 2026-12-18 ~15:45Z: all 23 cloud runs served `required_bar` empty, while every
local run carried it. The cloud run's terminal is the canonical ``ModelDelegationResult`` (omnibase_core), whose bar
field is ``required_quality_bar``; the projection's ``_canonical_result_to_task_delegated_payload`` read only
``required_bar``, a name the canonical DTO does not have, so the bar was dropped on every canonical terminal.

Failure modes, each with a test below:
  B1  a canonical terminal carrying required_quality_bar projects required_bar None
  B2  the canonical DTO renames or drops the field, and the converter silently reads nothing again
  B3  a payload that already names required_bar (a compat producer) loses it, or it is overridden
  B4  a terminal with no bar invents one
"""

from __future__ import annotations

import pytest
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)

from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    _canonical_result_to_task_delegated_payload,
)

_CID = "0adbc01e-0000-4000-8000-000000000001"


def _canonical_terminal(**extra: object) -> dict[str, object]:
    """A completed cloud terminal as the projection receives it (ModelDelegationResult.model_dump(mode="json"))."""
    payload: dict[str, object] = {
        "correlation_id": _CID,
        "task_type": "reasoning",
        "model_used": "example-vendor/model-alpha:free",
        "endpoint_url": "https://openrouter.ai/api/v1",
        "content": "answer",
        "quality_passed": True,
        "quality_score": 0.9,
        "latency_ms": 5006,
        "prompt_tokens": 120,
        "completion_tokens": 439,
        "total_tokens": 559,
        "fallback_to_claude": False,
        "failure_reason": "",
    }
    payload.update(extra)
    return payload


@pytest.mark.unit
def test_b2_the_canonical_dto_names_the_bar_required_quality_bar() -> None:
    fields = ModelDelegationResult.model_fields
    assert "required_quality_bar" in fields
    assert "required_bar" not in fields


@pytest.mark.unit
def test_b1_a_canonical_terminal_bar_reaches_the_row() -> None:
    converted = _canonical_result_to_task_delegated_payload(
        _canonical_terminal(required_quality_bar=0.7)
    )
    assert converted["required_bar"] == 0.7


@pytest.mark.unit
def test_b3_an_explicit_required_bar_is_kept() -> None:
    assert (
        _canonical_result_to_task_delegated_payload(
            _canonical_terminal(required_bar=0.6)
        )["required_bar"]
        == 0.6
    )
    both = _canonical_terminal(required_bar=0.6, required_quality_bar=0.7)
    assert _canonical_result_to_task_delegated_payload(both)["required_bar"] == 0.6


@pytest.mark.unit
def test_b4_no_bar_stays_none() -> None:
    assert (
        _canonical_result_to_task_delegated_payload(_canonical_terminal())[
            "required_bar"
        ]
        is None
    )
    zero = _canonical_result_to_task_delegated_payload(
        _canonical_terminal(required_quality_bar=0.0)
    )
    assert zero["required_bar"] == 0.0
