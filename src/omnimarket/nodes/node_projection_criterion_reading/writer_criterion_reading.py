# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab reading projection writer (OMN-28328): the one writer of omninode_internal.criterion_readings.

Each recorded reading is inserted once, keyed by ticket, criterion and the request that brought it in, so a
redelivery adds no row and a later reading keeps the earlier ones. The stored row is then read back and published
on the snapshot topic under that key, on a redelivery too, so a publish that failed is repaired and every stored
reading is on the topic. It takes no lease: the insert is the only write and two of them cannot conflict.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.models.criterion_reading import ModelCriterionReadingRecorded
from omnimarket.models.model_projection_request import ModelProjectionRequest
from omnimarket.projection.discovery import load_projection_exposures_from_contract
from omnimarket.projection.envelope import strip_runner_injected_keys
from omnimarket.projection.runner import (
    BaseProjectionRunner,
    MessageMeta,
    deterministic_correlation_id,
)
from omnimarket.work_ledger_bus.bus import node_contract

NODE = "node_projection_criterion_reading"
TABLE = "omninode_internal.criterion_readings"
KEY_COLUMNS = ("ticket_id", "criterion_label", "correlation_id")
COLUMNS = (
    *KEY_COLUMNS,
    "criterion_hash",
    "verdict",
    "revisions",
    "running_path",
    "running_line",
    "command",
    "expected",
    "read_at",
    "reader_lane",
    "reader_run",
    "reader_started_at",
    "projected_at",
    "bound_check",
)
# projected_at is the database's clock, so the writer binds every other column.
_BOUND = tuple(c for c in COLUMNS if c != "projected_at")
_VALUES = ", ".join(
    "CURRENT_TIMESTAMP" if c == "projected_at" else f"${_BOUND.index(c) + 1}"
    for c in COLUMNS
)
_INSERT = (
    f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) VALUES ({_VALUES}) "
    f"ON CONFLICT ({', '.join(KEY_COLUMNS)}) DO NOTHING RETURNING ticket_id"
)
_SELECT = (
    f"SELECT {', '.join(COLUMNS)} FROM {TABLE} "
    "WHERE ticket_id = $1 AND criterion_label = $2 AND correlation_id = $3"
)
# The runtime reads this key: a row declined on purpose is not a write path that stored nothing.
ROWS_REFUSED_KEY = "rows_refused_by_ordering_guard"


def _served(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    return value if isinstance(value, (str, int, list, dict)) else str(value)


class CriterionReadingProjectionWriter(BaseProjectionRunner):
    """Stores each recorded reading and publishes the stored row."""

    #: The shared runtime dispatches this writer once per message in process.
    onex_runtime_inprocess_dispatch = True

    def __init__(self, contract: dict[str, Any] | None = None) -> None:
        super().__init__()
        self._contract = contract or node_contract(NODE)
        self._exposure = next(
            e
            for e in load_projection_exposures_from_contract(
                self._contract,
                str(self._contract["name"]),
                Path(NODE),
            )
            if e.bus_backed
        )

    @property
    def subscribe_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["subscribe_topics"])

    @property
    def topics(self) -> list[str]:
        return self.subscribe_topics

    @property
    def poison_dlq_topics(self) -> list[str]:
        return list(self._contract["event_bus"]["dlq_topics"])

    async def publish_dlq(self, topic: str, value: bytes) -> None:
        publish = await self.get_publish_fn()
        if publish is None:
            raise RuntimeError(f"no publisher available for {topic}")
        await publish(topic, value)

    def project_request(self, request: ModelProjectionRequest) -> dict[str, Any]:
        """RuntimeLocal shim: one injected message, one reading, one write."""
        topics = self.subscribe_topics
        topic = request.topic_or(topics[0])
        meta = MessageMeta(
            partition=request.partition,
            offset=request.offset,
            fallback_id=request.fallback_id
            or deterministic_correlation_id(topic, request.partition, request.offset),
            topic=topic,
        )
        payload = strip_runner_injected_keys(dict(request.payload))
        for key in ("_db", "_fallback_id"):
            payload.pop(key, None)
        return asyncio.run(self._project(payload, meta))

    async def project_event(
        self, topic: str, data: dict[str, Any], meta: MessageMeta
    ) -> bool:
        """Standalone entrypoint."""
        await self._project(data, meta)
        return True

    async def _project(self, data: dict[str, Any], meta: MessageMeta) -> dict[str, Any]:
        event = ModelCriterionReadingRecorded.model_validate(data)
        reading = event.reading
        dumped = reading.model_dump(mode="json")
        values: dict[str, Any] = {
            **dumped,
            "criterion_label": reading.label,
            "correlation_id": str(event.correlation_id),
            "revisions": json.dumps(dumped["revisions"]),
            "expected": json.dumps(dumped["expected"]),
            "read_at": reading.read_at,
            "reader_started_at": reading.reader_started_at,
        }
        await self.db.connect()
        try:
            inserted = await self.db.execute(_INSERT, *(values[c] for c in _BOUND))
            stored = await self.db.execute(_SELECT, *(values[c] for c in KEY_COLUMNS))
            if not stored:
                raise RuntimeError(f"the reading of {reading.ticket_id} was not stored")
            row = {c: _served(stored[0][c]) for c in COLUMNS}
            if not await self.publish_snapshot_delta(
                self._exposure,
                op="upsert",
                row=row,
                source_event_id=meta.fallback_id,
                source_topic=meta.topic,
                source_partition=meta.partition,
                source_offset=meta.offset,
            ):
                raise RuntimeError(
                    f"the stored reading of {reading.ticket_id} was not published"
                )
        finally:
            await self._stop_producer()
            await self.db.close()
        written = len(inserted or [])
        return {
            "rows_upserted": written,
            ROWS_REFUSED_KEY: 1 - written,
            "criterion_reading_rows": [row],
        }


__all__ = ["COLUMNS", "KEY_COLUMNS", "CriterionReadingProjectionWriter"]
