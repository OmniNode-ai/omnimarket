# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The handler as the runtime builds it, and the terminal topic its contract publishes."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_ci_red_decision_train_effect.handlers import (
    handler_ci_red_decision_train as handler_module,
)
from tests.nodes.node_ci_red_decision_train_effect.train_support import (
    RecordedBackend,
    request,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_ci_red_decision_train_effect/contract.yaml"
)


async def test_handle_runs_through_the_subprocess_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = RecordedBackend()
    monkeypatch.setattr(handler_module, "SubprocessTrainerBackend", lambda: backend)
    receipt = await handler_module.HandlerCiRedDecisionTrain().handle(request(tmp_path))
    assert receipt.ok
    assert backend.calls == ["smoke", "train"]


def test_the_terminal_topic_is_published() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    terminal = contract["terminal_event"]
    assert terminal == "onex.evt.omnimarket.ci-red-decision-train-completed.v1"
    assert contract["event_bus"]["publish_topics"] == [terminal]
