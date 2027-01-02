# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EFFECT: re-project the records a projection writer refused (OMN-22811).

A refused record's dead-letter envelope names the topic, partition and offset
the record was read from. This handler reads each dead letter off the
dead-letter topic by correlation id, reads the source record again by those
coordinates (an assigned seek, never a consumer group, so no offset moves),
and projects it through the topic's projection writer.

A record whose tenant the registry still cannot resolve is skipped and left on
the dead-letter topic, so a later run picks it up once the tenant is
registered. A dead letter with no source coordinates (written before they were
recorded) is skipped with its own reason, never guessed at.

A ``from_quarantine`` request replays the quarantine topic instead (OMN-28425,
``_quarantine_replay``).

A ``hook_ledger`` request replays the hook ledger writer's dead letters into that
writer, from the record each one carries (OMN-24302). Each goes through the
writer's own derivation and write, so the tenant comes from the source topic,
the event's own time is kept and the table's unique key suppresses a record
already held. Nothing is deleted and nothing is published to a hook or
dead-letter topic.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import IO, Any

import yaml

from omnimarket.models.model_message_meta import MessageMeta
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._kafka_readers import (
    LazyKafkaDeadLetterReader,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_boundary import (
    ContractProjection,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._quarantine_replay import (
    QuarantineReplay,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.models import (
    EnumHookReplayStop,
    EnumRedriveOutcome,
    EnumRedriveVerdict,
    ModelDeadLetterSource,
    ModelHookReplayCandidate,
    ModelHookReplayHeld,
    ModelHookReplayReport,
    ModelProjectionDlqRedriveRequest,
    ModelProjectionDlqRedriveResult,
    ModelQuarantineNamedRecord,
    ModelRedriveRecordResult,
    QuarantineScanIncompleteError,
)
from omnimarket.nodes.node_projection_dlq_redrive_effect.protocols import (
    ProtocolDeadLetterReader,
    ProtocolHookLedgerWriter,
    ProtocolQuarantineProjection,
    ProtocolQuarantineReader,
    ProtocolRecordProjector,
    ProtocolSourceRecordReader,
    ProtocolTenantRegistry,
)
from omnimarket.nodes.node_projection_hook_ledger import HandlerHookLedgerProjection
from omnimarket.projection.envelope import envelope_tenant_identity, unwrap_envelope
from omnimarket.projection.error_classification import PoisonEventError
from omnimarket.projection.runner import deterministic_correlation_id

_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"
_SKIPS = {
    EnumRedriveOutcome.SKIPPED_NO_SOURCE,
    EnumRedriveOutcome.SKIPPED_SOURCE_GONE,
    EnumRedriveOutcome.SKIPPED_TENANT_UNKNOWN,
    EnumRedriveOutcome.NOT_PROJECTED,
}


def _contract_config() -> dict[str, Any]:
    data = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    config: dict[str, Any] = data["config"]["projection_dlq_redrive"]
    config["db_tables"] = data["db_io"]["db_tables"]
    return config


def contract_dlq_topic() -> str:
    topic: str = _contract_config()["dlq_topic"]
    return topic


class HandlerProjectionDlqRedrive:
    def __init__(
        self,
        *,
        dead_letters: ProtocolDeadLetterReader | None = None,
        source: ProtocolSourceRecordReader | None = None,
        tenants: ProtocolTenantRegistry | None = None,
        projector: ProtocolRecordProjector | None = None,
        quarantine_reader: Callable[
            [], ProtocolQuarantineReader
        ] = LazyKafkaDeadLetterReader,
        projection_loader: Callable[
            [Mapping[str, Any]], ProtocolQuarantineProjection
        ] = ContractProjection,
        hook_writer: Callable[
            [], ProtocolHookLedgerWriter
        ] = HandlerHookLedgerProjection,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._hook_writer = hook_writer
        self._clock = clock
        self._sleep = sleep
        self._quarantine_reader = quarantine_reader
        self._projection_loader = projection_loader
        if dead_letters is None or source is None:
            from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._kafka_readers import (
                LazyKafkaDeadLetterReader,
                LazyKafkaSourceReader,
            )

            dead_letters = dead_letters or LazyKafkaDeadLetterReader()
            source = source or LazyKafkaSourceReader()
        if tenants is None or projector is None:
            from omnimarket.nodes.node_projection_dlq_redrive_effect.handlers._delegation_boundary import (
                DelegationRedriveBoundary,
            )

            boundary = DelegationRedriveBoundary()
            tenants = tenants or boundary
            projector = projector or boundary
        self._dead_letters: ProtocolDeadLetterReader = dead_letters
        self._source: ProtocolSourceRecordReader = source
        self._tenants: ProtocolTenantRegistry = tenants
        self._projector: ProtocolRecordProjector = projector

    async def handle(
        self, request: ModelProjectionDlqRedriveRequest
    ) -> ModelProjectionDlqRedriveResult:
        if request.from_quarantine:
            return await self._replay_quarantine(request)
        if request.hook_ledger:
            return await self._replay_hook_ledger(request)
        dlq_topic = request.dlq_topic or contract_dlq_topic()
        raw_envelopes = await self._dead_letters.read_dead_letters(
            dlq_topic, frozenset(request.correlation_ids)
        )
        results: list[ModelRedriveRecordResult] = []
        seen: set[tuple[str, int, int]] = set()
        for raw in raw_envelopes:
            result = await self._redrive_one(raw, request.dry_run, seen)
            results.append(result)
        reprojected = sum(r.outcome is EnumRedriveOutcome.REPROJECTED for r in results)
        failed = sum(r.outcome is EnumRedriveOutcome.FAILED for r in results)
        skipped = sum(r.outcome in _SKIPS for r in results)
        return ModelProjectionDlqRedriveResult(
            dlq_topic=dlq_topic,
            dead_letters_read=len(raw_envelopes),
            reprojected=reprojected,
            skipped=skipped,
            failed=failed,
            verdict=_verdict(request.dry_run, results, skipped, failed),
            records=results,
        )

    async def _replay_hook_ledger(
        self, request: ModelProjectionDlqRedriveRequest
    ) -> ModelProjectionDlqRedriveResult:
        config = _contract_config()
        spec: dict[str, Any] = config["hook_ledger"]
        topic = request.dlq_topic or str(spec["dlq_topic"])
        writer = self._hook_writer()
        report = ModelHookReplayReport(write=request.write)
        limits = (
            int(config["quarantine_named_limit"]),
            int(config["quarantine_reason_limit"]),
        )
        # The spool holds hook content; it is unnamed and goes with the run.
        with tempfile.TemporaryFile() as spool:
            held = await self._scan_hook_letters(topic, writer, spool, report, limits)
            if held:
                await writer.open_for_replay(config["db_tables"])
                try:
                    await self._write_hook_letters(
                        request, spec, writer, held, spool, report, limits
                    )
                finally:
                    await writer.close_after_replay()
        complete = report.stop_reason is EnumHookReplayStop.COMPLETED
        if not report.records_read and complete:
            verdict = EnumRedriveVerdict.NOTHING_TO_REDRIVE
        elif not complete:
            verdict = EnumRedriveVerdict.PARTIAL
        elif not request.write:
            verdict = EnumRedriveVerdict.DRY_RUN
        elif report.failed or report.refused:
            verdict = EnumRedriveVerdict.PARTIAL
        else:
            verdict = EnumRedriveVerdict.REDRIVEN
        return ModelProjectionDlqRedriveResult(
            dlq_topic=topic,
            dead_letters_read=report.records_read,
            reprojected=report.inserted,
            skipped=report.records_read - report.inserted - report.failed,
            failed=report.failed,
            verdict=verdict,
            records=[],
            hook_replay=report,
        )

    async def _scan_hook_letters(
        self,
        topic: str,
        writer: ProtocolHookLedgerWriter,
        spool: IO[bytes],
        report: ModelHookReplayReport,
        limits: tuple[int, int],
    ) -> list[ModelHookReplayHeld]:
        """Every replayable record on the topic, oldest hook event first."""
        held: list[ModelHookReplayHeld] = []
        seen: set[tuple[str, str]] = set()
        try:
            async for (
                partition,
                offset,
                value,
            ) in self._quarantine_reader().read_records(topic):
                report.records_read += 1
                taken = self._take_hook_letter(value, writer, spool)
                if isinstance(taken, tuple):
                    code, detail = taken
                    report.refused[code] = report.refused.get(code, 0) + 1
                    self._name_hook_record(
                        report, limits, (partition, offset, ""), f"{code}: {detail}"
                    )
                    continue
                key = (taken.candidate.tenant_id, taken.candidate.event_sha)
                if key in seen:
                    report.duplicates += 1
                else:
                    seen.add(key)
                    held.append(taken)
        except QuarantineScanIncompleteError:
            # Oldest first needs the whole topic, so a short read writes nothing.
            report.stop_reason = EnumHookReplayStop.SCAN_INCOMPLETE
        report.replayable = len(held)
        held.sort(
            key=lambda h: (
                h.candidate.occurred_at.timestamp(),
                h.partition,
                h.offset,
            )
        )
        return held

    def _take_hook_letter(
        self, value: bytes, writer: ProtocolHookLedgerWriter, spool: IO[bytes]
    ) -> ModelHookReplayHeld | tuple[str, str]:
        """The record to replay, or (refusal code, detail)."""
        try:
            envelope = json.loads(value)
            letter = ModelDeadLetterSource.model_validate(envelope)
        except ValueError as exc:
            return "unreadable", type(exc).__name__
        original = envelope.get("original_message")
        topic = letter.source_topic
        partition, offset = letter.source_partition, letter.source_offset
        if not topic or partition is None or offset is None:
            return "no_source_coordinates", ""
        if envelope.get("original_message_truncated"):
            return "truncated", "the dead letter holds a cut body"
        if not isinstance(original, dict):
            return "unreadable", "no original_message object"
        if not writer.in_wire_scope(topic):
            return "not_a_hook_wire_topic", topic
        meta = MessageMeta(
            partition=partition, offset=offset, fallback_id="", topic=topic
        )
        try:
            row = writer.derive_row(topic, original, meta)
        except (PoisonEventError, ValueError) as exc:
            return "writer_refused", f"{type(exc).__name__}: {exc}"
        body = json.dumps(original).encode("utf-8")
        position = spool.seek(0, 2)
        spool.write(body)
        return ModelHookReplayHeld(
            candidate=ModelHookReplayCandidate(
                tenant_id=row["tenant_id"],
                event_sha=row["event_sha"],
                envelope_id=row["envelope_id"],
                occurred_at=row["occurred_at"],
            ),
            topic=topic,
            partition=partition,
            offset=offset,
            position=position,
            length=len(body),
        )

    def _name_hook_record(
        self,
        report: ModelHookReplayReport,
        limits: tuple[int, int],
        place: tuple[int, int, str],
        reason: str,
    ) -> None:
        named_limit, reason_limit = limits
        if len(report.named) >= named_limit:
            report.named_omitted += 1
            return
        partition, offset, topic = place
        report.named.append(
            ModelQuarantineNamedRecord(
                partition=partition,
                offset=offset,
                topic=topic,
                reason=reason[:reason_limit],
            )
        )

    async def _compare_hook_rows(
        self,
        writer: ProtocolHookLedgerWriter,
        held: list[ModelHookReplayHeld],
        batch_size: int,
    ) -> tuple[set[tuple[str, str]], int]:
        """The replayable keys the table holds, and the rows that hold one of
        their hook event ids under another body."""
        present: set[tuple[str, str]] = set()
        other_body = 0
        for start in range(0, len(held), batch_size):
            by_tenant: dict[str, list[ModelHookReplayHeld]] = {}
            for record in held[start : start + batch_size]:
                by_tenant.setdefault(record.candidate.tenant_id, []).append(record)
            for tenant, records in by_tenant.items():
                wanted = {r.candidate.event_sha for r in records}
                ids = {r.candidate.envelope_id for r in records}
                rows = await writer.find_rows(
                    tenant,
                    sorted(wanted),
                    sorted(ids),
                    records[0].candidate.occurred_at,
                    records[-1].candidate.occurred_at,
                )
                present.update((tenant, sha) for sha, _ in rows if sha in wanted)
                other_body += len(
                    {sha for sha, eid in rows if eid in ids and sha not in wanted}
                )
        return present, other_body

    async def _write_hook_letters(
        self,
        request: ModelProjectionDlqRedriveRequest,
        spec: dict[str, Any],
        writer: ProtocolHookLedgerWriter,
        held: list[ModelHookReplayHeld],
        spool: IO[bytes],
        report: ModelHookReplayReport,
        limits: tuple[int, int],
    ) -> None:
        """Compare with the table and, on a write, replay what it lacks."""
        batch_size = int(spec["batch_size"])
        try:
            present, other_body = await self._compare_hook_rows(
                writer, held, batch_size
            )
        except Exception as exc:
            report.count_error = f"{type(exc).__name__}: {exc}"[: limits[1]]
            report.not_attempted = len(held) if request.write else 0
            report.stop_reason = EnumHookReplayStop.COUNT_FAILED
            return
        report.present_before = len(present)
        report.absent_before = len(held) - len(present)
        report.same_event_id_other_body = other_body
        if not request.write:
            return
        if report.stop_reason is EnumHookReplayStop.SCAN_INCOMPLETE:
            report.not_attempted = len(held)
            return
        rate = request.rate_per_second or float(spec["rate_per_second"])
        max_errors = int(spec["max_consecutive_errors"])
        stop_file = Path(str(request.stop_file))
        started = self._clock()
        attempts = errors_in_a_row = 0
        for index, record in enumerate(held):
            key = (record.candidate.tenant_id, record.candidate.event_sha)
            if key in present:
                report.already_there += 1
                continue
            if request.limit is not None and attempts >= request.limit:
                report.stop_reason = EnumHookReplayStop.LIMIT
            elif errors_in_a_row >= max_errors:
                report.stop_reason = EnumHookReplayStop.CONSECUTIVE_ERRORS
            else:
                wait = started + attempts / rate - self._clock()
                if wait > 0:
                    await self._sleep(wait)
                if stop_file.exists():
                    report.stop_reason = EnumHookReplayStop.STOP_SWITCH
            if report.stop_reason is not EnumHookReplayStop.COMPLETED:
                rest = held[index:]
                there = sum(
                    (r.candidate.tenant_id, r.candidate.event_sha) in present
                    for r in rest
                )
                report.already_there += there
                report.not_attempted = len(rest) - there
                break
            attempts += 1
            spool.seek(record.position)
            data: dict[str, Any] = json.loads(spool.read(record.length))
            meta = MessageMeta(
                partition=record.partition,
                offset=record.offset,
                fallback_id=deterministic_correlation_id(
                    record.topic, record.partition, record.offset
                ),
                topic=record.topic,
            )
            try:
                rows = await writer.project_counted(record.topic, data, meta)
            except Exception as exc:  # counted and named; a run of them stops it
                report.failed += 1
                errors_in_a_row += 1
                self._name_hook_record(
                    report,
                    limits,
                    (record.partition, record.offset, record.topic),
                    f"write failed: {type(exc).__name__}: {exc}",
                )
                continue
            errors_in_a_row = 0
            if rows:
                report.inserted += 1
            else:
                report.already_there += 1
        try:
            after, _ = await self._compare_hook_rows(writer, held, batch_size)
        except Exception as exc:
            report.count_error = f"{type(exc).__name__}: {exc}"[: limits[1]]
            return
        report.present_after = len(after)
        report.absent_after = len(held) - len(after)

    async def _replay_quarantine(
        self, request: ModelProjectionDlqRedriveRequest
    ) -> ModelProjectionDlqRedriveResult:
        config = _contract_config()
        topic = request.dlq_topic or str(config["quarantine_topic"])
        writers: dict[str, dict[str, Any]] = config["quarantine_writers"]
        report = await QuarantineReplay(
            reader=self._quarantine_reader(),
            projections={
                spec["node"]: self._projection_loader(spec) for spec in writers.values()
            },
            writers={name: spec["node"] for name, spec in writers.items()},
            batch_size=int(config["quarantine_batch_size"]),
            named_limit=int(config["quarantine_named_limit"]),
            reason_limit=int(config["quarantine_reason_limit"]),
            write=request.write,
        ).run(topic)
        replayed = sum(c.replayed for c in report.projections)
        failed = sum(c.failed for c in report.projections)
        skipped = report.records_read - replayed - failed
        unreplayed = report.unreadable + sum(report.no_writer_by_topic.values())
        if not report.records_read and report.scan_complete:
            verdict = EnumRedriveVerdict.NOTHING_TO_REDRIVE
        elif not report.scan_complete:
            verdict = EnumRedriveVerdict.PARTIAL
        elif not request.write:
            verdict = EnumRedriveVerdict.DRY_RUN
        elif failed or unreplayed:
            verdict = EnumRedriveVerdict.PARTIAL
        else:
            verdict = EnumRedriveVerdict.REDRIVEN
        return ModelProjectionDlqRedriveResult(
            dlq_topic=topic,
            dead_letters_read=report.records_read,
            reprojected=replayed,
            skipped=skipped,
            failed=failed,
            verdict=verdict,
            records=[],
            quarantine=report,
        )

    async def _redrive_one(
        self, raw: bytes, dry_run: bool, seen: set[tuple[str, int, int]]
    ) -> ModelRedriveRecordResult:
        try:
            letter = ModelDeadLetterSource.model_validate(json.loads(raw))
        except ValueError as exc:
            return ModelRedriveRecordResult(
                correlation_id="",
                outcome=EnumRedriveOutcome.NOT_PROJECTED,
                detail=f"dead-letter envelope is not readable: {exc}",
            )
        cid = letter.correlation_id
        if (
            not letter.has_source()
            or letter.source_topic is None
            or letter.source_partition is None
            or letter.source_offset is None
        ):
            return ModelRedriveRecordResult(
                correlation_id=cid,
                outcome=EnumRedriveOutcome.SKIPPED_NO_SOURCE,
                detail="the envelope names no source topic, partition and offset",
            )
        topic, partition, offset = (
            letter.source_topic,
            letter.source_partition,
            letter.source_offset,
        )
        if (topic, partition, offset) in seen:
            return ModelRedriveRecordResult(
                correlation_id=cid,
                outcome=EnumRedriveOutcome.NOT_PROJECTED,
                detail="another dead letter already redrove this source record",
            )
        seen.add((topic, partition, offset))
        value = await self._source.read_record(topic, partition, offset)
        if value is None:
            return ModelRedriveRecordResult(
                correlation_id=cid,
                outcome=EnumRedriveOutcome.SKIPPED_SOURCE_GONE,
                detail=f"{topic}[{partition}]@{offset} is no longer on the broker",
            )
        data = unwrap_envelope(value)
        if data is None:
            return ModelRedriveRecordResult(
                correlation_id=cid,
                outcome=EnumRedriveOutcome.NOT_PROJECTED,
                detail="the source record is not a JSON message",
            )
        if not await self._tenants.tenant_is_registered(envelope_tenant_identity(data)):
            return ModelRedriveRecordResult(
                correlation_id=cid,
                outcome=EnumRedriveOutcome.SKIPPED_TENANT_UNKNOWN,
                detail="its tenant is still not registered; left on the dead-letter topic",
            )
        if dry_run:
            return ModelRedriveRecordResult(
                correlation_id=cid, outcome=EnumRedriveOutcome.DRY_RUN
            )
        meta = MessageMeta(
            partition=partition,
            offset=offset,
            fallback_id=deterministic_correlation_id(topic, partition, offset),
            topic=topic,
        )
        try:
            projected = await self._projector.project(topic, data, meta)
        except Exception as exc:
            return ModelRedriveRecordResult(
                correlation_id=cid,
                outcome=EnumRedriveOutcome.FAILED,
                detail=f"{type(exc).__name__}: {exc}",
            )
        return ModelRedriveRecordResult(
            correlation_id=cid,
            outcome=(
                EnumRedriveOutcome.REPROJECTED
                if projected
                else EnumRedriveOutcome.NOT_PROJECTED
            ),
        )


def _verdict(
    dry_run: bool,
    results: list[ModelRedriveRecordResult],
    skipped: int,
    failed: int,
) -> EnumRedriveVerdict:
    if not results:
        return EnumRedriveVerdict.NOTHING_TO_REDRIVE
    if dry_run:
        return EnumRedriveVerdict.DRY_RUN
    if failed or skipped:
        return EnumRedriveVerdict.PARTIAL
    return EnumRedriveVerdict.REDRIVEN
