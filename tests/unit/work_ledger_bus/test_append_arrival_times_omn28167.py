# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Observe append timing through the ledger worker without logging the row (OMN-28167)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from tests.unit.work_ledger_bus.test_append_held_connection_omn20275 import (
    ROW_TEXT,
    WRITER,
    _Database,
    _host,
    _request,
    _serve,
    db,
)

pytestmark = pytest.mark.unit

__all__ = ["db"]


class _Message:
    def __init__(self, value: bytes) -> None:
        self.value = value


async def _served_line(
    database: _Database, published_at: str | None, caplog: pytest.LogCaptureFixture
) -> str:
    request = _request().model_copy(
        update={"requested_at": datetime.now(UTC) - timedelta(minutes=2)}
    )
    envelope: dict[str, object] = {
        "envelope_id": str(uuid4()),
        "payload": request.model_dump(mode="json"),
    }
    if published_at is not None:
        envelope["envelope_timestamp"] = published_at
    message = _Message(json.dumps(envelope).encode())
    host = _host(_serve(database))
    worker = asyncio.create_task(host._worker())
    try:
        with caplog.at_level(logging.INFO):
            await host._enqueue(message, writer_principal=WRITER)
    finally:
        worker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await worker
    lines = [line for line in caplog.messages if " arrived " in line]
    assert len(lines) == 1
    line = lines[0]
    assert f"request {request.request_id} arrived" in line
    assert f"requested_at={request.requested_at.isoformat()} " in line
    assert "status=accepted" in caplog.text
    assert ROW_TEXT not in caplog.text
    return line


async def test_the_serve_logs_when_a_command_was_published_and_received(
    db: _Database, caplog: pytest.LogCaptureFixture
) -> None:
    before = datetime.now(UTC)
    published = before - timedelta(seconds=90)

    line = await _served_line(db, published.isoformat(), caplog)

    cells = dict(re.findall(r"(\w+)=(\S+)", line))
    assert datetime.fromisoformat(cells["published_at"]) == published
    received = datetime.fromisoformat(cells["received_at"])
    assert before <= received <= datetime.now(UTC)
    assert int(cells["publish_to_receive_ms"]) == round(
        (received - published).total_seconds() * 1000
    )


@pytest.mark.parametrize("published_at", [None, "not a time", "2027-01-01T00:00:00"])
async def test_a_command_with_no_usable_publish_time_is_still_served_and_says_so(
    db: _Database, caplog: pytest.LogCaptureFixture, published_at: str | None
) -> None:
    line = await _served_line(db, published_at, caplog)

    assert "published_at=- " in line
    assert line.endswith("publish_to_receive_ms=-")
