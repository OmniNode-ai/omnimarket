# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scheduled runs of the host disk orchestrator are off until its settings turn them on (OMN-28934)."""

from __future__ import annotations

import pytest

from tests.nodes.node_host_disk_orchestrator.orchestrator_inputs import (
    T0,
    Orchestrator,
    overlay,
    payloads,
    read_event,
    tick,
)

pytestmark = pytest.mark.unit


def _without_the_switch() -> object:
    document = overlay().model_dump()
    document.pop("schedule_enabled", None)
    return type(overlay()).model_validate(document)


def test_a_record_that_names_no_switch_starts_nothing_on_a_tick() -> None:
    orchestrator = Orchestrator(ovl=_without_the_switch())
    orchestrator.read(read_event("example-host-a"))
    assert payloads(orchestrator.scheduled.handle(tick(T0))) == []


def test_a_record_that_turns_the_schedule_on_starts_a_run() -> None:
    orchestrator = Orchestrator(
        ovl=overlay().model_copy(update={"schedule_enabled": True})
    )
    orchestrator.read(read_event("example-host-a"))
    assert payloads(orchestrator.scheduled.handle(tick(T0)))
