# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28763: a host with only the public key archives; searching needs the private key."""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import pytest
from pydantic import ValidationError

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
from omnimarket.nodes.node_ledger_archive_search_effect.handlers.handler_ledger_archive_search import (
    HandlerLedgerArchiveSearch,
)
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_archive import (
    HandlerLedgerDayArchive,
)
from omnimarket.nodes.node_ledger_day_archive_effect.handlers.handler_ledger_day_rows import (
    HandlerLedgerDayRows,
)
from omnimarket.topic_archive.live import AgeArchiveCipher, LocalDirArchiveSink
from tests.nodes.ledger_day_archive_containers import (
    archive_container,
    search_container,
)

pytestmark = pytest.mark.unit

_DAY = dt.date(2026, 12, 1)
_TOPIC = "onex.evt.test.thing.v1"


def _rows() -> list[ModelLedgerArchiveRow]:
    return [
        ModelLedgerArchiveRow(
            topic=_TOPIC,
            partition=0,
            kafka_offset=offset,
            ledger_entry_id=f"e-{offset}",
            event_key=None,
            event_value=f"needle-{offset}".encode(),
            onex_headers="{}",
            envelope_id=f"env-{offset}",
            correlation_id=None,
            event_type=None,
            source=None,
            event_timestamp=None,
            ledger_written_at=dt.datetime(2026, 12, 1, 5, offset, tzinfo=dt.UTC),
        )
        for offset in range(3)
    ]


class _Source:
    def handle(self, request: ModelLedgerDayRead) -> ModelLedgerDayRows:
        return ModelLedgerDayRows(rows=_rows())


def _keys(tmp_path: Path) -> tuple[str, Path]:
    """A throwaway pair made for this test: the public key and the private key's file."""
    import pyrage

    identity = pyrage.x25519.Identity.generate()
    path = tmp_path / "identity"
    path.write_text(str(identity), encoding="utf-8")
    return str(identity.to_public()), path


def test_a_host_with_only_the_public_key_archives_and_its_search_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipient, identity_file = _keys(tmp_path)
    monkeypatch.setattr(
        HandlerLedgerDayRows, "handle", lambda _self, request: _Source().handle(request)
    )
    monkeypatch.setattr(
        HandlerLedgerDayArchive,
        "_stored_limit_record",
        lambda _self, _id: {"keep_days": 1},
    )

    listed = HandlerLedgerDayArchive().handle(
        ModelLedgerArchiveRequest(
            topic=_TOPIC,
            day=_DAY,
            copy_dirs=[tmp_path / "a"],
            age_recipient=recipient,
        )
    )
    assert listed.verdict is EnumLedgerArchiveVerdict.LISTED, listed.reason

    search = HandlerLedgerArchiveSearch()
    for missing in (None, tmp_path / "not-on-this-host"):
        with pytest.raises(ValueError, match="no private key on this host"):
            search.handle(
                ModelLedgerArchiveSearchRequest(
                    copy_dir=tmp_path / "a",
                    age_recipient=recipient,
                    age_identity_file=missing,
                )
            )

    found = search.handle(
        ModelLedgerArchiveSearchRequest(
            copy_dir=tmp_path / "a",
            age_recipient=recipient,
            age_identity_file=identity_file,
            envelope_id="env-1",
        )
    )
    assert [r.kafka_offset for r in found.rows] == [1]


def test_the_archive_request_cannot_name_a_private_key(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="age_identity_file"):
        ModelLedgerArchiveRequest.model_validate(
            {"topic": _TOPIC, "day": _DAY, "age_identity_file": str(tmp_path / "x")}
        )


class _LosingParquet(HandlerLedgerDayParquet):
    """Writes a file that holds one row fewer than it was given."""

    def handle(self, request: ModelLedgerDayRows) -> ModelLedgerDayParquet:
        whole = super().handle(request)
        short = super().handle(ModelLedgerDayRows(rows=request.rows[:-1]))
        return ModelLedgerDayParquet(
            data=short.data, content_sha256=whole.content_sha256
        )


def test_a_file_that_does_not_hold_the_source_rows_is_never_written(
    tmp_path: Path,
) -> None:
    recipient, _ = _keys(tmp_path)
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=AgeArchiveCipher(recipient=recipient),
        limit_record=lambda _id: {"keep_days": 1},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
        parquet=_LosingParquet(),
    )
    result = archive.handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY))
    assert result.verdict is EnumLedgerArchiveVerdict.MISMATCH
    assert sink.list_names("") == []


def test_opened_rows_that_differ_from_the_manifest_are_not_answered(
    tmp_path: Path,
) -> None:
    recipient, identity_file = _keys(tmp_path)
    sink = LocalDirArchiveSink(tmp_path / "a")
    archive = archive_container(
        source=_Source(),
        sinks=[sink],
        cipher=AgeArchiveCipher(recipient=recipient),
        limit_record=lambda _id: {"keep_days": 1},
        clock=lambda: dt.datetime(2026, 12, 30, tzinfo=dt.UTC),
    )
    listed = archive.handle(ModelLedgerArchiveRequest(topic=_TOPIC, day=_DAY))
    assert listed.file is not None
    wrong = listed.file.model_copy(update={"content_sha256": "0" * 64})
    sink.put(
        listed.file.object_name + ".manifest.json",
        wrong.model_dump_json().encode("utf-8"),
    )
    cipher = AgeArchiveCipher(
        recipient=recipient, identity=identity_file.read_text(encoding="utf-8")
    )
    found = search_container(sink=sink, cipher=cipher).handle(
        ModelLedgerArchiveSearchRequest()
    )
    assert found.rows == []
    assert found.unreadable == [listed.file.object_name]
