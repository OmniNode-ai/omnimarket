# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1: one terminal per request, with every record field and a deterministic key."""

import hashlib
import json
from pathlib import Path

import pytest

from omnimarket.models.ci_red_shadow import (
    EnumCiRedShadowDecider,
    EnumCiRedTrialClass,
    ModelCiRedShadowRecord,
)
from tests.nodes.node_ci_red_decision_shadow_effect.conftest import (
    ADAPTER_SHA,
    PROBABILITIES,
    StubStore,
    answering,
    handler_for,
    overlay_document,
    request_model,
)

pytestmark = pytest.mark.unit


def test_the_terminal_carries_every_record_field(store: StubStore) -> None:
    unit = answering()
    request = request_model()

    record = handler_for(unit.transport, store).handle(request)

    assert isinstance(record, ModelCiRedShadowRecord)
    assert record.attempt_key() == request.attempt_key()
    assert record.decider is EnumCiRedShadowDecider.MODEL
    assert record.predicted_class is EnumCiRedTrialClass.FLAKY_OR_BASE
    assert {k.value: v for k, v in record.probabilities.items()} == PROBABILITIES
    assert record.threshold == 0.8
    assert record.confident is True
    assert record.adapter_sha == ADAPTER_SHA
    assert record.refusal_reason is None
    assert record.latency_ms is not None
    assert record.latency_ms >= 0
    assert record.emitted_at.tzinfo is not None
    expected = hashlib.sha256(
        json.dumps(
            [*request.attempt_key(), ADAPTER_SHA], separators=(",", ":")
        ).encode()
    ).hexdigest()
    assert record.record_key == expected


def test_the_unit_receives_features_and_no_label(
    store: StubStore, tmp_path: Path
) -> None:
    unit = answering()
    request = request_model()

    handler_for(unit.transport, store).handle(request)

    (sent,) = unit.seen
    assert sent["adapter_sha"] == ADAPTER_SHA
    assert sent["adapter_path"] == str(tmp_path / "adapter")
    state = json.loads(sent["state"])
    assert state == request.model_dump(mode="json")
    assert not {"controller_label", "resolved_label"} & set(state)


def test_an_identical_request_yields_the_identical_key(
    store: StubStore, tmp_path: Path
) -> None:
    handler = handler_for(answering().transport, store)
    first = handler.handle(request_model())
    second = handler.handle(request_model(log_tail="a later read"))
    assert first.record_key == second.record_key
    assert handler.handle(request_model(run_attempt=2)).record_key != first.record_key

    other = "b" * 64
    rebound = StubStore(overlay_document(tmp_path, adapter_sha=other))
    changed = handler_for(answering(adapter_sha=other).transport, rebound).handle(
        request_model()
    )
    assert changed.record_key != first.record_key


def test_below_the_threshold_is_not_confident(tmp_path: Path) -> None:
    store = StubStore(overlay_document(tmp_path, threshold=0.95))
    record = handler_for(answering().transport, store).handle(request_model())
    assert record.confident is False
    assert record.predicted_class is EnumCiRedTrialClass.FLAKY_OR_BASE
