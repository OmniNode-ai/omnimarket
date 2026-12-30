# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-19609 (L13): the fenced handover records fence_seq, drains the outbox through it and checks the last row.

Exemplar: ``test_fenced_flip.py`` beside this file (the fence, the retry receipt, the in-flight append).
The handover test sends commands throughout the fence, holds one transaction in flight and leaves one accepted
row unpublished: every command ends with exactly one row and one receipt. A local append of a read-only export
exits 65 naming the rule.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelBusAppend,
    ModelFlipResult,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.ledger_export import (
    export_watermark_path,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import LedgerFlipFence
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerFile,
    ModelAppendCommandResult,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.local_ledger_append_command import (
    APPEND_REFUSED_RULE,
    LocalLedgerAppendCommand,
)

pytestmark = pytest.mark.unit

PRIOR_ROW = "2026-11-09T10:00:00Z | STATUS | lane=old | ticket=OMN-1 | req=00000000-0000-4000-8000-000000000001 | earlier row"


class _Runner:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.gate: threading.Event | None = None
        self.entered = threading.Event()

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.entered.set()
        if self.gate is not None:
            assert self.gate.wait(10)
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


class _Sink:
    """Publishes accepted requests; refuses the first ``fail`` calls, as a down journal does."""

    def __init__(self, fail: int = 0) -> None:
        self.fail = fail
        self.published: list[ModelBusAppend] = []

    def accepted(self, landed: ModelBusAppend) -> None:
        if self.fail:
            self.fail -= 1
            raise OSError("journal unavailable")
        self.published.append(landed)


def _request(text: str = "probe") -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-11-09T12:00:00Z | STATUS | lane=probe | ticket=OMN-19609 | req={request_id} | {text}",
        requested_by_lane="lab",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


def _serve(
    path: Path, runner: _Runner, store: InMemoryBusLedgerStore, sink: _Sink
) -> HandlerWorkLedgerAppendEffect:
    return HandlerWorkLedgerAppendEffect(
        runner,
        LocalLedgerFile(path),
        "ledger",
        writer_principals=("developer",),
        operator_principal="operator",
        fence=LedgerFlipFence(),
        bus_store=store,
        bus_judge=InMemoryBusLedgerJudge(),
        bus_accepted=sink,
    )


def _wait_for(predicate: object, timeout_s: float = 5.0) -> None:
    assert callable(predicate)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("condition not reached")


def _rows_of(store: InMemoryBusLedgerStore, request_id: UUID) -> int:
    return store.text().count(f"req={request_id}")


def test_handover_commands_throughout_the_fence_end_with_one_row_and_one_receipt(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.md"
    path.write_text(PRIOR_ROW + "\n", encoding="utf-8")
    runner = _Runner(path)
    store = InMemoryBusLedgerStore(head=1, head_row=PRIOR_ROW)
    sink = _Sink(fail=1)
    serve = _serve(path, runner, store, sink)

    # An accepted row whose event never reached the sink (the unpublished one), on the bus before the handover.
    serve.flip_to_bus(5)
    stranded = _request("accepted, not published")
    stranded_receipt = serve.handle(stranded, writer_principal="developer")
    assert stranded_receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert sink.published == []
    serve.rollback_to_file(5)
    # The file judge takes one more row, held in flight while the handover begins.
    path.write_text(
        path.read_text(encoding="utf-8") + store.text(), encoding="utf-8"
    )  # the export brought the file level with the table

    def reaches_table(text: str | None) -> str | None:
        assert text is not None
        last = text.strip().splitlines()[-1]
        if f"req={stranded.request_id}" not in last:
            store.append(uuid4(), 1, last)  # the emit journal's job
        return None

    runner.gate = threading.Event()
    in_flight = _request("in flight at the fence")
    receipts: dict[UUID, list[ModelWorkLedgerAppendReceipt]] = {
        stranded.request_id: [stranded_receipt]
    }

    def send(request: ModelWorkLedgerAppendRequest) -> None:
        receipts.setdefault(request.request_id, []).append(
            serve.handle(request, writer_principal="developer")
        )

    holder = threading.Thread(target=send, args=(in_flight,))
    holder.start()
    assert runner.entered.wait(5)
    flips: list[ModelFlipResult] = []
    flipper = threading.Thread(
        target=lambda: flips.append(serve.flip_to_bus(10, handover_check=reaches_table))
    )
    flipper.start()
    _wait_for(lambda: serve.mode is EnumLedgerAppendMode.FENCED)

    arrivals = [_request(f"during the fence {n}") for n in range(3)]
    for request in arrivals:
        send(request)
        assert (
            receipts[request.request_id][0].status is EnumWorkLedgerAppendStatus.RETRY
        )
        assert _rows_of(store, request.request_id) == 0

    runner.gate.set()
    holder.join(10)
    flipper.join(10)
    flip = flips[0]
    assert flip.flipped is True, flip.reason
    assert flip.fence_seq == 3  # stranded row 2, the in-flight row 3
    assert flip.outbox_drained == 1
    assert [p.request_id for p in sink.published] == [stranded.request_id]

    for request in arrivals:  # the retried commands land on the database once
        send(request)
        send(request)  # a second delivery is a duplicate, not a second row
    for request in (in_flight, stranded, *arrivals):
        assert receipts[request.request_id], request
    for request in arrivals:
        assert _rows_of(store, request.request_id) == 1
        statuses = [r.status for r in receipts[request.request_id]]
        assert statuses == [
            EnumWorkLedgerAppendStatus.RETRY,
            EnumWorkLedgerAppendStatus.ACCEPTED,
            EnumWorkLedgerAppendStatus.DUPLICATE,
        ]
    assert path.read_text(encoding="utf-8").count(f"req={in_flight.request_id}") == 1
    assert (
        _rows_of(store, in_flight.request_id) == 1
    )  # reached the table once, through the emit journal
    assert path.read_text(encoding="utf-8").count(f"req={stranded.request_id}") == 1


def test_fence_seq_is_the_highest_committed_seq_and_the_outbox_that_will_not_drain_refuses(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.md"
    path.write_text(PRIOR_ROW + "\n", encoding="utf-8")
    store = InMemoryBusLedgerStore(head=1, head_row=PRIOR_ROW)
    sink = _Sink(fail=2)  # the accept's emit fails, and so does the handover's drain
    serve = _serve(path, _Runner(path), store, sink)
    assert serve.flip_to_bus(5).fence_seq == 1
    serve.handle(_request("stranded"), writer_principal="developer")
    serve.rollback_to_file(5)
    path.write_text(path.read_text(encoding="utf-8") + store.text(), encoding="utf-8")

    refused = serve.flip_to_bus(5)

    assert refused.flipped is False
    assert refused.fence_seq == 2
    assert "outbox did not drain through fence_seq 2" in refused.reason
    assert serve.mode is EnumLedgerAppendMode.FILE
    assert serve.flip_to_bus(5).flipped is True  # the sink is back: drained, flipped


def test_handover_refuses_when_the_files_last_row_is_not_the_tables_row_at_fence_seq(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ledger.md"
    path.write_text(PRIOR_ROW + "\n", encoding="utf-8")
    other = (
        "2026-11-09T10:01:00Z | STATUS | lane=old | ticket=OMN-1 | the table's last row"
    )
    serve = _serve(
        path, _Runner(path), InMemoryBusLedgerStore(head=1, head_row=other), _Sink()
    )

    flip = serve.flip_to_bus(5)

    assert flip.flipped is False
    assert flip.fence_seq == 1
    assert "is not the table's row at fence_seq 1" in flip.reason
    assert serve.mode is EnumLedgerAppendMode.FILE


def test_append_refused_locally_exits_65_naming_the_rule_once_the_file_is_an_export(
    tmp_path: Path,
) -> None:
    ledger = tmp_path / "ledger.md"
    ledger.write_text(PRIOR_ROW + "\n", encoding="utf-8")
    marker = export_watermark_path(ledger)
    command = LocalLedgerAppendCommand(["true"], export_marker=marker)

    marker.write_text("1\n", encoding="utf-8")
    result = command.append("2026-11-09T12:00:00Z | STATUS | lane=x | ticket=OMN-1 | x")

    assert result.exit_code == 65
    assert APPEND_REFUSED_RULE in result.stderr
    assert ledger.read_text(encoding="utf-8") == PRIOR_ROW + "\n"
