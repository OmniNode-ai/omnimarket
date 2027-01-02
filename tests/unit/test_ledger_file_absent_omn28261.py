# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""With no ledger file on disk, each reader handed its path answers from the work-ledger reader (OMN-28261).

A reader that does not answer is a typed refusal and no file is opened in its place. The readers that only
served the file (the parity receipt writer and the locked file append) are deleted.
"""

from __future__ import annotations

import base64
import importlib.util
import io
import tarfile
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.handlers import claim_index
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.models.liveness.model_automation_liveness_deadman import (
    EnumDeadmanPhase,
    ModelDeadmanEpisodeKey,
)
from omnimarket.nodes.node_automation_liveness_deadman_effect.handlers.ledger_appender import (
    LedgerCommandAppender,
)
from omnimarket.nodes.node_board_truth_reconcile_effect.handlers.handler_board_truth_reconcile import (
    HandlerBoardTruthReconcile,
)
from omnimarket.nodes.node_board_truth_reconcile_effect.models.model_board_reconcile_input import (
    ModelBoardReconcileInput,
)
from omnimarket.nodes.node_claude_token_pool_effect.handlers.handler_pool_steering import (
    HandlerPoolSteering,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelRotationSteering,
)
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools import (
    catalog,
    local_reads,
)
from omnimarket.nodes.node_morning_ground_state_orchestrator.tools.context import (
    ModelMorningToolContext,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.orchestration.ledger_snapshot import (
    LedgerSnapshotError,
    build_ledger_snapshot,
)
from omnimarket.nodes.node_remote_lane_stop_effect.protocols.local_remote_lane_stop_adapters import (
    LocalStopLedger,
)
from omnimarket.nodes.node_remote_lane_stop_effect.protocols.protocol_remote_lane_stop import (
    RemoteLaneStopPortError,
)
from omnimarket.nodes.node_triage_fences_effect import (
    runtime_triage_fences_cli as cli,
)
from omnimarket.nodes.node_triage_fences_effect.handlers.handler_triage_fences import (
    HandlerTriageFences,
)
from omnimarket.nodes.node_triage_fences_effect.models.model_triage_fences_options import (
    ModelTriageFencesOptions,
)
from omnimarket.nodes.node_triage_fences_effect.models.model_triage_fences_overlay import (
    ModelTriageFencesOverlay,
)

pytestmark = pytest.mark.unit


def _stamp(minutes_ago: int = 5) -> str:
    moment = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


CLAIM = f"{_stamp()} | CLAIM | lane=lane-a | ticket=OMN-1 | login=acct-a | x"


@pytest.fixture(autouse=True)
def _times_of_this_test() -> None:
    """Take the time when the test runs: one taken at load ages past the limit."""
    global CLAIM
    CLAIM = f"{_stamp()} | CLAIM | lane=lane-a | ticket=OMN-1 | login=acct-a | x"


class Rows:
    def __init__(self, *rows: str) -> None:
        self.rows = rows
        self.readers: list[str] = []

    def __call__(self, reader: str, since: datetime, **_: object) -> tuple[str, ...]:
        self.readers.append(reader)
        return self.rows


def _refuse(*_: object, **__: object) -> tuple[str, ...]:
    raise LedgerRowsUnreadableError("the rows loader exited 69")


@pytest.fixture
def absent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ledger path with no file, and every file open under its directory refused."""
    ledger = tmp_path / "ledger" / "rows.md"
    real_open = io.open

    def guarded(file: object, *args: object, **kwargs: object) -> object:
        if str(ledger.parent) in str(file):
            raise AssertionError(f"a ledger file was opened: {file}")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(io, "open", guarded)
    monkeypatch.setattr("builtins.open", guarded)
    return ledger


def _morning(absent: Path, rows: object) -> ModelMorningToolContext:
    return ModelMorningToolContext.model_construct(ledger_path=absent, rows_reader=rows)


def _triage(absent: Path, tmp_path: Path, rows: object) -> HandlerTriageFences:
    overlay = ModelTriageFencesOverlay(
        stale_after_minutes=2880,
        pr_window_hours=6,
        repos=("omnimarket",),
        receipt_dir=tmp_path / "receipts",
        running_receipt_max_age_minutes=240,
        watcher_state=None,
    )
    return HandlerTriageFences(
        ModelTriageFencesOptions(ledger=absent),
        overlay,
        receipt_reader=lambda *_: ((), ()),
        rows_reader=rows,
    )


def _steering(rows: object) -> HandlerPoolSteering:
    return HandlerPoolSteering(
        steering=ModelRotationSteering(
            enabled=True,
            verdict_argv=("verdict",),
            verdict_timeout_seconds=1,
            open_claim_max_age_seconds=3600,
        ),
        rows_reader=rows,
        run=lambda *_: (0, '{"drain_labels": []}'),
    )


def test_ledger_file_absent_deadman_finds_the_row_through_the_reader() -> None:
    key = ModelDeadmanEpisodeKey(episode_id=uuid4(), phase=next(iter(EnumDeadmanPhase)))
    row = f"2026-12-01T00:00:00Z | STATUS | episode={key.episode_id} | phase={key.phase.value} | x"
    appender = LedgerCommandAppender(("append",), rows_reader=Rows(row))
    assert appender.find_line(key) == "ledger:2026-12-01T00:00:00Z"
    with pytest.raises(LedgerRowsUnreadableError):
        LedgerCommandAppender(("append",), rows_reader=_refuse).find_line(key)


def _board(rows: object) -> HandlerBoardTruthReconcile:
    handler = HandlerBoardTruthReconcile()
    handler.rows_reader = rows
    return handler


def test_ledger_file_absent_board_truth_merges_reader_claims(absent: Path) -> None:
    request = ModelBoardReconcileInput(
        correlation_id=uuid4(),
        tickets=(),
        ledger_window_hours=24,
        evaluated_at=datetime.now(UTC),
        staleness_days=7,
    )
    out = _board(Rows(CLAIM)).handle(request)
    assert out.summary.ledger_claims_parsed == 1
    with pytest.raises(LedgerRowsUnreadableError):
        _board(_refuse).handle(request)


def test_ledger_file_absent_pool_steering_counts_reader_claims(absent: Path) -> None:
    steer = _steering(Rows(CLAIM)).handle()
    assert steer is not None
    assert [(c.label, c.lanes) for c in steer.lane_counts] == [("acct-a", 1)]
    with pytest.raises(LedgerRowsUnreadableError):
        _steering(_refuse).handle()


def test_ledger_file_absent_morning_tools_answer_from_the_reader(absent: Path) -> None:
    ctx = _morning(absent, Rows(CLAIM))
    lane_rows = catalog.ledger_lane_rows(
        ctx, catalog.ModelLedgerLaneRowsInput(lanes=["lane-a"], since_hours=24)
    )
    assert len(lane_rows["rows"]) == 1
    claims = local_reads.ledger_open_claims(
        ctx, local_reads.ModelSinceHoursInput(since_hours=24)
    )
    assert claims["open_claims_total"] == 1
    with pytest.raises(LedgerRowsUnreadableError):
        local_reads.ledger_open_claims(
            _morning(absent, _refuse),
            local_reads.ModelSinceHoursInput(since_hours=24),
        )


def test_ledger_file_absent_lane_start_snapshot_holds_reader_rows(
    absent: Path,
) -> None:
    snap = build_ledger_snapshot(absent, rows_reader=Rows(CLAIM))
    raw = io.BytesIO(base64.b64decode(snap.content))
    with tarfile.open(fileobj=raw, mode="r:gz") as tar:
        member = tar.extractfile(absent.name)
        assert member is not None
        assert member.read() == f"{CLAIM}\n".encode()
    with pytest.raises(LedgerSnapshotError):
        build_ledger_snapshot(absent, rows_reader=_refuse)


def test_ledger_file_absent_lane_stop_reads_the_lane_rows(absent: Path) -> None:
    assert LocalStopLedger(rows_reader=Rows(CLAIM)).read_rows("lane-a") == CLAIM
    with pytest.raises(RemoteLaneStopPortError):
        LocalStopLedger(rows_reader=_refuse).read_rows("lane-a")


def test_ledger_file_absent_triage_fences_from_the_reader(
    absent: Path, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_triage_fences_effect.models.model_triage_fences_request import (
        ModelTriageFencesRequest,
    )

    request = ModelTriageFencesRequest()
    answered = _triage(absent, tmp_path, Rows(CLAIM)).handle(request)
    assert answered.report is not None
    assert answered.report.fenced_tickets == ("OMN-1",)
    refused = _triage(absent, tmp_path, _refuse).handle(request)
    assert refused.exit_code == 2
    assert refused.report is None
    assert "LedgerRowsUnreadableError" in str(refused.error)


@pytest.mark.parametrize(
    "module",
    ["omnimarket.nodes.node_work_ledger_parity_receipt_effect"],
)
def test_ledger_file_absent_file_only_reader_is_deleted(module: str) -> None:
    assert importlib.util.find_spec(module) is None


@pytest.mark.parametrize("name", ["append_transition", "transition_lock"])
def test_ledger_file_absent_locked_file_append_is_deleted(name: str) -> None:
    removed: Sequence[str] = dir(claim_index)
    assert name not in removed


def test_ledger_file_absent_triage_fences_command_line_answers_from_the_reader(
    absent: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    handler = _triage(absent, tmp_path, Rows(CLAIM))
    monkeypatch.setattr(cli, "load_triage_fences_overlay", lambda: handler._overlay)
    monkeypatch.setattr(cli, "HandlerTriageFences", lambda *_: handler)
    assert cli.main([str(absent)]) == 0
    assert "OMN-1" in capsys.readouterr().out
