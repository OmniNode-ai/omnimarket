# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28592: each change of a held send's state stands once on the ledger, however its rows travel.

Through the pass's own plan and row batch, with a ledger that answers a request id as the real one does and a stop
after the append and after each mark the queue clears.
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from tests.nodes.node_lab_fill_temporal_effect.test_missing_claim_sends_nothing_twice import (
    _Lab,
)

pytestmark = pytest.mark.unit


class _StoppedError(Exception):
    pass


class _Ledger:
    """A request id holds its rows: the same rows again are a duplicate, other rows under it are refused."""

    def __init__(self) -> None:
        self.held: dict[str, str] = {}

    def write(self, row: str, request_id: str) -> str:
        if request_id in self.held:
            return "" if self.held[request_id] == row else "append refused: other rows"
        self.held[request_id] = row
        return ""

    def transitions(self) -> list[str]:
        return [
            part.removeprefix("transition=").strip()
            for rows in self.held.values()
            for row in rows.splitlines()
            for part in row.split(" | ")
            if part.startswith("transition=")
        ]


def _batch(
    lab: _Lab, ledger: _Ledger, monkeypatch: pytest.MonkeyPatch, clears: list[int]
) -> runtime_lane_queue_fill.LedgerRowBatch:
    monkeypatch.setattr(
        runtime_lane_queue_fill, "ledger_appender", lambda *_: ledger.write
    )
    clear = runtime_lane_queue_fill.clear_told(lab.queue)

    def accepted(row: str) -> None:
        if clears[0] == 0:
            raise _StoppedError
        clears[0] -= 1
        clear(row)

    return runtime_lane_queue_fill.LedgerRowBatch(
        {}, {}, lambda: datetime(2026, 12, 14, 21, 0, tzinfo=UTC), accepted
    )


def _pass(
    lab: _Lab,
    ledger: _Ledger,
    monkeypatch: pytest.MonkeyPatch,
    run: str,
    *,
    cleared_before_stop: int = 99,
    also: tuple[str, ...] = (),
) -> None:
    batch = _batch(lab, ledger, monkeypatch, [cleared_before_stop])
    batch.extend(also)
    lab.run(
        run,
        send_reader=lab._reader(),
        on_transition=batch.extend_one,
    )
    batch.flush()


_OTHER = "2026-12-14T20:20:00Z | STATUS | lane=q-x | state=queue-refused | reason=none"


@pytest.mark.parametrize("also", [(), (_OTHER,)], ids=["alone", "with-another-row"])
@pytest.mark.parametrize("cleared_before_stop", [0, 1, 2])
def test_each_transition_stands_once_after_a_stop(
    cleared_before_stop: int, also: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = _Lab(("q-a", 1), ("q-b", 2))
    lab.run("run-1", room=2)
    ledger = _Ledger()
    lab.at(1200)
    with contextlib.suppress(_StoppedError):
        _pass(
            lab,
            ledger,
            monkeypatch,
            "run-2",
            cleared_before_stop=cleared_before_stop,
            also=also,
        )
    lab.at(1500)
    _pass(lab, ledger, monkeypatch, "run-3")
    assert sorted(ledger.transitions()) == ["q-a/1/held", "q-b/1/held"]
    assert not lab.row("q-a").get("owed")
    assert not lab.row("q-b").get("owed")


def test_each_transition_stands_once_after_a_stop_before_any_append(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lab = _Lab(("q-a", 1), ("q-b", 2))
    lab.run("run-1", room=2)
    ledger = _Ledger()

    def stop(*_: Any) -> str:
        raise _StoppedError

    lab.at(1200)
    with monkeypatch.context() as broken:
        broken.setattr(ledger, "write", stop)
        with pytest.raises(_StoppedError):
            _pass(lab, ledger, broken, "run-2")
    lab.at(1500)
    _pass(lab, ledger, monkeypatch, "run-3")
    assert sorted(ledger.transitions()) == ["q-a/1/held", "q-b/1/held"]
