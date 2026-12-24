# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Mark the listed failing node tests as strict expected failures (OMN-14880)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml


def load_known_failures(path: Path) -> list[dict[str, str]]:
    """The ``known_failures`` entries of the committed list."""
    loaded: dict[str, list[dict[str, str]]] = yaml.safe_load(
        path.read_text(encoding="utf-8")
    )
    return loaded["known_failures"]


def mark_known_failures(items: list[pytest.Item], listed: list[dict[str, str]]) -> None:
    """Strict xfail each listed item, so a listed test that passes fails the run."""
    reasons = {entry["id"]: entry["reason"] for entry in listed}
    for item in items:
        if item.nodeid in reasons:
            item.add_marker(pytest.mark.xfail(reason=reasons[item.nodeid], strict=True))
