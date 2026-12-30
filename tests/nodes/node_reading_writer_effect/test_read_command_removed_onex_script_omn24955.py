# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A read command naming the removed ``<venv>/bin/onex`` script still reads the ledger (OMN-24955).

omnibase-core stopped declaring the ``onex`` console script (OMN-25070). Host read commands still name
``<venv>/bin/onex ledger query --stdin``, so every read of the units built on them failed with
``read-command-failed:FileNotFoundError``. The read route runs omnibase-core's CLI module with the
same venv's interpreter instead, as the sanctioned ``scripts/onex`` wrapper does.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    build_row_source,
)
from omnimarket.nodes.node_reading_writer_effect.overlay import (
    ModelCommandLedgerReadRoute,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ModelLedgerQuery,
    ModelLedgerRead,
)

pytestmark = pytest.mark.unit

ENV = "ONEX_LEDGER_BUS_READ_COMMAND"
EMPTY_ANSWER = '{"rows": [], "coverage": {"status": "complete"}}'


def _read(command: str) -> ModelLedgerRead:
    route = ModelCommandLedgerReadRoute(
        route="command", command_env=ENV, timeout_seconds=30, row_limit=10
    )
    return build_row_source(route, {ENV: command}).read(
        ModelLedgerQuery(
            since=datetime(2026, 1, 1, tzinfo=UTC),
            until=datetime(2026, 1, 2, tzinfo=UTC),
            row_type="STATUS",
        )
    )


def _venv(root: Path) -> tuple[Path, Path]:
    """A venv whose interpreter records its argv and answers a read."""
    binaries = root / ".venv" / "bin"
    binaries.mkdir(parents=True)
    record = root / "argv.txt"
    python = binaries / "python"
    python.write_text(
        f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{record}'\n"
        f"cat > /dev/null\nprintf '%s' '{EMPTY_ANSWER}'\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    return binaries, record


def test_absent_onex_script_runs_the_core_cli_module(tmp_path: Path) -> None:
    binaries, record = _venv(tmp_path)

    answer = _read(f"{binaries / 'onex'} ledger query --stdin")

    assert answer.error is None
    assert record.read_text(encoding="utf-8").split() == [
        "-P",
        "-m",
        "omnibase_core.cli.cli_commands",
        "ledger",
        "query",
        "--stdin",
    ]


def test_present_onex_script_is_run_as_declared(tmp_path: Path) -> None:
    binaries, record = _venv(tmp_path)
    script = binaries / "onex"
    script.write_text(
        f"#!/bin/sh\ncat > /dev/null\nprintf '%s' '{EMPTY_ANSWER}'\n",
        encoding="utf-8",
    )
    script.chmod(0o755)

    assert _read(f"{script} ledger query --stdin").error is None
    assert not record.exists()


def test_other_absent_program_is_still_refused(tmp_path: Path) -> None:
    binaries, record = _venv(tmp_path)

    answer = _read(f"{binaries / 'other'} ledger query --stdin")

    assert answer.error == "read-command-failed:FileNotFoundError"
    assert not record.exists()
