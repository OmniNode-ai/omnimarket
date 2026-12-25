# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab fill reads a ticket through the ticket read command its step environment declares (OMN-19998).

The scheduled launch step carries ``ONEX_TICKET_READ_COMMAND``, the ticket node's read over the bus, and the lab host
holds no tracker key. The pre-launch check resolved a key from the secret store instead, was refused, and every lane
would have ended ``ticket-unreadable``.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_adapters import (
    LocalLiveChecks,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.local_lab_fill_ticket_read_command import (
    ticket_facts_reader,
)
from omnimarket.nodes.node_lab_fill_effect.protocols.protocol_lab_fill_effect import (
    LabFillPortError,
)

pytestmark = pytest.mark.unit


def _command(tmp_path: Path, *, state: str, assignee: str, code: int = 0) -> str:
    """A stand-in for ``onex ticket read``: the terminal event as the last line of standard output."""
    answer = {"payload": {"result": {"ticket_status": state, "assignee": assignee}}}
    script = tmp_path / "read.py"
    script.write_text(
        "import sys\n"
        "print('a log line first')\n"
        f"print({json.dumps(answer)!r})\n"
        f"sys.exit({code})\n",
        encoding="utf-8",
    )
    return shlex.join([sys.executable, str(script)])


def _skip(command: str, kind: str) -> tuple[str, str]:
    facts = ticket_facts_reader({"ONEX_TICKET_READ_COMMAND": command})
    return LocalLiveChecks(facts).skip_reason(
        ticket="OMN-1", kind=kind, pr="", operator_id="", ledger_path="unused"
    )


def test_an_assigned_ticket_is_skipped_from_the_command_read(tmp_path: Path) -> None:
    command = _command(tmp_path, state="In Progress", assignee="Somebody Else")
    assert _skip(command, "ticket") == ("assigned-other", "assignee Somebody Else")


def test_a_closed_state_name_reads_as_done(tmp_path: Path) -> None:
    command = _command(tmp_path, state="Done", assignee="")
    assert _skip(command, "wiring") == ("done", "state completed")


def test_a_failed_command_read_is_a_port_error(tmp_path: Path) -> None:
    command = _command(tmp_path, state="Todo", assignee="", code=1)
    with pytest.raises(LabFillPortError, match="OMN-1"):
        _skip(command, "ticket")
