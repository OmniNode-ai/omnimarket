# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The auth provision node answers for every example setting in its contract, so it needs no overlay file (OMN-22160).

Operator ruling 2026-12-10T12:18:31Z: settings go in overlay files only to bootstrap or as default contract parameters; the rest
lives in the settings store. The overlay required check refuses a node whose example holds a setting the contract neither defaults
(overlay.defaults) nor names as a store reference (overlay.store_refs). Nearest exemplar:
tests/unit/nodes/node_overlay_main_load_check_effect/test_overlay_settings_coverage.py.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_overlay_main_load_check_effect.handlers.handler_overlay_required_check import (
    overlay_requirement,
)

NODE_DIR = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_auth_provision_effect"
)


def test_every_example_setting_is_declared_by_the_contract() -> None:
    requirement = overlay_requirement(NODE_DIR)
    assert requirement is not None
    assert requirement.uncovered_settings == ()
    assert requirement.required is False


def test_control_a_setting_the_contract_does_not_declare_is_uncovered(
    tmp_path: Path,
) -> None:
    node = tmp_path / "node_auth_provision_effect"
    node.mkdir()
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text("utf-8"))
    (node / "contract.yaml").write_text(yaml.safe_dump(contract), encoding="utf-8")
    example = yaml.safe_load((NODE_DIR / "overlay.example.yaml").read_text("utf-8"))
    example["undeclared_extra_setting"] = {"x": 1}
    (node / "overlay.example.yaml").write_text(
        yaml.safe_dump(example), encoding="utf-8"
    )
    requirement = overlay_requirement(node)
    assert requirement is not None
    assert requirement.uncovered_settings == ("undeclared_extra_setting",)
    assert requirement.required is True
