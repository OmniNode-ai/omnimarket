# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A dry hourly tick with a command behind it starts no model and keeps no result (OMN-28598)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_hourly_tick_effect import runtime_hourly_tick_cli as cli
from omnimarket.nodes.node_hourly_tick_effect.models.model_hourly_tick import (
    ModelHourlyTickRequest,
    ModelHourlyTickResult,
    ModelSweepRequest,
    ModelTickState,
)

STATE = ModelTickState(
    now="2026-12-14T21:40:00Z",
    prev="2026-12-14T20:40:00Z",
    sweepSince="2026-12-14T20:40:00Z",
    rows=1,
    terminal=0,
    lanes="none",
    ledgerTotal=1,
    tail=["x"],
)


def asking_for_a_sweep(request: ModelHourlyTickRequest) -> ModelHourlyTickResult:
    """A forced answer: it asks for a sweep whatever the request says."""
    return ModelHourlyTickResult(
        correlation_id=request.correlation_id,
        state=STATE,
        checkpoint_line="c",
        completion_line="",
        window={"from": STATE.prev, "to": STATE.now},
        sweep_since=STATE.sweep_since,
        ledger_rows=1,
        terminal_rows=0,
        terminal_lanes="none",
        ledger_total_control=1,
        facts_source="test",
        dry_run=request.dry_run,
        sweep_skipped=False,
        sweep_request=ModelSweepRequest(since=STATE.sweep_since, facts="f"),
        phase="prepared",
        degraded=False,
        held_class=None,
        readbacks={},
    )


class Recorder:
    def __init__(self, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = home
        self.starts: list[list[str]] = []
        monkeypatch.setenv("OMNI_HOME", str(home))
        monkeypatch.setattr(cli, "dispatch", lambda r, _root: asking_for_a_sweep(r))
        monkeypatch.setattr(
            cli.os, "execvp", lambda _file, argv: self.starts.append(list(argv))
        )

    def kept(self) -> list[Path]:
        return [p for p in self.home.rglob("*") if p.is_file()]


@pytest.mark.parametrize(
    "argv",
    [
        ["--fire-id", "f1", "--dry-run"],
        ["--fire-id", "f1", "--request-json", '{"dry_run": true, "fire_id": "f1"}'],
    ],
    ids=["flag", "json-alone"],
)
def test_dry_tick_starts_nothing(
    argv: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    recorder = Recorder(tmp_path, monkeypatch)
    assert cli.main([*argv, "--then", "model", "-p"]) == 0
    assert recorder.starts == []
    assert recorder.kept() == []
    assert "dry run: no model started" in capsys.readouterr().out


def test_a_live_tick_with_the_same_answer_starts_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorder = Recorder(tmp_path, monkeypatch)
    assert cli.main(["--fire-id", "f1", "--then", "model", "-p"]) == 0
    assert recorder.starts == [["model", "-p"]]
    assert len(recorder.kept()) == 1
