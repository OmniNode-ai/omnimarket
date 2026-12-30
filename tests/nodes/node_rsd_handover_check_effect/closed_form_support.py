# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the closed-form checks of the hand-over check share (OMN-28768)."""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path

import yaml

from omnimarket.nodes.node_rsd_handover_check_effect.handlers import (
    handler_rsd_handover_check as handler_module,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
VARIABLE = "PYTHONDONTWRITEBYTECODE"
PREFIX = f"env {VARIABLE}=1 "
# The requirement's closed form, written from its words: what may stand in front, one space
# between words, and only plain words behind pytest.
CLOSED_FORM = re.compile(
    r"env PYTHONDONTWRITEBYTECODE=1 uv run(?: --frozen)? (?:python -m )?pytest"
    r"(?P<words>(?: [A-Za-z0-9_./:,=@+-]+)+)"
)
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


@cache
def contract_test_commands() -> tuple[str, ...]:
    """Every distinct test command of the repository's own contracts, read from the tree."""
    commands: set[str] = set()
    for path in sorted((REPO_ROOT / "contracts").glob("*.yaml")):
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_LOADER)
        if not isinstance(document, dict):
            continue
        for item in document.get("dod_evidence") or ():
            for check in (item.get("checks") or ()) if isinstance(item, dict) else ():
                value = check.get("check_value")
                if check.get("check_type") == "test_passes" and isinstance(value, str):
                    commands.add(value)
    return tuple(sorted(commands))


def ordinary(command: str) -> str:
    """The handler's own function, looked up at call time so that each test fails by itself."""
    return str(handler_module.ordinary_command(command))
