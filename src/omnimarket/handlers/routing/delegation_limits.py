# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Read the declared delegation time settings from delegation_limits.v1.yaml."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

import yaml

_CONFIG_PATH = (
    Path(__file__).resolve().parents[2] / "configs" / "delegation_limits.v1.yaml"
)


@cache
def _document() -> dict[str, Any]:
    document = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("delegation_limits.v1.yaml must be a mapping")
    return document


def output_timeout_ms(max_tokens: int) -> int:
    """The call timeout, in ms, that follows from the requested output budget."""
    if max_tokens < 1:
        raise ValueError(f"max_tokens must be >= 1, got {max_tokens}")
    scale = _document()["output_timeout"]
    seconds = float(scale["base_seconds"]) + (
        max_tokens / 1000.0 * float(scale["seconds_per_thousand_tokens"])
    )
    return int(seconds * 1000)


def delegate_skill_time_budget_ms() -> int:
    """The delegate skill's declared time budget, in ms."""
    return int(float(_document()["delegate_skill"]["time_budget_seconds"]) * 1000)


__all__ = ["delegate_skill_time_budget_ms", "output_timeout_ms"]
