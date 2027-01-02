# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare the settings store's record against the copy this host has loaded, append one row (OMN-27592).

Each side is a revision and a document digest. A loaded copy at a different revision or digest is drift:
the field and the value on each side. A side that cannot be read gives an UNKNOWN row; a loaded copy
whose revision is unrecorded but whose digest matches gives UNKNOWN, not drift. It writes reading rows
only, never a gate, a stop or an admission.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import ValidationError

from omnimarket.models.model_host_table_copies_drift import (
    ModelCopyValue,
    ModelFieldDifference,
    ModelHostTableDriftCommand,
    ModelHostTableDriftResult,
)
from omnimarket.models.model_reading import EnumReadingOutcome, EnumReadingVerdict
from omnimarket.nodes.node_host_table_copies_drift_compute.overlay import (
    ModelHostTableCopiesDriftOverlay,
)
from omnimarket.nodes.node_host_table_copies_drift_compute.protocols import (
    LOADED_COPY,
    STORE_RECORD,
    CopyReadError,
    ProtocolCopySource,
)
from omnimarket.nodes.node_reading_compute.handlers.handler_reading_compute import (
    reason_token,
    stamp_text,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolReadingAppender,
)

_ROW_TYPE = "STATUS"
_ROW_SOURCE_CELL = "src=host-table-copies-drift"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _clean(text: str) -> str:
    return " ".join(text.replace("|", "/").split())


def _value_token(text: str, limit: int) -> str:
    """A value as one cell-safe token, cut to ``limit`` characters."""
    token = "".join("_" if ch.isspace() or ch in "|=," else ch for ch in text)
    return token[:limit]


class HandlerHostTableCopiesDrift:
    """Run the drift read of the store record against the loaded copy for one host."""

    def __init__(
        self,
        *,
        overlay: ModelHostTableCopiesDriftOverlay,
        host: str,
        source: ProtocolCopySource,
        appender: ProtocolReadingAppender | None,
        clock: Callable[[], datetime],
    ) -> None:
        self._overlay = overlay
        self._host = host
        self._source = source
        self._appender = appender
        self._clock = clock

    @staticmethod
    def cells(
        result: ModelHostTableDriftResult, digest_chars: int = 12
    ) -> dict[str, str]:
        """The measured counts, then each side's revision and short digest; a side not read says so."""
        cells = {
            "copies": str(len(result.copies)),
            "hosts": str(result.hosts_compared),
            "differing_hosts": str(result.differing_hosts),
            "differing_fields": str(len(result.differences)),
        }
        for side, version in (("record", result.record), ("loaded", result.loaded)):
            revision = version.revision if version is not None else None
            cells[f"{side}_revision"] = str(revision or "unread")
            cells[f"{side}_digest"] = (
                version.digest[:digest_chars] if version is not None else "unread"
            )
        return cells

    def handle(self, request: ModelHostTableDriftCommand) -> ModelHostTableDriftResult:
        if request.write and self._appender is None:
            return ModelHostTableDriftResult(
                correlation_id=request.correlation_id,
                status="failed",
                host=self._host,
                failure="no-appender-for-a-writing-run",
            )
        now = self._clock().astimezone(UTC)
        return self._publish(self._read(request.correlation_id), now, request.write)

    def _unknown(self, correlation_id: str, reason: str) -> ModelHostTableDriftResult:
        return ModelHostTableDriftResult(
            correlation_id=correlation_id,
            status="completed",
            host=self._host,
            verdict=EnumReadingVerdict.UNKNOWN,
            outcome=EnumReadingOutcome.SOURCE_UNREADABLE,
            reasons=(reason_token(reason),),
            copies=(STORE_RECORD, LOADED_COPY),
        )

    def _read(self, correlation_id: str) -> ModelHostTableDriftResult:
        try:
            record = self._source.version(STORE_RECORD)
            loaded = self._source.version(LOADED_COPY)
        except CopyReadError as exc:
            return self._unknown(correlation_id, f"copy-unreadable-{exc}")
        differences: list[ModelFieldDifference] = []
        if (
            record.revision is not None
            and loaded.revision is not None
            and record.revision != loaded.revision
        ):
            differences.append(
                ModelFieldDifference(
                    host=self._host,
                    field="revision",
                    values=(
                        ModelCopyValue(
                            copy_name=STORE_RECORD, value=str(record.revision)
                        ),
                        ModelCopyValue(
                            copy_name=LOADED_COPY, value=str(loaded.revision)
                        ),
                    ),
                )
            )
        if record.digest != loaded.digest:
            differences.append(
                ModelFieldDifference(
                    host=self._host,
                    field="digest",
                    values=(
                        ModelCopyValue(copy_name=STORE_RECORD, value=record.digest),
                        ModelCopyValue(copy_name=LOADED_COPY, value=loaded.digest),
                    ),
                )
            )
        if differences:
            verdict = EnumReadingVerdict.NOT_WORKING
            outcome = EnumReadingOutcome.READ
            reasons = (
                "loaded-differs-" + "-".join(item.field for item in differences),
            )
        elif record.revision is None or loaded.revision is None:
            verdict = EnumReadingVerdict.UNKNOWN
            outcome = EnumReadingOutcome.SOURCE_UNREADABLE
            reasons = ("revision-unrecorded",)
        else:
            verdict = EnumReadingVerdict.WORKING
            outcome = EnumReadingOutcome.READ
            reasons = (f"loaded-matches-record-revision-{record.revision}",)
        return ModelHostTableDriftResult(
            correlation_id=correlation_id,
            status="completed",
            host=self._host,
            verdict=verdict,
            outcome=outcome,
            reasons=reasons,
            copies=(STORE_RECORD, LOADED_COPY),
            hosts_compared=1,
            differing_hosts=1 if differences else 0,
            differences=tuple(differences),
            record=record,
            loaded=loaded,
        )

    def _named(self, result: ModelHostTableDriftResult) -> str:
        publish = self._overlay.publish
        named = [
            f"{item.host}.{_value_token(item.field, publish.value_chars)}="
            + "+".join(
                f"{value.copy_name}:{_value_token(value.value, publish.value_chars)}"
                for value in item.values
            )
            for item in result.differences[: publish.max_named]
        ]
        if len(result.differences) > publish.max_named:
            named.append(f"and-{len(result.differences) - publish.max_named}-more")
        return ",".join(named) or "none"

    def _publish(
        self, result: ModelHostTableDriftResult, now: datetime, write: bool
    ) -> ModelHostTableDriftResult:
        overlay_hash = self._overlay.overlay_hash()
        key = _sha("|".join((self._host, stamp_text(now), overlay_hash)))[:32]
        publish = self._overlay.publish
        cells_by_name = {
            **self.cells(result, publish.value_chars),
            # The row names the sides; the probe's cell of the same key counts them.
            "copies": ",".join(result.copies),
            "differing": self._named(result),
        }
        content = _sha(
            json.dumps(
                [
                    result.verdict.value,
                    result.outcome.value,
                    list(result.reasons),
                    cells_by_name,
                ],
                sort_keys=True,
            )
        )[:32]
        result = result.model_copy(update={"row_key": key})
        if not write:
            return result
        assert self._appender is not None
        cells = [
            f"lane={publish.lane}",
            _ROW_SOURCE_CELL,
            f"actor={publish.actor}",
            "model=none",
            f"host={self._host}",
            f"verdict={result.verdict.value}",
            f"outcome={result.outcome.value}",
            f"reason={','.join(result.reasons)}",
            *(f"{name}={value}" for name, value in cells_by_name.items()),
            f"probed_at={stamp_text(now)}",
            f"published_at={stamp_text(now)}",
            f"max_age={publish.publish_max_age_seconds}",
            f"key={key}",
            f"content={content}",
            f"overlay_hash={overlay_hash[:12]}",
            _clean(f"injected fault: {self._overlay.injected_fault}"),
        ]
        row = f"{stamp_text(now)} | {_ROW_TYPE} | " + " | ".join(cells)
        request_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{key}|{content}"))
        appended = self._appender.append(row + "\n", request_id)
        if not appended.ok:
            return result.model_copy(
                update={"ledger": f"append-failed:{appended.status}", "row": row}
            )
        return result.model_copy(
            update={
                "ledger": "written"
                if appended.status == "accepted"
                else "already-written",
                "row": row,
            }
        )


def events_of(
    result: ModelHostTableDriftResult, topics: dict[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The events a run produces, in order, all under its correlation id."""
    if result.status == "failed":
        return [
            (
                topics["host_table_copies_drift_run_failed"],
                {"correlation_id": result.correlation_id, "failure": result.failure},
            )
        ]
    body: dict[str, object] = {
        "correlation_id": result.correlation_id,
        "host": result.host,
        "verdict": result.verdict.value,
        "outcome": result.outcome.value,
        "reasons": list(result.reasons),
        "copies": list(result.copies),
        "hosts_compared": result.hosts_compared,
        "differences": [item.model_dump(mode="json") for item in result.differences],
        "record": result.record.model_dump(mode="json")
        if result.record is not None
        else None,
        "loaded": result.loaded.model_dump(mode="json")
        if result.loaded is not None
        else None,
        "row_key": result.row_key,
        "ledger": result.ledger,
    }
    return [
        (
            topics["host_table_copies_drift_failed"]
            if result.failed
            else topics["host_table_copies_drift_written"],
            body,
        ),
        (
            topics["host_table_copies_drift_run_completed"],
            {
                "correlation_id": result.correlation_id,
                "host": result.host,
                "verdict": result.verdict.value,
                "failed": int(result.failed),
            },
        ),
    ]


def answer_command(
    payload: bytes, handler: HandlerHostTableCopiesDrift, topics: dict[str, str]
) -> list[tuple[str, bytes]]:
    """One command message in, the events it produces out, each as (topic, JSON bytes).

    A payload that is not a command is answered with a typed failure event, never dropped.
    """
    try:
        command = ModelHostTableDriftCommand.model_validate_json(payload)
    except ValidationError as exc:
        fields = sorted(
            {".".join(str(p) for p in e["loc"]) or "<document>" for e in exc.errors()}
        )
        failure = {"correlation_id": "unknown", "failure": f"bad-payload:{fields}"}
        return [
            (
                topics["host_table_copies_drift_run_failed"],
                json.dumps(failure).encode(),
            )
        ]
    return [
        (topic, json.dumps(body, sort_keys=True).encode())
        for topic, body in events_of(handler.handle(command), topics)
    ]


__all__ = [
    "HandlerHostTableCopiesDrift",
    "answer_command",
    "events_of",
]
