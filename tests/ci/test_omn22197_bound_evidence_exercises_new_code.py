# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every bound check of contracts/OMN-22197.yaml runs tests of the node this change adds.

repo-evidence dod-verify runs each own bound check at the merge base and refuses one that still passes
there ("the control did not fail (always-pass)"). A bound check whose test reads only the contract file
passes on any tree, so it can never fail at the merge base. The bound tests must import the new
node_work_progress_compute episode surface, which the merge base lacks.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-22197.yaml"
NODE_TESTS = "tests/nodes/node_work_progress_compute/"


def _bound_test_paths() -> list[tuple[str, str]]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    found: list[tuple[str, str]] = []
    for item in document["dod_evidence"]:
        if not item.get("binds_ac"):
            continue
        for check in item.get("checks", []):
            for token in shlex.split(check.get("check_value", "")):
                if token.endswith(".py"):
                    found.append((item["id"], token))
    return found


def test_bound_checks_exist() -> None:
    assert _bound_test_paths()


def test_every_bound_test_lives_with_the_new_node() -> None:
    for item_id, path in _bound_test_paths():
        assert path.startswith(NODE_TESTS), f"{item_id} binds {path}, not a node test"


def test_bound_tests_import_the_new_surface() -> None:
    root = CONTRACT.parents[1]
    for item_id, path in _bound_test_paths():
        text = (root / path).read_text(encoding="utf-8")
        assert "NodeWorkEpisodesCompute" in text or "handler_work_episodes" in text, (
            f"{item_id}: {path} does not touch the code this change adds"
        )
