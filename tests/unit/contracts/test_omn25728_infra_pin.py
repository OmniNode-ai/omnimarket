# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25728: uv.lock locks the omnibase-infra that carries the boot loop-hold fix."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA_TAG = "dev-20261202081741-d42c33536fe7"


def _locked_package(name: str) -> dict[str, Any]:
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    matches = [p for p in lock["package"] if p["name"] == name]
    assert len(matches) == 1, f"uv.lock must lock {name} exactly once"
    return matches[0]


def test_lock_names_infra_0_38_91() -> None:
    assert _locked_package("omnibase-infra")["version"] == "0.38.91"


def test_lock_and_pyproject_name_the_same_infra_tag() -> None:
    source = _locked_package("omnibase-infra")["source"]["git"]
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert source.endswith(INFRA_TAG) or INFRA_TAG in source
    assert INFRA_TAG in pyproject
