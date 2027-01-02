# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The files a shard was asked to run, and the file of each collected test."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelTestOrderRequest(BaseModel):
    """``planned_files`` is in start order; ``item_files`` names one file per test."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    planned_files: tuple[str, ...]
    item_files: tuple[str, ...] = ()
