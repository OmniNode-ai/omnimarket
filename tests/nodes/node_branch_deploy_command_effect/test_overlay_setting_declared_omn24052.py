# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The set node declares the branch deploy command's overlay as a settable whole document (OMN-24052)."""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_branch_deploy_command_effect.overlay import (
    NODE_NAME,
    ModelBranchDeployCommandOverlay,
)
from tests.nodes.node_branch_deploy_command_effect.support import overlay

pytestmark = pytest.mark.unit

SET_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
)


def _declared() -> dict[str, object]:
    rows = yaml.safe_load(SET_CONTRACT.read_text())["settable_settings"]
    (row,) = [r for r in rows if r["overlay_id"] == NODE_NAME]
    return dict(row)


def test_the_overlay_is_declared_settable_as_a_whole_document() -> None:
    row = _declared()
    assert row["whole_document"] is True
    module, _, name = str(row["document_model"]).partition(":")
    assert (
        getattr(importlib.import_module(module), name)
        is ModelBranchDeployCommandOverlay
    )
    ModelBranchDeployCommandOverlay.model_validate(
        overlay().model_dump(mode="json", exclude_none=True)
    )
