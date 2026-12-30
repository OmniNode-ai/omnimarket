# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Two tests that went red on a loaded runner stay fixed (OMN-27720, AC9).

The code graph parsed every contract with the pure-Python YAML loader, so the fixture that builds the graph of this
repository ran close to the per-test limit. The open-budget pass of the prove-running workflow left its closing write,
a real process, 20 s of the server's clock.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml
from temporalio.testing import WorkflowEnvironment

from omnimarket.nodes.node_code_graph_effect.handlers import (
    code_graph_index,
    graph_compute,
)
from tests.nodes.node_prove_running_workflow import (
    test_prove_running_pass_budget as pass_budget,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_batch import (
    batch_files as batch_files,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_workflow import (
    env as env,
)
from tests.nodes.node_prove_running_workflow.test_prove_running_workflow import (
    files as files,
)

pytestmark = pytest.mark.unit

# Longer than the 20 s the pass used to keep for its closing write.
SLOW_WRITE_SECONDS = 25


@pytest.mark.skipif(not yaml.__with_libyaml__, reason="PyYAML built without libyaml")
def test_code_graph_parses_yaml_with_the_libyaml_loader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _pure_python(_text: str) -> None:
        raise AssertionError("parsed with the pure-Python loader")

    monkeypatch.setattr(yaml, "safe_load", _pure_python)
    modules = graph_compute._contract_modules("module: omnimarket.a\n", ("module",))
    assert list(modules) == ["omnimarket.a"]
    exemplar = code_graph_index._exemplar("a/contract.yaml", "node_type: COMPUTE\n")
    assert exemplar is not None


async def test_open_budget_pass_completes_when_its_closing_write_is_slow(
    env: WorkflowEnvironment,
    batch_files: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fast = pass_budget._batch_steps()["write_line_result"]
    slow = [
        sys.executable,
        "-c",
        f"import os,sys,time; time.sleep({SLOW_WRITE_SECONDS}); os.execv(sys.argv[1], sys.argv[1:])",
        *fast,
    ]
    steps = pass_budget._batch_steps
    monkeypatch.setattr(
        pass_budget, "_batch_steps", lambda: steps(write_line_result=slow)
    )
    await pass_budget.test_changes_still_open_when_the_budget_is_spent_end_in_one_row_each(
        env, batch_files, monkeypatch
    )
