# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The R2 scenario's child runs in the scenario's fresh home, not the unit's working directory (OMN-23172).

The scenario child inherited the unit's working directory (the registry root). The delegate's read-only file tools
read that tree, so the pinned local-url request grew to 78155 tokens against the 65536 slot of the served model
(HTTP 400); from another directory it sends about 1000 tokens.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers.handler_scenario_r2 import (
    HandlerSubprocessCommand,
)

pytestmark = pytest.mark.unit


def test_child_runs_in_the_fresh_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unit_directory = tmp_path / "unit_cwd"
    unit_directory.mkdir()
    home = tmp_path / "fresh_home"
    home.mkdir()
    monkeypatch.chdir(unit_directory)

    outcome = HandlerSubprocessCommand({"PATH": "/bin:/usr/bin"}).run(
        ["/bin/pwd", "-P"], stdin=None, home=home, timeout_seconds=30
    )

    assert outcome.returncode == 0, outcome.stderr
    assert Path(outcome.stdout.strip()).resolve() == home.resolve()
    assert Path(os.getcwd()).resolve() == unit_directory.resolve()
