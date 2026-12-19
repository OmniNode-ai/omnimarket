# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime readout and the five prove-running readings read from it (startup and hot loading)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelParseCounts(_Frozen):
    """Contract YAML parses a runtime counted: those made while it booted, and each contract's own total."""

    boot_yaml_parses: int = Field(ge=0)
    by_contract: dict[str, int]


class ModelBootHotloadRequest(_Frozen):
    """One read of a runtime: its /ready body as served, and the parse counts when the runtime serves them."""

    target: str = Field(min_length=1)
    read_at: str = Field(min_length=1)
    ready: dict[str, Any]
    parse_counts: ModelParseCounts | None = None


class ModelItemReading(_Frozen):
    """One open-work item's reading: RUNNING or NOT_RUNNING, the number read (None when unread) and what was seen."""

    item: str = Field(pattern=r"^W\d+$")
    check: str = Field(min_length=1)
    verdict: Literal["RUNNING", "NOT_RUNNING"]
    number: int | None
    observed: str = Field(min_length=1)


class ModelBootHotloadResult(_Frozen):
    """One prove-running reading per item, in the order the items are declared."""

    target: str
    read_at: str
    items: tuple[ModelItemReading, ...]


__all__ = [
    "ModelBootHotloadRequest",
    "ModelBootHotloadResult",
    "ModelItemReading",
    "ModelParseCounts",
]
