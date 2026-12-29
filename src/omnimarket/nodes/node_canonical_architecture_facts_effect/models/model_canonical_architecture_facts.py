# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed data of node_canonical_architecture_facts_effect, rendered from the contract's inputs and outputs (OMN-28642)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelCanonicalArchitectureFactsRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    root: str = "."
    base: str = "origin/dev"
    head: str = ""
    since: str = ""
    opened_at: str = ""
    output: str = ".onex_state/canonical_architecture/facts.json"


class ModelCanonicalArchitectureFactsResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["completed", "failed"]
    output: str
    merge_base: str
    changes_read: int
    commits_read: int
    error_message: str
