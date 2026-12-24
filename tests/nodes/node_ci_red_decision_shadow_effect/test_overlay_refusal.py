# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4: an unbound or invalid overlay is a typed refusal, and there is no default endpoint."""

from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.ci_red_shadow import EnumCiRedShadowDecider
from omnimarket.nodes.node_ci_red_decision_shadow_effect import (
    HandlerCiRedDecisionShadow,
)
from omnimarket.nodes.node_ci_red_decision_shadow_effect.models import (
    ModelCiRedDecisionShadowOverlay,
)
from tests.nodes.node_ci_red_decision_shadow_effect.conftest import (
    StubStore,
    answering,
    handler_for,
    overlay_document,
    request_model,
)

pytestmark = pytest.mark.unit


def refused(tmp_path: Path, document: Any, reason: str) -> None:
    unit = answering()
    record = handler_for(unit.transport, StubStore(document)).handle(request_model())
    assert record.decider is EnumCiRedShadowDecider.REFUSED
    assert record.refusal_reason == reason
    assert record.adapter_sha == "unbound"
    assert record.threshold == 1.0
    assert record.latency_ms is None
    assert unit.seen == []


def test_an_unbound_overlay_is_refused_and_nothing_is_called(tmp_path: Path) -> None:
    refused(tmp_path, None, "overlay_unbound")


@pytest.mark.parametrize(
    "field",
    [
        "endpoint_url",
        "adapter_path",
        "adapter_sha",
        "threshold",
        "request_timeout_s",
    ],
)
def test_every_field_is_required(tmp_path: Path, field: str) -> None:
    document = overlay_document(tmp_path)
    del document[field]
    refused(tmp_path, document, "overlay_invalid")
    assert ModelCiRedDecisionShadowOverlay.model_fields[field].is_required()


@pytest.mark.parametrize(
    "changes",
    [
        {"endpoint_url": ""},
        {"endpoint_url": "file:///tmp/x"},
        {"endpoint_url": "http://"},
        {"adapter_sha": "short"},
        {"threshold": 1.5},
        {"request_timeout_s": 0},
        {"unknown_field": "x"},
    ],
)
def test_an_invalid_value_is_refused(tmp_path: Path, changes: dict[str, Any]) -> None:
    refused(tmp_path, overlay_document(tmp_path, **changes), "overlay_invalid")


def test_a_document_that_is_not_a_mapping_is_refused(tmp_path: Path) -> None:
    refused(tmp_path, ["a"], "overlay_invalid")


def test_a_store_that_does_not_answer_is_refused(tmp_path: Path) -> None:
    unit = answering()
    record = handler_for(unit.transport, StubStore(None, error=OSError("down"))).handle(
        request_model()
    )
    assert record.refusal_reason == "overlay_invalid"
    assert unit.seen == []


def test_a_process_that_declares_no_store_is_unbound(tmp_path: Path) -> None:
    handler = HandlerCiRedDecisionShadow()
    handler.environ = {"HOME": str(tmp_path)}
    handler.transport = answering().transport
    record = handler.handle(request_model())
    assert record.refusal_reason == "overlay_unbound"
