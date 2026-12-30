# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the closed-form checks of the hand-over check share (OMN-28768)."""

from __future__ import annotations

import json
import re
from functools import cache
from pathlib import Path

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)

_COMMANDS_FILE = Path(__file__).with_name("closed_form_commands.json")
VARIABLE = "PYTHONDONTWRITEBYTECODE"
PREFIX = f"env {VARIABLE}=1 "
# The requirement's closed form, written from its words: what may stand in front, one space
# between words, and only plain words behind pytest.
CLOSED_FORM = re.compile(
    r"env PYTHONDONTWRITEBYTECODE=1 uv run(?: --frozen)? (?:python -m )?pytest"
    r"(?P<words>(?: [A-Za-z0-9_./:,=@+-]+)+)"
)


@cache
def contract_test_commands() -> tuple[str, ...]:
    """Test commands of the repository's own ticket records, from the data file beside this module.

    The file holds every command that begins with ``env`` and the first command of each shape of
    the others; it names the commit it was taken from and the rule. It is a fixed list on purpose:
    reading the whole record tree here made every data-only change run these tests.
    """
    document = json.loads(_COMMANDS_FILE.read_text(encoding="utf-8"))
    return tuple(sorted({*document["env_commands"], *document["shape_commands"]}))


def ordinary(command: str) -> str:
    """The handler's own function, looked up at call time so that each test fails by itself."""
    return str(handler_module.ordinary_command(command))
