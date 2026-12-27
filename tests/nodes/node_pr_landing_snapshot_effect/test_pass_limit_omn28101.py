# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pass holds its own time limit, counted from the start of the program (OMN-28101).

A limit held by the Job that runs the pass starts when the pod is placed, so late container starts
spend it before the program runs. The overlay declares the limit, no code or contract does, and ``main`` ends a pass that overruns it as a typed failure.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.cycle_interrupt import CycleInterrupted, interruptible
from omnimarket.nodes.node_pr_landing_snapshot_effect import runtime_snapshot
from omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.snapshot_ports import (
    InMemoryLandingSnapshotPublisher,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_snapshot_overlay import (
    OVERLAY_FILE_ENV,
    ModelSnapshotOverlay,
)
from tests.nodes.node_pr_landing_snapshot_effect.controller_inputs import (
    write_controller_state,
)
from tests.nodes.node_pr_landing_snapshot_effect.snapshot_inputs import overlay

pytestmark = pytest.mark.unit


def _pin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **changes: object) -> None:
    path = tmp_path / "overlay.yaml"
    body = {**overlay().model_dump(mode="json", exclude_unset=True), **changes}
    path.write_text(yaml.safe_dump(body), encoding="utf-8")
    monkeypatch.setenv(OVERLAY_FILE_ENV, str(path))


@pytest.mark.parametrize(
    ("changes", "expected"), [({"pass_limit_seconds": 7}, 7), ({}, 0)]
)
def test_the_limit_armed_is_the_overlays_and_none_is_written_in_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    changes: dict[str, object],
    expected: int,
) -> None:
    _pin(tmp_path, monkeypatch, **changes)
    armed: list[int] = []

    @contextmanager
    def recording(seconds: int) -> Iterator[None]:
        armed.append(seconds)
        yield

    monkeypatch.setattr(runtime_snapshot, "interruptible", recording)
    monkeypatch.setattr(
        runtime_snapshot, "run_once", lambda _o: (0, {"status": "recorded"})
    )
    assert runtime_snapshot.main([]) == 0
    assert armed == [expected]


def test_a_pass_over_its_limit_ends_as_a_typed_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _pin(tmp_path, monkeypatch, pass_limit_seconds=1)

    def hung(_overlay: ModelSnapshotOverlay) -> tuple[int, dict[str, object]]:
        time.sleep(5)
        return 0, {"status": "recorded"}

    monkeypatch.setattr(runtime_snapshot, "run_once", hung)
    code = runtime_snapshot.main(["--state-dir", str(tmp_path / "state")])
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (code, line["status"]) == (1, "cycle_deadline_exceeded"), line
    heartbeat = json.loads((tmp_path / "state" / "last-run.json").read_text())
    assert heartbeat["exit_code"] == 1


def test_a_pass_inside_its_limit_is_not_touched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _pin(tmp_path, monkeypatch, pass_limit_seconds=5)
    monkeypatch.setattr(
        runtime_snapshot, "run_once", lambda _o: (0, {"status": "recorded"})
    )
    assert runtime_snapshot.main([]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "recorded"


def test_a_cut_pass_closes_its_emission_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts_path, _, _ = write_controller_state(tmp_path)
    ov = ModelSnapshotOverlay.model_validate(
        {
            **overlay().model_dump(mode="json", exclude_unset=True),
            "backend": "redpanda",
            "bootstrap_servers": "broker.invalid:9092",
            "facts_path": str(facts_path),
            "watcher_state_path": str(tmp_path / "state.json"),
            "watcher_max_age_seconds": 900,
            "owner": "acme",
            "record_journal": str(tmp_path / "records.jsonl"),
            "emission_journal": str(tmp_path / "emissions.jsonl"),
            "record_max_bytes": 10_000_000,
        }
    )

    def hung(_self: object, _request: object) -> None:
        time.sleep(5)

    monkeypatch.setattr(runtime_snapshot.HandlerPrLandingSnapshot, "handle", hung)
    with pytest.raises(CycleInterrupted), interruptible(1):
        runtime_snapshot.run_once(ov, publisher=InMemoryLandingSnapshotPublisher())
    emitted = (tmp_path / "emissions.jsonl").read_text(encoding="utf-8")
    assert "cycle_deadline_exceeded" in emitted, emitted
