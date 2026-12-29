# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An oversized or failing prompt never stops the capture of the next one (OMN-28116).

The append handler is the real one over a file-writing command, so the append request's own size
limit applies. The model is an injected port that answers with an error, so the deterministic
fallback classifies, as it does for a prompt the model cannot take.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import ValidationError

from omnimarket.handlers.operator_capture_raw_rows import read_captures
from omnimarket.models.operator_capture import (
    OPERATOR_PROMPT_KIND,
    ModelAppendBatchesRequest,
    ModelCaptureProcessRequest,
    ModelCapturesReadRequest,
)
from omnimarket.models.work_ledger_append import ModelWorkLedgerAppendRequest
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_append_batches import (
    HandlerAppendBatches,
)
from omnimarket.nodes.node_operator_capture_effect.handlers import (
    capture_store,
    handler_capture_process,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    DelegateAnswer,
    accepted_ledger_appender,
    stamp_request_cells,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_capture_process import (
    HandlerCaptureProcess,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_capture_serve import (
    OperatorCaptureHost,
    load_operator_capture_topics,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_operator_capture_effect import (
    HandlerOperatorCaptureEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 10, 10, 23, 0, 0, tzinfo=UTC)
OPERATOR = "dev-cli-operator"
#: The most the append request carries.
APPEND_MAX_BYTES = 65_536
#: The request cells and the newline an append adds to a row.
OVERHEAD = len(f" | req={'0' * 36} | via=bus:capture") + 1
PROMOTION_LANE = "orchestrator-1"
GOOD = "Always run the focused test before the whole folder."
#: About 120 000 characters of decisions: more than one append can carry.
OVERSIZED = " ".join(
    f"We will never merge change number {n} without a second reader "
    + "and " * 90
    + "that is final."
    for n in range(300)
)
#: The ledger host adds its own principal cell to each row it takes.
ROW_BYTES_IN_THE_LEDGER = APPEND_MAX_BYTES + len(f" | principal={OPERATOR}")
_APPEND_SCRIPT = (
    "import sys; from pathlib import Path; p = Path(sys.argv[1]); "
    "p.write_text(p.read_text() + sys.argv[3] + '\\n')"
)


def _no_model(prompt: str, contract: Mapping[str, Any]) -> DelegateAnswer:
    return DelegateAnswer(None, None, "no model in this test")


def _ledger(tmp_path: Path) -> Path:
    path = tmp_path / "scratch_rows.md"
    path.write_text("# Ledger\n")
    return path


def _appender(ledger: Path) -> Any:
    handler = HandlerWorkLedgerAppendEffect(
        LocalLedgerAppendCommand([sys.executable, "-c", _APPEND_SCRIPT, str(ledger)]),
        LocalLedgerFile(ledger),
        "h-ledger",
        writer_principals=[],
        operator_principal=OPERATOR,
    )
    return accepted_ledger_appender(handler, principal=OPERATOR, host_name="h-ledger")


def _rows(ledger: Path) -> list[str]:
    return ledger.read_text().splitlines()[1:]


def _captured_texts(rows: list[str]) -> list[str]:
    request = ModelCapturesReadRequest(
        rows=tuple(rows), since=datetime.min.replace(tzinfo=UTC)
    )
    return [c.text for c in read_captures(request).captures if c.complete]


def _take(store: Path, text: str, prompt_id: str, minute: int) -> Path:
    path = capture_store.ingest(
        store,
        session_id="s1",
        text=text,
        source="bus:claude",
        received_at=NOW.replace(minute=minute),
        origin_event="content-captured",
        prompt_id=prompt_id,
    )
    assert path is not None
    return path


def _process(store: Path, append: Any, **request: Any) -> Any:
    return HandlerCaptureProcess(_no_model, append, now=NOW).handle(
        ModelCaptureProcessRequest(store_dir=store, **request)
    )


def test_an_oversized_prompt_then_a_good_one_both_reach_the_ledger(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path)
    store = tmp_path / "store"
    handler = HandlerOperatorCaptureEffect(
        store_dir=store,
        ledger_path=ledger,
        host_name="h-ledger",
        delegate=_no_model,
        append=_appender(ledger),
        clock=lambda: NOW,
        promotion_lane=PROMOTION_LANE,
    )
    topics = load_operator_capture_topics()
    bus = EventBusInmemory()

    async def run() -> OperatorCaptureHost:
        await bus.start()
        host = OperatorCaptureHost(bus, handler, retry_seconds=0)
        await host.start()
        for prompt_id, text in (("p1", OVERSIZED), ("p2", GOOD)):
            envelope = ModelEventEnvelope[dict[str, object]](
                payload={
                    "session_id": "s1",
                    "prompt_id": prompt_id,
                    "content_kind": OPERATOR_PROMPT_KIND,
                    "content": text,
                    "chunk_index": 0,
                    "chunk_count": 1,
                    "said_at": NOW.isoformat(),
                },
                event_type="content.captured",
            )
            await bus.publish(
                topics.prompts, b"s1", envelope.model_dump_json().encode()
            )
        for _ in range(600):
            if host.handled == 2:
                break
            await asyncio.sleep(0.05)
        await host.stop()
        await bus.close()
        return host

    host = asyncio.run(run())

    assert host.handled == 2
    assert capture_store.pending(store) == []
    rows = _rows(ledger)
    assert sorted(_captured_texts(rows), key=len) == [GOOD, OVERSIZED]
    assert max(len(r.encode()) for r in rows) <= ROW_BYTES_IN_THE_LEDGER
    # The words of the oversized prompt became one message too long for a row, sent in parts.
    first = next(r for r in rows if "| prompt=p1 |" in r)
    capture = next(c for c in first.split(" | ") if c.startswith("capture="))
    messages = [r for r in rows if " | MSG | " in r and f"| {capture} |" in r]
    assert len(messages) > 1
    assert [f"part={n}/{len(messages)}" for n in range(1, len(messages) + 1)] == [
        next(c for c in r.split(" | ") if c.startswith("part=")) for r in messages
    ]
    ids = [next(c for c in r.split(" | ") if c.startswith("id=")) for r in messages]
    assert len(set(ids)) == len(ids)


@pytest.mark.parametrize("error", [ValueError, OSError, KeyError])
def test_an_append_that_raises_counts_as_an_attempt_and_blocks_nothing(
    tmp_path: Path, error: type[Exception]
) -> None:
    store = tmp_path / "store"
    appended: list[str] = []

    def append(rows: str) -> tuple[bool, str]:
        if "bad words" in rows or " | FRICTION | " in rows:
            raise error("the operator's bad words")
        appended.append(rows)
        return True, "ok"

    bad = _take(store, "These are the bad words.", "p1", 1)
    _take(store, GOOD, "p2", 2)

    first = _process(store, append)

    assert first.processed == 1
    assert _captured_texts("\n".join(appended).splitlines()) == [GOOD]
    assert capture_store.pending(store) == [bad]
    assert capture_store.read_pending(bad)["attempts"] == 1
    assert first.errors == (f"{bad.name}: {error.__name__}",)

    _process(store, append)
    third = _process(store, append)

    assert capture_store.pending(store) == []
    dead = json.loads((store / "dead-letter" / bad.name).read_text())
    assert dead["attempts"] == 3
    # The FRICTION append raised too: the record keeps the row and the run still ends.
    assert " | FRICTION | " in dead["friction_row"]
    assert any("FRICTION row not appended" in e for e in third.errors)


def test_a_record_that_cannot_be_processed_counts_and_blocks_nothing(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    bad = _take(store, "Never do that.", "p1", 1)
    record = capture_store.read_pending(bad)
    del record["received_at"]
    capture_store.rewrite_pending(bad, record)
    _take(store, GOOD, "p2", 2)

    result = _process(store, lambda _rows: (True, "ok"), max_captures=2)

    assert result.processed == 1
    assert capture_store.pending(store) == [bad]
    assert capture_store.read_pending(bad)["attempts"] == 1


def test_a_stored_plan_with_a_row_too_long_is_split_and_appended(
    tmp_path: Path,
) -> None:
    """The shape a waiting prompt has: planned before the split existed, never appended."""
    ledger = _ledger(tmp_path)
    store = tmp_path / "store"
    path = _take(store, "Never.", "p1", 1)
    words = "é" * 70_000
    record = capture_store.read_pending(path)
    record["rows_planned"] = [
        "2026-10-10T22:00:00Z | STATUS | lane=operator-capture | kind=decision "
        f'| capture=abc | "{words}"'
    ]
    capture_store.rewrite_pending(path, record)

    result = _process(store, _appender(ledger))

    assert result.processed == 1, result.errors
    rows = _rows(ledger)
    assert "".join(r.split(' | "')[1].removesuffix('"') for r in rows) == words
    assert all(len(r.encode()) <= ROW_BYTES_IN_THE_LEDGER for r in rows)


def test_a_batch_that_fails_later_is_resumed_without_sending_the_first_again(
    tmp_path: Path,
) -> None:
    store = tmp_path / "store"
    path = _take(store, OVERSIZED, "p1", 1)
    sent: list[str] = []
    refuse = [False, True]

    def append(rows: str) -> tuple[bool, str]:
        if refuse and refuse.pop(0):
            return False, "ledger append refused"
        sent.append(rows)
        return True, "ok"

    first = _process(store, append)

    assert first.processed == 0
    assert len(sent) == 1
    assert first.rows_appended == len(sent[0].splitlines())
    assert capture_store.read_pending(path)["attempts"] == 1

    second = _process(store, append)

    assert second.processed == 1
    rows = "\n".join(sent).splitlines()
    assert len(rows) == first.rows_appended + second.rows_appended
    assert _captured_texts(rows) == [OVERSIZED]
    captured = (store / "captures.jsonl").read_text().splitlines()
    assert [json.loads(line)["text"] for line in captured] == [OVERSIZED]


def _batches(rows: list[str], max_bytes: int) -> tuple[tuple[str, ...], ...]:
    request = ModelAppendBatchesRequest(
        rows=tuple(rows), max_bytes=max_bytes, row_overhead_bytes=OVERHEAD
    )
    return HandlerAppendBatches().handle(request).batches


def test_a_row_is_split_only_when_it_does_not_fit_with_its_request_cells() -> None:
    head = '2026-10-10T22:00:00Z | STATUS | lane=x | "'
    fits = head + "a" * 400 + '"'
    size = len(fits) + OVERHEAD

    assert _batches([fits], size) == ((fits,),)
    parts = [p for batch in _batches([fits], size - 1) for p in batch]
    assert len(parts) == 2
    assert all(len(p) + OVERHEAD <= size - 1 for p in parts)
    assert "".join(p.split(' | "')[1].removesuffix('"') for p in parts) == "a" * 400


def test_batches_hold_as_many_rows_as_fit_and_no_more() -> None:
    row = '2026-10-10T22:00:00Z | STATUS | lane=x | "' + "a" * 400 + '"'
    size = len(row) + OVERHEAD

    assert [len(b) for b in _batches([row] * 5, size * 2)] == [2, 2, 1]
    assert [len(b) for b in _batches([row] * 3, size * 2 - 1)] == [1, 1, 1]


def test_a_row_whose_other_cells_leave_no_room_is_an_error_not_a_loop() -> None:
    cells = " | ".join(f"k{n}=v" for n in range(80))
    row = f'2026-10-10T22:00:00Z | STATUS | {cells} | "bbbb"'

    with pytest.raises(ValueError, match="cannot be split"):
        _batches([row], 400)


def test_the_bytes_an_append_adds_to_a_row_are_counted() -> None:
    """The process handler measures what the ledger appender stamps on each row."""
    row = "2026-10-10T22:00:00Z | STATUS | lane=x"

    assert len(stamp_request_cells(row, "0" * 36)) + 1 - len(row) == (
        handler_capture_process._ROW_OVERHEAD_BYTES
    )


def test_an_append_is_bounded_by_what_the_append_request_takes() -> None:
    assert handler_capture_process._APPEND_MAX_BYTES == APPEND_MAX_BYTES
    ModelWorkLedgerAppendRequest(
        request_id=UUID(int=0),
        rows="a" * APPEND_MAX_BYTES,
        requested_by_lane="l",
        requesting_host="h",
        requested_at=NOW,
    )
    with pytest.raises(ValidationError):
        ModelWorkLedgerAppendRequest(
            request_id=UUID(int=0),
            rows="a" * (APPEND_MAX_BYTES + 1),
            requested_by_lane="l",
            requesting_host="h",
            requested_at=NOW,
        )
