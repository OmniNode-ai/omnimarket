# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: the search says what it could not read, and when it stopped short."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest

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
