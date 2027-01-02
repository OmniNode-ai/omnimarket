# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: the search says what it could not read, and when it stopped short."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import pytest

from omnimarket.handlers.handler_ledger_day_parquet import HandlerLedgerDayParquet
from omnimarket.models.ledger_day_archive import (
    ModelLedgerArchiveRequest,
    ModelLedgerArchiveRow,
    ModelLedgerArchiveSearchRequest,
    ModelLedgerDayRead,
    ModelLedgerDayRows,
)
from omnimarket.nodes.node_ledger_archive_search_effect.handlers.handler_ledger_archive_search import (
    HandlerLedgerArchiveSearch,
)
from omnimarket.topic_archive.live import AgeArchiveCipher, LocalDirArchiveSink
from tests.nodes.ledger_day_archive_containers import (
    archive_container,
    search_container,
)

pytestmark = pytest.mark.unit

_TOPIC = "onex.evt.test.thing.v1"


class _Source:
    def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
        topic, day = request.topic, request.day
        rows = [
            ModelLedgerArchiveRow(
                topic=topic,
                partition=0,
                kafka_offset=offset,
                ledger_entry_id=f"e-{offset}",
                event_key=None,
                event_value=b"same",
                onex_headers="{}",
                envelope_id=None,
                correlation_id="run-1",
                event_type=None,
                source=None,
                event_timestamp=None,
                ledger_written_at=dt.datetime.combine(day, dt.time(1), tzinfo=dt.UTC),
            )
            for offset in range(3)
        ]
        return ModelLedgerDayRows(rows=rows)


def test_limit_is_said_and_a_changed_file_is_named(tmp_path: Path) -> None:
    import pyrage

    identity = pyrage.x25519.Identity.generate()
    cipher = AgeArchiveCipher(
        recipient=str(identity.to_public()), identity=str(identity)
    )
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=cipher,
        limit_record=lambda _id: {"keep_days": 14},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    listed = archive.handle(
        ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 1))
    )
    assert listed.file is not None
    search = search_container(sink=sink, cipher=cipher)

    short = search.handle(
        ModelLedgerArchiveSearchRequest(correlation_id="run-1", limit=2)
    )
    assert len(short.rows) == 2
    assert short.truncated

    sink.put(listed.file.object_name, b"not the listed bytes")
    broken = search.handle(ModelLedgerArchiveSearchRequest(correlation_id="run-1"))
    assert broken.rows == []
    assert broken.files_read == 0
    assert broken.unreadable == [listed.file.object_name]


def test_a_search_with_no_registered_effects_uses_what_the_request_names(
    tmp_path: Path,
) -> None:
    import pyrage

    identity = pyrage.x25519.Identity.generate()
    key = tmp_path / "identity"
    key.write_text(str(identity), encoding="utf-8")
    search = HandlerLedgerArchiveSearch()

    found = search.handle(
        ModelLedgerArchiveSearchRequest(
            copy_dir=tmp_path / "a",
            age_recipient=str(identity.to_public()),
            age_identity_file=key,
        )
    )
    assert found.rows == []
    assert found.files_read == 0

    with pytest.raises(ValueError, match="copy_dir"):
        search.handle(ModelLedgerArchiveSearchRequest())


def test_search_by_correlation_id_returns_only_the_matching_rows(
    tmp_path: Path,
) -> None:
    """A correlation_id filter excludes rows carrying other correlation ids."""
    import pyrage

    class _Correlated:
        def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
            return ModelLedgerDayRows(
                rows=[
                    ModelLedgerArchiveRow(
                        topic=request.topic,
                        partition=0,
                        kafka_offset=offset,
                        ledger_entry_id=f"e-{offset}",
                        event_key=None,
                        event_value=b"same",
                        onex_headers="{}",
                        envelope_id=None,
                        correlation_id=f"run-{offset}",
                        event_type=None,
                        source=None,
                        event_timestamp=None,
                        ledger_written_at=dt.datetime.combine(
                            request.day, dt.time(1), tzinfo=dt.UTC
                        ),
                    )
                    for offset in range(3)
                ]
            )

    identity = pyrage.x25519.Identity.generate()
    cipher = AgeArchiveCipher(
        recipient=str(identity.to_public()), identity=str(identity)
    )
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Correlated(),
        sinks=[sink],
        cipher=cipher,
        limit_record=lambda _id: {"keep_days": 14},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    listed = archive.handle(
        ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 1))
    )
    assert listed.file is not None
    search = search_container(sink=sink, cipher=cipher)
    found = search.handle(ModelLedgerArchiveSearchRequest(correlation_id="run-2"))
    assert [row.kafka_offset for row in found.rows] == [2]
    assert all(row.correlation_id == "run-2" for row in found.rows)
    assert found.files_read == 1


def test_an_unreadable_manifest_is_named_and_other_files_are_still_read(
    tmp_path: Path,
) -> None:
    """Invalid JSON in one manifest does not stop the other listed file."""
    import pyrage

    identity = pyrage.x25519.Identity.generate()
    cipher = AgeArchiveCipher(
        recipient=str(identity.to_public()), identity=str(identity)
    )
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=cipher,
        limit_record=lambda _id: {"keep_days": 14},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    first = archive.handle(
        ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 1))
    )
    second = archive.handle(
        ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 2))
    )
    assert first.file is not None
    assert second.file is not None
    bad_name = first.file.object_name + ".manifest.json"
    sink.put(bad_name, b"not json")
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest(correlation_id="run-1")
    )
    assert bad_name in found.unreadable
    assert found.files_read == 1
    assert len(found.rows) == 3


def _make_row(topic: str, offset: int, day: dt.date) -> ModelLedgerArchiveRow:
    return ModelLedgerArchiveRow(
        topic=topic,
        partition=0,
        kafka_offset=offset,
        ledger_entry_id=f"e-{offset}",
        event_key=None,
        event_value=b"same",
        onex_headers="{}",
        envelope_id=None,
        correlation_id="run-1",
        event_type=None,
        source=None,
        event_timestamp=None,
        ledger_written_at=dt.datetime.combine(day, dt.time(1), tzinfo=dt.UTC),
    )


def _archive_rows(tmp_path: Path, topic: str, day: dt.date, cipher: object):
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=cipher,
        limit_record=lambda _id: {"keep_days": 14},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    listed = archive.handle(ModelLedgerArchiveRequest(topic=topic, day=day))
    assert listed.file is not None
    return sink, listed.file


def _new_cipher():
    import pyrage

    identity = pyrage.x25519.Identity.generate()
    return AgeArchiveCipher(recipient=str(identity.to_public()), identity=str(identity))


def test_search_filters_rows_by_topic_inside_a_file(tmp_path: Path) -> None:

    cipher = _new_cipher()
    sink, file = _archive_rows(tmp_path, _TOPIC, dt.date(2026, 12, 1), cipher)
    day = dt.date(2026, 12, 1)
    mixed = [
        _make_row(_TOPIC, 0, day),
        _make_row(_TOPIC, 1, day),
        _make_row("onex.evt.other.thing.v1", 2, day),
    ]
    written = HandlerLedgerDayParquet().handle(ModelLedgerDayRows(rows=mixed))
    encrypted = cipher.encrypt(written.data)
    sink.put(file.object_name, encrypted)
    manifest_name = file.object_name + ".manifest.json"
    manifest = json.loads(sink.get(manifest_name).decode())
    manifest.update(
        rows=len(mixed),
        content_sha256=written.content_sha256,
        object_sha256=hashlib.sha256(encrypted).hexdigest(),
    )
    sink.put(manifest_name, json.dumps(manifest).encode())
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest(topic=_TOPIC)
    )
    assert [r.kafka_offset for r in found.rows] == [0, 1]
    assert found.files_read == 1


def test_search_manifest_topic_filter_reads_only_matching_file(tmp_path: Path) -> None:
    cipher = _new_cipher()
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=cipher,
        limit_record=lambda _id: {"keep_days": 14},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    assert (
        archive.handle(
            ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 1))
        ).file
        is not None
    )
    assert (
        archive.handle(
            ModelLedgerArchiveRequest(
                topic="onex.evt.other.thing.v1", day=dt.date(2026, 12, 1)
            )
        ).file
        is not None
    )
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest(topic=_TOPIC)
    )
    assert found.files_read == 1
    assert len(found.rows) == 3
    assert all(r.topic == _TOPIC for r in found.rows)


def test_search_names_missing_object_and_reads_other_file(tmp_path: Path) -> None:
    cipher = _new_cipher()
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=cipher,
        limit_record=lambda _id: {"keep_days": 14},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    first = archive.handle(
        ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 1))
    )
    second = archive.handle(
        ModelLedgerArchiveRequest(topic=_TOPIC, day=dt.date(2026, 12, 2))
    )
    assert first.file is not None
    assert second.file is not None
    (tmp_path / "a" / first.file.object_name).unlink()
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest(correlation_id="run-1")
    )
    assert found.unreadable == [first.file.object_name]
    assert found.files_read == 1
    assert len(found.rows) == 3


@pytest.mark.parametrize("mode", ["wrong_identity", "not_age"])
def test_search_names_unopenable_file(tmp_path: Path, mode: str) -> None:

    cipher = _new_cipher()
    sink, file = _archive_rows(tmp_path, _TOPIC, dt.date(2026, 12, 1), cipher)
    search_cipher = _new_cipher() if mode == "wrong_identity" else cipher
    if mode == "not_age":
        bad = b"not an age file"
        sink.put(file.object_name, bad)
        manifest_name = file.object_name + ".manifest.json"
        manifest = json.loads(sink.get(manifest_name).decode())
        manifest["object_sha256"] = hashlib.sha256(bad).hexdigest()
        sink.put(manifest_name, json.dumps(manifest).encode())
    found = search_container(sink=sink, cipher=search_cipher).handle(
        ModelLedgerArchiveSearchRequest(correlation_id="run-1")
    )
    assert found.unreadable == [file.object_name]
    assert found.files_read == 0
    assert found.rows == []


@pytest.mark.parametrize("field", ["rows", "content_sha256"])
def test_search_names_file_whose_rows_differ_from_manifest(
    tmp_path: Path, field: str
) -> None:

    cipher = _new_cipher()
    sink, file = _archive_rows(tmp_path, _TOPIC, dt.date(2026, 12, 1), cipher)
    manifest_name = file.object_name + ".manifest.json"
    manifest = json.loads(sink.get(manifest_name).decode())
    if field == "rows":
        manifest["rows"] = manifest["rows"] + 1
    else:
        manifest["content_sha256"] = "0" * 64
    sink.put(manifest_name, json.dumps(manifest).encode())
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest(correlation_id="run-1")
    )
    assert found.unreadable == [file.object_name]
    assert found.files_read == 0
    assert found.rows == []


def test_search_checks_object_sha256_against_reencrypted_bytes(
    tmp_path: Path,
) -> None:
    cipher = _new_cipher()
    sink, file = _archive_rows(tmp_path, _TOPIC, dt.date(2026, 12, 1), cipher)
    stored = sink.get(file.object_name)
    sink.put(file.object_name, cipher.encrypt(cipher.decrypt(stored)))
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest(correlation_id="run-1")
    )
    assert found.unreadable == [file.object_name]
    assert found.files_read == 0
    assert found.rows == []
