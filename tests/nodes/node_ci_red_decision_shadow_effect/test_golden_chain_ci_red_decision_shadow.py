# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: a command's JSON is answered with the terminal the contract declares."""

from pathlib import Path

import pytest
import yaml

from omnimarket.models.ci_red_shadow import (
    ModelCiRedShadowRecord,
    ModelCiRedShadowRequest,
)
from tests.nodes.node_ci_red_decision_shadow_effect.conftest import (
    StubStore,
    answering,
    handler_for,
    request_model,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_ci_red_decision_shadow_effect/contract.yaml"
)


def test_golden_chain_command_json_to_the_declared_terminal(
    store: StubStore,
) -> None:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert contract["terminal_event"] == (
        "onex.evt.omnimarket.ci-red-decision-shadow-predicted.v1"
    )
    assert contract["event_bus"]["publish_topics"] == [contract["terminal_event"]]
    (published,) = contract["published_events"]
    assert published["event_type"] == ModelCiRedShadowRecord.__name__
    assert published["topic"] == contract["terminal_event"]

    wire = request_model().model_dump_json()
    record = handler_for(answering().transport, store).handle(
        ModelCiRedShadowRequest.model_validate_json(wire)
    )
    assert (
        ModelCiRedShadowRecord.model_validate_json(record.model_dump_json()) == record
    )
