# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The packaged contract of node_draft_pr_triage_effect and its onex.nodes registration (OMN-25668)."""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[3]
NODE_DIR = ROOT / "src" / "omnimarket" / "nodes" / "node_draft_pr_triage_effect"


def load_contract() -> dict[str, Any]:
    return yaml.safe_load((NODE_DIR / "contract.yaml").read_text(encoding="utf-8"))


def test_the_contract_names_its_handler_topics_and_is_an_effect() -> None:
    contract = load_contract()
    assert contract["node_type"] == "effect"
    assert contract["handler"]["class"] == "HandlerDraftPrTriage"
    assert hasattr(
        importlib.import_module(contract["handler"]["module"]), "HandlerDraftPrTriage"
    )
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}


def test_the_node_is_registered_under_onex_nodes() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    entries = project["project"]["entry-points"]["onex.nodes"]
    assert (
        entries["node_draft_pr_triage_effect"]
        == "omnimarket.nodes.node_draft_pr_triage_effect"
    )
