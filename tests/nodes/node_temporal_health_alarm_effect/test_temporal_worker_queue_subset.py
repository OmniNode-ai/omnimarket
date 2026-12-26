# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Temporal worker supervisor serves a named subset of its declared task queues (OMN-27939).

A host serving part of the queues lets the worker move to another runtime one queue at a time. With no subset the
supervisor serves every declared queue and its start line is the one recorded here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_temporal_health_alarm_effect import (
    runtime_temporal_worker as worker,
)

ALL_MODULES = [
    "omnimarket.nodes.node_prove_running_workflow",
    "omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read_worker",
    "omnimarket.nodes.node_sprint_closer_effect",
    "omnimarket.nodes.node_worktree_prune_temporal_effect",
    "omnimarket.nodes.node_lab_fill_temporal_effect",
    "omnimarket.nodes.node_item_owner_dispatch_effect.runtime_item_owner_worker",
    "omnimarket.nodes.node_floor_fill_temporal_workflow",
    "omnimarket.nodes.node_landing_temporal_workflow",
]
ALL_QUEUES = [
    "onex-prove-running",
    "onex-merged-change-runner-read",
    "onex-sprint-closer",
    "onex-worktree-prune",
    "onex-fill-tick",
    "onex-item-owner",
    "onex-floor-fill",
    "onex-landing-pass",
]
SUBSET = ["onex-sprint-closer", "onex-floor-fill"]


def _carry(project: Path, module: str) -> None:
    parts = module.split(".")
    base = project / "src" / Path(*parts[:-1])
    base.mkdir(parents=True, exist_ok=True)
    if parts[-1].startswith("runtime_"):
        (base / f"{parts[-1]}.py").write_text("", encoding="utf-8")
    else:
        (base / parts[-1]).mkdir(exist_ok=True)


@pytest.fixture
def unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    for module in ALL_MODULES:
        _carry(tmp_path, module)
    monkeypatch.setenv("ONEX_TEMPORAL_WORKER_PROJECT", str(tmp_path))
    monkeypatch.delenv("ONEX_TEMPORAL_ADDRESS", raising=False)
    monkeypatch.delenv("ONEX_TEMPORAL_NAMESPACE", raising=False)
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    return tmp_path


def _run(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> tuple[int, list[list[str]], dict[str, object]]:
    started: list[list[str]] = []

    def fake_supervise(commands: list[list[str]], *_a: object, **_k: object) -> int:
        started.extend(commands)
        return 0

    monkeypatch.setattr(worker, "supervise", fake_supervise)
    code = worker.main(argv)
    out = capsys.readouterr().out.strip().splitlines()
    return code, started, json.loads(out[0]) if out else {}


def _modules(commands: list[list[str]]) -> list[str]:
    return [c[c.index("-m") + 1] for c in commands]


@pytest.mark.unit
def test_temporal_worker_serves_only_named_queues(
    unit: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, started, line = _run(
        monkeypatch, capsys, ["--queues", ",".join(SUBSET), "--omni-home", "/omni"]
    )
    assert code == 0
    assert _modules(started) == [ALL_MODULES[2], ALL_MODULES[6]]
    assert line["left_out"] == [q for q in ALL_QUEUES if q not in SUBSET]
    assert line["served"] == SUBSET


@pytest.mark.unit
def test_temporal_worker_refuses_unknown_queue(
    unit: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, started, line = _run(
        monkeypatch, capsys, ["--queues", "onex-sprint-closer,onex-nope"]
    )
    assert code != 0
    assert started == []
    assert line["error"] == "UnknownQueueError"
    assert line["unknown"] == ["onex-nope"]
    with pytest.raises(worker.UnknownQueueError):
        worker.select_queues(worker.worker_settings(), ["onex-nope"])


@pytest.mark.unit
def test_temporal_worker_default_serves_all_queues(
    unit: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, started, line = _run(monkeypatch, capsys, ["--omni-home", "/omni"])
    assert code == 0
    assert _modules(started) == ALL_MODULES
    # The recorded start line: only "start" and "skipped", no subset keys.
    assert list(line) == ["start", "skipped"]
    assert line["skipped"] == []
    start = line["start"]
    assert isinstance(start, list)
    assert len(start) == 8
