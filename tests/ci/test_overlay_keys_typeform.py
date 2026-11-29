# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The overlay key field adapter type-checks under the locked pydantic 2.14.

pydantic 2.14 types ``TypeAdapter``'s argument as ``TypeForm``; a starred
``Annotated`` is only a typing special form, so ``mypy --strict`` refused
``overlay_keys.py`` until the argument was cast.
"""

from __future__ import annotations

import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TARGET = "src/omnimarket/handlers/overlay_keys.py"


def _locked_pydantic() -> tuple[int, ...]:
    data = tomllib.loads((REPO / "uv.lock").read_text())
    (version,) = [p["version"] for p in data["package"] if p["name"] == "pydantic"]
    return tuple(int(part) for part in version.split(".")[:3])


def test_overlay_keys_type_checks_under_locked_pydantic_2_14() -> None:
    assert _locked_pydantic() >= (2, 14, 0), (
        "the lock must pin the pydantic that types TypeForm"
    )
    result = subprocess.run(
        [sys.executable, "-m", "mypy", TARGET, "--strict"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
