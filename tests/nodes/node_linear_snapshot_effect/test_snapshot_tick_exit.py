# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Eight tests for the linear-snapshot tick exit: the tick judges the work, not the node status alone."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest

from omnimarket.nodes.node_linear_snapshot_effect.models.model_linear_snapshot import (
    ModelLinearSnapshotResult,
)
from omnimarket.nodes.node_linear_snapshot_effect.runtime_linear_snapshot_tick import (
    main,
)

pytestmark = pytest.mark.unit

FAKE_KEY = "lin_api_FAKE_SECRET_KEY_000"
NOW = datetime(2026, 7, 15, 12, 0, 0, tzinfo=UTC)
DATE_STAMP = "2026-07-15"
EXPECTED_FILENAME = f"linear-{DATE_STAMP}.json"

SnapshotStatus = Literal["written", "partial", "stale", "failed"]


def _make_result(
    status: SnapshotStatus = "written",
    path: str = "",
    issue_count: int = 3,
    reason: str = "",
) -> ModelLinearSnapshotResult:
    return ModelLinearSnapshotResult(
        status=status,
        path=path,
        issue_count=issue_count,
        with_description=1,
        reason=reason,
    )


def _write_snapshot_file(
    out_dir: Path,
    filename: str = EXPECTED_FILENAME,
    issues: list[dict[str, Any]] | None = None,
) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / filename
    doc: dict[str, Any] = {
        "operator": "fake-operator-id",
        "issues": issues if issues is not None else [{"id": "OMN-1"}],
    }
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def _argv(root_dir: Path, state_dir: Path, out_dir: Path | None = None) -> list[str]:
    argv = ["--omni-home", str(root_dir), "--state-dir", str(state_dir)]
    return [*argv, "--out-dir", str(out_dir)] if out_dir else argv


def test_success_returns_zero_and_prints_ok(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    snap_path = _write_snapshot_file(out_dir)
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(status="written", path=str(snap_path), issue_count=5)

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert (
        captured.out
        == f"linear-snapshot-job | ok issues=5 path={snap_path} status=written\n"
    )


def test_stale_status_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    snap_path = _write_snapshot_file(out_dir)
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(
            status="stale", path=str(snap_path), issue_count=3, reason="too old"
        )

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "linear-snapshot-job | failed reason:" in captured.err


def test_failed_status_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(
            status="failed", path="", issue_count=0, reason="connection refused"
        )

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "linear-snapshot-job | failed reason:" in captured.err


def test_file_missing_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)
    state_dir = tmp_path / "state"
    missing = out_dir / EXPECTED_FILENAME

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(status="written", path=str(missing), issue_count=2)

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "linear-snapshot-job | failed reason:" in captured.err


def test_wrong_date_file_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    wrong_path = _write_snapshot_file(out_dir, filename="linear-2025-01-01.json")
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(status="written", path=str(wrong_path), issue_count=1)

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "linear-snapshot-job | failed reason:" in captured.err


def test_empty_issues_returns_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    snap_path = _write_snapshot_file(out_dir, issues=[])
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(status="written", path=str(snap_path), issue_count=0)

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert "linear-snapshot-job | failed reason:" in captured.err


def test_no_key_for_the_real_node_returns_one_and_names_no_secret(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LINEAR_API_KEY", raising=False)
    out_dir = tmp_path / "out"
    state_dir = tmp_path / "state"
    rc = main(_argv(tmp_path, state_dir, out_dir), now=NOW)
    captured = capsys.readouterr()
    assert rc == 1
    assert "linear-snapshot-job | failed reason:" in captured.err
    doc = json.loads((state_dir / "last-run.json").read_text(encoding="utf-8"))
    assert doc["outcome"] == "failed"
    assert not (out_dir / EXPECTED_FILENAME).exists()


def test_out_dir_defaults_to_the_plans_today_directory_of_the_registry_root(
    tmp_path: Path,
) -> None:
    seen: list[str] = []

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        seen.append(d)
        return _make_result(status="failed", reason="seen")

    main(_argv(tmp_path, tmp_path / "state"), snapshot=fake_snapshot, now=NOW)
    assert seen == [str(tmp_path / ".claude_scratch/plans-today")]


def test_secret_never_appears_in_output_or_last_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    snap_path = _write_snapshot_file(out_dir)
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(status="written", path=str(snap_path), issue_count=2)

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert FAKE_KEY not in captured.out
    assert FAKE_KEY not in captured.err
    last_run = state_dir / "last-run.json"
    assert last_run.exists()
    content = last_run.read_text(encoding="utf-8")
    assert FAKE_KEY not in content


def test_last_run_json_records_outcome(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out_dir = tmp_path / "out"
    snap_path = _write_snapshot_file(out_dir)
    state_dir = tmp_path / "state"

    def fake_snapshot(d: str) -> ModelLinearSnapshotResult:
        return _make_result(status="written", path=str(snap_path), issue_count=4)

    rc = main(
        _argv(tmp_path, state_dir, out_dir),
        snapshot=fake_snapshot,
        now=NOW,
    )
    assert rc == 0
    last_run = state_dir / "last-run.json"
    assert last_run.exists()
    doc = json.loads(last_run.read_text(encoding="utf-8"))
    assert doc["outcome"] == "ok"
    assert isinstance(doc["reason"], str)
