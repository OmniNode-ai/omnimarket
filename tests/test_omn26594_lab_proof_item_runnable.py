# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Done gate can launch the lab proof and wait for its receipt."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)
from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    DEFAULT_ALLOWED_EXECUTABLES,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26594.yaml"
PROOF_ID = "dod-omn26594-integration-proof"


def _commands(document: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (item["id"], check["check_value"])
        for item in document["dod_evidence"]
        for check in item.get("checks", [])
        if "lab-work run" in check.get("check_value", "")
    ]


def _problems(command: str) -> list[str]:
    words = shlex.split(command)
    inner = words[words.index("--") + 1]
    found = []
    if words[0] == "onex":
        found.append("bare onex")
    if inner not in DEFAULT_ALLOWED_EXECUTABLES:
        found.append(f"inner executable {inner}")
    if "--bus-lane" not in words:
        found.append("no --bus-lane")
    return found


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_the_proof_item_is_a_lab_work_item() -> None:
    assert PROOF_ID in [item_id for item_id, _ in _commands(_document())]


def test_every_lab_work_item_is_runnable() -> None:
    commands = _commands(_document())
    assert commands
    for item_id, command in commands:
        assert _problems(command) == [], item_id


def test_check_rejects_the_env_prefixed_command() -> None:
    bad = "onex lab-work run --kind test -- env A=1 uv run pytest x"
    assert _problems(bad) == [
        "bare onex",
        "inner executable env",
        "no --bus-lane",
    ]


def test_check_rejects_a_bare_onex_launcher() -> None:
    bad = "onex lab-work run --bus-lane dev -- uv run pytest x"
    assert _problems(bad) == ["bare onex"]


def test_the_proof_item_launches_through_uv_run_onex() -> None:
    command = dict(_commands(_document()))[PROOF_ID]
    assert shlex.split(command)[:6] == [
        "uv",
        "run",
        "--frozen",
        "onex",
        "lab-work",
        "run",
    ]


@pytest.mark.parametrize("launcher", ["uv run onex", "uv run --frozen onex"])
def test_uv_launcher_preserves_the_declared_timeout(launcher: str) -> None:
    command = f"{launcher} lab-work run --timeout 600 -- uv run pytest x"
    assert integration_proof_ceiling_s(command) == 630.0


def test_uv_command_that_mentions_lab_work_declares_no_budget() -> None:
    bad = "uv run --frozen python -c 'print(\"onex lab-work run --timeout 600\")'"
    assert integration_proof_ceiling_s(bad) is None


def test_every_lab_work_item_declares_its_wait_above_the_plain_ceiling() -> None:
    commands = _commands(_document())
    assert commands
    for item_id, command in commands:
        assert "--timeout 600" in command, item_id
        assert integration_proof_ceiling_s(command) == 630.0, item_id
