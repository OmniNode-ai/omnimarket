# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane work orchestrator's overlay document is a shared model its overlay can be pinned to (OMN-26698).

A node overlay is pinned to a merged revision that already holds its model, so the model lives
in the shared overlay documents package and merges ahead of the node that reads it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_lane_work_orchestrator_overlay import (
    ModelLaneWorkOrchestratorOverlay,
    load_orchestrator_overlay,
)

TIERS = (
    "local",
    "glm-small",
    "glm-medium",
    "glm-large",
    "codex-cheapest",
    "claude-small",
    "claude-medium",
    "claude-large",
)
_DOC: dict[str, Any] = {
    "schema_version": 1,
    "requesting_host": "lab-orchestrator",
    "requesting_lane": "lane-work-orchestrator",
    "proof_target_host": "lab-pool",
    "default_wait_seconds": 60,
    "decision_owner": "orchestrator session",
    "proof_commands": {
        "omnimarket": ["uv", "run", "pytest", "tests/unit", "-m", "unit"],
        "default": ["uv", "run", "pytest", "-x", "-q"],
    },
    "worker_start": {
        "target_host": "lab-pool",
        "repo": "OmniNode-ai/omnimarket",
        "argv": ["onex", "run-node", "node_remote_lane_start_orchestrator"],
    },
    "reducer": {"repeat_bound": 2, "help_budget": 3},
    "help_tiers": [
        {
            "name": name,
            "backend_id": f"backend-{name}",
            "harness": "local",
            "model": "m",
            "effort": "high",
        }
        for name in TIERS
    ],
}


def test_the_complete_document_loads_and_keeps_the_chain_order_at_the_top_level() -> (
    None
):
    overlay = ModelLaneWorkOrchestratorOverlay.model_validate(_DOC)

    assert tuple(tier.name for tier in overlay.help_tiers) == TIERS
    assert overlay.proof_commands["omnimarket"][0] == "uv"


def test_the_model_refuses_a_reducer_help_tiers_key() -> None:
    document = {
        **_DOC,
        "reducer": {**_DOC["reducer"], "help_tiers": _DOC["help_tiers"][:3]},
    }

    with pytest.raises(ValidationError):
        ModelLaneWorkOrchestratorOverlay.model_validate(document)


def test_the_model_refuses_a_tier_named_twice() -> None:
    document = {**_DOC, "help_tiers": [_DOC["help_tiers"][0]] * 2}

    with pytest.raises(ValidationError):
        ModelLaneWorkOrchestratorOverlay.model_validate(document)


def test_the_model_refuses_a_missing_proof_commands_key() -> None:
    document = {k: v for k, v in _DOC.items() if k != "proof_commands"}

    with pytest.raises(ValidationError):
        ModelLaneWorkOrchestratorOverlay.model_validate(document)


def test_the_reducer_config_carries_the_chain_from_the_top_level_key() -> None:
    overlay = ModelLaneWorkOrchestratorOverlay.model_validate(_DOC)
    config = overlay.reducer_config()

    assert config.help_tiers == overlay.help_tiers
    assert config.repeat_bound == overlay.reducer.repeat_bound


def test_the_loader_reads_an_overlay_file(tmp_path: Path) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(_DOC), encoding="utf-8")

    assert tuple(t.name for t in load_orchestrator_overlay(path).help_tiers) == TIERS
