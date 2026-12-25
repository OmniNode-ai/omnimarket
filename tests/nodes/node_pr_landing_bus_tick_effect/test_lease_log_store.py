# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lease table as a fold over a topic: which record is the newest table (OMN-19998).

Golden: a chain of writes reads back its last table. Control: a write computed from an older table is
never the table, wherever it lands. Error: a read that cannot see every record after the newest
anchor refuses instead of guessing.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.landing_bus_tick import ModelLandingTickLeaseRecord
from omnimarket.models.lease_receipt.model_lease_table import ModelLeaseTable
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.lease_log_store import (
    LeaseLogUnreadableError,
    LogLeaseTableStore,
    newest_lease_record,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    InMemoryTopicLog,
    ModelTopicLogRecord,
)

pytestmark = pytest.mark.unit

TOPIC = "lease"
KIND = "landing-tick"


def _store(log: InMemoryTopicLog, writer: str, tail: int = 8) -> LogLeaseTableStore:
    return LogLeaseTableStore(
        log, topic=TOPIC, key="acme/infra", writer=writer, tail_records=tail
    )


def _table(version: int) -> ModelLeaseTable:
    return ModelLeaseTable(kind=KIND, version=version)


def _record(offset: int, prev: int, version: int) -> ModelTopicLogRecord:
    value = ModelLandingTickLeaseRecord(
        record_id=f"r{offset}", writer="w", prev_offset=prev, table=_table(version)
    )
    return ModelTopicLogRecord(
        partition=0,
        offset=offset,
        timestamp=datetime(2026, 12, 9, tzinfo=UTC),
        key="acme/infra",
        value=value.model_dump_json().encode("utf-8"),
    )


def test_an_empty_topic_holds_no_table() -> None:
    assert _store(InMemoryTopicLog(), "a").read(KIND) is None


def test_a_chain_of_writes_reads_back_its_last_table() -> None:
    log = InMemoryTopicLog()
    store = _store(log, "a")
    for version in (1, 2, 3):
        store.read(KIND)
        assert store.compare_and_write(KIND, version - 1 or None, _table(version))

    assert _store(log, "b").read(KIND) == _table(3)


def test_of_two_writers_that_read_one_table_the_first_in_the_log_wins() -> None:
    log = InMemoryTopicLog()
    first, second = _store(log, "a"), _store(log, "b")
    first.read(KIND)
    second.read(KIND)

    assert first.compare_and_write(KIND, None, _table(1))
    assert not second.compare_and_write(KIND, None, _table(1))
    # the loser's record is in the log after the winner's and is not the table, for any reader
    assert len(log.records(TOPIC)) == 2
    reader = _store(log, "c")
    reader.read(KIND)
    assert reader.compare_and_write(KIND, 1, _table(2))
    assert _store(log, "d").read(KIND) == _table(2)


def test_a_write_from_an_older_table_is_never_the_table() -> None:
    records = (_record(0, -1, 1), _record(1, 0, 2), _record(2, -1, 9), _record(3, 0, 8))

    newest = newest_lease_record(records, truncated=False)

    assert newest is not None
    assert newest[0] == 1
    assert newest[1].table.version == 2


def test_a_read_that_cannot_see_the_newest_anchor_refuses() -> None:
    # every record read was written from offset 3, and the read starts at 9: an earlier write from 3 may exist
    records = (_record(9, 3, 5), _record(10, 3, 6))

    with pytest.raises(LeaseLogUnreadableError):
        newest_lease_record(records, truncated=True)

    assert newest_lease_record(records, truncated=False) is not None


def test_a_short_tail_still_reads_a_table_whose_anchor_it_holds() -> None:
    log = InMemoryTopicLog()
    store = _store(log, "a", tail=2)
    for version in (1, 2, 3, 4, 5):
        store.read(KIND)
        assert store.compare_and_write(KIND, version - 1 or None, _table(version))

    assert _store(log, "b", tail=2).read(KIND) == _table(5)
