# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain: contract -> bus -> effect, a dry run that sends and logs nothing."""

from __future__ import annotations

import importlib
from importlib.metadata import entry_points
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_review_request_effect as node_package
from omnimarket.nodes.node_review_request_effect.handlers.review_request_check import (
    sample_container,
)
from omnimarket.nodes.node_review_request_effect.models.model_review_request import (
    EnumRequestOutcome,
    ModelReviewRequestResult,
)
from tests.nodes.node_review_request_effect.test_review_request_effect import batch, pr

pytestmark = pytest.mark.unit

NODE_DIR = Path(node_package.__file__).parent


def test_golden_chain_review_request_effect_is_a_registered_entry_point() -> None:
    registered = {e.name: e for e in entry_points(group="onex.nodes")}
    assert registered["node_review_request_effect"].load() is node_package


def test_golden_chain_review_request_effect_dry_run_from_the_contract() -> None:
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    module = importlib.import_module(contract["handler"]["module"])
    handler = getattr(module, contract["handler"]["class"])(
        sample_container(None, None)
    )
    result = handler.handle(batch([pr()], dry_run=True))
    assert isinstance(result, ModelReviewRequestResult)
    assert result.records[0].outcome is EnumRequestOutcome.DRY_RUN
    assert result.sent_count == 0
    assert contract["terminal_event"] == "onex.evt.omnimarket.review-request-sent.v1"
