# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Queue intake refuses a line that writes code on another person's ticket (OMN-27663 AC9).

The ticket write node refuses such a lane's writes, so the line would end blocked after it ran. Every name is invented.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-9001"
OPERATOR = "Invented Operator"
ADMITTED = "Invented Admitted"
OTHER = "Invented Other"
ADMITTED_ENV = "ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-1")
    monkeypatch.delenv(ADMITTED_ENV, raising=False)


def _declare_operator(
    root: Path, monkeypatch: pytest.MonkeyPatch, operator: str
) -> None:
    """The fill's operator_id record, as the settings store holds it."""
    folder = root / "settings" / "node_lab_fill_effect"
    folder.mkdir(parents=True)
    (folder / "overlay.yaml").write_text(
        f"operator_id: {json.dumps(operator)}\n", encoding="utf-8"
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root / "settings"))


def _ticket_command(root: Path, assignee: str, assignee_id: str = "") -> str:
    script = root / "ticket_read.py"
    answer = {
        "payload": {
            "result": {
                "ticket_status": "In Progress",
                "description_body": "",
                "assignee": assignee,
                "assignee_id": assignee_id,
            }
        }
    }
    script.write_text(f"print({json.dumps(json.dumps(answer))})\n", encoding="utf-8")
    return f"{sys.executable} {script}"


def _line(kind: str) -> str:
    brief = (
        f"Read at: 2026-01-02T03:04:05Z\\nkind: {kind}\\nown-pr=new\\nproves: AC1\\n"
        f"ticket-criteria: {TICKET}\\n"
        "> - [ ] AC1: the reader answers -- falsifier: uv run pytest tests/a.py -q\\n"
        "Repair the reader named in the ticket."
    )
    return "\t".join(("a-line", TICKET, "omnimarket", "lab", "-", brief, ""))


def _load(root: Path, command: str, kind: str = "code") -> dict[str, Any]:
    queue = HandlerFloorFillWorkQueue(
        store=InMemoryFloorStateStore(),
        now=lambda: datetime.now(UTC),
        lease_ttl_seconds=600,
    )
    env = {"ONEX_TICKET_READ_COMMAND": command}
    if (admitted := _ADMITTED_NOW.get(root)) is not None:
        env[ADMITTED_ENV] = admitted
    answer, _ = fill.load_text(
        fill.load_queue_config(str(root)),
        queue,
        env,
        lambda: datetime.now(UTC),
        _line(kind) + "\n",
    )
    return answer


_ADMITTED_NOW: dict[Path, str] = {}


@pytest.fixture
def declared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _declare_operator(tmp_path, monkeypatch, OPERATOR)
    _ADMITTED_NOW[tmp_path] = ADMITTED
    return tmp_path


def test_a_code_line_on_another_persons_ticket_is_refused_with_the_repair(
    declared: Path,
) -> None:
    answer = _load(declared, _ticket_command(declared, OTHER))

    assert answer["refused_names"] == ["a-line"]
    assert answer["stored_names"] == []
    reason = answer["refused"][0]["reason"]
    assert "use a ticket of ours" in reason
    assert TICKET in reason
    assert OTHER not in reason


def test_an_analysis_line_on_another_persons_ticket_is_kept(declared: Path) -> None:
    answer = _load(declared, _ticket_command(declared, OTHER), kind="analysis")

    assert answer["stored_names"] == ["a-line"]


def test_a_line_whose_assignee_could_not_be_read_is_kept(declared: Path) -> None:
    answer = _load(declared, f"{sys.executable} -c raise-nothing-printed")

    assert answer["stored_names"] == ["a-line"]
    assert answer["assignees_unread"] == ["a-line"]


@pytest.mark.parametrize(
    ("assignee", "assignee_id"),
    [
        ("", ""),
        (OPERATOR, ""),
        ("Invented Display", OPERATOR),
        (ADMITTED.upper(), ""),
    ],
    ids=["unassigned", "operator-by-name", "operator-by-id", "admitted"],
)
def test_a_code_line_the_ticket_node_would_write_for_is_kept(
    declared: Path, assignee: str, assignee_id: str
) -> None:
    answer = _load(declared, _ticket_command(declared, assignee, assignee_id))

    assert answer["stored_names"] == ["a-line"]


def test_nothing_declared_refuses_no_line(tmp_path: Path) -> None:
    answer = _load(tmp_path, _ticket_command(tmp_path, OTHER))

    assert answer["stored_names"] == ["a-line"]
