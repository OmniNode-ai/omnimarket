# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant registry mirror is filled from the compacted topic when the writer starts (OMN-17446 AC8).

The consumer is the double of the bus record reader's own tests: it has no commit call and no group, so a fill that
tried to move an offset fails here.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import logging
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import yaml

from omnimarket.handlers.bus_record_reader_kafka import KafkaBusRecordReader
from omnimarket.nodes.node_projection_tenant_registry.handlers import (
    handler_tenant_registry_projection as projection,
)
from tests.nodes.node_gateway_batch_pull_effect.test_bus_record_reader import Broker

TOPIC = "onex.tenant.events"
HOOK_MODULE = (
    "omnimarket.nodes.node_projection_tenant_registry.handlers.handler_runtime_writer"
)
ALPHA = UUID("11111111-1111-4111-8111-111111111111")
BRAVO = UUID("22222222-2222-4222-8222-222222222222")
OTHER = UUID("33333333-3333-4333-8333-333333333333")


def _event(
    slug: str,
    tenant_id: UUID,
    status: str = "active",
    operation: str = "TENANT_CREATED",
) -> bytes:
    return json.dumps(
        {
            "operation": operation,
            "payload": {
                "tenant": {
                    "tenant_id": str(tenant_id),
                    "tenant_slug": slug,
                    "status": status,
                }
            },
        }
    ).encode()


class FakeMirror:
    """The two statements the writer runs against ``tenant_registry_mirror``."""

    def __init__(self, rows: dict[str, tuple[str, str]] | None = None) -> None:
        self.rows = dict(rows or {})
        self.closed = False

    async def connect(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True

    async def execute(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        slug = args[0]
        if sql.lstrip().startswith("SELECT"):
            held = self.rows.get(slug)
            return [{"tenant_uuid": held[0]}] if held else []
        self.rows[slug] = (args[1], args[3])
        return [{"tenant_slug": slug}]


def _declared_hook() -> dict[str, Any]:
    contract = yaml.safe_load(
        (Path(projection.__file__).parent.parent / "contract.yaml").read_text()
    )
    declared: dict[str, Any] = contract["lifecycle_hooks"]["on_start"]
    return declared


async def _start(
    monkeypatch: pytest.MonkeyPatch,
    mirror: FakeMirror,
    values: list[bytes],
    down: bool = False,
) -> Any:
    """Run the hook the contract declares, and wait for the work it started."""
    hook = importlib.import_module(HOOK_MODULE)
    broker = Broker({(TOPIC, 0): (0, values)})
    if down:
        broker.down = True

    def projection_over_the_double() -> Any:
        built = missing_row_projection()
        monkeypatch.setattr(built, "_db", mirror)

        async def already_connected() -> None:
            return None

        monkeypatch.setattr(built, "_connect_standalone_databases", already_connected)
        return built

    missing_row_projection = hook.TenantMirrorMissingRowProjection
    monkeypatch.setattr(
        hook, "TenantMirrorMissingRowProjection", projection_over_the_double
    )
    monkeypatch.setattr(
        hook,
        "log_reader_from_environment",
        lambda: KafkaBusRecordReader(broker.consumer),
    )
    attribute = _declared_hook()["callable_ref"].rsplit(".", 1)[1]
    result = await getattr(hook, attribute)(_Context())
    assert result.success
    assert len(result.background_workers) == 1
    await asyncio.gather(
        *[t for t in asyncio.all_tasks() if t.get_name() in result.background_workers]
    )
    if not down:
        assert broker.opened == broker.closed > 0
    return result


class _Context:
    phase = "on_start"


def _reports(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("tenant_registry_mirror start fill: filled=")
    ]


@pytest.mark.asyncio
async def test_a_tenant_the_mirror_lacks_is_written_and_counted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror({"alpha": (str(ALPHA), "active")})

    await _start(monkeypatch, mirror, [_event("alpha", ALPHA), _event("bravo", BRAVO)])

    assert mirror.rows["bravo"] == (str(BRAVO), "active")
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=1 refused=0"]
    assert mirror.closed


@pytest.mark.asyncio
async def test_every_missing_tenant_is_written_and_counted(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror({"alpha": (str(ALPHA), "active")})

    await _start(
        monkeypatch,
        mirror,
        [_event("bravo", BRAVO), _event("charlie", OTHER), _event("alpha", ALPHA)],
    )

    assert sorted(mirror.rows) == ["alpha", "bravo", "charlie"]
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=2 refused=0"]


@pytest.mark.asyncio
async def test_a_mirror_that_holds_them_reports_zero(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror({"alpha": (str(ALPHA), "active")})

    await _start(monkeypatch, mirror, [_event("alpha", ALPHA, status="suspended")])

    assert mirror.rows == {"alpha": (str(ALPHA), "active")}
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=0 refused=0"]


@pytest.mark.asyncio
async def test_the_latest_event_of_a_missing_tenant_is_the_one_written(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mirror = FakeMirror()

    await _start(
        monkeypatch,
        mirror,
        [
            _event("bravo", BRAVO),
            _event("bravo", BRAVO, status="suspended", operation="TENANT_UPDATED"),
        ],
    )

    assert mirror.rows == {"bravo": (str(BRAVO), "suspended")}


@pytest.mark.asyncio
async def test_a_rebinding_and_an_unreadable_record_are_refused_and_the_rest_filled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror({"alpha": (str(ALPHA), "active")})

    await _start(
        monkeypatch,
        mirror,
        [
            _event("alpha", OTHER),
            b"not json",
            b'{"operation": "TENANT_CREATED", "payload": {}}',
            _event("x", ALPHA, operation="TENANT_BILLING"),
            _event("bravo", BRAVO),
        ],
    )

    assert mirror.rows == {
        "alpha": (str(ALPHA), "active"),
        "bravo": (str(BRAVO), "active"),
    }
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=1 refused=3"]


def test_the_contract_declares_the_start_hook() -> None:
    declared = _declared_hook()

    module_name, attribute = declared["callable_ref"].rsplit(".", 1)

    assert module_name == HOOK_MODULE
    assert callable(getattr(importlib.import_module(module_name), attribute))
    assert declared["required"] is False
    assert "timeout_seconds" not in declared


@pytest.mark.asyncio
async def test_a_record_with_a_non_string_operation_is_passed_over(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror()

    await _start(
        monkeypatch,
        mirror,
        [b'{"operation": ["TENANT_CREATED"]}', _event("bravo", BRAVO)],
    )

    assert mirror.rows["bravo"] == (str(BRAVO), "active")
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=1 refused=0"]


@pytest.mark.asyncio
async def test_a_tombstone_is_passed_over(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror()

    await _start(monkeypatch, mirror, [b"", _event("bravo", BRAVO)])

    assert mirror.rows["bravo"] == (str(BRAVO), "active")
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=1 refused=0"]


@pytest.mark.asyncio
async def test_a_record_that_is_not_an_object_is_refused_and_the_rest_filled(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror()

    await _start(monkeypatch, mirror, [b"[1]", _event("bravo", BRAVO)])

    assert mirror.rows["bravo"] == (str(BRAVO), "active")
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=1 refused=1"]


@pytest.mark.asyncio
async def test_the_first_binding_of_a_missing_slug_is_kept(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror()

    await _start(
        monkeypatch,
        mirror,
        [_event("bravo", BRAVO), _event("bravo", OTHER)],
    )

    assert mirror.rows == {"bravo": (str(BRAVO), "active")}
    assert _reports(caplog) == ["tenant_registry_mirror start fill: filled=1 refused=1"]


@pytest.mark.asyncio
async def test_a_read_that_fails_is_logged_and_the_resources_closed(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    mirror = FakeMirror()

    result = await _start(monkeypatch, mirror, [], down=True)

    assert result.success
    assert "tenant_registry_mirror start fill failed" in caplog.text
    assert _reports(caplog) == []
    assert mirror.closed


@pytest.mark.asyncio
async def test_a_projection_that_cannot_be_built_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    hook = importlib.import_module(HOOK_MODULE)

    def broken_projection() -> Any:
        raise RuntimeError("cannot build")

    monkeypatch.setattr(hook, "TenantMirrorMissingRowProjection", broken_projection)
    attribute = _declared_hook()["callable_ref"].rsplit(".", 1)[1]
    result = await getattr(hook, attribute)(_Context())
    assert result.success
    await asyncio.gather(
        *[t for t in asyncio.all_tasks() if t.get_name() in result.background_workers]
    )
    assert "tenant_registry_mirror start fill failed" in caplog.text


@pytest.mark.asyncio
async def test_the_fill_task_is_held_until_it_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hook = importlib.import_module(HOOK_MODULE)
    mirror = FakeMirror()

    missing_row_projection = hook.TenantMirrorMissingRowProjection

    def projection_over_the_double() -> Any:
        built = missing_row_projection()
        monkeypatch.setattr(built, "_db", mirror)

        async def already_connected() -> None:
            return None

        monkeypatch.setattr(built, "_connect_standalone_databases", already_connected)
        return built

    monkeypatch.setattr(
        hook, "TenantMirrorMissingRowProjection", projection_over_the_double
    )
    monkeypatch.setattr(
        hook,
        "log_reader_from_environment",
        lambda: KafkaBusRecordReader(Broker({(TOPIC, 0): (0, [])}).consumer),
    )
    attribute = _declared_hook()["callable_ref"].rsplit(".", 1)[1]
    result = await getattr(hook, attribute)(_Context())
    task_name = result.background_workers[0]
    assert any(t.get_name() == task_name for t in hook._TASKS)
    await asyncio.gather(*[t for t in asyncio.all_tasks() if t.get_name() == task_name])
    await asyncio.sleep(0)
    assert not any(t.get_name() == task_name for t in hook._TASKS)
