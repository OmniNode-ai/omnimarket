# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: the predicted terminal's JSON is projected, then a report command's JSON is answered."""

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes.node_ci_red_shadow_report_effect import shadow_store
from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowProjection,
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReport,
    ModelCiRedShadowReportOverlay,
    ModelCiRedShadowReportRequest,
)


def test_terminals_then_report_command(
    projection: HandlerCiRedShadowProjection,
    records: list[ModelCiRedShadowRecord],
    day: dict[str, Any],
) -> None:
    for record in records:
        wire = record.model_dump_json()
        projection.handle(ModelCiRedShadowRecord.model_validate_json(wire))
    command = json.dumps(
        {"report_date": day["report_date"], "attempts": day["attempts"]}
    )
    report = HandlerCiRedShadowReport().handle(
        ModelCiRedShadowReportRequest.model_validate_json(command)
    )
    terminal = ModelCiRedShadowReport.model_validate_json(report.model_dump_json())
    assert (terminal.eligible, terminal.agreed, terminal.disagreed) == (6, 2, 1)


def test_a_node_with_no_settings_record_reads_its_contract_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = shadow_store.load_overlay()
    assert settings.projection_path.endswith("ci-red-shadow/projection.sqlite")
    assert (
        HandlerCiRedShadowReport()
        .handle(ModelCiRedShadowReportRequest(report_date="2026-12-05", attempts=()))
        .eligible
        == 0
    )
    assert (tmp_path / ".local/state/omni/ci-red-shadow/projection.sqlite").is_file()


def test_the_contract_declares_the_model_defaults() -> None:
    contract = yaml.safe_load(
        Path(shadow_store.__file__).with_name("contract.yaml").read_text()
    )
    assert (
        contract["overlay"]["defaults"] == ModelCiRedShadowReportOverlay().model_dump()
    )
