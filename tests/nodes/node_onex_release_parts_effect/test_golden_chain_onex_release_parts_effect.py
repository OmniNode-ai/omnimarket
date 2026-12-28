# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the release parts contract and run a handler through it (OMN-26620 AC238), golden and error leg."""

from __future__ import annotations

import importlib
import zipfile
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NAME = "node_onex_release_parts_effect"
LIST = (
    '{"format":1,"onex":"0.0.10","systems":'
    '{"macos-arm64":{},"linux-x86_64":{},"linux-arm64":{}}}'
)


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(
        files(f"omnimarket.nodes.{NAME}").joinpath("contract.yaml").read_text()
    )
    assert isinstance(loaded, dict)
    return loaded


def _named(dotted: str) -> Any:
    module, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(module), name)


def _routed() -> dict[str, tuple[Any, Any, Any]]:
    return {
        entry["operation"]: (
            _named(f"{entry['handler']['module']}.{entry['handler']['name']}"),
            _named(entry["input_model"]),
            _named(entry["output_model"]),
        )
        for entry in _contract()["handler_routing"]["handlers"]
    }


def _release(tmp_path: Path, held: str) -> dict[str, Path]:
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "0.0.10"\n')
    (tmp_path / "parts.json").write_text(LIST)
    with zipfile.ZipFile(tmp_path / "omninode_onex-0.0.10-x.whl", "w") as wheel:
        wheel.writestr("o-0.0.10.dist-info/extra_metadata/parts.json", held)
    return {"package_dir": tmp_path, "dist": tmp_path}


def test_golden_chain_onex_release_parts_effect(tmp_path: Path) -> None:
    contract = _contract()
    assert (contract["name"], contract["node_type"]) == (NAME, "effect")
    routed = _routed()
    assert set(routed) == {
        "write_onex_parts",
        "check_onex_parts_wheel",
        "try_onex_release",
    }
    handler_type, request_type, result_type = routed["check_onex_parts_wheel"]
    request = request_type.model_validate(_release(tmp_path, LIST))
    result = handler_type().handle(request)
    assert isinstance(result, result_type)
    assert result.text == "omninode_onex-0.0.10-x.whl holds the written list."


def test_error_chain_onex_release_parts_effect_refuses_another_list(
    tmp_path: Path,
) -> None:
    handler_type, request_type, _ = _routed()["check_onex_parts_wheel"]
    request = request_type.model_validate(_release(tmp_path, LIST + " "))
    with pytest.raises(Exception, match="does not hold the list that was written"):
        handler_type().handle(request)
