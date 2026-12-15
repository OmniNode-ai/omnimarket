# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The serve body lives in the append node's package, so the baselined command module does not grow (OMN-19609)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_work_ledger_append_effect import serve_ledger
from omnimarket.work_ledger_bus import cli

# The code lines of cli.py on dev before the database-only serve; the Canonical File Shape ratchet's baseline.
_BASELINE_CODE_LINES = 470


def _code_lines(path: Path) -> int:
    return sum(
        1
        for line in path.read_text().splitlines()
        if line.strip() and not line.strip().startswith("#")
    )


def test_the_command_module_does_not_grow_past_its_baseline() -> None:
    assert _code_lines(Path(cli.__file__)) <= _BASELINE_CODE_LINES


def test_the_serve_command_hands_its_options_to_the_node_body() -> None:
    assert cli.serve_ledger is serve_ledger.serve_ledger
