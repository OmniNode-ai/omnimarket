# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Practice mode is set per host, and a host the settings do not name practises (OMN-28936)."""

from __future__ import annotations

import pytest

from omnimarket.models.model_host_disk_orchestrator import (
    ModelHostDiskEvictRequested,
)
from tests.nodes.node_host_disk_orchestrator.orchestrator_inputs import (
    HOSTS,
    T0,
    Orchestrator,
    overlay,
    payloads,
    read_event,
    tick,
)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, {HOSTS[0]: True, HOSTS[1]: True}),
        ({"host_practice_mode": {HOSTS[0]: False}}, {HOSTS[0]: False, HOSTS[1]: True}),
        (
            {"practice_mode": False, "host_practice_mode": {HOSTS[1]: True}},
            {HOSTS[0]: False, HOSTS[1]: True},
        ),
    ],
)
def test_each_command_takes_its_hosts_practice_mode(
    changes: dict[str, object], expected: dict[str, bool]
) -> None:
    orchestrator = Orchestrator(ovl=overlay().model_copy(update=changes))
    for host in HOSTS:
        orchestrator.read(read_event(host))
    sent = payloads(orchestrator.scheduled.handle(tick(T0)))
    requests = [p for p in sent if isinstance(p, ModelHostDiskEvictRequested)]
    assert {r.command.host_name: r.practice_mode for r in requests} == expected
