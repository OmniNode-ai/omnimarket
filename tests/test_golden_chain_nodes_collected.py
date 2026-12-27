# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate: a full test run collects the golden chain tests of nine nodes (OMN-14880).

A full run is the shard plan of ``scripts/ci/merge_test_durations.py``, proven
against the collect step of ``ci.yml``. Each node below is named with its golden
chain files; a file must exist, hold a test and be in the plan.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[1]
_NODE_TESTS = "src/omnimarket/nodes/*/tests/"
_SRC = "src/omnimarket/nodes"


def _local(node: str, name: str = "test_golden_chain.py") -> str:
    return f"{_SRC}/{node}/tests/{name}"


def _central(node: str) -> str:
    return f"tests/nodes/{node}/test_golden_chain_{node.removeprefix('node_')}.py"


_NINE: dict[str, tuple[str, ...]] = {
    "node_changelog_audit_compute": (_local("node_changelog_audit_compute"),),
    "node_checkpoint_compute": (_local("node_checkpoint_compute"),),
    "node_delegation_routing_feedback_reducer": (
        _local(
            "node_delegation_routing_feedback_reducer",
            "test_golden_chain_delegation_routing_feedback_reducer.py",
        ),
    ),
    "node_demo_fanout_orchestrator": (_central("node_demo_fanout_orchestrator"),),
    "node_env_sync_alert_effect": (_local("node_env_sync_alert_effect"),),
    "node_projection_delegation_inference_response": (
        _central("node_projection_delegation_inference_response"),
    ),
    "node_projection_live_events": (
        _local(
            "node_projection_live_events",
            "test_golden_chain_projection_live_events.py",
        ),
        _central("node_projection_live_events"),
    ),
    "node_swarm_fleet_discovery_effect": (
        _local("node_swarm_fleet_discovery_effect"),
        "tests/nodes/node_swarm_fleet_discovery_effect/"
        "test_golden_chain_swarm_fleet_discovery.py",
    ),
    "node_swarm_subtask_state_reducer": (
        _local(
            "node_swarm_subtask_state_reducer",
            "test_golden_chain_replay_idempotency.py",
        ),
        _central("node_swarm_subtask_state_reducer"),
    ),
}


def _planner() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "merge_test_durations_14880",
        _REPO / "scripts" / "ci" / "merge_test_durations.py",
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _planned(root: Path) -> set[str]:
    weights, _, _ = _planner()._plan(
        root, _REPO / "config" / "test_file_durations.json", 20
    )
    return set(weights)


def _problems(root: Path, planned: set[str], files: tuple[str, ...]) -> list[str]:
    """Why a full run would not collect ``files``."""
    problems: list[str] = []
    for name in files:
        path = root / name
        if not path.is_file():
            problems.append(f"{name}: no such file")
            continue
        if "def test_" not in path.read_text(encoding="utf-8"):
            problems.append(f"{name}: holds no test")
        if name not in planned:
            problems.append(f"{name}: in no shard of a full run")
    return problems


@pytest.fixture(scope="module")
def planned() -> set[str]:
    return _planned(_REPO)


@pytest.mark.parametrize("node", sorted(_NINE))
def test_golden_chain_is_collected_by_a_full_run(node: str, planned: set[str]) -> None:
    assert _problems(_REPO, planned, _NINE[node]) == []


def test_nine_nodes_are_named() -> None:
    assert len(_NINE) == 9


def test_the_collect_step_names_the_node_test_folders() -> None:
    workflow = yaml.safe_load(
        (_REPO / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    (command,) = [
        step["run"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if "--collect-only" in step.get("run", "")
        and "collected.txt" in step.get("run", "")
    ]
    assert _NODE_TESTS in command.split()


# --- planted cases: each must be reported ----------------------------------------------


def test_a_missing_file_is_reported(tmp_path: Path) -> None:
    assert _problems(tmp_path, set(), ("tests/test_gone.py",)) == [
        "tests/test_gone.py: no such file"
    ]


def test_an_unplanned_or_empty_file_is_reported(tmp_path: Path) -> None:
    (tmp_path / "test_empty.py").write_text("", encoding="utf-8")
    assert _problems(tmp_path, set(), ("test_empty.py",)) == [
        "test_empty.py: holds no test",
        "test_empty.py: in no shard of a full run",
    ]
