# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28344: the dead daily LLM delegation projection stays removed.

The node refused every record the runtime handed it and nothing read its table.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_NODE = "node_llm_delegation_projection"
_NAMES = (
    _NODE,
    "llm_delegation_daily_projection",
    "delegation-projection-snapshot",
    "DELEGATION_PROJECTION_SNAPSHOT_TOPIC_V1",
)
# The places a node, its table ownership, its snapshot topic, a test or a list
# entry can live. Contracts and docs of past tickets are history and stay.
_ROOTS = ("src", "scripts", "tests", "config", ".onex_ratchets")


def _offenders() -> list[str]:
    found = []
    for root in _ROOTS:
        for path in sorted((_REPO / root).rglob("*")):
            if path == Path(__file__) or "__pycache__" in path.parts:
                continue
            # An applied migration's bytes are never rewritten.
            if path.suffix == ".sql" and "migrations" in path.parts:
                continue
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            relative = path.relative_to(_REPO).as_posix()
            if any(name in text or name in relative for name in _NAMES):
                found.append(relative)
    return found


def test_removed_delegation_projection_has_no_entry_point() -> None:
    project = tomllib.loads((_REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert _NODE not in project["project"]["entry-points"]["onex.nodes"]
    assert not (_REPO / "src/omnimarket/nodes" / _NODE).exists()


def test_removed_delegation_projection_is_named_nowhere() -> None:
    assert _offenders() == []
