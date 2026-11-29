# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every lab-work item of contracts/OMN-26656.yaml names an inner executable the lab host runs.

A lab host judges the executable that follows ``--`` in an ``onex lab-work run`` command against
DEFAULT_ALLOWED_EXECUTABLES. An item whose inner command opened with an ``env`` prefix was refused
(exit 70) before anything ran, so the own-key integration proof could never pass the local Done gate.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    DEFAULT_ALLOWED_EXECUTABLES,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26656.yaml"
PROOF_ID = "dod-omn26656-own-key-integration-proof"


def _lab_work_commands(document: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for item in document["dod_evidence"]:
        for check in item.get("checks", []):
            value = check.get("check_value", "")
            if "lab-work run" in value:
                found.append((item["id"], value))
    return found


def _inner_executable(command: str) -> str:
    words = shlex.split(command)
    return words[words.index("--") + 1]


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_contract_carries_the_own_key_proof_item() -> None:
    ids = [item_id for item_id, _ in _lab_work_commands(_document())]
    assert PROOF_ID in ids


def test_every_lab_work_inner_executable_is_one_the_host_runs() -> None:
    commands = _lab_work_commands(_document())
    assert commands
    for item_id, command in commands:
        executable = _inner_executable(command)
        assert executable != "env", f"{item_id}: inner command carries an env prefix"
        assert executable in DEFAULT_ALLOWED_EXECUTABLES, item_id


def test_check_rejects_an_env_prefixed_command() -> None:
    bad = "onex lab-work run --bus-lane dev --kind test -- env A=1 uv run pytest x"
    assert _inner_executable(bad) == "env"
    assert _inner_executable(bad) not in DEFAULT_ALLOWED_EXECUTABLES


def test_every_lab_work_item_opens_with_uv_so_the_gate_resolves_it() -> None:
    """The Done gate resolves a command's first word with shutil.which on its own PATH.

    A bare ``onex`` is not on that PATH on a lab host, so the item failed
    INVALID_CHECK_VALUE_NOT_A_COMMAND before it ran; ``uv`` is.
    """
    commands = _lab_work_commands(_document())
    assert commands
    for item_id, command in commands:
        assert shlex.split(command)[:3] == ["uv", "run", "--frozen"], item_id
        assert "onex" in shlex.split(command)[:5], item_id


def test_every_lab_work_item_names_the_workspace_root() -> None:
    """``uv run onex`` is not the sanctioned wrapper, which binds OMNIBASE_PATH.

    Without ``--omnibase-path`` the lab bus lane declaration cannot be read and the
    command exits before placing anything.
    """
    commands = _lab_work_commands(_document())
    assert commands
    for item_id, command in commands:
        assert "--omnibase-path" in shlex.split(command), item_id
