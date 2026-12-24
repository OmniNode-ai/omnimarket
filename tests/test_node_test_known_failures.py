# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Gate: the list of failing node tests only gets shorter (OMN-14880).

A full run, the shard plan of ``scripts/ci/merge_test_durations.py``, holds every
node test file; the files are found on disk by this module's own search.
``node_tests_known_failures.yaml`` names the node test ids that fail today. The
root ``conftest.py`` marks them strict xfail, so a listed id that passes fails the
run. This check refuses an added id and an id pytest no longer collects.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from tests.helpers.node_test_known_failures import load_known_failures

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[1]
_LIST = Path(__file__).with_name("node_tests_known_failures.yaml")
_NODES = "src/omnimarket/nodes"
# The most the list may hold. Remove an id here when it leaves the list; never add one.
_MAY_FAIL: frozenset[str] = frozenset(
    {
        "src/omnimarket/nodes/node_floor_fill_owner_count_compute/tests/test_floor_fill_owner_count.py::test_overlay_a_missing_overlay_refuses_naming_the_setting",
        "src/omnimarket/nodes/node_floor_fill_scheduled_effect/tests/test_live_profile.py::test_live_golden_a_due_live_tick_writes_the_answer_row",
        "src/omnimarket/nodes/node_hook_delegate_effect/tests/test_hook_delegate.py::test_the_onex_beside_this_python_is_used_before_path",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/manual/engines/codex-host]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/manual/engines/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/manual/engines/tie-load]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/manual/engines/two-claude]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/manual/mixed/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/manual/overcap/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/parent/engines/codex-host]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/parent/engines/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/parent/engines/tie-load]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/parent/engines/two-claude]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/parent/mixed/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/parent/overcap/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/approved/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/engines/claude-only-small]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/engines/codex-host]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/engines/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/engines/tie-load]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/engines/two-claude]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/mixed/codex-only]",
        "src/omnimarket/nodes/node_lab_fill_orchestrator/tests/test_parity_lab_fill_js.py::test_parity_with_lab_fill_js[tick/dispatch/project/overcap/codex-only]",
        "src/omnimarket/nodes/node_swarm_fleet_discovery_effect/tests/test_handler_swarm_fleet_discovery.py::test_default_env_resolves_canonical_open_router_api_key",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_case_holds[error_spool_is_down]",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_case_holds[golden_claim_row_is_taken_in]",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_kept_receipts_are_the_fresh_proof",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_named_break_turns_the_case_red[error_spool_is_down-DROP_TERMINAL_PUBLISH]",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_named_break_turns_the_case_red[error_spool_is_down-WRONG_CORRELATION_ID]",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_named_break_turns_the_case_red[golden_claim_row_is_taken_in-DROP_TERMINAL_PUBLISH]",
        "src/omnimarket/nodes/node_work_ledger_emit_effect/tests/test_chain_scenarios.py::test_the_named_break_turns_the_case_red[golden_claim_row_is_taken_in-WRONG_CORRELATION_ID]",
    }
)


def _problems(listed: list[dict[str, str]], ceiling: frozenset[str]) -> list[str]:
    """Why ``listed`` is not the ceiling, or an entry of it is not complete."""
    problems: list[str] = []
    ids = [entry.get("id", "") for entry in listed]
    for entry in listed:
        test_id, node = entry.get("id", ""), entry.get("node", "")
        if test_id not in ceiling:
            problems.append(f"{test_id}: added, and the list only shrinks")
        if not test_id.startswith(f"{_NODES}/{node}/tests/"):
            problems.append(f"{test_id}: is not a test of node {node!r}")
        if not entry.get("reason"):
            problems.append(f"{test_id}: has no reason")
    problems += [f"{i}: listed twice" for i in sorted(set(ids)) if ids.count(i) > 1]
    problems += [
        f"{i}: no longer listed, so remove it from the ceiling too"
        for i in sorted(ceiling - set(ids))
    ]
    return problems


def _pytest(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(_REPO)}
    env.pop("PYTEST_ADDOPTS", None)
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args, "-p", "no:cacheprovider"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=240,
    )


def _not_collected(ids: list[str]) -> list[str]:
    """The listed ids pytest no longer collects."""
    files = sorted({i.split("::", 1)[0] for i in ids})
    run = _pytest(_REPO, *files, "--collect-only", "-q", "--no-cov", "-n", "0")
    collected = set(run.stdout.splitlines())
    return [i for i in ids if i not in collected]


def test_the_list_only_shrinks() -> None:
    assert _problems(load_known_failures(_LIST), _MAY_FAIL) == []


def test_every_listed_id_is_still_collected() -> None:
    assert _not_collected([e["id"] for e in load_known_failures(_LIST)]) == []


def test_the_root_conftest_marks_a_listed_id_expected_to_fail() -> None:
    test_id = load_known_failures(_LIST)[0]["id"]
    run = _pytest(_REPO, test_id, "-q", "--no-cov", "-n", "0")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 xfailed" in run.stdout


def _node_test_files(root: Path) -> set[str]:
    """Every node test file, found by this module's own search.

    Searches ``root / _NODES / <node> / tests`` at any depth for
    ``test_*.py`` and ``*_test.py`` files, returning POSIX paths
    relative to ``root``. Deliberately does not use any planner
    function, so a planner that misses a node directory is caught.
    """
    found: set[str] = set()
    for tests_dir in sorted((root / _NODES).glob("*/tests")):
        if not tests_dir.is_dir():
            continue
        for pattern in ("test_*.py", "*_test.py"):
            for path in tests_dir.rglob(pattern):
                if path.is_file():
                    found.add(path.relative_to(root).as_posix())
    return found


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
    """The union of all shards of a full run planned for ``root``."""
    _, _, shards = _planner()._plan(
        root, _REPO / "config" / "test_file_durations.json", 20
    )
    return {name for shard in shards for name in shard}


def _in_no_shard(found: set[str], planned: set[str]) -> list[str]:
    return [f"{name}: in no shard of a full run" for name in sorted(found - planned)]


def test_every_node_test_file_is_in_a_shard_of_a_full_run() -> None:
    assert _node_test_files(_REPO)
    assert _in_no_shard(_node_test_files(_REPO), _planned(_REPO)) == []


# --- planted cases: each must be reported ----------------------------------------------


def _entry(name: str) -> dict[str, str]:
    node = "node_planted"
    return {"id": f"{_NODES}/{node}/tests/{name}", "node": node, "reason": "planted"}


def test_a_planted_extra_id_is_reported() -> None:
    listed = [*load_known_failures(_LIST), _entry("test_x.py::test_extra")]
    assert _problems(listed, _MAY_FAIL) == [
        f"{_NODES}/node_planted/tests/test_x.py::test_extra: "
        "added, and the list only shrinks"
    ]


def test_a_planted_stale_id_is_reported() -> None:
    stale = f"{load_known_failures(_LIST)[0]['id']}_gone"
    assert _not_collected([stale]) == [stale]


@pytest.mark.parametrize(
    ("body", "returncode", "word"),
    [("assert True", 1, "XPASS(strict)"), ("assert False", 0, "1 xfailed")],
    ids=["passing-id-fails-the-run", "failing-id-is-expected"],
)
def test_a_planted_listed_id(
    tmp_path: Path, body: str, returncode: int, word: str
) -> None:
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (tmp_path / "test_planted.py").write_text(
        f"def test_it():\n    {body}\n", encoding="utf-8"
    )
    (tmp_path / "list.yaml").write_text(
        yaml.safe_dump(
            {"known_failures": [{"id": "test_planted.py::test_it", "reason": "p"}]}
        ),
        encoding="utf-8",
    )
    (tmp_path / "conftest.py").write_text(
        "from pathlib import Path\n"
        "from tests.helpers.node_test_known_failures import (\n"
        "    load_known_failures,\n"
        "    mark_known_failures,\n"
        ")\n"
        "def pytest_collection_modifyitems(items):\n"
        "    listed = load_known_failures(Path(__file__).with_name('list.yaml'))\n"
        "    mark_known_failures(items, listed)\n",
        encoding="utf-8",
    )
    run = _pytest(tmp_path, "-q", "-rX")
    assert run.returncode == returncode, run.stdout + run.stderr
    assert word in run.stdout


def test_a_planted_node_test_file_in_no_shard_is_reported(tmp_path: Path) -> None:
    node_tests = tmp_path / _NODES / "node_planted" / "tests"
    node_tests.mkdir(parents=True)
    (node_tests / "test_planted.py").write_text(
        "def test_planted():\n    assert True\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert True\n", encoding="utf-8"
    )
    assert _in_no_shard(_node_test_files(tmp_path), {"tests/test_a.py"}) == [
        f"{_NODES}/node_planted/tests/test_planted.py: in no shard of a full run"
    ]
