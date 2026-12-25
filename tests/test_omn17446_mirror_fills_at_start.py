# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant registry writer fills a short mirror from the topic when it starts.

The writer's consumer group resumes from its committed offset, so a mirror that
was rebuilt or left short is never refilled by ordinary delivery. These tests
drive the start hook the contract declares, with a consumer double holding the
topic and a mirror double holding the rows.
"""

from __future__ import annotations

import importlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
import yaml

from omnimarket.nodes.node_projection_tenant_registry.handlers.handler_tenant_registry_projection import (
    HandlerTenantRegistryProjectionRunner as Runner,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).parents[1]
    / "src/omnimarket/nodes/node_projection_tenant_registry/contract.yaml"
)
_A = str(UUID(int=1))
_B = str(UUID(int=2))
_C = str(UUID(int=3))


def _record(offset: int, slug: str, tenant_id: str) -> SimpleNamespace:
    envelope = {
        "operation": "TENANT_CREATED",
        "payload": {
            "tenant": {"tenant_id": tenant_id, "tenant_slug": slug, "status": "active"}
        },
    }
    return SimpleNamespace(
        partition=0, offset=offset, value=json.dumps(envelope).encode()
    )


class _Partition:
    partition = 0


_PARTITION = _Partition()


class _Consumer:
    """One partition of a compacted topic. It has no way to commit."""

    def __init__(self, records: list[SimpleNamespace]) -> None:
        self.records = records
        self.cursor = len(records)
        self.stopped = False

    async def start(self) -> None: ...

    async def stop(self) -> None:
        self.stopped = True

    def assignment(self) -> set[Any]:
        return {_PARTITION}

    async def seek_to_beginning(self, *partitions: Any) -> None:
        self.cursor = 0

    async def end_offsets(self, partitions: list[Any]) -> dict[Any, int]:
        return {tp: len(self.records) for tp in partitions}

    async def position(self, partition: Any) -> int:
        return self.cursor

    async def getone(self, *partitions: Any) -> SimpleNamespace:
        record = self.records[self.cursor]
        self.cursor += 1
        return record


class _Mirror:
    def __init__(self, rows: dict[str, str]) -> None:
        self.rows = dict(rows)

    async def execute(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "INSERT INTO" in sql:
            self.rows[args[0]] = args[1]
            return [{"tenant_slug": args[0]}]
        slugs = [args[0]] if args else list(self.rows)
        return [
            {"tenant_slug": s, "tenant_uuid": self.rows[s]}
            for s in slugs
            if s in self.rows
        ]


async def _start(
    monkeypatch: pytest.MonkeyPatch,
    mirror: _Mirror,
    records: list[SimpleNamespace],
) -> tuple[Any, _Consumer]:
    """Run the on_start hook the contract declares."""
    consumer = _Consumer(records)

    async def connect(self: Runner) -> None:
        self._db = mirror  # type: ignore[assignment]

    async def close(self: Runner) -> None: ...

    monkeypatch.setattr(Runner, "_connect_standalone_databases", connect)
    monkeypatch.setattr(Runner, "_close_standalone_databases", close)
    monkeypatch.setattr(Runner, "build_earliest_reader", lambda *_: consumer)

    declared = yaml.safe_load(_CONTRACT.read_text())["lifecycle_hooks"]["on_start"]
    module, name = declared["callable_ref"].rsplit(".", 1)
    hook = getattr(importlib.import_module(module), name)
    return await hook(SimpleNamespace(phase="on_start")), consumer


async def test_a_tenant_the_mirror_lacks_is_written_and_counted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mirror = _Mirror({"held": _A})
    with caplog.at_level(logging.INFO):
        result, consumer = await _start(
            monkeypatch, mirror, [_record(0, "held", _A), _record(1, "lacked", _B)]
        )

    assert result.success, result.error_message
    assert mirror.rows == {"held": _A, "lacked": _B}
    assert "filled 1 tenant(s)" in caplog.text
    assert consumer.stopped


async def test_a_mirror_that_holds_every_tenant_reports_zero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mirror = _Mirror({"held": _A})
    with caplog.at_level(logging.INFO):
        result, _ = await _start(monkeypatch, mirror, [_record(0, "held", _A)])

    assert result.success, result.error_message
    assert "filled 0 tenant(s)" in caplog.text


async def test_a_tenant_mirrored_under_another_id_is_refused_and_others_fill(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    mirror = _Mirror({"held": _A})
    with caplog.at_level(logging.INFO):
        result, _ = await _start(
            monkeypatch, mirror, [_record(0, "held", _C), _record(1, "lacked", _B)]
        )

    assert not result.success
    assert "held" in result.error_message
    assert mirror.rows == {"held": _A, "lacked": _B}
    assert "filled 1 tenant(s)" in caplog.text


def test_the_reader_joins_no_group_and_commits_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built: dict[str, Any] = {}
    runner_module = importlib.import_module("omnimarket.projection.runner")
    monkeypatch.setattr(
        runner_module,
        "AIOKafkaConsumer",
        lambda *topics, **kwargs: built.update(kwargs, topics=topics),
    )

    Runner().build_earliest_reader("a.topic")

    assert built["topics"] == ("a.topic",)
    assert built["group_id"] is None
    assert built["enable_auto_commit"] is False
    assert built["auto_offset_reset"] == "earliest"
