# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""omnimarket runs omnibase_core's handler-di-gate, and the gate refuses a self-built handler.

The tests read the hook's own pin and arguments from ``.pre-commit-config.yaml`` and run the
core runtime at that pin on a fixture module, the way the hook does. Before the wiring there is
no such hook block, so every test here fails; the pinned core carries the call-site rule.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
BASELINE_ARGS = ["--baseline", ".onex_ratchets/handler_di_baseline.txt"]
RUNTIME = "omnibase_core.nodes.node_handler_di_check_effect.runtime_handler_di_check"

SELF_BUILT = """\
from omnibase_core.handlers.handler_delegation import HandlerDelegation


class Poller:
    def __init__(self) -> None:
        self._handler = HandlerDelegation()

    def poll(self) -> None:
        self._handler.handle(None)
"""

INJECTED = """\
from omnibase_core.handlers.handler_delegation import HandlerDelegation


class Poller:
    def __init__(self, handler: HandlerDelegation) -> None:
        self._handler = handler

    def poll(self) -> None:
        self._handler.handle(None)
"""


def _gate_hook() -> tuple[str, dict[str, Any]]:
    config = yaml.safe_load((REPO_ROOT / ".pre-commit-config.yaml").read_text())
    for repo in config["repos"]:
        if str(repo.get("repo", "")).endswith("/omnibase_core"):
            for hook in repo["hooks"]:
                if hook["id"] == "handler-di-gate":
                    return str(repo["rev"]), hook
    pytest.fail("handler-di-gate is not wired in .pre-commit-config.yaml")


def _run_gate(tmp_path: Path, source: str) -> subprocess.CompletedProcess[str]:
    rev, _ = _gate_hook()
    module = tmp_path / "poller.py"
    module.write_text(source)
    empty_baseline = tmp_path / "baseline.txt"
    empty_baseline.write_text("")
    return subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--with",
            f"omnibase-core @ git+https://github.com/OmniNode-ai/omnibase_core@{rev}",
            "python",
            "-m",
            RUNTIME,
            "--repo-root",
            str(tmp_path),
            "--baseline",
            str(empty_baseline),
            str(module),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=540,
    )


def test_handler_di_gate_is_wired_with_the_shrink_only_baseline() -> None:
    _, hook = _gate_hook()
    assert hook.get("args") == BASELINE_ARGS
    assert (REPO_ROOT / ".onex_ratchets" / "handler_di_baseline.txt").is_file()
    ci = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert RUNTIME in ci, "ci.yml does not run the handler DI check"


def test_handler_di_refuses_self_built(tmp_path: Path) -> None:
    result = _run_gate(tmp_path, SELF_BUILT)
    assert result.returncode == 1, result.stderr
    assert "call_site_construction" in result.stderr, result.stderr


def test_handler_di_accepts_injected(tmp_path: Path) -> None:
    result = _run_gate(tmp_path, INJECTED)
    assert result.returncode == 0, result.stderr


BASELINED_FILES = (
    "src/omnimarket/nodes/node_closer_orphan_claim_compute/__main__.py",
    "src/omnimarket/nodes/node_lab_fill_temporal_effect/handlers/queue_intake.py",
    "src/omnimarket/nodes/node_boot_hotload_prove_running_compute/node.py",
    "src/omnimarket/nodes/node_heavy_work_guard_compute/handlers/heavy_work_decision.py",
    "src/omnimarket/nodes/node_landing_temporal_workflow/runtime_landing_temporal.py",
    "src/omnimarket/nodes/node_morning_tick_verdict_compute/node.py",
    "src/omnimarket/nodes/node_morning_tick_verdict_effect/handlers/handler_morning_tick_verdict_run.py",
    "src/omnimarket/nodes/node_morning_tick_verdict_effect/runtime_morning_tick_verdict.py",
    "src/omnimarket/nodes/node_prrp_snapshot_publish_effect/handlers/handler_prrp_snapshot_fetch.py",
)


def _check_repository_files(names: tuple[str, ...], baseline: Path) -> None:
    paths = [REPO_ROOT / name for name in names]
    assert all(path.is_file() for path in paths), [
        path for path in paths if not path.is_file()
    ]
    rev, _ = _gate_hook()
    result = subprocess.run(
        [
            "uv",
            "run",
            "--no-project",
            "--with",
            f"omnibase-core @ git+https://github.com/OmniNode-ai/omnibase_core@{rev}",
            "python",
            "-m",
            RUNTIME,
            "--repo-root",
            str(REPO_ROOT),
            "--baseline",
            str(baseline),
            *map(str, paths),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=540,
    )
    assert result.returncode == 0, result.stderr


def test_handler_di_baseline_covers_files_added_by_dev() -> None:
    _check_repository_files(
        BASELINED_FILES, REPO_ROOT / ".onex_ratchets/handler_di_baseline.txt"
    )


def test_handler_di_baseline_names_only_files_that_exist() -> None:
    """A renamed or deleted file leaves its baseline entry behind and the moved file fails the gate.

    The baseline keys files by path, so a node rename (OMN-25070 moved node_baseline_capture to
    node_baseline_probe_capture) must move the entries in the same change, or the gate reports
    the file at its new path as a new finding and every open pull request goes red on lint.
    """
    baseline = REPO_ROOT / ".onex_ratchets" / "handler_di_baseline.txt"
    entries = [
        line.rsplit(" ", 1)[0]
        for line in baseline.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    missing = [path for path in entries if not (REPO_ROOT / path).is_file()]
    assert not missing, f"baseline entries for files that do not exist: {missing}"


def test_shipped_callers_have_no_handler_di_exemptions(tmp_path: Path) -> None:
    """These callers outside the CI src/ glob must pass Core with no allowance."""
    empty = tmp_path / "empty.txt"
    empty.write_text("")
    _check_repository_files(
        (
            "benchmarks/delegation_false_pass_growth/draw_manifest.py",
            "benchmarks/delegation_false_pass_growth/readout.py",
            "benchmarks/delegation_ladder/build_bundles.py",
            "benchmarks/delegation_ladder/scorers.py",
            "scripts/ci/aggregate_coverage_artifacts.py",
            "scripts/ci/check_wire_compatibility.py",
            "scripts/ci/detect_test_paths.py",
            "scripts/ci/run_contract_sweep_gate.py",
            "scripts/ci/run_coverage_sweep_gate.py",
            "scripts/hooks/pytest_full_suite_host_guard.py",
            "scripts/lane_liveness_reader.py",
            "scripts/proof_of_life_overseer_verifier.py",
            "scripts/proof_of_life_seam_parallel.py",
            "scripts/run_context_roi_battery.py",
            "scripts/run_orchestrated_merge_sweep_workflow.py",
        ),
        empty,
    )


def test_shipped_r6_fixture_retains_its_prompt_and_scorer_bytes() -> None:
    """Read the frozen pre-fix test as data without executing the benchmark."""
    from benchmarks.delegation_ladder import build_bundles, scorers

    fixtures = build_bundles.FIXTURES
    bundle = json.loads((build_bundles.BUNDLES / "R6-03.json").read_text())
    config = bundle["scorer_config"]
    logical = config["focused_test_file"]
    assert logical == "r6_03_test.py"
    assert not (fixtures / logical).exists()
    original = (fixtures / f"{logical}.txt").read_bytes()
    assert hashlib.sha256(original).hexdigest() == (
        "8dcc99809aa92d29ab5bc8ec9345f95a94caa1ca5f9cc621cbb2ec5e99b90364"
    )
    task = next(item for item in build_bundles.r6() if item["task_id"] == "R6-03")
    assert task["prompt"] == bundle["prompt"]
    assert original in bundle["prompt"].encode()
    focused = scorers._fixture_text(
        config, fixtures, "focused_test_file", "focused_test_text"
    )
    assert focused.encode() == original
