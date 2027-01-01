# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: a ledger day is listed only after every copy reads back equal, and is searched in the file."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

from omnimarket.models.ledger_day_archive import (
    EnumLedgerArchiveVerdict,
    ModelLedgerArchiveRequest,
    ModelLedgerArchiveRow,
    ModelLedgerArchiveSearchRequest,
    ModelLedgerDayRead,
    ModelLedgerDayRows,
)
from omnimarket.topic_archive.live import (
    AgeArchiveCipher,
    LocalDirArchiveSink,
    NoArchiveCipher,
)
from tests.nodes.ledger_day_archive_containers import (
    archive_container,
    search_container,
)

pytestmark = pytest.mark.unit

_DAY = dt.date(2026, 12, 1)
_NOW = dt.datetime(2026, 12, 30, tzinfo=dt.UTC)
_TOPIC = "onex.evt.test.thing.v1"
_RECORD = {"limit_bytes": 9, "alert_bytes": 8, "keep_days": 14}


def _row(offset: int) -> ModelLedgerArchiveRow:
    return ModelLedgerArchiveRow(
        topic=_TOPIC,
        partition=offset % 2,
        kafka_offset=offset,
        ledger_entry_id=f"entry-{offset}",
        event_key=None if offset % 2 else b"k",
        event_value=f'{{"word":"needle-{offset}"}}'.encode() + b"\x00\xff",
        onex_headers="{}",
        envelope_id=f"env-{offset}",
        correlation_id=None,
        event_type="thing",
        source="test",
        event_timestamp=None,
        ledger_written_at=dt.datetime(2026, 12, 1, 5, offset, tzinfo=dt.UTC),
    )


class _Source:
    """Copied rows held in memory; it offers a read and nothing else."""

    def __init__(self, rows: list[ModelLedgerArchiveRow]) -> None:
        self.rows = rows

    def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
        return ModelLedgerDayRows(
            rows=[r for r in self.rows if r.topic == request.topic]
        )


class _LosingSink(LocalDirArchiveSink):
    """Gives back something else than it was given for the data object."""

    def put(self, name: str, data: bytes) -> None:
        super().put(name, data[:-1] if name.endswith(".age") else data)


def _cipher() -> AgeArchiveCipher:
    import pyrage

    identity = pyrage.x25519.Identity.generate()
    return AgeArchiveCipher(recipient=str(identity.to_public()), identity=str(identity))


def _archive(source: _Source, sinks: list, cipher: object, record: object = _RECORD):
    handler = archive_container(
        source=source,
        sinks=sinks,
        cipher=cipher,
        limit_record=lambda _id: record,
        clock=lambda: _NOW,
    )
    return handler.handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY))


def test_a_day_is_listed_and_a_row_is_found_in_the_file(tmp_path: Path) -> None:
    source = _Source([_row(i) for i in range(6)])
    cipher = _cipher()
    sinks = [LocalDirArchiveSink(tmp_path / "a"), LocalDirArchiveSink(tmp_path / "b")]
    result = _archive(source, sinks, cipher)
    assert result.verdict is EnumLedgerArchiveVerdict.LISTED
    assert result.file is not None
    assert result.file.rows == 6
    assert len(source.rows) == 6
    stored = (tmp_path / "a" / result.file.object_name).read_bytes()
    assert b"needle" not in stored
    assert not stored.startswith(b"PAR1")

    search = search_container(sink=sinks[1], cipher=cipher)
    found = search.handle(ModelLedgerArchiveSearchRequest(envelope_id="env-3"))
    (row,) = found.rows
    assert (row.topic, row.partition, row.kafka_offset) == (_TOPIC, 1, 3)
    assert row.event_value == source.rows[3].event_value
    by_text = search.handle(
        ModelLedgerArchiveSearchRequest(topic=_TOPIC, day=_DAY, text="needle-4")
    )
    assert [r.kafka_offset for r in by_text.rows] == [4]
    other_day = search.handle(
        ModelLedgerArchiveSearchRequest(day=_DAY + dt.timedelta(days=1))
    )
    assert other_day.rows == []
    assert other_day.files_read == 0


def test_a_copy_that_does_not_read_back_equal_is_not_listed(tmp_path: Path) -> None:
    sinks = [LocalDirArchiveSink(tmp_path / "a"), _LosingSink(tmp_path / "b")]
    result = _archive(_Source([_row(1)]), sinks, _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    for sink in sinks:
        assert not [n for n in sink.list_names("") if n.endswith(".manifest.json")]


def test_a_listed_file_is_never_written_over(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    cipher = _cipher()
    first = _archive(_Source([_row(1), _row(2)]), [sink], cipher)
    assert first.file is not None
    before = sink.get(first.file.object_name)
    again = _archive(_Source([_row(1), _row(2)]), [sink], cipher)
    assert again.verdict is EnumLedgerArchiveVerdict.ALREADY_LISTED
    fewer = _archive(_Source([_row(1)]), [sink], cipher)
    assert fewer.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert sink.get(first.file.object_name) == before


@pytest.mark.parametrize("record", [None, {"keep_days": 0}, {"keep_days": 40}])
def test_a_young_day_or_no_record_writes_nothing(
    tmp_path: Path, record: object
) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Source([_row(1)]), [sink], _cipher(), record)
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert sink.list_names("") == []


def test_an_unencrypted_copy_is_refused(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Source([_row(1)]), [sink], NoArchiveCipher())
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert sink.list_names("") == []


def test_an_empty_day_lists_no_file(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Source([]), [sink], _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.EMPTY
    assert sink.list_names("") == []


def test_a_source_that_changes_before_listing_is_not_listed(tmp_path: Path) -> None:
    class _Growing(_Source):
        def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
            seen = list(self.rows)
            self.rows.append(_row(len(self.rows) + 1))
            return ModelLedgerDayRows(rows=seen)

    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Growing([_row(1)]), [sink], _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert not [n for n in sink.list_names("") if n.endswith(".manifest.json")]


def test_rows_of_another_day_or_one_place_twice_write_nothing(tmp_path: Path) -> None:
    later = _row(2).model_copy(
        update={"ledger_written_at": dt.datetime(2026, 12, 2, tzinfo=dt.UTC)}
    )
    sink = LocalDirArchiveSink(tmp_path / "a")
    for rows in ([_row(1), later], [_row(1), _row(1)]):
        result = _archive(_Source(rows), [sink], _cipher())
        assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert sink.list_names("") == []


def test_the_same_place_given_as_both_copies_is_refused(tmp_path: Path) -> None:
    sinks = [LocalDirArchiveSink(tmp_path / "a"), LocalDirArchiveSink(tmp_path / "a")]
    result = _archive(_Source([_row(1)]), sinks, _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
