# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fact gate runs the tree under test's code, not the checker's."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)

pytestmark = pytest.mark.unit


def testfact_gate_command_runs_the_gate_of_the_tree(tmp_path: Path) -> None:
    gate = tmp_path / "src/omnimarket/nodes/node_deployment_fact_gate_effect"
    for package in (
        tmp_path / "src/omnimarket",
        tmp_path / "src/omnimarket/nodes",
        gate,
    ):
        package.mkdir(parents=True)
        (package / "__init__.py").write_text("", encoding="utf-8")
    (gate / "__main__.py").write_text(
        'print("gate of the tree")\nimport sys\nsys.exit(7)\n',
        encoding="utf-8",
    )

    command = handler_module._fact_gate_command(tmp_path, "abc123")
    assert command is not None
    assert command[:2] == ["env", f"PYTHONPATH={tmp_path / 'src'}"]

    done = subprocess.run(
        command, capture_output=True, text=True, check=False, cwd=tmp_path
    )
    assert done.returncode == 7, done
    assert "gate of the tree" in done.stdout, done
