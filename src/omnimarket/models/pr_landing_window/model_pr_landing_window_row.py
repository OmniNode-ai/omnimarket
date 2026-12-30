# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one row of a repository's window, and the record of one dispatch's first act."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)


class ModelPrLandingWindowRow(BaseModel):
    """The window row. The change it is bound to is written only when it is opened."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    window_number: int
    state: EnumPrLandingWindowState
    repository: str
    pr_node_id: str
    execution_id: str | None = None
    dispatch_id: str | None = None
    merge_commit_sha: str | None = None
    reason: str | None = None
    # The admitted change, written with the claim; a row without them is never settled.
    pr_number: int | None = Field(default=None, exclude_if=lambda value: value is None)
    head_sha: str | None = Field(default=None, exclude_if=lambda value: value is None)
    base_ref: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # How the merge was learned. Neither word says who caused it.
    merge_word: Literal["answered", "observed"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
