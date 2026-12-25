# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every lab-work item of contracts/OMN-26720.yaml names the dev bus lane it publishes on.

``onex lab-work run`` with no ``--bus-lane`` refuses to publish ("names no broker"), so an integration
proof item without the flag can never pass the local Done gate.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26720.yaml"
PROOF_ID = "dod-omn26720-integration-proof-bus-lane"


def _lab_work_commands(document: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for item in document["dod_evidence"]:
        for check in item.get("checks", []):
            value = check.get("check_value", "")
            if "lab-work run" in value:
                found.append((item["id"], value))
    return found


def _names_bus_lane(command: str) -> bool:
    words = shlex.split(command)
    outer = words[: words.index("--")] if "--" in words else words
    return "--bus-lane" in outer


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_contract_carries_the_integration_proof_item() -> None:
    ids = [item_id for item_id, _ in _lab_work_commands(_document())]
    assert PROOF_ID in ids


def test_every_lab_work_command_names_a_bus_lane() -> None:
    commands = _lab_work_commands(_document())
    assert commands
    for item_id, command in commands:
        assert _names_bus_lane(command), f"{item_id}: lab-work run names no --bus-lane"


def test_check_rejects_a_command_without_a_bus_lane() -> None:
    bad = "onex lab-work run --repo R --kind test -- uv run pytest x"
    good = "onex lab-work run --bus-lane dev --repo R --kind test -- uv run pytest x"
    assert not _names_bus_lane(bad)
    assert _names_bus_lane(good)
