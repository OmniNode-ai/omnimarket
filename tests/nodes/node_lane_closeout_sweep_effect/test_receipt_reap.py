# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The sweep ends a remote-lane receipt whose runner died after placement (OMN-23404)."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.models.lane_closeout.model_lane_closeout_sweep_request import (
    ModelLaneCloseoutSweepRequest,
)
from omnimarket.models.lane_closeout.model_lane_closeout_sweep_result import (
    ModelLaneCloseoutSweepResult,
)
from omnimarket.nodes.node_lane_closeout_sweep_effect.handlers.handler_lane_closeout_sweep import (
    HandlerLaneCloseoutSweep,
)
from tests.nodes.node_lane_closeout_sweep_effect.test_golden_chain_lane_closeout_sweep import (
    NOW,
    request,
    settings,
)

pytestmark = pytest.mark.unit

LANE = "q-lane-1a2b"
RUN = f"rlane-{LANE}-a1b2c3"
DEAD_PID = 4_000_001
LIVE_PID = 4_000_002
REUSED_PID = 4_000_003
LIVE_COMMAND = f"python -m onex_remote_lane run --lane {LANE}"
OLD = NOW - 3600


def stamp(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def runner_command(pid: int) -> str | None:
    return {
        LIVE_PID: LIVE_COMMAND,
        REUSED_PID: "/usr/bin/sleep 100",
    }.get(pid)


def sweep_request(tmp_path: Path, **over: object) -> ModelLaneCloseoutSweepRequest:
    receipts = settings(tmp_path).model_copy(
        update={"receipts_root": str(tmp_path / "receipts")}
    )
    return request(tmp_path, settings=receipts, **over)


def receipt(
    tmp_path: Path,
    run: str = RUN,
    *,
    pid: int | None = DEAD_PID,
    status: str = "running",
    final: bool = False,
    started: float = OLD,
    suffix: str = ".json",
) -> Path:
    directory = tmp_path / "receipts" / LANE
    directory.mkdir(parents=True, exist_ok=True)
    body: dict[str, object] = {
        "run_id": run,
        "lane": LANE,
        "status": status,
        "final": final,
        "started_at": stamp(started),
    }
    if pid is not None:
        body["pid"] = pid
    path = directory / f"{run}{suffix}"
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    return path


def sweep(tmp_path: Path, **over: object) -> ModelLaneCloseoutSweepResult:
    return HandlerLaneCloseoutSweep(runner_command=runner_command).handle(
        sweep_request(tmp_path, **over)
    )


def test_a_dead_runner_receipt_is_ended_with_the_newest_mtime(tmp_path: Path) -> None:
    path = receipt(tmp_path)
    log = path.with_suffix(".log.jsonl")
    out = path.with_suffix(".out")
    log.write_text("{}\n", encoding="utf-8")
    out.write_text("x\n", encoding="utf-8")
    os.utime(path, (OLD, OLD))
    os.utime(log, (OLD + 100, OLD + 100))
    os.utime(out, (OLD + 500, OLD + 500))

    result = sweep(tmp_path)

    body = json.loads(path.read_text(encoding="utf-8"))
    assert body["status"] == "runner-lost"
    assert body["final"] is True
    assert body["exit_code"] == 70
    assert body["ended_at"] == stamp(OLD + 500)
    assert str(DEAD_PID) in body["error"]
    assert body["lane"] == LANE  # the rest of the receipt is kept
    assert result.receipts_lost == (RUN,)
    assert not list(path.parent.glob("*.tmp"))


def test_a_reused_pid_on_another_command_does_not_keep_the_receipt_alive(
    tmp_path: Path,
) -> None:
    path = receipt(tmp_path, pid=REUSED_PID, status="preparing")
    sweep(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["status"] == "runner-lost"


def test_a_live_runner_receipt_is_never_touched(tmp_path: Path) -> None:
    path = receipt(tmp_path, pid=LIVE_PID)
    before = path.read_bytes()
    result = sweep(tmp_path)
    assert path.read_bytes() == before
    assert result.receipts_lost == ()


def test_a_final_receipt_is_never_touched(tmp_path: Path) -> None:
    path = receipt(tmp_path, status="done", final=True)
    before = path.read_bytes()
    result = sweep(tmp_path)
    assert path.read_bytes() == before
    assert result.receipts_lost == ()


def test_read_mode_names_the_lost_receipt_and_changes_nothing(tmp_path: Path) -> None:
    path = receipt(tmp_path)
    before = path.read_bytes()
    result = sweep(tmp_path, read_only=True)
    assert path.read_bytes() == before
    assert result.receipts_lost == (RUN,)


def test_job_and_finished_files_are_skipped(tmp_path: Path) -> None:
    job = receipt(tmp_path, suffix=".job.json")
    finished = receipt(tmp_path, suffix=".finished.json")
    before = (job.read_bytes(), finished.read_bytes())
    sweep(tmp_path)
    assert (job.read_bytes(), finished.read_bytes()) == before


def test_a_young_receipt_and_a_receipt_with_no_pid_wait(tmp_path: Path) -> None:
    young = receipt(tmp_path, started=NOW - 60)
    no_pid = receipt(tmp_path, run="rlane-q-lane-1a2b-d4e5f6", pid=None)
    before = (young.read_bytes(), no_pid.read_bytes())
    result = sweep(tmp_path)
    assert (young.read_bytes(), no_pid.read_bytes()) == before
    assert result.receipts_lost == ()


def _spy_read_text(monkeypatch: pytest.MonkeyPatch, target: Path) -> list[Path]:
    opened: list[Path] = []
    original = Path.read_text

    def spy(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == target:
            opened.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    return opened


def test_a_final_receipt_is_opened_once_and_memoised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = receipt(tmp_path, status="done", final=True)
    opened = _spy_read_text(monkeypatch, path)
    sweep(tmp_path)
    assert len(opened) == 1
    sweep(tmp_path)
    assert len(opened) == 1
    memo = Path(sweep_request(tmp_path).state_dir) / "receipts-final.txt"
    assert memo.read_text(encoding="utf-8").splitlines() == [
        path.relative_to(tmp_path / "receipts").as_posix()
    ]


def test_a_non_final_live_receipt_is_opened_on_every_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = receipt(tmp_path, pid=LIVE_PID)
    opened = _spy_read_text(monkeypatch, path)
    sweep(tmp_path)
    sweep(tmp_path)
    assert len(opened) == 2


def test_a_read_only_sweep_writes_no_memo(tmp_path: Path) -> None:
    receipt(tmp_path, status="done", final=True)
    sweep(tmp_path, read_only=True)
    assert not (Path(sweep_request(tmp_path).state_dir) / "receipts-final.txt").exists()
