# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5: one row per record key on redelivery, and a topic replay rebuilds identical rows."""

from datetime import timedelta
from pathlib import Path

import pytest
from omnibase_infra.runtime.event_bus_subcontract_wiring import (
    load_published_events_map,
)

from omnimarket.models.ci_red_shadow import ModelCiRedShadowRecord
from omnimarket.nodes import node_ci_red_shadow_report_effect as node
from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers import (
    HandlerCiRedShadowProjection,
    HandlerCiRedShadowReport,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.handlers.handler_ci_red_shadow_report import (
    read_records,
)
from omnimarket.nodes.node_ci_red_shadow_report_effect.models import (
    ModelCiRedShadowReportRequest,
)
from tests.nodes.node_ci_red_shadow_report_effect.conftest import bind_overlay

CONTRACT = Path(node.__file__).parent / "contract.yaml"


def test_a_terminal_delivered_twice_keeps_one_row(
    projection: HandlerCiRedShadowProjection,
    records: list[ModelCiRedShadowRecord],
) -> None:
    first = projection.handle(records[0])
    second = projection.handle(records[0])
    assert (first.applied, second.applied) == (True, False)
    assert [r.record_key for r in read_records()] == ["key-1"]


def test_an_older_terminal_never_replaces_a_newer_row(
    projection: HandlerCiRedShadowProjection,
    records: list[ModelCiRedShadowRecord],
) -> None:
    newer = records[0].model_copy(
        update={"emitted_at": records[0].emitted_at + timedelta(seconds=1)}
    )
    projection.handle(newer)
    assert projection.handle(records[0]).applied is False
    assert read_records() == (newer,)


def test_a_replay_rebuilds_identical_rows(
    projection: HandlerCiRedShadowProjection,
    records: list[ModelCiRedShadowRecord],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    for record in [*records, records[2]]:
        projection.handle(record)
    first = read_records()
    bind_overlay(monkeypatch, tmp_path / "replay.sqlite")
    assert read_records() == ()
    for record in [*reversed(records), *records]:
        projection.handle(record)
    assert read_records() == first
    assert len(first) == len(records)


def test_each_result_class_has_its_own_topic(
    projection: HandlerCiRedShadowProjection,
    records: list[ModelCiRedShadowRecord],
    report_request: ModelCiRedShadowReportRequest,
) -> None:
    topics = load_published_events_map(CONTRACT)
    projected = projection.handle(records[0])
    report = HandlerCiRedShadowReport().handle(report_request)
    assert topics[type(projected).__name__] == (
        "onex.evt.omnimarket.ci-red-shadow-projected.v1"
    )
    assert topics[type(report).__name__] == (
        "onex.evt.omnimarket.ci-red-shadow-report-rendered.v1"
    )
