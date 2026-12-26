# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replays the quarantine topic's records into the projections that refused them.

The topic is streamed. Records are counted as they arrive and each
projection's are written in batches, its counts read before and after each
batch, so nothing but the keys already seen grows with the topic.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_record import (
    read_source_record,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    ModelQuarantineCandidate,
    ModelQuarantineNamedRecord,
    ModelQuarantineProjectionCounts,
    ModelQuarantineReplayReport,
    QuarantineScanIncompleteError,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.protocols import (
    ProtocolQuarantineProjection,
    ProtocolQuarantineReader,
)


class _Lane:
    """One projection's counts, keys seen and pending batch."""

    def __init__(
        self,
        projection: ProtocolQuarantineProjection,
        counts: ModelQuarantineProjectionCounts,
    ) -> None:
        self.projection = projection
        self.counts = counts
        self.seen: set[tuple[str, ...]] = set()
        self.batch: list[tuple[int, int, ModelQuarantineCandidate]] = []


class QuarantineReplay:
    def __init__(
        self,
        *,
        reader: ProtocolQuarantineReader,
        projections: Mapping[str, ProtocolQuarantineProjection],
        writers: Mapping[str, str],
        batch_size: int,
        named_limit: int,
        reason_limit: int,
        write: bool,
    ) -> None:
        self._reader = reader
        self._batch_size = batch_size
        self._named_limit = named_limit
        self._reason_limit = reason_limit
        self._report = ModelQuarantineReplayReport(write=write)
        self._lanes: dict[str, _Lane] = {}
        for topic, name in writers.items():
            counts = ModelQuarantineProjectionCounts(projection=name, topic=topic)
            self._report.projections.append(counts)
            self._lanes[topic] = _Lane(projections[name], counts)

    async def run(self, quarantine_topic: str) -> ModelQuarantineReplayReport:
        try:
            async for partition, offset, value in self._reader.read_records(
                quarantine_topic
            ):
                self._report.records_read += 1
                await self._take(partition, offset, value)
        except QuarantineScanIncompleteError:
            self._report.scan_complete = False
        for lane in self._lanes.values():
            await self._flush(lane)
        return self._report

    def _name(self, partition: int, offset: int, topic: str, reason: str) -> None:
        if len(self._report.named) >= self._named_limit:
            self._report.named_omitted += 1
            return
        self._report.named.append(
            ModelQuarantineNamedRecord(
                partition=partition,
                offset=offset,
                topic=topic,
                reason=reason[: self._reason_limit],
            )
        )

    async def _take(self, partition: int, offset: int, value: bytes) -> None:
        try:
            source = read_source_record(value)
        except ValueError as exc:
            self._report.unreadable += 1
            self._name(partition, offset, "", f"unreadable: {exc}")
            return
        lane = self._lanes.get(source.topic)
        if lane is None:
            by_topic = self._report.no_writer_by_topic
            if source.topic not in by_topic:
                self._name(partition, offset, source.topic, "no writer for its topic")
            by_topic[source.topic] = by_topic.get(source.topic, 0) + 1
            return
        try:
            candidate = lane.projection.candidate(source.topic, source.data)
        except ValueError as exc:
            self._report.unreadable += 1
            self._name(partition, offset, source.topic, f"unreadable: {exc}")
            return
        lane.counts.records += 1
        if candidate is None:
            lane.counts.declined += 1
            return
        if candidate.identity in lane.seen:
            lane.counts.duplicates += 1
            return
        lane.seen.add(candidate.identity)
        lane.counts.replayable += 1
        placed = candidate.model_copy(
            update={"partition": source.partition, "offset": source.offset}
        )
        lane.batch.append((partition, offset, placed))
        if len(lane.batch) >= self._batch_size:
            await self._flush(lane)

    async def _flush(self, lane: _Lane) -> None:
        if not lane.batch:
            return
        batch, lane.batch = lane.batch, []
        candidates = [candidate for _, _, candidate in batch]
        lane.counts.present_before = await self._count(
            lane, candidates, lane.counts.present_before
        )
        if not self._report.write:
            return
        for partition, offset, candidate in batch:
            try:
                await lane.projection.replay(candidate)
            except Exception as exc:  # counted and named, never stops the run
                lane.counts.failed += 1
                self._name(
                    partition,
                    offset,
                    candidate.topic,
                    f"write refused: {type(exc).__name__}: {exc}",
                )
            else:
                lane.counts.replayed += 1
        lane.counts.present_after = await self._count(
            lane, candidates, lane.counts.present_after
        )

    async def _count(
        self,
        lane: _Lane,
        candidates: list[ModelQuarantineCandidate],
        total: dict[str, int] | None,
    ) -> dict[str, int] | None:
        """``total`` plus this batch's rows; ``None`` once any read has failed."""
        if lane.counts.count_error:
            return None
        try:
            present = await lane.projection.count_present(candidates)
        except Exception as exc:  # a missing table is a finding, not a stop
            lane.counts.count_error = f"{type(exc).__name__}: {exc}"[
                : self._reason_limit
            ]
            lane.counts.present_before = lane.counts.present_after = None
            return None
        return {
            table: rows + (total or {}).get(table, 0) for table, rows in present.items()
        }
