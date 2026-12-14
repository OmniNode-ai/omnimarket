# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve writes to the database alone once the settings store says so (OMN-19609, L13).

RULING 2026-12-05T21:56:28Z: writes go to the database only, judged by the reducer's guards, and nothing
appends to the ledger file. Before this change the flip landed rows on the bus store with no judge at all,
and nothing chose the mode: the serve stood on the file judge for good.

- With no judge bound the serve refuses to flip, so it never lands an unjudged row.
- On the database a command the judge refuses is refused under the judge's rule; the file judge is never
  called and nothing lands.
- An accepted command lands with a ledger_seq, the file judge is never called, the file is untouched, and
  the accepted rows are handed on (the row events).
- The handover refuses to flip while a row of the file is not yet in the database.
- The mode is a setting of the settings store: no overlay means the file, as before.
- The judge reads the database's window and history, so a second RULING on an unacknowledged subject is
  refused there exactly as the file judge refuses it.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelBusAppend,
)
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    SERVE_MODE_OVERLAY_ID,
    ReducerBusJudge,
    load_serve_mode,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.row_event_journal import (
    events_for_rows,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import LedgerFlipFence
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerFile,
    ModelAppendCommandResult,
)

pytestmark = pytest.mark.unit

LEDGER = next(iter(GOVERNED_LEDGER_NAMES))

PRIOR = "2026-12-05T10:00:00Z | STATUS | lane=old | ticket=OMN-1 | req=00000000-0000-4000-8000-000000000001 | earlier"


class _FileJudge:
    """The file judge's append; the database-only serve must never call it."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls = 0

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.calls += 1
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


class _Sink:
    def __init__(self) -> None:
        self.landed: list[ModelBusAppend] = []

    def accepted(self, landed: ModelBusAppend) -> None:
        self.landed.append(landed)


def _ledger(tmp_path: Path) -> Path:
    path = tmp_path / "ledger.md"
    path.write_text(PRIOR + "\n", encoding="utf-8")
    return path


def _serve(
    path: Path,
    runner: _FileJudge,
    *,
    judge: InMemoryBusLedgerJudge | ReducerBusJudge | None,
    sink: _Sink | None = None,
    store: InMemoryBusLedgerStore | None = None,
) -> HandlerWorkLedgerAppendEffect:
    handler = HandlerWorkLedgerAppendEffect(
        runner,
        LocalLedgerFile(path),
        "h200",
        writer_principals=("developer",),
        operator_principal="operator",
        fence=LedgerFlipFence(),
    )
    if judge is not None:
        handler.bind_bus(
            store
            if store is not None
            else InMemoryBusLedgerStore(head=594929, head_row=PRIOR),
            judge,
            sink,
        )
    return handler


def _request(row: str) -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"{row} | req={request_id}",
        requested_by_lane="lane",
        requesting_host="h051",
        requested_at=datetime.now(UTC),
    )


STATUS = "2026-12-05T22:00:00Z | STATUS | lane=probe | ticket=OMN-19609 | probe"


def test_the_serve_refuses_to_flip_with_no_judge_bound(tmp_path: Path) -> None:
    serve = _serve(_ledger(tmp_path), _FileJudge(_ledger(tmp_path)), judge=None)
    flip = serve.flip_to_bus(drain_timeout_s=1)
    assert flip.flipped is False
    assert serve.mode is EnumLedgerAppendMode.FILE


def test_a_refused_command_is_refused_on_the_database_and_nothing_lands(
    tmp_path: Path,
) -> None:
    path = _ledger(tmp_path)
    runner = _FileJudge(path)
    store = InMemoryBusLedgerStore(head=10, head_row=PRIOR)
    judge = InMemoryBusLedgerJudge(refuse="OMN-18258 ruling guard rejected append")
    serve = _serve(path, runner, judge=judge, store=store)
    assert serve.flip_to_bus(drain_timeout_s=1).flipped is True

    receipt = serve.handle(_request(STATUS), writer_principal="developer")

    assert receipt.status is EnumWorkLedgerAppendStatus.REFUSED
    assert receipt.exit_code == 65
    assert receipt.message.startswith("OMN-18258 ruling guard rejected append")
    assert runner.calls == 0
    assert store.text() == ""


def test_an_accepted_command_lands_on_the_database_only(tmp_path: Path) -> None:
    path = _ledger(tmp_path)
    before = path.read_text(encoding="utf-8")
    runner = _FileJudge(path)
    sink = _Sink()
    serve = _serve(path, runner, judge=InMemoryBusLedgerJudge(), sink=sink)
    assert serve.flip_to_bus(drain_timeout_s=1).flipped is True

    receipt = serve.handle(_request(STATUS), writer_principal="developer")

    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED, receipt.message
    assert receipt.ledger_seq == 594930
    assert runner.calls == 0
    assert path.read_text(encoding="utf-8") == before
    assert [landed.ledger_seqs for landed in sink.landed] == [(594930,)]
    assert "principal=developer" in sink.landed[0].rows


def test_the_handover_refuses_while_a_file_row_is_missing_from_the_database(
    tmp_path: Path,
) -> None:
    path = _ledger(tmp_path)
    serve = _serve(path, _FileJudge(path), judge=InMemoryBusLedgerJudge())

    def missing(text: str | None) -> str | None:
        assert text is not None
        assert PRIOR in text
        return "1 row of the file is not in the database"

    flip = serve.flip_to_bus(drain_timeout_s=1, handover_check=missing)

    assert flip.flipped is False
    assert "not in the database" in flip.reason
    assert serve.mode is EnumLedgerAppendMode.FILE


def _overlay_root(tmp_path: Path, document: dict[str, object] | None) -> dict[str, str]:
    root = tmp_path / "settings"
    if document is not None:
        target = root / SERVE_MODE_OVERLAY_ID / "overlay.yaml"
        target.parent.mkdir(parents=True)
        target.write_text(yaml.safe_dump(document), encoding="utf-8")
    return {"ONEX_SKILL_OVERLAY_ROOTS": str(root)}


def test_no_setting_keeps_the_file(tmp_path: Path) -> None:
    mode = load_serve_mode(_overlay_root(tmp_path, None))
    assert mode.append_mode is EnumLedgerAppendMode.FILE


def test_the_setting_selects_the_database(tmp_path: Path) -> None:
    env = _overlay_root(tmp_path, {"schema_version": 1, "append_mode": "bus"})
    mode = load_serve_mode(env)
    assert mode.append_mode is EnumLedgerAppendMode.BUS
    assert mode.judge_window_hours == 24


class _History:
    def __init__(self, window: str) -> None:
        self.window = window

    def window_text(self) -> str:
        return self.window

    def has_friction_row(self, lane: str) -> bool:
        return False

    def ruling_stamps(self) -> frozenset[str]:
        return frozenset()

    def question_rows(self) -> str:
        return ""


def test_the_reducer_judge_reads_the_database_window(tmp_path: Path) -> None:
    ruling = '{stamp} | RULING | lane=orch-a | ticket=OMN-990001 | question=which way? | "go left"'
    history = _History(ruling.format(stamp="2026-12-05T21:59:00Z") + "\n")
    judge = ReducerBusJudge(history, ledger_name=LEDGER)

    refusal = judge.refusal(ruling.format(stamp="2026-12-05T22:00:10Z"))

    assert refusal is not None
    assert refusal.startswith("OMN-18258 ruling guard rejected append")
    assert judge.refusal(STATUS) is None


def test_the_row_events_match_the_file_judges_emit() -> None:
    rows = f"{STATUS} | req=00000000-0000-4000-8000-000000000002\n  a continuation\n"
    events = events_for_rows(rows, first_seq=594930, source="work-ledger-serve")

    assert [e.event_type for e in events] == [
        "work.ledger.status",
        "work.ledger.row_accepted",
    ]
    event = events[0]
    body = json.loads(event.payload_json)
    raw = rows.strip()
    assert event.event_type == "work.ledger.status"
    assert body == {
        "ledger_id": "rolling-work-ledger",
        "row_id": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
        "row_timestamp": "2026-12-05T22:00:00Z",
        "row_type": "STATUS",
        "raw_row": raw,
        "source": "work-ledger-serve",
        "ledger_seq": 594930,
    }
