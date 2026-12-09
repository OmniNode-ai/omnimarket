# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden-chain test for node_c16_check_trigger_effect: environment in, one command out."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_c16_check_trigger_effect import (
    runtime_c16_check_trigger_tick as tick,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_c16_check_trigger_effect/contract.yaml"
)


class _Recorder:
    def __init__(self) -> None:
        self.sent: list[dict[str, object]] = []

    def publish(self, **kwargs: object) -> bool:
        self.sent.append(dict(kwargs))
        return True


def test_environment_in_one_command_out(tmp_path: Path) -> None:
    env: Mapping[str, str] = {
        "ONEX_C16_BASE_URL": "https://gateway.example.test",
        "ONEX_C16_CREDENTIAL_REF": "ONEX_C16_API_KEY",
        "ONEX_C16_TERMINAL_TOPIC": "onex.evt.platform.delegation-terminal.v1",
        "ONEX_C16_RUNNER_IDENTITY": "lab-h202",
    }
    recorder = _Recorder()
    assert (
        tick.main(["--state-dir", str(tmp_path)], environ=env, publisher=recorder) == 0
    )
    assert [row["topic"] for row in recorder.sent] == [
        "onex.cmd.platform.c16-receipt-identity-check.v1"
    ]


def test_the_contract_publishes_only_the_command_topic() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert contract["event_bus"]["publish_topics"] == [
        "onex.cmd.platform.c16-receipt-identity-check.v1"
    ]
