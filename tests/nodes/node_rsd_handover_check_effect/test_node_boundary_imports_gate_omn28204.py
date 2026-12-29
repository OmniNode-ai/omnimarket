# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hand-over check runs omnibase_infra's Node Boundary Imports gate (OMN-28204 AC12).

The fixture repository declares the hook as omnibase_infra does, at the manual stage, and the
hook runs omnibase_core's own gate over a fixture package.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
    ModelRsdHandoverCheckResult,
)
from omnimarket.nodes.node_rsd_handover_check_effect.runtime_rsd_handover_check import (
    load_policy,
)
from tests.nodes.node_rsd_handover_check_effect.test_handover_check import (
    _check,
    _contract,
    _git,
    _repo,
)

pytestmark = pytest.mark.unit

# The fixture contract's evidence test, red on the base as the check asks.
SHOWS_CHANGE = "def test_it():\n    assert open('value.txt').read() == '2\\n'\n"

HOOKS = f"""repos:
  - repo: local
    hooks:
      - id: check-node-boundary-imports
        name: node boundary imports
        entry: {sys.executable} -m omnibase_core.nodes.node_boundary_import_check_compute.runtime_node_boundary_import_check --root . --base HEAD
        language: system
        pass_filenames: false
        always_run: true
        stages: [manual]
"""
BASELINE = "schema_version: 2\ngate: OMN-17427\nedges: []\n"
TARGET = "src/pkg/nodes/node_b/handlers/handler_b.py"


def _infra_repo(tmp_path: Path, change_files: dict[str, str]) -> Path:
    root = _repo(
        tmp_path,
        contract=_contract(),
        base_files={
            ".pre-commit-config.yaml": HOOKS,
            ".onex_ratchets/node_boundary_import_baseline.yaml": BASELINE,
            "src/pkg/__init__.py": "",
            "src/pkg/nodes/__init__.py": "",
            "src/pkg/nodes/node_b/__init__.py": "",
            TARGET: "class HandlerB:\n    pass\n\n\nclass OtherB:\n    pass\n",
        },
        change_files={**change_files, "tests/test_value.py": SHOWS_CHANGE},
    )
    _git(
        root, "remote", "set-url", "origin", "git@example.invalid:o/omnibase_infra.git"
    )
    return root


def _infra_check(root: Path) -> ModelRsdHandoverCheckResult:
    policy = load_policy()
    infra = policy.repositories["omnibase_infra"]
    only = infra.model_copy(update={"commands": {}})
    return _check(
        root,
        policy=policy.model_copy(update={"repositories": {"omnibase_infra": only}}),
    )


def test_each_new_boundary_import_is_named(tmp_path: Path) -> None:
    importer = "from pkg.nodes.node_b.handlers.handler_b import HandlerB, OtherB\n"
    root = _infra_repo(
        tmp_path, {"src/pkg/nodes/node_a/handlers/handler_a.py": importer}
    )
    result = _infra_check(root)

    assert result.line == "RSD-HANDOVER NOT-READY item=check-node-boundary-imports", (
        result
    )
    assert "handler_b:HandlerB" in result.tail
    assert "handler_b:OtherB" in result.tail


def test_a_change_with_no_boundary_import_passes(tmp_path: Path) -> None:
    root = _infra_repo(tmp_path, {"src/pkg/shared.py": "VALUE = 1\n"})
    result = _infra_check(root)

    assert result.verdict is EnumHandoverVerdict.READY, result
