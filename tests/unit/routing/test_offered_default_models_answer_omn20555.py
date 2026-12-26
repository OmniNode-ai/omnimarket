# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every default offered for a customer's OpenRouter key answered when asked (OMN-20555).

The readings are recorded in ``fixtures/receipts/offered_default_readings_*.json``
and the newest file replaces the older ones. A default needs a recorded reading,
every reading of it in that file answered, and a model its provider lists with a
negative status is neither offered first nor alone.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)

pytestmark = pytest.mark.unit

RECEIPTS = Path(__file__).parents[2] / "fixtures" / "receipts"


def _newest_capture() -> dict[str, Any]:
    captures = sorted(RECEIPTS.glob("offered_default_readings_*.json"))
    assert captures, "no recorded readings of the offered default models"
    payload: dict[str, Any] = json.loads(captures[-1].read_text(encoding="utf-8"))
    return payload


def _violations(defaults: tuple[str, ...], capture: dict[str, Any]) -> dict[str, str]:
    """Offered model id to the reason it may not be offered as it is."""
    bad: dict[str, str] = {}
    for position, model in enumerate(defaults):
        outcomes = [r["outcome"] for r in capture["readings"] if r["model"] == model]
        down = any(
            row["status"] < 0
            for row in capture["provider_status"]
            if row["model"] == model
        )
        if not outcomes:
            bad[model] = "no recorded reading"
        elif set(outcomes) != {"answered"}:
            bad[model] = f"answered {outcomes.count('answered')} of {len(outcomes)}"
        elif down and len(defaults) == 1:
            bad[model] = "provider reports it down and it is offered alone"
        elif down and position == 0:
            bad[model] = "provider reports it down and it is offered first"
    return bad


def _capture(
    outcomes: dict[str, list[str]], status: dict[str, int] | None = None
) -> dict[str, Any]:
    return {
        "readings": [
            {"model": model, "outcome": outcome}
            for model, seen in outcomes.items()
            for outcome in seen
        ],
        "provider_status": [
            {"model": model, "status": value} for model, value in (status or {}).items()
        ],
    }


def test_every_offered_openrouter_default_has_a_recorded_answer() -> None:
    row = resolve_byok_provider_backend("openrouter")
    assert row is not None
    assert row.default_models
    assert _violations(row.default_models, _newest_capture()) == {}


def test_a_default_with_no_recorded_reading_is_flagged() -> None:
    assert _violations(("v/never-asked",), _capture({})) == {
        "v/never-asked": "no recorded reading"
    }


@pytest.mark.parametrize(
    "outcomes",
    [["refused"], ["answered", "refused"], ["no_correct_answer"]],
)
def test_a_default_that_did_not_always_answer_is_flagged(
    outcomes: list[str],
) -> None:
    assert "v/flaky" in _violations(("v/flaky",), _capture({"v/flaky": outcomes}))


def test_a_down_model_is_flagged_first_or_alone_and_allowed_second() -> None:
    capture = _capture(
        {"v/down": ["answered"], "v/up": ["answered"]}, {"v/down": -5, "v/up": 0}
    )
    assert list(_violations(("v/down", "v/up"), capture)) == ["v/down"]
    assert list(_violations(("v/down",), capture)) == ["v/down"]
    assert _violations(("v/up", "v/down"), capture) == {}
