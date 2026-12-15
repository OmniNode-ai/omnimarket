# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every handler class the agent message projection ships has wiring evidence (OMN-26677)."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.ci.check_unimported_handlers import find_dead_handlers

_REPO_ROOT = Path(__file__).resolve().parents[4]
_SRC = _REPO_ROOT / "src" / "omnimarket"
_BASELINE = _REPO_ROOT / "scripts" / "validation" / "unimported_handler_baseline.txt"


@pytest.mark.unit
def test_no_handler_of_the_projection_is_unimported() -> None:
    dead = find_dead_handlers(_SRC, _BASELINE)
    mine = [d for d in dead if "node_projection_agent_message" in d]
    assert mine == []
