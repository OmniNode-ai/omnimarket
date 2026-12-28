# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The committed narrowed-against-full report, and the figures written next to the stage.

A figure that differs from the sum or mean of the listed runs is refused, a missing sample size is refused, the
stage receipt holds the report's figures, and a receipt without them is refused by the stage gate.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.nodes.node_test_selection_selector_compute.handlers.handler_stage_receipt_validation import (
    HandlerStageReceiptValidation,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_stage_receipt import (
    EnumStageReceiptViolation,
    ModelStageReceipt,
    ModelStageReceiptValidationRequest,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_time_saved_report import (
    ModelTimeSavedReport,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
REPORT_PATH = "config/test_selection_time_saved_report.json"
STAGE_RECEIPT = REPO_ROOT / "config" / "test_selection_stage_receipts" / "stage_1.yaml"


def _raw() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((REPO_ROOT / REPORT_PATH).read_text())
    return loaded


def _receipt_raw() -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load(STAGE_RECEIPT.read_text())
    return loaded


def test_the_committed_report_figures_equal_the_listed_runs() -> None:
    report = ModelTimeSavedReport.model_validate(_raw())
    assert report.window_days == 7
    for group in (report.narrowed, report.full):
        held = [run for run in report.runs if run.run_id in group.run_ids]
        assert group.sample_size == len(held) == len(group.run_ids)
        assert group.test_seconds_total == pytest.approx(
            sum(run.test_seconds for run in held)
        )
        assert group.ci_minutes_total == pytest.approx(
            sum(run.ci_minutes for run in held)
        )
    assert report.narrowed_share == pytest.approx(
        report.narrowed.sample_size / len(report.runs), abs=1e-6
    )


@pytest.mark.parametrize("group", ["narrowed", "full"])
@pytest.mark.parametrize(
    "figure",
    [
        "test_seconds_total",
        "test_seconds_per_run",
        "ci_minutes_total",
        "ci_minutes_per_pr",
        "sample_size",
    ],
)
def test_a_group_figure_that_differs_from_its_runs_fails(
    group: str, figure: str
) -> None:
    raw = _raw()
    raw[group][figure] += 1
    with pytest.raises(ValidationError, match="differ"):
        ModelTimeSavedReport.model_validate(raw)


def test_a_share_that_differs_from_the_runs_fails() -> None:
    raw = _raw()
    raw["narrowed_share"] += 0.001
    with pytest.raises(ValidationError, match="narrowed_share"):
        ModelTimeSavedReport.model_validate(raw)


def test_a_run_dropped_from_the_list_fails() -> None:
    raw = _raw()
    raw["runs"].pop()
    with pytest.raises(ValidationError):
        ModelTimeSavedReport.model_validate(raw)


@pytest.mark.parametrize(
    "path",
    [
        ("sample_size",),
        ("narrowed_share_sample_size",),
        ("narrowed", "sample_size"),
        ("full", "sample_size"),
    ],
)
def test_a_missing_sample_size_fails(path: tuple[str, ...]) -> None:
    raw = _raw()
    target = raw
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    with pytest.raises(ValidationError, match="required"):
        ModelTimeSavedReport.model_validate(raw)


def test_the_stage_receipt_holds_the_figures_of_the_report() -> None:
    report = ModelTimeSavedReport.model_validate(_raw())
    held = ModelStageReceipt.model_validate(_receipt_raw()).pull_request_runs
    assert held is not None
    assert held.model_dump() == {
        "report_path": REPORT_PATH,
        "narrowed_share": report.narrowed_share,
        "runs_sample_size": report.narrowed_share_sample_size,
        "narrowed_sample_size": report.narrowed.sample_size,
        "full_sample_size": report.full.sample_size,
        "narrowed_test_seconds_per_run": report.narrowed.test_seconds_per_run,
        "full_test_seconds_per_run": report.full.test_seconds_per_run,
        "narrowed_ci_minutes_per_pr": report.narrowed.ci_minutes_per_pr,
        "full_ci_minutes_per_pr": report.full.ci_minutes_per_pr,
    }


def test_a_stage_receipt_without_the_figures_is_refused() -> None:
    raw = _receipt_raw()
    del raw["pull_request_runs"]
    result = HandlerStageReceiptValidation().handle(
        ModelStageReceiptValidationRequest(
            current_stage=1,
            base_stage=0,
            receipts=(
                ModelStageReceipt(stage=0),
                ModelStageReceipt.model_validate(raw),
            ),
        )
    )
    assert [(v.code, "pull_request_runs" in v.detail) for v in result.violations] == [
        (EnumStageReceiptViolation.TARGETS_ABSENT, True)
    ]
