# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lease reducer's table store on the bus: the lease table is a fold over a topic (OMN-19998).

node_lease_receipt_reducer writes its table through a store by compare and swap. This store keeps the
table as records on a topic, so every host reads the same table and no host holds it. Each record names
the offset of the record it was computed from (``prev_offset``). The broker orders the records, so of
two hosts that wrote from one table exactly one is first, and every host agrees which:

    the newest table is the first record that names the highest ``prev_offset`` in the log.

A record that names an older offset lost the compare and swap and is never a table. The read takes only
the end of the topic; when it cannot see every record after the highest ``prev_offset`` it refuses
(``LeaseLogUnreadableError``) and the tick is not served, never served on a guessed table.
"""

from __future__ import annotations

from uuid import uuid4

from pydantic import ValidationError

from omnimarket.models.landing_bus_tick import ModelLandingTickLeaseRecord
from omnimarket.models.lease_receipt.model_lease_table import ModelLeaseTable
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    ModelTopicLogRecord,
    ProtocolTopicLog,
)


class LeaseLogUnreadableError(Exception):
    """The end of the lease topic does not show which record is the newest table."""


def newest_lease_record(
    records: tuple[ModelTopicLogRecord, ...], truncated: bool
) -> tuple[int, ModelLandingTickLeaseRecord] | None:
    """The offset and the record of the newest table among one key's records, or None when there is none.

    ``records`` are one key's records in offset order (one partition); ``truncated`` says the partition
    holds older records than the read returned.
    """
    parsed: list[tuple[int, ModelLandingTickLeaseRecord]] = []
    for record in records:
        try:
            parsed.append(
                (
                    record.offset,
                    ModelLandingTickLeaseRecord.model_validate_json(record.value),
                )
            )
        except ValidationError:
            continue  # the topic is shared: a record of another shape is not a table
    if not parsed:
        return None
    anchor = max(entry.prev_offset for _, entry in parsed)
    first_seen = records[0].offset
    if (
        truncated
        and anchor < first_seen - 1
        and not any(offset == anchor for offset, _ in parsed)
    ):
        raise LeaseLogUnreadableError(
            f"the newest lease table was written from offset {anchor}, before the first record "
            f"read ({first_seen}); read more of the lease topic (lease.tail_records)"
        )
    for offset, entry in parsed:
        if entry.prev_offset == anchor and offset > anchor:
            return offset, entry
    raise LeaseLogUnreadableError(
        f"no lease record after offset {anchor} names it"
    )  # unreachable: the anchor is a prev_offset one of the records carries


class LogLeaseTableStore:
    """ProtocolLeaseTableStore over a topic log: one writer's view of one scope's lease table."""

    def __init__(
        self,
        log: ProtocolTopicLog,
        *,
        topic: str,
        key: str,
        writer: str,
        tail_records: int,
    ) -> None:
        self._log = log
        self._topic = topic
        self._key = key
        self._writer = writer
        self._tail_records = tail_records
        self._read_offset = -1

    def _newest(self) -> tuple[int, ModelLandingTickLeaseRecord] | None:
        tail = self._log.tail(self._topic, self._tail_records)
        records = tail.keyed(self._key)
        if not records:
            return None
        return newest_lease_record(records, records[0].partition in tail.truncated)

    def read(self, kind: str) -> ModelLeaseTable | None:
        newest = self._newest()
        if newest is None or newest[1].table.kind != kind:
            self._read_offset = -1
            return None
        self._read_offset = newest[0]
        return newest[1].table

    def compare_and_write(
        self, kind: str, expected_version: int | None, table: ModelLeaseTable
    ) -> bool:
        """Append the table as written from the record last read; True when it is now the newest table."""
        record = ModelLandingTickLeaseRecord(
            record_id=uuid4().hex,
            writer=self._writer,
            prev_offset=self._read_offset,
            table=table,
        )
        self._log.append(
            self._topic, self._key, record.model_dump_json().encode("utf-8")
        )
        newest = self._newest()
        if newest is None or newest[1].record_id != record.record_id:
            return False
        self._read_offset = newest[0]
        return True


__all__: list[str] = [
    "LeaseLogUnreadableError",
    "LogLeaseTableStore",
    "newest_lease_record",
]
