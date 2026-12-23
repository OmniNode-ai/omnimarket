# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An aggregate job that is red only because a sibling was cancelled is load, not a wrong change."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_classify_landing_red import (
    HandlerClassifyLandingRed,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.models.model_landing_red_facts import (
    ModelLandingRedFacts,
)

pytestmark = pytest.mark.unit

_RECORDED: dict[str, Any] = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "fixtures"
        / "landing_red_rules"
        / "recorded_2738.json"
    ).read_text()
)


def _row(name: str, conclusion: str) -> tuple[str, str, str, str]:
    return (name, "completed", conclusion, "")


def _class(
    red: tuple[str, ...],
    runs: tuple[tuple[str, ...], ...],
    *,
    companion_merged: bool = False,
    cancelled: tuple[str, ...] = (),
) -> str:
    facts = ModelLandingRedFacts(
        red=red,
        runs=runs,
        companion_merged=companion_merged,
        cancelled=cancelled,
    )
    return HandlerClassifyLandingRed().handle(facts).red_class.value


@pytest.mark.parametrize("companion_merged", [False, True])
def test_recorded_2738_head_is_runner_saturation(companion_merged: bool) -> None:
    rows = tuple(tuple(r) for r in _RECORDED["runs"])
    assert (
        _class(tuple(_RECORDED["red"]), rows, companion_merged=companion_merged)
        == "runner_saturation"
    )


@pytest.mark.parametrize(
    "red",
    [("validate-plugin",), ("CI Summary",), ("validate-plugin", "CI Summary")],
)
def test_cancelled_sibling_with_no_failed_job_is_runner_saturation(
    red: tuple[str, ...],
) -> None:
    runs = (
        *(_row(name, "failure") for name in red),
        _row("serial", "cancelled"),
        _row("shard", "success"),
    )
    assert _class(red, runs) == "runner_saturation"


def test_cancelled_sibling_read_from_the_cancelled_copies() -> None:
    runs = (_row("validate-plugin", "failure"),)
    assert (
        _class(("validate-plugin",), runs, cancelled=("serial",)) == "runner_saturation"
    )


@pytest.mark.parametrize("failed", ["failure", "timed_out", "startup_failure"])
def test_cancelled_sibling_beside_one_failed_job_is_product(failed: str) -> None:
    runs = (
        _row("validate-plugin", "failure"),
        _row("serial", "cancelled"),
        _row("shard", failed),
    )
    assert _class(("validate-plugin",), runs) == "product"
    assert _class(("validate-plugin", "shard"), runs) == "product"


def test_cancelled_sibling_does_not_excuse_a_red_that_is_no_aggregate() -> None:
    runs = (_row("lint", "failure"), _row("serial", "cancelled"))
    assert _class(("lint",), runs) == "product"


def test_aggregate_red_without_a_cancelled_sibling_is_product() -> None:
    runs = (_row("validate-plugin", "failure"), _row("serial", "success"))
    assert _class(("validate-plugin",), runs) == "product"
