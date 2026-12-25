# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118: a node contract says where the lab can see the node run, and a contract that does not is refused early."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_contract_surface import (
    HandlerContractSurface,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.enum_surface_kind import (
    EnumSurfaceKind,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_contract_surface import (
    ModelContractSurfaceRequest,
    ModelNodeContractDocument,
)
from omnimarket.nodes.node_lab_proof_judge_compute.runtime_lab_proof_judge import main

DECLARED: dict[str, Any] = {
    "runs_by": "workflow",
    "reason": "Runs from the chain canary workflow through its own command; no runtime consumes a topic for it.",
    "substitute_proof": {
        "how": "The node's own tests at the change's exact head on a lab host",
        "host_classes": ["lab"],
    },
}

# The planted node of the measured case: a runtime profile and a publish topic, nothing consuming it, no declaration.
PLANTED_UNDECLARED: dict[str, Any] = {
    "name": "node_planted_probe_effect",
    "descriptor": {"node_archetype": "effect", "runtime_profiles": ["effects"]},
    "event_bus": {
        "version": {"major": 1, "minor": 0, "patch": 0},
        "subscribe_topics": [],
        "publish_topics": ["onex.evt.x.planted.v1"],
    },
}


def _kind(document: dict[str, Any]) -> EnumSurfaceKind:
    return HandlerContractSurface().classify("node_x", document).kind


def test_planted_node_with_no_declaration_is_undetermined() -> None:
    """The planted node: a profile and a publish topic, no consumer, no lab_proof_surface -> refused."""
    result = HandlerContractSurface().handle(
        ModelContractSurfaceRequest(
            contracts=(
                ModelNodeContractDocument(
                    node="node_planted_probe_effect", document=PLANTED_UNDECLARED
                ),
            )
        )
    )
    assert result.ok is False
    assert result.verdicts[0].kind is EnumSurfaceKind.UNDETERMINED
    assert "lab_proof_surface" in result.verdicts[0].detail


def test_declaration_makes_the_same_node_declared() -> None:
    doc = {**PLANTED_UNDECLARED, "lab_proof_surface": DECLARED}
    assert _kind(doc) is EnumSurfaceKind.DECLARED


def test_a_declaration_that_does_not_read_is_undetermined() -> None:
    broken = {**DECLARED, "substitute_proof": {"how": "x", "host_classes": []}}
    doc = {**PLANTED_UNDECLARED, "lab_proof_surface": broken}
    assert _kind(doc) is EnumSurfaceKind.UNDETERMINED
    assert _kind({**PLANTED_UNDECLARED, "lab_proof_surface": {"runs_by": "never"}}) is (
        EnumSurfaceKind.UNDETERMINED
    )


def test_consumer_topic_is_consumed_and_no_topic_no_profile_is_local() -> None:
    consumed = {
        "event_bus": {"subscribe_topics": ["onex.cmd.x.y.v1"], "publish_topics": []},
        "runtime_profiles": ["main"],
    }
    assert _kind(consumed) is EnumSurfaceKind.CONSUMED
    assert _kind({"event_bus": {"version": {"major": 1}}}) is EnumSurfaceKind.LOCAL
    assert _kind({"name": "node_y"}) is EnumSurfaceKind.LOCAL


def test_profile_alone_or_publish_alone_is_undetermined() -> None:
    assert _kind({"runtime_profiles": ["effects"]}) is EnumSurfaceKind.UNDETERMINED
    assert (
        _kind({"event_bus": {"publish_topics": ["onex.evt.x.y.v1"]}})
        is EnumSurfaceKind.UNDETERMINED
    )


def _plant(root: Path, node: str, document: dict[str, Any]) -> str:
    node_dir = root / "src/omnimarket/nodes" / node
    node_dir.mkdir(parents=True)
    (node_dir / "contract.yaml").write_text(yaml.safe_dump(document))
    return f"src/omnimarket/nodes/{node}/handlers/handler_x.py"


def test_command_refuses_the_planted_node_before_any_lab_slot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The pre-commit hook and the CI step run this command: it exits 1 and names the node."""
    monkeypatch.chdir(tmp_path)
    touched = _plant(tmp_path, "node_planted_probe_effect", PLANTED_UNDECLARED)
    assert main(["contract-surface", touched]) == 1
    assert "REFUSED node_planted_probe_effect" in capsys.readouterr().err


def test_command_accepts_a_declared_node_and_ignores_untouched_nodes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _plant(tmp_path, "node_planted_probe_effect", PLANTED_UNDECLARED)  # not touched
    declared = _plant(
        tmp_path,
        "node_declared_effect",
        {**PLANTED_UNDECLARED, "lab_proof_surface": DECLARED},
    )
    assert main(["contract-surface", declared, "docs/readme.md"]) == 0
