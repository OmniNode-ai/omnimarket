# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_code_job_diff_facts_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class DiffFacts(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tracked_paths: tuple[str, ...]
    added_paths: tuple[str, ...]
    reads_complete: bool
    bytes_omitted: bool


class DiffAnswer(BaseModel):
    """A record of the protocol."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changed_paths: tuple[str, ...]
    diff_truncated: bool
