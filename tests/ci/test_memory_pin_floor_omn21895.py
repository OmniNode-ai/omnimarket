# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21895: the nightly sibling-pin train moves omninode-memory forward only,
and this floor fails against a base whose memory pin is older.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
MEMORY_TAG_FLOOR = "dev-20261103064302-5a663eea25f3"


def _dev_timestamp(tag: str) -> int:
    match = re.fullmatch(r"dev-([0-9]{14})-[0-9a-f]{12}", tag)
    assert match is not None, f"Invalid dev tag: {tag}"
    return int(match[1])


def _pyproject_memory_tag() -> str:
    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    return pyproject["tool"]["uv"]["sources"]["omninode-memory"]["tag"]


def test_pyproject_memory_pin_not_below_floor() -> None:
    tag = _pyproject_memory_tag()
    assert _dev_timestamp(tag) >= _dev_timestamp(MEMORY_TAG_FLOOR), (
        f"omninode-memory pin {tag} is older than floor {MEMORY_TAG_FLOOR}"
    )


def test_lock_memory_source_matches_pyproject_tag() -> None:
    tag = _pyproject_memory_tag()
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    entries = [pkg for pkg in lock["package"] if pkg["name"] == "omninode-memory"]
    assert len(entries) == 1, (
        f"omninode-memory: expected one uv.lock entry, got {len(entries)}"
    )
    source = entries[0]["source"]["git"]
    assert f"?tag={tag}#" in source, (
        f"omninode-memory lock source {source} does not match pyproject tag {tag}"
    )
