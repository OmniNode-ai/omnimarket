# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The capture drift check reads only the rows it compares, and never holds a prompt for long (OMN-27481 AC6).

The failing control is the old read: every row type of the 720 h window, under the adapter's 120 s limit,
and an unread window that left the captured row looking like one with no earlier ruling.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.models.operator_capture import ModelCaptureProcessRequest
from omnimarket.nodes.node_operator_capture_effect.handlers import (
    capture_store,
    ledger_read,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    DelegateAnswer,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_capture_process import (
    HandlerCaptureProcess,
)
from tests.helpers.fake_ledger_rows import FakeLedgerRows

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 10, 18, 0, 0, tzinfo=UTC)
TEXT = "There should be no cloud work in M4."
ANSWER = json.dumps(
    {
        "items": [
            {
                "kind": "decision",
                "quote": TEXT,
                "subject": "cloud work m4",
                "confidence": 0.95,
            }
        ]
    }
)
RULING = (
    "2026-09-22T20:35:26Z | RULING | lane=m4-board-rescope | ticket=OMN-1 | question=Where does "
    'cloud work go? | kind=process | "No cloud work in M4; it leaves M4 for M4.5."'
)
CAPTURED = (
    "2026-10-01T10:00:00Z | STATUS | lane=operator-capture | kind=decision | item=cap-aaaaaaaaaa | "
    'classifier=heuristic | "No cloud work in M4."'
)
OTHER_STATUS = (
    "2026-10-02T10:00:00Z | STATUS | lane=other | kind=decision | item=cap-bbbbbbbbbb | "
    'classifier=heuristic | "No cloud work in M4."'
)


def _delegate(prompt: str, contract: Mapping[str, Any]) -> DelegateAnswer:
    return DelegateAnswer(ANSWER, "test-classifier", None)


def _run_one_prompt(root: Path, reader: Any = None) -> str:
    """Capture one decision prompt and return the decision row it appended."""
    capture_store.ingest(
        root,
        session_id="sess-1",
        text=TEXT,
        source="bus:claude",
        received_at=NOW,
        origin_event="content-captured",
    )
    rows: list[str] = []

    def append(payload: str) -> tuple[bool, str]:
        rows.extend(payload.splitlines())
        return True, "ok"

    result = HandlerCaptureProcess(_delegate, append, now=NOW, reader=reader).handle(
        ModelCaptureProcessRequest(store_dir=root)
    )
    assert result.processed == 1, result.errors
    (decision,) = [r for r in rows if " | kind=decision | " in r]
    return decision


def _subprocess_reader(
    monkeypatch: pytest.MonkeyPatch, run: Callable[..., Any]
) -> None:
    """The production reader adapter over a stand-in subprocess runner, on a clock the runner moves."""
    monkeypatch.setenv("ONEX_LEDGER_READER_PYTHON", sys.executable)

    def build(environ: Mapping[str, str], **kwargs: Any) -> SubprocessLedgerRowsReader:
        return SubprocessLedgerRowsReader(environ, run=run, **kwargs)

    monkeypatch.setattr(ledger_read, "SubprocessLedgerRowsReader", build)


def test_operator_capture_drift_read_asks_for_the_compared_rows_only(
    tmp_path: Path,
) -> None:
    reader = FakeLedgerRows([RULING, CAPTURED, OTHER_STATUS])
    decision = _run_one_prompt(tmp_path / "store", reader)
    assert [call[2] for call in reader.calls] == [("RULING",), ("STATUS",)]
    assert reader.lanes_asked == [(), ("operator-capture",)]
    assert "prior=2026-10-01T10:00:00Z,2026-09-22T20:35:26Z" in decision
    assert "drift=unknown" not in decision


def test_operator_capture_drift_read_gives_up_within_ten_seconds_and_says_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    limits: list[float] = []

    def never_answers(argv: list[str], **kwargs: Any) -> Any:
        limits.append(kwargs["timeout"])
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    _subprocess_reader(monkeypatch, never_answers)
    decision = _run_one_prompt(tmp_path / "store")
    assert len(limits) == 1
    assert 0 < limits[0] <= 10
    assert "drift=unknown" in decision
    assert "prior=" not in decision


def test_operator_capture_drift_read_shares_one_ten_second_limit_across_its_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    limits: list[float] = []

    def slow(argv: list[str], **kwargs: Any) -> Any:
        limits.append(kwargs["timeout"])
        clock[0] += 7.0
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        ledger_read,
        "time",
        SimpleNamespace(monotonic=lambda: clock[0]),
        raising=False,
    )
    _subprocess_reader(monkeypatch, slow)
    _run_one_prompt(tmp_path / "store")
    assert limits == [pytest.approx(10.0), pytest.approx(3.0)]


@pytest.mark.parametrize(
    ("error", "unknown"), [("reader not moved", True), ("", False)]
)
def test_operator_capture_drift_read_unread_is_unknown_and_read_empty_is_not(
    tmp_path: Path, error: str, unknown: bool
) -> None:
    decision = _run_one_prompt(tmp_path / "store", FakeLedgerRows(error=error))
    assert ("drift=unknown" in decision) is unknown


def test_operator_capture_drift_read_unreadable_ledger_file_is_unknown(
    tmp_path: Path,
) -> None:
    capture_store.ingest(
        tmp_path / "store",
        session_id="sess-1",
        text=TEXT,
        source="bus:claude",
        received_at=NOW,
        origin_event="content-captured",
    )
    rows: list[str] = []

    def append(payload: str) -> tuple[bool, str]:
        rows.extend(payload.splitlines())
        return True, "ok"

    HandlerCaptureProcess(_delegate, append, now=NOW).handle(
        ModelCaptureProcessRequest(
            store_dir=tmp_path / "store", ledger_path=tmp_path / "missing.md"
        )
    )
    assert any("drift=unknown" in r for r in rows)
