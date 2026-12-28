# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded day, loaded once per test into the real models."""

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes.node_ci_red_shadow_report_effect import shadow_store
from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowProjection,
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReportOverlay,
    ModelCiRedShadowReportRequest,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def day() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((FIXTURES / "recorded_day.json").read_text())
    return loaded


def bind_overlay(monkeypatch: pytest.MonkeyPatch, store_path: Path) -> None:
    """Answer the node's settings read with a document naming this test's store."""
    document = ModelCiRedShadowReportOverlay(
        projection_path=str(store_path),
        case_link_template="https://code.example.invalid/{repo}/pull/{pr}/commits/{head_sha}",
    )
    monkeypatch.setattr(
        shadow_store, "load_store_setting", lambda *_args, **_kw: document
    )


@pytest.fixture
def overlay(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bind_overlay(monkeypatch, tmp_path / "shadow.sqlite")


@pytest.fixture
def projection(overlay: None) -> HandlerCiRedShadowProjection:
    return HandlerCiRedShadowProjection()


@pytest.fixture
def records(day: dict[str, Any]) -> list[ModelCiRedShadowRecord]:
    return [ModelCiRedShadowRecord.model_validate(r) for r in day["records"]]


@pytest.fixture
def report_request(day: dict[str, Any]) -> ModelCiRedShadowReportRequest:
    return ModelCiRedShadowReportRequest.model_validate(
        {"report_date": day["report_date"], "attempts": day["attempts"]}
    )


@pytest.fixture
def reporter(
    projection: HandlerCiRedShadowProjection,
    records: list[ModelCiRedShadowRecord],
) -> HandlerCiRedShadowReport:
    for record in records:
        projection.handle(record)
    return HandlerCiRedShadowReport()
