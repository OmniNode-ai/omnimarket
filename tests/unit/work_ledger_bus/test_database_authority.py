# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The database keeps the ledger's authority across a crash, an outage and a rollback (OMN-19609, L13).

RULING 2026-12-05T21:56:28Z: writes go to the database only. The flip in #7415 to #7646 moved the mode of
one process, so these cases lost or refused rows:

- the watermark that marks the file as an export was never written, so nothing refused a local append;
- a serve that restarted on an exported ledger took commands on the file judge, which the export refuses;
- a refused handover that had written the watermark left the file judge refusing every row;
- a mirrored row met by the fence got a retry receipt nobody reads, and its offset moved on;
- a database that does not answer came back as an error the writer does not send again;
- a rollback left the rows the database took out of the file and gave their sequences out a second time.
"""

from __future__ import annotations

import hashlib
import json
import stat
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolLabRunBus
from omnimarket.models.work_ledger_append import EnumLedgerAppendMode, ModelBusAppend
from omnimarket.nodes.node_work_ledger_append_effect import (
    EnumWorkLedgerAppendStatus,
    HandlerWorkLedgerAppendEffect,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
    database_flip,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    SERVE_MODE_OVERLAY_ID,
    ServeModeFollower,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.ledger_export import (
    EXPORT_MODE,
    LedgerExporter,
    read_export_watermark,
    seq_cache_path,
    write_export_watermark,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers import LedgerFlipFence
from omnimarket.nodes.node_work_ledger_append_effect.protocols import (
    LocalLedgerFile,
    ModelAppendCommandResult,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreUnavailableError,
)
from omnimarket.work_ledger_bus.bus import WorkLedgerAppendHost

pytestmark = pytest.mark.unit

PRIOR = "2026-12-14T10:00:00Z | STATUS | lane=old | ticket=OMN-1 | req=00000000-0000-4000-8000-000000000001 | earlier"
HEADER = "# ledger\n\n## §5 Action Log (append-only)\n\n"


class _Table(InMemoryBusLedgerStore):
    """The table of the database: survives a serve, and can stop answering."""

    def __init__(self) -> None:
        super().__init__(head=1, head_row=PRIOR)
        self.down = False
        self.missing: list[str] = []
        self.cut_after_commit = False

    def _answer(self) -> None:
        if self.down:
            raise LedgerStoreUnavailableError("ConnectionRefusedError")

    def lookup(self, request_id: UUID) -> ModelBusAppend | None:
        self._answer()
        return super().lookup(request_id)

    def append(self, request_id: UUID, row_count: int, rows: str) -> ModelBusAppend:
        self._answer()
        landed = super().append(request_id, row_count, rows)
        if self.cut_after_commit:
            self.cut_after_commit = False
            raise LedgerStoreUnavailableError("ConnectionDoesNotExistError")
        return landed

    def committed_head(self) -> int:
        self._answer()
        return super().committed_head()

    def missing_row_ids(self, row_ids: list[str]) -> list[str]:
        return [row_id for row_id in row_ids if row_id in self.missing]


class _ExportRows:
    def __init__(self, table: _Table) -> None:
        self.table = table

    def rows_after(self, seq: int, limit: int) -> list[tuple[int, str]]:
        self.table._answer()
        return [r for r in self.table.rows_by_seq() if r[0] > seq][:limit]

    def head(self) -> int:
        return self.table.committed_head()


class _FileJudge:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls = 0

    def append(self, rows: str) -> ModelAppendCommandResult:
        self.calls += 1
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(rows + "\n")
        return ModelAppendCommandResult(exit_code=0)


class _Follower(ServeModeFollower):
    """The follower on a table double in place of Postgres."""

    def __init__(self, handler: Any, table: _Table, **kwargs: Any) -> None:
        super().__init__(
            handler,
            ledger_name="ledger.md",
            handover_wait_s=0.0,
            drain_timeout_s=5.0,
            export_rows=_ExportRows(table),
            **kwargs,
        )
        self._table = table

    def _bind(self, window_hours: int) -> Any:
        self._handler.bind_bus(self._table, InMemoryBusLedgerJudge(), None)
        return self._table


class _Host:
    """One ledger host: the file, the table behind it, the setting, and the serve that runs now."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path
        self.ledger = tmp_path / "ledger.md"
        self.ledger.write_text(HEADER + PRIOR + "\n", encoding="utf-8")
        self.table = _Table()
        self.judge = _FileJudge(self.ledger)
        self.set_mode("file")
        self.start()

    def set_mode(self, mode: str) -> None:
        overlay = self.root / "settings" / SERVE_MODE_OVERLAY_ID / "overlay.yaml"
        overlay.parent.mkdir(parents=True, exist_ok=True)
        overlay.write_text(f"schema_version: 1\nappend_mode: {mode}\n")

    def start(self) -> None:
        """A new serve process: a new handler that knows nothing of the one before it."""
        self.serve = HandlerWorkLedgerAppendEffect(
            self.judge,
            LocalLedgerFile(self.ledger),
            "ledger-host",
            writer_principals=("developer",),
            operator_principal="operator",
            fence=LedgerFlipFence(),
        )
        self.follower = _Follower(
            self.serve,
            self.table,
            ledger=self.ledger,
            environ={"ONEX_SKILL_OVERLAY_ROOTS": str(self.root / "settings")},
        )
        self.follower.hold_if_exported()

    def export(self) -> int:
        return LedgerExporter(_ExportRows(self.table), self.ledger).export_once()

    def send(self, request: ModelWorkLedgerAppendRequest | None = None) -> Any:
        return self.serve.handle(request or _request(), writer_principal="developer")


def _request(text: str = "probe") -> ModelWorkLedgerAppendRequest:
    request_id = uuid4()
    return ModelWorkLedgerAppendRequest(
        request_id=request_id,
        rows=f"2026-12-14T12:00:00Z | STATUS | lane=probe | ticket=OMN-19609 | req={request_id} | {text}",
        requested_by_lane="lane",
        requesting_host="lab-host",
        requested_at=datetime.now(UTC),
    )


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Host:
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    return _Host(tmp_path)


def _flipped(host: _Host) -> _Host:
    host.set_mode("bus")
    done = host.follower.apply_once()
    assert "flipped=True" in done, done
    return host


def test_the_flip_marks_the_file_as_an_export_at_the_fence_seq(host: _Host) -> None:
    _flipped(host)

    assert host.serve.mode is EnumLedgerAppendMode.BUS
    assert read_export_watermark(host.ledger) == 1
    assert stat.S_IMODE(host.ledger.stat().st_mode) == EXPORT_MODE


def test_a_refused_handover_leaves_the_file_writable_and_unmarked(host: _Host) -> None:
    host.table.missing = [hashlib.sha256(PRIOR.encode()).hexdigest()]
    host.set_mode("bus")

    done = host.follower.apply_once()

    assert "flipped=False" in done
    assert read_export_watermark(host.ledger) is None
    receipt = host.send()
    assert receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert host.judge.calls == 1


def test_a_handover_whose_mark_cannot_be_written_stays_on_the_file(
    host: _Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: LedgerExporter, seq: int, **_: str) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(LedgerExporter, "take_over", broken)
    host.set_mode("bus")

    assert "flipped=False" in host.follower.apply_once()
    assert host.send().status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert host.judge.calls == 1


def test_a_restart_on_an_exported_ledger_takes_nothing_until_it_is_on_the_database(
    host: _Host,
) -> None:
    """The export is behind the table, which is the state a crash leaves."""
    _flipped(host)
    assert host.send().ledger_seq == 2
    assert PRIOR in host.ledger.read_text().splitlines()[-1]  # not exported yet

    host.start()
    early = _request("sent while the serve starts")
    assert host.send(early).status is EnumWorkLedgerAppendStatus.RETRY
    assert host.follower.apply_once() == "resumed on the database"

    late = host.send(early)
    assert late.status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert late.ledger_seq == 3
    assert host.judge.calls == 0


def test_a_restart_with_the_database_down_keeps_asking_for_a_retry(host: _Host) -> None:
    _flipped(host)
    host.start()
    host.table.down = True
    assert "asked to retry" in host.follower.apply_once()
    request = _request()
    assert host.send(request).status is EnumWorkLedgerAppendStatus.RETRY

    host.table.down = False
    host.follower.apply_once()
    assert host.send(request).ledger_seq == 2
    assert host.judge.calls == 0


def test_a_crash_between_the_mark_and_the_mode_resumes_on_the_database(
    host: _Host,
) -> None:
    """The mark is on disk and the process died before it served one row from the database."""
    write_export_watermark(host.ledger, 1)
    host.set_mode("bus")
    host.start()
    host.follower.apply_once()
    assert host.send().ledger_seq == 2
    assert host.judge.calls == 0


def test_a_database_that_does_not_answer_asks_the_writer_to_retry(host: _Host) -> None:
    _flipped(host)
    host.table.down = True
    request = _request()

    refused = host.send(request)

    assert (refused.status, refused.exit_code) == (EnumWorkLedgerAppendStatus.RETRY, 75)
    host.table.down = False
    assert host.send(request).status is EnumWorkLedgerAppendStatus.ACCEPTED


def test_a_commit_whose_answer_was_lost_lands_one_row(host: _Host) -> None:
    _flipped(host)
    host.table.cut_after_commit = True
    request = _request()

    assert host.send(request).status is EnumWorkLedgerAppendStatus.RETRY
    again = host.send(request)

    assert again.status is EnumWorkLedgerAppendStatus.DUPLICATE
    assert again.ledger_seq == 2
    assert host.table.head == 2


def test_the_rollback_writes_the_missing_rows_and_gives_the_sequence_back(
    host: _Host,
) -> None:
    _flipped(host)
    sent = [_request(f"row {n}") for n in range(3)]
    for request in sent[:2]:
        host.send(request)
    assert host.export() == 2
    host.send(sent[2])  # on the database, not in the file
    host.set_mode("file")

    done = host.follower.apply_once()

    assert "restored=True" in done, done
    assert host.serve.mode is EnumLedgerAppendMode.FILE
    assert read_export_watermark(host.ledger) is None
    text = host.ledger.read_text(encoding="utf-8")
    for request in sent:
        assert text.count(f"req={request.request_id}") == 1
    assert stat.S_IMODE(host.ledger.stat().st_mode) == 0o644
    cache = json.loads(seq_cache_path(host.ledger).read_text())
    data = host.ledger.read_bytes()
    assert (cache["ledger_seq"], cache["offset"]) == (4, len(data))
    assert cache["tail"] == hashlib.sha256(data[-256:]).hexdigest()
    # A request the database took is a duplicate for the file judge, and a new one lands on the file,
    # whether or not the database answers.
    assert host.send(sent[2]).status is EnumWorkLedgerAppendStatus.DUPLICATE
    host.table.down = True
    assert host.send().status is EnumWorkLedgerAppendStatus.ACCEPTED
    assert host.judge.calls == 1


def test_a_setting_that_goes_missing_keeps_the_database(host: _Host) -> None:
    _flipped(host)
    (host.root / "settings" / SERVE_MODE_OVERLAY_ID / "overlay.yaml").unlink()

    assert host.follower.apply_once() == ""
    host.start()
    assert host.follower.apply_once() == "resumed on the database"
    assert host.follower.apply_once() == ""

    assert host.serve.mode is EnumLedgerAppendMode.BUS
    assert read_export_watermark(host.ledger) == 1


def test_a_unit_rendered_again_without_the_database_still_finds_it(
    host: _Host, tmp_path: Path
) -> None:
    """The drift fix re-rendered the ledger host's unit on 2026-12-14; a setting it drops is on disk."""
    held = tmp_path / "db.env"
    held.write_text("OMNINODE_INTERNAL_DB_URL=postgresql://scratch@localhost/x\n")
    host.follower._environ = {
        **(host.follower._environ or {}),
        "ONEX_WORK_LEDGER_DB_ENV_FILE": str(held),
    }
    _flipped(host)

    found = database_flip.resolve_db_url({}, ledger=host.ledger)

    assert found == "postgresql://scratch@localhost/x"
    host.set_mode("file")
    assert "restored=True" in host.follower.apply_once()
    with pytest.raises(database_flip.WorkLedgerDbConfigError):
        database_flip.resolve_db_url({}, ledger=host.ledger)


def test_a_rollback_with_the_database_down_is_refused(host: _Host) -> None:
    _flipped(host)
    host.table.down = True
    host.set_mode("file")

    assert "restored=False" in host.follower.apply_once()

    assert host.serve.mode is EnumLedgerAppendMode.BUS
    assert read_export_watermark(host.ledger) == 1


def test_two_writers_through_the_flip_lose_and_double_nothing(host: _Host) -> None:
    requests = [_request(f"w{n}") for n in range(60)]
    receipts: dict[UUID, Any] = {}

    def writer(mine: list[ModelWorkLedgerAppendRequest]) -> None:
        for request in mine:
            while True:
                receipt = host.serve.handle(request, writer_principal="developer")
                if receipt.status is not EnumWorkLedgerAppendStatus.RETRY:
                    receipts[request.request_id] = receipt
                    break
                time.sleep(0.001)

    # The table learns the rows the file judge takes as they land, as the journal does on the host.
    real = host.judge.append

    def land(rows: str) -> ModelAppendCommandResult:
        result = real(rows)
        InMemoryBusLedgerStore.append(host.table, uuid4(), 1, rows + "\n")
        return result

    object.__setattr__(host.judge, "append", land)
    threads = [
        threading.Thread(target=writer, args=(requests[n::2],)) for n in range(2)
    ]
    for thread in threads:
        thread.start()
    host.set_mode("bus")
    assert "flipped=True" in host.follower.apply_once()
    for thread in threads:
        thread.join(20)

    host.export()
    text = host.ledger.read_text(encoding="utf-8")
    assert len(receipts) == 60
    for request in requests:
        assert receipts[request.request_id].exit_code == 0
        assert text.count(f"req={request.request_id}") == 1
    seqs = [seq for seq, _ in host.table.rows_by_seq()]
    assert seqs == list(range(2, 62))


class _Held:
    """The table's side of the catch-up: what it holds, and what was placed."""

    def __init__(self, held: dict[str, int | None]) -> None:
        self.held = {hashlib.sha256(k.encode()).hexdigest(): v for k, v in held.items()}
        self.placed: list[tuple[int | None, str]] = []

    def sequences(self, row_ids: list[str]) -> dict[str, int | None]:
        return {r: self.held[r] for r in row_ids if r in self.held}

    def place(self, rows: list[tuple[int | None, str]]) -> None:
        self.placed += rows

    def missing_row_ids(self, row_ids: list[str]) -> list[str]:
        return [r for r in row_ids if r not in self.held]


def _numbered(tmp_path: Path, last_seq: int, rows: list[str]) -> tuple[Path, str]:
    ledger = tmp_path / "ledger.md"
    text = HEADER + "".join(row + "\n" for row in rows)
    ledger.write_text(text, encoding="utf-8")
    cache = seq_cache_path(ledger)
    cache.parent.mkdir()
    cache.write_text(json.dumps({"ledger_seq": last_seq, "offset": len(text.encode())}))
    return ledger, text


def test_the_handover_writes_the_files_late_rows_under_the_judges_sequences(
    tmp_path: Path,
) -> None:
    rows = [_row(0), _row(1), _row(2), _row(3), _row(1), _row(4)]  # 101 to 106
    ledger, text = _numbered(tmp_path, 106, rows)
    # Row 0 is also in an older file, and row 1 is twice in this one: the database holds each once.
    table = _Held({_row(0): 40, _row(1): 102, _row(3): 104})

    assert database_flip.place_missing_rows(table, ledger, text) == 2

    assert table.placed == [(103, _row(2)), (106, _row(4))]


def test_a_row_numbered_otherwise_refuses_the_handover(tmp_path: Path) -> None:
    ledger, text = _numbered(tmp_path, 105, [_row(n) for n in range(5)])
    table = _Held({_row(1): 103})

    with pytest.raises(
        database_flip.SequenceMismatchError, match="103 in the database"
    ):
        database_flip.place_missing_rows(table, ledger, text)

    assert table.placed == []


def test_rows_past_the_judges_cache_are_not_numbered_by_guess(tmp_path: Path) -> None:
    ledger, text = _numbered(tmp_path, 105, [_row(n) for n in range(5)])
    table = _Held({})
    assert database_flip.place_missing_rows(table, ledger, text + _row(5) + "\n") == 0
    assert table.placed == []


class _Bus:
    def __init__(self) -> None:
        self.published: list[tuple[str, bytes]] = []

    async def publish(self, topic: str, key: bytes, value: bytes) -> None:
        self.published.append((topic, value))


async def test_a_mirrored_row_met_by_the_fence_is_waited_out(host: _Host) -> None:
    _flipped(host)
    host.start()  # fenced until the follower resumes
    append_host = WorkLedgerAppendHost(
        cast(ProtocolLabRunBus, _Bus()),
        host.serve,
        writer_principals=("developer",),
        operator_principal="operator",
        mirror_retry_poll_s=0.01,
    )
    timer = threading.Timer(0.1, host.follower.apply_once)
    timer.start()
    request = _request("a mirrored terminal")

    await append_host._append_and_publish(
        request, None, mirror=True, writer_principal="operator"
    )

    assert host.table.lookup(request.request_id) is not None


async def test_a_mirrored_row_that_stays_fenced_withholds_its_offset(
    host: _Host,
) -> None:
    _flipped(host)
    host.start()
    bus = _Bus()
    append_host = WorkLedgerAppendHost(
        cast(ProtocolLabRunBus, bus),
        host.serve,
        writer_principals=("developer",),
        operator_principal="operator",
        mirror_retry_wait_s=0.05,
        mirror_retry_poll_s=0.01,
    )
    with pytest.raises(RuntimeError, match="retry"):
        await append_host._append_and_publish(
            _request(), None, mirror=True, writer_principal="operator"
        )
    assert bus.published == []


def test_a_connection_fault_is_retryable_and_a_statement_fault_is_not() -> None:
    def raises(exc: Exception) -> Callable[[], None]:
        async def call() -> None:
            raise exc

        return lambda: database_flip._run(call())

    class _ShutdownError(Exception):
        sqlstate = "57P01"

    class _BadColumnError(Exception):
        sqlstate = "42703"

    for fault in (ConnectionRefusedError(), TimeoutError(), _ShutdownError()):
        with pytest.raises(LedgerStoreUnavailableError):
            raises(fault)()
    with pytest.raises(_BadColumnError):
        raises(_BadColumnError())()


def _row(n: int) -> str:
    return f"2026-12-14T12:00:00Z | STATUS | lane=r{n} | ticket=OMN-1 | row {n}"


def test_the_export_rolls_its_own_file_and_holds_each_row_once(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.md"
    ledger.write_text(HEADER + PRIOR + "\n", encoding="utf-8")

    class _Rows:
        upto = 25

        def rows_after(self, seq: int, limit: int) -> list[tuple[int, str]]:
            return [(n, _row(n)) for n in range(seq + 1, self.upto + 1)]

        def head(self) -> int:
            return self.upto

    rows = _Rows()
    exporter = LedgerExporter(rows, ledger, roll_max_rows=20, roll_keep_rows=10)
    exporter.init_watermark(1)
    assert exporter.export_once() == 24
    archive = next((tmp_path / "archive").iterdir())
    live = ledger.read_text(encoding="utf-8")
    assert live.startswith(
        "# ledger\n\n## §5 Action Log (append-only)\n\n<!-- ledger-roll:"
    )
    assert [line for line in live.splitlines() if " | STATUS | " in line] == [
        _row(n) for n in range(16, 26)
    ]

    # A pass that died after the archive and the file and before the watermark is repeated whole.
    exporter.init_watermark(1)
    exporter.export_once()
    rows.upto = 45
    exporter.export_once()

    held = archive.read_text(encoding="utf-8") + ledger.read_text(encoding="utf-8")
    for n in range(16, 46):
        assert held.count(_row(n) + "\n") == 1, n
    assert ledger.read_text(encoding="utf-8").count("<!-- ledger-roll:") == 1
