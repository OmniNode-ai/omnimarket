# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The locked pydantic is outside the range advisory SFTY-20261029-23230 names.

The Dependency Security Scan exports uv.lock to requirements and runs ``safety
check`` on it; the advisory affects pydantic >=2.0.0,<2.14.0, so a lock that pins
2.13.5 fails the scan.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
FIXED_IN = (2, 14, 0)


def _locked_version(lock_text: str, package: str) -> tuple[int, ...]:
    data = tomllib.loads(lock_text)
    versions = [p["version"] for p in data["package"] if p["name"] == package]
    assert len(versions) == 1, f"expected one locked {package}, got {versions}"
    return tuple(int(part) for part in versions[0].split(".")[:3])


def test_locked_pydantic_is_not_in_the_advisory_range() -> None:
    locked = _locked_version((REPO / "uv.lock").read_text(), "pydantic")
    assert locked >= FIXED_IN, f"pydantic {locked} is affected (<{FIXED_IN})"


def test_advisory_range_check_fails_the_known_bad_lock() -> None:
    bad = '[[package]]\nname = "pydantic"\nversion = "2.13.5"\n'
    assert _locked_version(bad, "pydantic") < FIXED_IN
