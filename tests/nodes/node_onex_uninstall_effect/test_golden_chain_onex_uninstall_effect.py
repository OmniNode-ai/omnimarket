# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the packaged onex uninstall contract and run its handler through it (OMN-25070 AC34), golden and error leg."""

from __future__ import annotations

import importlib
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.errors.model_onex_error import ModelOnexError

pytestmark = pytest.mark.unit

NAME = "node_onex_uninstall_effect"


def _routed() -> tuple[Any, Any, Any]:
    contract = yaml.safe_load(
        files(f"omnimarket.nodes.{NAME}").joinpath("contract.yaml").read_text()
    )
    assert contract["name"] == NAME
    assert contract["node_type"] == "effect"
    (entry,) = contract["handler_routing"]["handlers"]
    handler_type = getattr(
        importlib.import_module(entry["handler"]["module"]), entry["handler"]["name"]
    )
    request_module, _, request_name = entry["input_model"].rpartition(".")
    result_module, _, result_name = entry["output_model"].rpartition(".")
    return (
        handler_type,
        getattr(importlib.import_module(request_module), request_name),
        getattr(importlib.import_module(result_module), result_name),
    )


def _tool_env(root: Path) -> Path:
    env = root / "tool"
    info = env / "lib/python3.12/site-packages/omninode_onex-0.0.4.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: omninode-onex\nVersion: 0.0.4\n")
    (env / "uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "omninode-onex" }]\n'
    )
    return env


def test_golden_chain_onex_uninstall_effect(tmp_path: Path) -> None:
    handler_type, request_type, result_type = _routed()
    env = _tool_env(tmp_path)
    handler = handler_type(tool_env=env, home=tmp_path)
    result = handler.handle(request_type(dry_run=True))
    assert isinstance(result, result_type)
    assert result.removed is False
    assert [item.what for item in result.plan.items] == ["onex 0.0.4"]
    assert env.exists()


def test_error_chain_onex_uninstall_effect_refuses_a_foreign_install(
    tmp_path: Path,
) -> None:
    handler_type, request_type, _ = _routed()
    handler = handler_type(tool_env=tmp_path / "not-a-tool", home=tmp_path)
    with pytest.raises(ModelOnexError, match="was not installed by the onex installer"):
        handler.handle(request_type(dry_run=True))
