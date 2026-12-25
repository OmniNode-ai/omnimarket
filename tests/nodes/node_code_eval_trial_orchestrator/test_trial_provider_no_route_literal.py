# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pinned trial provider names no route in code (deployment fact gate)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_deployment_fact_gate_effect.handlers.handler_routing_in_code import (
    routing_branches,
)

pytestmark = pytest.mark.unit

_PROVIDER = Path(
    "src/omnimarket/nodes/node_code_eval_trial_orchestrator/orchestration/trial_provider.py"
)
_REPO = Path(__file__).resolve().parents[3]


def test_trial_provider_compares_no_routing_selector_with_a_literal() -> None:
    source = (_REPO / _PROVIDER).read_text()
    assert not routing_branches([(_PROVIDER.as_posix(), source)])
