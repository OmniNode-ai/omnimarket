# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: the predicted terminal's JSON is projected, then a report command's JSON is answered."""

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayNotFoundError
from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowProjection,
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReport,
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


def test_a_node_with_no_settings_record_refuses(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(NodeOverlayNotFoundError):
        HandlerCiRedShadowReport().handle(
            ModelCiRedShadowReportRequest(report_date="2026-12-05", attempts=())
        )
