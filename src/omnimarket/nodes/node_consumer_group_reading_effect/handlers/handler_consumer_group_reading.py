# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only consumer-group reading for node_consumer_group_reading_effect (OMN-18505).

Lists group states, describes members and per-partition lag, and counts delegation
runs that never received a terminal record. Every broker call is admin-read-only:
no joins, commits, offset resets, deletions or writes.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from importlib import resources
from typing import TYPE_CHECKING, Any, cast

import yaml

from omnimarket.models.consumer_group_reading import (
    ModelConsumerGroupReading,
    ModelConsumerGroupReadingRequest,
    ModelGroupReading,
    ModelHourRuns,
    ModelPartitionLag,
    ModelTopicEndOffsets,
    ModelTopicPartitionKey,
)
from omnimarket.nodes.node_consumer_group_reading_effect.protocols import (
    DelegationRecord,
    GroupDescription,
    ProtocolBrokerResolver,
    ProtocolGroupReader,
    TopicReadRefusedError,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

_NODE = "node_consumer_group_reading_effect"


def contract_delegation_topics() -> tuple[str, tuple[str, ...]]:
    """Read ``group_reading.delegation_runs.request_topic`` and ``.terminal_topics``."""
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_NODE}")
        .joinpath("contract.yaml")
        .read_text()
    )
    dr = contract["group_reading"]["delegation_runs"]
    return dr["request_topic"], tuple(dr["terminal_topics"])


def _not_found(name: str) -> ModelGroupReading:
    return ModelGroupReading(
        name=name,
        exists=False,
        state="NOT_FOUND",
        member_count=0,
        members=(),
        partitions=(),
        total_lag=None,
    )


def _group_reading(
    name: str,
    desc: GroupDescription,
    committed: Mapping[ModelTopicPartitionKey, int],
    offsets: Mapping[ModelTopicPartitionKey, tuple[int, int]],
) -> ModelGroupReading:
    rows: list[ModelPartitionLag] = []
    for key in sorted(offsets, key=lambda k: (k.topic, k.partition)):
        end = offsets[key][1]
        at = committed.get(key)
        rows.append(
            ModelPartitionLag(
                topic=key.topic,
                partition=key.partition,
                committed_offset=at,
                end_offset=end,
                lag=None if at is None else max(end - at, 0),
            )
        )
    known = [row.lag for row in rows if row.lag is not None]
    return ModelGroupReading(
        name=name,
        exists=True,
        state=desc.state,
        member_count=len(desc.members),
        members=desc.members,
        partitions=tuple(rows),
        total_lag=sum(known) if known else None,
    )


def _topic_totals(
    offsets: Mapping[ModelTopicPartitionKey, tuple[int, int]],
) -> tuple[ModelTopicEndOffsets, ...]:
    by_topic: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for key, pair in offsets.items():
        by_topic[key.topic].append(pair)
    return tuple(
        ModelTopicEndOffsets(
            topic=topic,
            partition_count=len(pairs),
            end_offset_total=sum(high for _low, high in pairs),
            retained_messages=sum(max(high - low, 0) for low, high in pairs),
        )
        for topic, pairs in sorted(by_topic.items())
    )


def _hour(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


def _first_by_hour(
    records: Sequence[DelegationRecord], topics: Sequence[str]
) -> dict[datetime, list[str]]:
    """Distinct run ids by the hour of their first record on ``topics``."""
    first: dict[str, datetime] = {}
    for record in sorted(records, key=lambda r: r.at):
        if record.topic in topics and record.correlation_id is not None:
            first.setdefault(record.correlation_id, record.at)
    by_hour: dict[datetime, list[str]] = defaultdict(list)
    for run, at in first.items():
        by_hour[_hour(at)].append(run)
    return by_hour


async def _delegation_runs(
    reader: ProtocolGroupReader,
    config: Mapping[str, str],
    observed_at: datetime,
    hours: int,
) -> tuple[tuple[ModelHourRuns, ...], int, str]:
    """Rows per whole hour (the last one still running), unidentified records, and why not matched."""
    request_topic, terminals = contract_delegation_topics()
    starts = [_hour(observed_at) - timedelta(hours=n) for n in reversed(range(hours))]
    ends = await asyncio.to_thread(
        reader.delegation_records, config, terminals, starts[0]
    )
    finished = _first_by_hour(ends, terminals)
    ended = {r.correlation_id for r in ends}
    note = ""
    try:
        requests = await asyncio.to_thread(
            reader.delegation_records, config, (request_topic,), starts[0]
        )
    except TopicReadRefusedError as refused:
        requests = []
        note = (
            f"without_terminal is unreadable: this login is refused reading {refused.topic} "
            "(TOPIC_AUTHORIZATION_FAILED); started is the request record count from offsets and "
            "finished counts runs by their first terminal record, so the two are not subtractable"
        )
        counts = await asyncio.to_thread(
            reader.message_counts, config, request_topic, [*starts, observed_at]
        )
        started = dict(zip(starts, counts, strict=True))
        without: dict[datetime, int | None] = dict.fromkeys(starts)
    else:
        runs = _first_by_hour(requests, (request_topic,))
        started = {at: len(runs.get(at, ())) for at in starts}
        without = {
            at: sum(1 for run in runs.get(at, ()) if run not in ended) for at in starts
        }
    rows = tuple(
        ModelHourRuns(
            hour=at,
            started=started[at],
            finished=len(finished.get(at, ())),
            without_terminal=without[at],
        )
        for at in starts
    )
    unidentified = sum(1 for r in [*ends, *requests] if r.correlation_id is None)
    return rows, unidentified, note


class HandlerConsumerGroupReading:
    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    async def handle(
        self, request: ModelConsumerGroupReadingRequest
    ) -> ModelConsumerGroupReading:
        observed_at = request.as_of or datetime.now(UTC)
        # A variable, because mypy refuses a protocol class passed straight as a key.
        reader_key = cast("type[Any]", ProtocolGroupReader)
        resolver_key = cast("type[Any]", ProtocolBrokerResolver)
        reader: ProtocolGroupReader = self._container.get_service(reader_key)
        resolve: ProtocolBrokerResolver = self._container.get_service(resolver_key)
        try:
            _broker, _env, config = resolve(request.bus_lane)
            listing = await asyncio.to_thread(reader.list_groups, config)
            groups: list[ModelGroupReading] = []
            offsets: dict[ModelTopicPartitionKey, tuple[int, int]] = {}
            for name in request.groups:
                if name not in listing:
                    groups.append(_not_found(name))
                    continue
                desc = await asyncio.to_thread(reader.describe_group, config, name)
                committed = await asyncio.to_thread(
                    reader.committed_offsets, config, name
                )
                wanted = set(desc.assigned) | set(committed)
                names = sorted({key.topic for key in wanted})
                found = (
                    await asyncio.to_thread(reader.end_offsets, config, names)
                    if names
                    else {}
                )
                offsets.update(found)
                groups.append(_group_reading(name, desc, committed, found))

            delegation_runs: tuple[ModelHourRuns, ...] = ()
            unidentified, note = 0, ""
            if request.delegation_hours > 0:
                delegation_runs, unidentified, note = await _delegation_runs(
                    reader, config, observed_at, request.delegation_hours
                )

            return ModelConsumerGroupReading(
                bus_lane=request.bus_lane,
                observed_at=observed_at,
                status="OK",
                groups=tuple(groups),
                topics=_topic_totals(offsets),
                delegation_runs=delegation_runs,
                delegation_note=note,
                unidentified_records=unidentified,
                error="",
            )
        except Exception as exc:
            return ModelConsumerGroupReading(
                bus_lane=request.bus_lane,
                observed_at=observed_at,
                status="FAIL",
                groups=(),
                topics=(),
                delegation_runs=(),
                unidentified_records=0,
                error=f"group reading unreadable: {type(exc).__name__}",
            )


__all__ = ["HandlerConsumerGroupReading", "contract_delegation_topics"]
