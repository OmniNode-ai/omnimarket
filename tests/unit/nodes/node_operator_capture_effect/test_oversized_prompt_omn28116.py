# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A long prompt is appended whole, and one queued prompt never holds back the next (OMN-28116).

One append request takes a bounded number of characters. The append here is the real append
handler over a file-writing command; only the file is a tmp_path and no model is called.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from omnimarket.models.operator_capture import (
    ModelCaptureProcessRequest,
    ModelCaptureProcessResult,
    ModelCapturesReadRequest,
)
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_captures_read import (
    HandlerCapturesRead,
)
from omnimarket.nodes.node_operator_capture_effect.handlers import capture_store
from omnimarket.nodes.node_operator_capture_effect.handlers.capture_ports import (
    DelegateAnswer,
    LedgerAppender,
    accepted_ledger_appender,
    stamp_request_cells,
)
from omnimarket.nodes.node_operator_capture_effect.handlers.handler_capture_process import (
    HandlerCaptureProcess,
    append_batches,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    HandlerWorkLedgerAppendEffect,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerAppendCommand,
    LocalLedgerFile,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 12, 18, 0, 0, tzinfo=UTC)
OPERATOR = "dev-cli-operator"
# What one append request takes.
LIMIT = 65536
RULE = "From now on every lane writes its closing row before it stops."
# Over one append request in raw rows alone, and again in the one inbox row its words become.
LONG = " ".join(f"{RULE[:-1]}, part {n:05d}." for n in range(1400))
GOOD = "Build the report page now."

_APPEND_SCRIPT = "; ".join(
    (
        "import sys",
        "from pathlib import Path",
        "p = Path(sys.argv[1])",
        "p.write_text(p.read_text() + sys.argv[3] + '\\n')",
    )
)


def _no_model(*_: object) -> DelegateAnswer:
    return DelegateAnswer(None, None, "no model in this test")


@pytest.fixture
def ledger(tmp_path: Path) -> Path:
    path = tmp_path / "scratch_rows.md"
    path.write_text("# Ledger\n")
    return path


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "store"


def _appender(ledger: Path) -> LedgerAppender:
    handler = HandlerWorkLedgerAppendEffect(
        LocalLedgerAppendCommand([sys.executable, "-c", _APPEND_SCRIPT, str(ledger)]),
        LocalLedgerFile(ledger),
        "h-ledger",
        writer_principals=["dev-cli-other"],
        operator_principal=OPERATOR,
    )
    return accepted_ledger_appender(handler, principal=OPERATOR, host_name="h-ledger")


def _ingest(store: Path, text: str, prompt_id: str, seconds: int = 0) -> Path:
    path = capture_store.ingest(
        store,
        session_id="s1",
        text=text,
        source="bus:claude",
        received_at=NOW + timedelta(seconds=seconds),
        origin_event="content-captured",
        prompt_id=prompt_id,
    )
    assert path is not None
    return path


def _run(
    store: Path, append: LedgerAppender, **extra: object
) -> ModelCaptureProcessResult:
    return HandlerCaptureProcess(delegate=_no_model, append=append, now=NOW).handle(
        ModelCaptureProcessRequest(store_dir=store, delegate=False, **extra)
    )


def _texts(ledger: Path) -> dict[str, str]:
    read = HandlerCapturesRead().handle(
        ModelCapturesReadRequest(
            rows=tuple(ledger.read_text().splitlines()),
            since=NOW - timedelta(days=1),
        )
    )
    return {c.prompt_id: c.text for c in read.captures if c.complete}


def test_a_long_prompt_is_appended_whole_and_the_next_one_lands(
    store: Path, ledger: Path
) -> None:
    _ingest(store, LONG, "p-long")
    _ingest(store, GOOD, "p-good", seconds=1)
    real = _appender(ledger)
    sent: list[str] = []

    def append(payload: str) -> tuple[bool, str]:
        sent.append(payload)
        return real(payload)

    result = _run(store, append, promotion_lane="orchestrator")

    assert result.errors == ()
    assert (result.processed, result.pending) == (2, 0)
    assert _texts(ledger) == {"p-long": LONG, "p-good": GOOD}
    rows = ledger.read_text().splitlines()[1:]
    assert result.rows_appended == len(rows)
    # Raw rows alone pass the limit, and so does the one inbox row of the long prompt.
    assert len(sent) > 2
    assert all(len(stamp_request_cells(payload, "0" * 36)) <= LIMIT for payload in sent)
    long_message = max((r for r in rows if r.split(" | ")[1] == "MSG"), key=len)
    assert "| truncated=yes |" in long_message
    assert ' ..."' in long_message
    # The projection holds the whole prompt although its rows went in several appends.
    projected = [
        json.loads(line) for line in (store / "captures.jsonl").read_text().splitlines()
    ]
    assert [(p["prompt_id"], p["complete"]) for p in projected] == [
        ("p-long", True),
        ("p-good", True),
    ]


def test_a_raised_append_error_is_an_attempt_and_the_next_prompt_lands(
    store: Path, ledger: Path
) -> None:
    good = _appender(ledger)

    def append(rows: str) -> tuple[bool, str]:
        if "prompt=p-bad" in rows or "| FRICTION |" in rows:
            raise ValueError(f"cannot take {rows}")
        return good(rows)

    path = _ingest(store, "The secret words of the bad one.", "p-bad")
    _ingest(store, GOOD, "p-good", seconds=1)

    first = _run(store, append)

    assert (first.processed, first.pending) == (1, 1)
    assert first.errors == (f"{path.name}: ledger append raised ValueError",)
    assert capture_store.read_pending(path)["attempts"] == 1
    assert _texts(ledger) == {"p-good": GOOD}
    _run(store, append)
    third = _run(store, append)
    assert third.pending == 0
    assert (store / "dead-letter" / path.name).is_file()
    assert "secret words" not in " ".join(third.errors)


def test_a_part_appended_prompt_resumes_without_a_second_row(
    store: Path, ledger: Path
) -> None:
    good = _appender(ledger)
    calls: list[int] = []

    def append(rows: str) -> tuple[bool, str]:
        calls.append(len(calls))
        if len(calls) == 2:
            return False, "ledger append exit 1: busy"
        return good(rows)

    path = _ingest(store, LONG, "p-long")

    first = _run(store, append)
    record = capture_store.read_pending(path)
    landed_first = len(ledger.read_text().splitlines()) - 1
    second = _run(store, append)

    assert (first.pending, second.pending) == (1, 0)
    assert first.rows_appended == landed_first == len(record["rows_landed"])
    rows = ledger.read_text().splitlines()[1:]
    assert len(rows) == first.rows_appended + second.rows_appended
    assert _texts(ledger) == {"p-long": LONG}
    (line,) = (store / "captures.jsonl").read_text().splitlines()
    assert json.loads(line)["text"] == LONG


def test_an_item_that_raises_before_its_append_does_not_hold_back_the_next(
    store: Path, ledger: Path
) -> None:
    path = _ingest(store, "A prompt whose record lost its time.", "p-bad")
    record = capture_store.read_pending(path)
    del record["received_at"]
    capture_store.rewrite_pending(path, record)
    _ingest(store, GOOD, "p-good", seconds=1)

    result = _run(store, _appender(ledger), max_captures=1)

    assert result.errors == (f"{path.name}: KeyError",)
    assert (result.processed, result.pending) == (1, 1)
    assert _texts(ledger) == {"p-good": GOOD}


def test_the_run_still_stops_at_its_budget(store: Path, ledger: Path) -> None:
    _ingest(store, GOOD, "p-one")
    _ingest(store, "Write the second page too.", "p-two", seconds=1)

    result = _run(store, _appender(ledger), max_captures=1)

    assert (result.processed, result.pending) == (1, 1)
    assert set(_texts(ledger)) == {"p-one"}


@pytest.mark.parametrize(
    ("row_type", "cut"), [("MSG", True), ("RULING", True), ("OPERATOR-CONSENT", False)]
)
def test_only_quoted_words_are_cut_and_never_a_consent_row(
    ledger: Path, row_type: str, cut: bool
) -> None:
    row = (
        f"2026-12-12T18:00:00Z | {row_type} | lane=orchestrator "
        f'| capture=abc | "{"é" * LIMIT}"'
    )

    ((fitted,),) = append_batches([row])

    assert (fitted != row) is cut
    stamped = stamp_request_cells(fitted, "0" * 36).encode()
    assert (len(stamped) <= LIMIT) is cut
    if cut:
        assert fitted.split(" | ")[1:4] == [
            row_type,
            "lane=orchestrator",
            "capture=abc",
        ]
        assert "| truncated=yes |" in fitted
        assert fitted.endswith(' ..."')


@pytest.mark.parametrize(
    "row",
    [
        "2026-12-12T18:00:00Z | MSG | lane=x | note=" + "a" * 70000,
        "2026-12-12T18:00:00Z | MSG | pad=" + "a" * 70000 + ' | "short"',
    ],
    ids=["no-quoted-words", "other-cells-too-long"],
)
def test_a_row_whose_words_cannot_make_room_is_left_as_it_is(row: str) -> None:
    assert append_batches([row]) == [[row]]


def test_batches_fill_to_the_limit_and_no_further() -> None:
    stamp = "2026-12-12T18:00:00Z | STATUS | lane=x | n="
    overhead = len(stamp_request_cells(stamp, "0" * 36))
    half = (LIMIT - 1) // 2
    row = stamp + "a" * (half - overhead)
    longer = row + "a" * 2

    assert append_batches([row, row]) == [[row, row]]
    assert append_batches([row, longer]) == [[row], [longer]]


def test_a_row_that_just_fits_is_not_cut() -> None:
    stamp = '2026-12-12T18:00:00Z | MSG | lane=x | "'
    overhead = len(stamp_request_cells(stamp + '"', "0" * 36))
    row = stamp + "a" * (LIMIT - overhead) + '"'

    assert append_batches([row]) == [[row]]


class _Killed(BaseException):
    """The process ending between two appends: nothing in the run may catch it."""


def test_a_run_killed_between_appends_resends_no_landed_row(
    store: Path, ledger: Path
) -> None:
    good = _appender(ledger)
    calls: list[str] = []

    def append(rows: str) -> tuple[bool, str]:
        calls.append(rows)
        if len(calls) == 2:
            raise _Killed
        return good(rows)

    _ingest(store, LONG, "p-long")

    with pytest.raises(_Killed):
        _run(store, append)
    landed = len(ledger.read_text().splitlines()) - 1
    resumed = _run(store, append)

    assert resumed.pending == 0
    assert len(ledger.read_text().splitlines()) - 1 == landed + resumed.rows_appended
    assert _texts(ledger) == {"p-long": LONG}


@pytest.mark.parametrize("first", ["machine", "failed-append"])
def test_a_handled_item_takes_one_place_in_the_run_budget(
    store: Path, ledger: Path, first: str
) -> None:
    good = _appender(ledger)

    def append(rows: str) -> tuple[bool, str]:
        if "prompt=p-first" in rows:
            return False, "ledger append exit 1: busy"
        return good(rows)

    text = "<task-notification>done</task-notification>"
    _ingest(store, text if first == "machine" else "Ship it now.", "p-first")
    _ingest(store, GOOD, "p-good", seconds=1)

    result = _run(store, append, max_captures=1)

    assert _texts(ledger) == {}
    assert result.machine == (1 if first == "machine" else 0)


def test_an_unreadable_file_takes_no_place_in_the_run_budget(
    store: Path, ledger: Path
) -> None:
    path = _ingest(store, "A prompt whose file was damaged.", "p-bad")
    path.write_text("{")
    _ingest(store, GOOD, "p-good", seconds=1)

    result = _run(store, _appender(ledger), max_captures=1)

    assert result.errors[0].startswith(f"{path.name}: unreadable")
    assert _texts(ledger) == {"p-good": GOOD}
