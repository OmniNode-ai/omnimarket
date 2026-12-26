# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill's ticket reads pass the settings store's copy age (OMN-27938)."""

from __future__ import annotations

import json
import subprocess
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_effect.protocols import (
    local_lab_fill_ticket_read_command as pre_launch,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import runtime_lane_queue_fill
from tests.nodes.node_create_ticket.linear_wire_fake import use_store

pytestmark = pytest.mark.unit


def _record(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    seen: list[list[str]] = []

    def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(argv)
        answer = {"payload": {"result": {"ticket_status": "Backlog"}}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    monkeypatch.setattr(subprocess, "run", run)
    return seen


@pytest.mark.parametrize(
    ("document", "age"),
    [
        ({"read_copy_max_age_ceiling_s": 300}, ["--max-age-s", "300"]),
        (None, []),
    ],
)
def test_the_queue_fill_and_pre_launch_reads_pass_the_stored_age(
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, object] | None,
    age: list[str],
) -> None:
    use_store(monkeypatch, document)
    seen = _record(monkeypatch)

    runtime_lane_queue_fill._ticket_reader(
        {"owed_criteria": {"command_env": "CMD", "read_timeout_seconds": 5}},
        {"CMD": "ticket read"},
    )("OMN-2")
    pre_launch.ticket_facts_reader({"ONEX_TICKET_READ_COMMAND": "ticket read"}).read(
        "OMN-2"
    )

    assert seen == [["ticket", "read", *age, "OMN-2"]] * 2
