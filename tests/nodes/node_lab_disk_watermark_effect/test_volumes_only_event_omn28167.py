# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Volumes-only host disk events for the lab disk watermark effect."""

from __future__ import annotations

import shutil
import subprocess
import threading

import pytest

from omnimarket.models.model_host_disk_reading import ModelHostDiskRead
from omnimarket.nodes.node_host_disk_orchestrator.handlers.handler_host_disk_record_read import (
    HandlerHostDiskRecordRead,
)
from omnimarket.nodes.node_host_disk_orchestrator.handlers.run_state import (
    HostDiskOrchestratorState,
    InMemoryHostDiskRows,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    set_io_priority,
)
from omnimarket.nodes.node_projection_host_disk.handlers.handler_projection_host_disk import (
    HandlerProjectionHostDisk,
)
from tests.nodes.node_projection_host_disk.host_disk_events import T0, later, reading

pytestmark = pytest.mark.unit


def _volumes_only_event() -> ModelHostDiskRead:
    return reading(host="h1").model_copy(update={"classes": (), "read_at": later(5)})


def test_a_volumes_only_event_projects_volume_rows_and_no_class_rows() -> None:
    event = _volumes_only_event()

    assert ModelHostDiskRead.model_validate(event.model_dump(mode="json")) == event

    result = HandlerProjectionHostDisk().handle(event)

    assert result.class_rows == ()
    assert len(result.volume_rows) == 1
    assert result.volume_rows[0].host_name == "h1"


def test_the_orchestrator_keeps_the_held_classes_over_a_volumes_only_event() -> None:
    state = HostDiskOrchestratorState(rows=InMemoryHostDiskRows())
    handler = HandlerHostDiskRecordRead(state)
    first = reading(host="h1", at=T0)

    handler.handle(first)
    handler.handle(_volumes_only_event())

    snapshot = state.rows.snapshot()
    assert len(snapshot) == 1
    assert snapshot[0].classes == first.classes
    assert snapshot[0].classes != ()
    assert snapshot[0].read_at == T0


@pytest.mark.parametrize(
    ("action", "expected_argv"),
    [
        ("send", ["ionice", "-c2", "-n4", "-p"]),
        ("scan", ["ionice", "-c3", "-p"]),
    ],
)
def test_the_priority_command_is_the_contracts(
    monkeypatch: pytest.MonkeyPatch, action: str, expected_argv: list[str]
) -> None:
    calls: list[tuple[list[str], dict[str, object]]] = []

    def fake_run(argv: list[str], **kwargs: object) -> None:
        calls.append((argv, kwargs))

    monkeypatch.setattr(shutil, "which", lambda _name: "/usr/bin/ionice")
    monkeypatch.setattr(subprocess, "run", fake_run)

    set_io_priority(action)

    assert calls == [
        (
            [*expected_argv, str(threading.get_native_id())],
            {"check": False},
        )
    ]


def test_a_host_with_no_ionice_runs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(subprocess, "run", lambda argv, **_kwargs: calls.append(argv))

    set_io_priority("send")
    set_io_priority("scan")

    assert calls == []
