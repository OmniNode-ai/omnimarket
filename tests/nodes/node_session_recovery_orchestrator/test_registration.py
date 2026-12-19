# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node is registered, and its contract names the handler and the typed models."""

from __future__ import annotations

import importlib
import tomllib
from pathlib import Path
from typing import get_type_hints

import pytest
import yaml
from pydantic import BaseModel

pytestmark = pytest.mark.unit

NODE = "node_session_recovery_orchestrator"
PACKAGE = f"omnimarket.nodes.{NODE}"
REPO = Path(__file__).resolve().parents[3]


def test_node_is_registered_as_an_onex_node() -> None:
    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["entry-points"]["onex.nodes"][NODE] == PACKAGE
    package = importlib.import_module(PACKAGE)
    assert package.__file__ is not None
    assert (Path(package.__file__).parent / "contract.yaml").is_file()


def test_contract_names_handler_and_frozen_models() -> None:
    package = importlib.import_module(PACKAGE)
    assert package.__file__ is not None
    here = Path(package.__file__).parent
    contract = yaml.safe_load((here / "contract.yaml").read_text(encoding="utf-8"))
    metadata = yaml.safe_load((here / "metadata.yaml").read_text(encoding="utf-8"))
    assert contract["name"] == metadata["name"] == NODE
    binding = contract["handler"]
    handler_class = getattr(
        importlib.import_module(binding["module"]), binding["class"]
    )

    def model(ref: str) -> type[BaseModel]:
        module, _, name = ref.rpartition(".")
        result = getattr(importlib.import_module(module), name)
        assert issubclass(result, BaseModel)
        assert result.model_config == {"frozen": True, "extra": "forbid"}
        return result

    hints = get_type_hints(handler_class.handle)
    assert hints["request"] is model(binding["input_model"])
    assert hints["return"] is model(binding["output_model"])
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    recovery = contract["recovery"]
    assert (
        recovery["soft_budget_tokens"],
        recovery["render_ceiling_tokens"],
        recovery["hard_limit_tokens"],
    ) == (6000, 12000, 20000)
