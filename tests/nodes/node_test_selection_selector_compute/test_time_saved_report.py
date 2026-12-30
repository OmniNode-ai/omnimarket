# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""report_time_saved: narrowed against full pull request runs, read through the gateway twin.

Golden chain: a narrowed and a full run of sampled pull requests are grouped with their sample sizes and run
ids. Error chain: an unmerged pull request, one with no record and one the gateway cannot answer for are listed
as unread and are in no figure.
"""

from __future__ import annotations

import datetime
import importlib
from pathlib import Path

import pytest
import yaml

from omnimarket.models.model_github_gateway_io import ModelPrHead
from omnimarket.nodes.node_test_selection_selector_compute.handlers.handler_time_saved_report import (
    HandlerTimeSavedReport,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_stage_savings_report import (
    ModelStageSavingsReportRequest,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_test_selection_record import (
    EnumSelectionKind,
)
from omnimarket.nodes.node_test_selection_selector_compute.models.model_time_saved_report import (
    ModelSampledPull,
    ModelTimeSavedReport,
    ModelTimeSavedReportRequest,
)
from tests.nodes.node_test_selection_selector_compute.test_stage_savings_report import (
    NODE_DIR,
    REPO,
    _sha,
    _World,
)

pytestmark = pytest.mark.unit

END = datetime.datetime(2026, 11, 25, tzinfo=datetime.UTC)


def _report(world: _World, pulls: tuple[int, ...]) -> ModelTimeSavedReport:
    read = world.handler().handle(
        ModelStageSavingsReportRequest(repository=REPO, repo_root=".", pr_numbers=pulls)
    )
    return HandlerTimeSavedReport().handle(
        ModelTimeSavedReportRequest(
            repository=REPO,
            window_days=7,
            window_end=END,
            population_count=10,
            sample_every=2,
            pulls=tuple(
                ModelSampledPull(
                    pr_number=n, merged_at=END - datetime.timedelta(days=1)
                )
                for n in pulls
            ),
            rows=read.rows,
        )
    )


def test_narrowed_and_full_runs_are_grouped_with_sample_sizes_and_run_ids() -> None:
    world = _World()
    world.merged(101, 9101, seconds=100.0)
    world.merged(102, 9102, seconds=300.0)
    world.merged(103, 9103, kind=EnumSelectionKind.FULL_SUITE, seconds=1000.0)
    report = _report(world, (101, 102, 103))
    assert (report.narrowed.sample_size, report.narrowed.run_ids) == (2, (9101, 9102))
    assert report.narrowed.test_seconds_per_run == 200.0
    assert (report.full.sample_size, report.full.run_ids) == (1, (9103,))
    assert report.full.test_seconds_total == 1000.0
    assert report.narrowed_share == pytest.approx(2 / 3, abs=1e-6)
    assert report.sample_size == 3
    assert report.window_start == END - datetime.timedelta(days=7)


def test_unreadable_pull_requests_are_listed_and_counted_in_no_figure() -> None:
    world = _World()
    world.merged(101, 9101, seconds=100.0)
    world.pr(102)  # merged, no run
    world.gateway.add_pr(
        ModelPrHead(number=103, state="OPEN", head_oid=_sha(103), base_ref="dev")
    )
    report = _report(world, (101, 102, 103, 104))
    assert [(row.pr_number, row.reason) for row in report.unread] == [
        (102, "no_run"),
        (103, "not_merged"),
        (104, "gateway_unreadable"),
    ]
    assert (report.narrowed.sample_size, report.full.sample_size) == (1, 0)
    assert report.full.test_seconds_per_run is None
    assert report.narrowed_share == 1.0


def test_the_contract_routes_the_operation_to_the_handler_and_its_models() -> None:
    contract = yaml.safe_load((Path(NODE_DIR) / "contract.yaml").read_text())
    [entry] = [
        entry
        for entry in contract["handler_routing"]["handlers"]
        if entry["operation"] == "report_time_saved"
    ]
    for key in ("input_model", "output_model"):
        module, _, name = entry[key].rpartition(".")
        assert hasattr(importlib.import_module(module), name)
    module = importlib.import_module(entry["handler"]["module"])
    assert getattr(module, entry["handler"]["name"]) is HandlerTimeSavedReport
