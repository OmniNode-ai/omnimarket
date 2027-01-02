# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: a ledger day is listed only after every copy reads back equal, and is searched in the file."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pytest

from omnimarket.handlers.handler_ledger_day_parquet import HandlerLedgerDayParquet
from omnimarket.models.ledger_day_archive import (
    EnumLedgerArchiveVerdict,
    ModelLedgerArchiveRequest,
    ModelLedgerArchiveRow,
    ModelLedgerArchiveSearchRequest,
    ModelLedgerDayParquet,
    ModelLedgerDayRead,
    ModelLedgerDayRows,
)
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_archive import (
    HandlerLedgerDayArchive,
)
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_rows import (
    HandlerLedgerDayRows,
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


def test_a_parquet_file_whose_rows_differ_from_the_source_is_not_listed(
    tmp_path: Path,
) -> None:
    """A writer returning the source digest for altered rows is caught on read-back."""
    from omnimarket.handlers.handler_ledger_day_parquet import HandlerLedgerDayParquet
    from omnimarket.models.ledger_day_archive import ModelLedgerDayParquet

    class _AlteringParquet(HandlerLedgerDayParquet):
        def handle(self, request: ModelLedgerDayRows) -> ModelLedgerDayParquet:
            genuine = super().handle(request)
            if not request.rows:
                return genuine
            altered = [
                request.rows[0].model_copy(update={"event_value": b"tampered"}),
                *request.rows[1:],
            ]
            return ModelLedgerDayParquet(
                data=super().handle(ModelLedgerDayRows(rows=altered)).data,
                content_sha256=genuine.content_sha256,
            )

    sink = LocalDirArchiveSink(tmp_path / "a")
    handler = archive_container(
        source=_Source([_row(1), _row(2)]),
        sinks=[sink],
        cipher=_cipher(),
        limit_record=lambda _id: _RECORD,
        clock=lambda: _NOW,
        parquet=_AlteringParquet(),
    )
    result = handler.handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY))
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert result.reason == "parquet_rows"
    assert sink.list_names("") == []


def test_a_source_changing_one_value_on_the_second_read_is_not_listed(
    tmp_path: Path,
) -> None:
    """Same row count, one event_value changed before listing, is source_changed."""

    class _Changing(_Source):
        def __init__(self, rows: list[ModelLedgerArchiveRow]) -> None:
            super().__init__(rows)
            self._reads = 0

        def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
            self._reads += 1
            rows = [r for r in self.rows if r.topic == request.topic]
            if self._reads > 1 and rows:
                rows = [
                    rows[0].model_copy(update={"event_value": b"changed"}),
                    *rows[1:],
                ]
            return ModelLedgerDayRows(rows=rows)

    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Changing([_row(1), _row(2)]), [sink], _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert result.reason == "source_changed"
    assert not [n for n in sink.list_names("") if n.endswith(".manifest.json")]


@pytest.mark.parametrize("tamper", ["data", "delete_data", "delete_manifest"])
def test_a_day_listed_in_two_sinks_is_not_already_listed_when_one_copy_differs(
    tmp_path: Path, tamper: str
) -> None:
    """Any divergence in the second sink makes re-archiving a mismatch."""
    sinks = [LocalDirArchiveSink(tmp_path / "a"), LocalDirArchiveSink(tmp_path / "b")]
    cipher = _cipher()
    first = _archive(_Source([_row(1), _row(2)]), sinks, cipher)
    assert first.verdict is EnumLedgerArchiveVerdict.LISTED
    assert first.file is not None
    manifest_name = first.file.object_name + ".manifest.json"
    second_path = tmp_path / "b" / first.file.object_name
    if tamper == "data":
        sinks[1].put(
            first.file.object_name, sinks[1].get(first.file.object_name) + b"x"
        )
    elif tamper == "delete_data":
        second_path.unlink()
    else:
        (tmp_path / "b" / manifest_name).unlink()
    again = _archive(_Source([_row(1), _row(2)]), sinks, cipher)
    assert again.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert again.reason == "existing_manifest"


def test_a_manifest_differing_only_in_listed_at_is_a_mismatch(
    tmp_path: Path,
) -> None:
    """Manifests that differ in any field, even listed_at, are manifests_differ."""

    sinks = [LocalDirArchiveSink(tmp_path / "a"), LocalDirArchiveSink(tmp_path / "b")]
    cipher = _cipher()
    first = _archive(_Source([_row(1), _row(2)]), sinks, cipher)
    assert first.file is not None
    manifest_name = first.file.object_name + ".manifest.json"
    manifest = json.loads(sinks[1].get(manifest_name).decode("utf-8"))
    manifest["listed_at"] = "2026-12-31T00:00:00Z"
    sinks[1].put(manifest_name, json.dumps(manifest).encode("utf-8"))
    again = _archive(_Source([_row(1), _row(2)]), sinks, cipher)
    assert again.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert again.reason == "manifests_differ"


@pytest.mark.parametrize("field", list(ModelLedgerArchiveRow.model_fields))
def test_changing_any_field_changes_the_content_hash(field: str) -> None:

    base = ModelLedgerArchiveRow(
        topic=_TOPIC,
        partition=1,
        kafka_offset=7,
        ledger_entry_id="entry-7",
        event_key=b"key",
        event_value=b"value",
        onex_headers='{"a": 1}',
        envelope_id="env-7",
        correlation_id="corr-7",
        event_type="thing",
        source="test",
        event_timestamp=dt.datetime(2026, 12, 1, 1, tzinfo=dt.UTC),
        ledger_written_at=dt.datetime(2026, 12, 1, 2, tzinfo=dt.UTC),
    )
    assert all(
        getattr(base, name) is not None for name in ModelLedgerArchiveRow.model_fields
    )
    alternatives = {
        "topic": "onex.evt.other.thing.v1",
        "partition": 2,
        "kafka_offset": 8,
        "ledger_entry_id": "entry-other",
        "event_key": b"other-key",
        "event_value": b"other-value",
        "onex_headers": '{"a": 2}',
        "envelope_id": "env-other",
        "correlation_id": "corr-other",
        "event_type": "other",
        "source": "other",
        "event_timestamp": dt.datetime(2026, 12, 1, 3, tzinfo=dt.UTC),
        "ledger_written_at": dt.datetime(2026, 12, 1, 4, tzinfo=dt.UTC),
    }
    handler = HandlerLedgerDayParquet()
    original = handler.handle(ModelLedgerDayRows(rows=[base])).content_sha256
    changed = handler.handle(
        ModelLedgerDayRows(rows=[base.model_copy(update={field: alternatives[field]})])
    ).content_sha256
    assert changed != original


def test_a_source_returning_another_topic_is_refused(tmp_path: Path) -> None:
    class _Unfiltered:
        def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
            return ModelLedgerDayRows(
                rows=[_row(1).model_copy(update={"topic": "onex.evt.other.thing.v1"})]
            )

    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Unfiltered(), [sink], _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert result.reason == "rows_outside_the_day_or_one_place_twice"
    assert sink.list_names("") == []


def test_no_sinks_is_refused(tmp_path: Path) -> None:
    result = _archive(_Source([_row(1)]), [], _cipher())
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert result.reason == "no_sinks"


def test_keep_days_true_is_refused(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Source([_row(1)]), [sink], _cipher(), {"keep_days": True})
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert result.reason == "keep_days"
    assert sink.list_names("") == []


def test_keep_days_28_is_listed_at_boundary(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    result = _archive(_Source([_row(1)]), [sink], _cipher(), {"keep_days": 28})
    assert result.verdict is EnumLedgerArchiveVerdict.LISTED


def test_no_copies_or_key_is_refused(tmp_path: Path) -> None:
    result = HandlerLedgerDayArchive().handle(
        ModelLedgerArchiveRequest(
            topic=_TOPIC, day=_DAY, copy_dirs=[tmp_path / "a"], age_recipient=""
        )
    )
    assert result.verdict is EnumLedgerArchiveVerdict.REFUSED
    assert result.reason == "no_copies_or_key"


def test_tampered_manifest_rows_is_existing_manifest(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    cipher = _cipher()
    first = _archive(_Source([_row(1), _row(2)]), [sink], cipher)
    assert first.file is not None
    manifest_name = first.file.object_name + ".manifest.json"
    manifest = json.loads(sink.get(manifest_name).decode("utf-8"))
    manifest["rows"] = manifest["rows"] + 1
    sink.put(manifest_name, json.dumps(manifest).encode("utf-8"))
    again = _archive(_Source([_row(1), _row(2)]), [sink], cipher)
    assert again.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert again.reason == "existing_manifest"


class _ConstantDigestParquet(HandlerLedgerDayParquet):
    def __init__(self, drop_first: bool = False) -> None:
        self._calls = 0
        self._drop_first = drop_first

    def handle(self, request: ModelLedgerDayRows) -> ModelLedgerDayParquet:
        self._calls += 1
        rows = request.rows
        if self._drop_first and self._calls == 1 and rows:
            rows = rows[:-1]
        genuine = super().handle(ModelLedgerDayRows(rows=rows))
        return ModelLedgerDayParquet(data=genuine.data, content_sha256="0" * 64)


def test_row_count_checked_even_when_hashes_agree(tmp_path: Path) -> None:
    sink = LocalDirArchiveSink(tmp_path / "a")
    handler = archive_container(
        source=_Source([_row(1), _row(2)]),
        sinks=[sink],
        cipher=_cipher(),
        limit_record=lambda _id: _RECORD,
        clock=lambda: _NOW,
        parquet=_ConstantDigestParquet(drop_first=True),
    )
    result = handler.handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY))
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert result.reason == "parquet_rows"


def test_source_growing_on_second_read_is_source_changed(tmp_path: Path) -> None:
    class _GrowingOnce(_Source):
        def __init__(self, rows: list[ModelLedgerArchiveRow]) -> None:
            super().__init__(rows)
            self._reads = 0

        def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
            self._reads += 1
            rows = [r for r in self.rows if r.topic == request.topic]
            if self._reads > 1:
                rows = [*rows, _row(3)]
            return ModelLedgerDayRows(rows=rows)

    sink = LocalDirArchiveSink(tmp_path / "a")
    handler = archive_container(
        source=_GrowingOnce([_row(1), _row(2)]),
        sinks=[sink],
        cipher=_cipher(),
        limit_record=lambda _id: _RECORD,
        clock=lambda: _NOW,
        parquet=_ConstantDigestParquet(),
    )
    result = handler.handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY))
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert result.reason == "source_changed"
    assert not [n for n in sink.list_names("") if n.endswith(".manifest.json")]


def test_day_rows_reader_uses_readonly_session(monkeypatch) -> None:
    recorded: dict = {}

    class _Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, *args, **kwargs):
            pass

        def fetchall(self):
            return []

    class _Conn:
        def set_session(self, **kwargs):
            recorded.update(kwargs)

        def cursor(self):
            return _Cursor()

        def close(self):
            pass

    class _Fake:
        @staticmethod
        def connect(_dsn):
            return _Conn()

    monkeypatch.setitem(sys.modules, "psycopg2", _Fake())
    result = HandlerLedgerDayRows().handle(ModelLedgerDayRead(topic=_TOPIC, day=_DAY))
    assert result.rows == []
    assert recorded == {"readonly": True}
