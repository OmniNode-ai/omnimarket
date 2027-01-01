# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Archive one wholly-old ledger day to every sink, only after readback."""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Mapping

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.ledger_day_archive import (
    EnumLedgerArchiveVerdict,
    ModelLedgerArchiveFile,
    ModelLedgerArchiveRequest,
    ModelLedgerArchiveResult,
    ModelLedgerDayRead,
    ModelLedgerDayRows,
)
from omnimarket.nodes.node_ledger_day_archive_effect.container.container_ledger_day_archive import (
    ContainerLedgerDayArchive,
)
from omnimarket.topic_archive.live import AgeArchiveCipher, LocalDirArchiveSink
from omnimarket.topic_archive.models import EnumArchiveEncryption
from omnimarket.topic_archive.protocols import (
    ProtocolArchiveSink,
)


class HandlerLedgerDayArchive:
    def _bind(
        self, request: ModelLedgerArchiveRequest
    ) -> ContainerLedgerDayArchive | None:
        """The effects the request itself names: its copies and an existing key."""
        if (
            not request.copy_dirs
            or not request.age_recipient
            or request.age_identity_file is None
        ):
            return None
        return ContainerLedgerDayArchive(
            sinks=[LocalDirArchiveSink(path.resolve()) for path in request.copy_dirs],
            cipher=AgeArchiveCipher(
                recipient=request.age_recipient,
                identity=request.age_identity_file.read_text(encoding="utf-8").strip(),
            ),
            limit_record=self._stored_limit_record,
            clock=lambda: dt.datetime.now(dt.UTC),
        )

    def _stored_limit_record(self, overlay_id: str) -> object:
        store = customer_path_settings.declared_store_from_inputs(overlay_id)
        if store is None:
            return None
        return customer_path_settings.document_from_store(store, overlay_id)

    def handle(self, request: ModelLedgerArchiveRequest) -> ModelLedgerArchiveResult:
        return self.run(request, self._bind(request))

    def run(
        self,
        request: ModelLedgerArchiveRequest,
        bound: ContainerLedgerDayArchive | None,
    ) -> ModelLedgerArchiveResult:
        """The same work with the effects given by the caller."""
        if bound is None:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED, reason="no_copies_or_key"
            )
        sinks = list(bound.sinks)
        if not sinks:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED, reason="no_sinks"
            )
        if len({sink.location for sink in sinks}) != len(sinks):
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED, reason="copies_share_a_place"
            )
        try:
            if bound.cipher.encryption is EnumArchiveEncryption.NONE:
                return ModelLedgerArchiveResult(
                    verdict=EnumLedgerArchiveVerdict.REFUSED, reason="encryption_none"
                )
            record = bound.limit_record("ledger_database_size")
        except Exception as exc:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED, reason=type(exc).__name__
            )
        keep_days: object = (
            record.get("keep_days") if isinstance(record, Mapping) else None
        )
        if (
            isinstance(keep_days, bool)
            or not isinstance(keep_days, int)
            or keep_days <= 0
        ):
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED, reason="keep_days"
            )
        try:
            now = bound.clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=dt.UTC)
            day_end = dt.datetime.combine(
                request.day + dt.timedelta(days=1), dt.time.min, tzinfo=dt.UTC
            )
            if not (day_end <= now - dt.timedelta(days=keep_days)):
                return ModelLedgerArchiveResult(
                    verdict=EnumLedgerArchiveVerdict.REFUSED,
                    reason="day_not_old_enough",
                )
            rows = bound.source.handle(
                ModelLedgerDayRead(
                    topic=request.topic, day=request.day, dsn=request.dsn
                )
            ).rows
        except Exception as exc:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED, reason=type(exc).__name__
            )
        if not rows:
            return ModelLedgerArchiveResult(verdict=EnumLedgerArchiveVerdict.EMPTY)
        places = {(row.partition, row.kafka_offset) for row in rows}
        if len(places) != len(rows) or any(
            row.topic != request.topic
            or row.ledger_written_at.astimezone(dt.UTC).date() != request.day
            for row in rows
        ):
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.REFUSED,
                reason="rows_outside_the_day_or_one_place_twice",
            )
        suffix = (
            ".parquet.age"
            if bound.cipher.encryption is EnumArchiveEncryption.AGE_X25519
            else ".parquet.enc"
        )
        object_name = f"ledger-archive/table=event_ledger/day={request.day.isoformat()}/topic={request.topic}{suffix}"
        manifest_name = object_name + ".manifest.json"
        written = bound.parquet.handle(ModelLedgerDayRows(rows=rows))
        digest = written.content_sha256
        # Existing manifest check: never write over anything.
        try:
            existing: list[tuple[ProtocolArchiveSink, ModelLedgerArchiveFile]] = []
            any_manifest = False
            for sink in sinks:
                if sink.exists(manifest_name):
                    any_manifest = True
                    existing.append(
                        (
                            sink,
                            ModelLedgerArchiveFile.model_validate_json(
                                sink.get(manifest_name).decode("utf-8")
                            ),
                        )
                    )
            if any_manifest:
                parsed = existing[0][1]
                if any(manifest != parsed for _, manifest in existing):
                    return ModelLedgerArchiveResult(
                        verdict=EnumLedgerArchiveVerdict.MISMATCH,
                        reason="manifests_differ",
                    )
                if parsed.rows == len(rows) and parsed.content_sha256 == digest:
                    ok = True
                    for sink in sinks:
                        if not sink.exists(manifest_name) or not sink.exists(
                            parsed.object_name
                        ):
                            ok = False
                            break
                        if (
                            hashlib.sha256(sink.get(parsed.object_name)).hexdigest()
                            != parsed.object_sha256
                        ):
                            ok = False
                            break
                    if ok:
                        return ModelLedgerArchiveResult(
                            verdict=EnumLedgerArchiveVerdict.ALREADY_LISTED, file=parsed
                        )
                return ModelLedgerArchiveResult(
                    verdict=EnumLedgerArchiveVerdict.MISMATCH,
                    reason="existing_manifest",
                )
        except Exception as exc:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.MISMATCH, reason=type(exc).__name__
            )
        try:
            encrypted = bound.cipher.encrypt(written.data)
            object_sha = hashlib.sha256(encrypted).hexdigest()
            for sink in sinks:
                sink.put(object_name, encrypted)
            for sink in sinks:
                stored = sink.get(object_name)
                if hashlib.sha256(stored).hexdigest() != object_sha:
                    return ModelLedgerArchiveResult(
                        verdict=EnumLedgerArchiveVerdict.MISMATCH, reason="sha256"
                    )
                back = bound.parquet.parse(bound.cipher.decrypt(stored))
                if (
                    len(back) != len(rows)
                    or bound.parquet.handle(
                        ModelLedgerDayRows(rows=back)
                    ).content_sha256
                    != digest
                ):
                    return ModelLedgerArchiveResult(
                        verdict=EnumLedgerArchiveVerdict.MISMATCH, reason="readback"
                    )
        except Exception as exc:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.MISMATCH, reason=type(exc).__name__
            )
        try:
            again = bound.source.handle(
                ModelLedgerDayRead(
                    topic=request.topic, day=request.day, dsn=request.dsn
                )
            ).rows
            if (
                len(again) != len(rows)
                or bound.parquet.handle(ModelLedgerDayRows(rows=again)).content_sha256
                != digest
            ):
                return ModelLedgerArchiveResult(
                    verdict=EnumLedgerArchiveVerdict.MISMATCH, reason="source_changed"
                )
        except Exception as exc:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.MISMATCH, reason=type(exc).__name__
            )
        file = ModelLedgerArchiveFile(
            day=request.day,
            topic=request.topic,
            rows=len(rows),
            content_sha256=digest,
            object_name=object_name,
            object_sha256=object_sha,
            encryption=bound.cipher.encryption,
            listed_at=bound.clock(),
        )
        try:
            payload = file.model_dump_json().encode("utf-8")
            for sink in sinks:
                sink.put(manifest_name, payload)
        except Exception as exc:
            return ModelLedgerArchiveResult(
                verdict=EnumLedgerArchiveVerdict.MISMATCH, reason=type(exc).__name__
            )
        return ModelLedgerArchiveResult(
            verdict=EnumLedgerArchiveVerdict.LISTED, file=file
        )
