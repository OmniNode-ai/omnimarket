# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden-chain test for node_c28_check_trigger_effect: settings and environment in, one command out."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.models.overlay_documents.model_c28_check_trigger_overlay import (
    ModelC28CheckTriggerOverlay,
)
from omnimarket.nodes.node_c28_check_trigger_effect import (
    runtime_c28_check_trigger_tick as tick,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_c28_check_trigger_effect/contract.yaml"
)


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    def publish(self, **kwargs: object) -> bool:
        self.sent.append(dict(kwargs))
        return True


def test_environment_in_one_command_out(tmp_path: Path) -> None:
    env: Mapping[str, str] = {}
    recorder = _Recorder()
    assert (
        tick.main(
            ["--state-dir", str(tmp_path)],
            environ=env,
            publisher=recorder,
            settings=ModelC28CheckTriggerOverlay(
                compose_project="omnibase-infra",
                base_url="http://dev-runtime.example.test:8085",
            ),
        )
        == 0
    )
    assert [row["topic"] for row in recorder.sent] == [
        "onex.cmd.platform.c28-consumer-flow-check.v1"
    ]


def test_the_contract_publishes_only_the_command_topic() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert contract["event_bus"]["publish_topics"] == [
        "onex.cmd.platform.c28-consumer-flow-check.v1"
    ]
