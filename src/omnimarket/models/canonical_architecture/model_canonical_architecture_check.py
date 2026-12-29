# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed data of node_canonical_architecture_check_compute, rendered from the contract's inputs and outputs (OMN-28642)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelArchitectureFileChange(BaseModel):
    """One row of changes of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    old_path: str | None = None
    base_text: str | None = None
    head_text: str | None = None
    contract_text: str | None = None
    base_contract_text: str | None = None


class ModelArchitectureCommit(BaseModel):
    """One row of commits of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    week: str
    subject: str
    paths: list[str]


class ModelSharedHandlerRevision(BaseModel):
    """Changed regular handlers and package contracts at one revision."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    contracts: dict[str, str | None]
    regular: list[str]


class ModelSharedHandlers(BaseModel):
    """Separate evidence for the merge base and the proposed change."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base: ModelSharedHandlerRevision
    head: ModelSharedHandlerRevision


class ModelCanonicalArchitectureCheckRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changes: list[ModelArchitectureFileChange]
    policy: dict[str, list[str]]
    modules: dict[str, str]
    opened_at: str = ""
    commits: list[ModelArchitectureCommit]
    shared_handlers: ModelSharedHandlers | None = None


class ModelArchitectureFinding(BaseModel):
    """One row of findings of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    line: int
    rule: Literal[
        "helper-module",
        "node-shell-logic",
        "logic-outside-nodes",
        "logic-in-data-shape",
        "handler-not-in-contract",
        "shell-script",
        "embedded-python",
        "unreadable-python",
    ]
    name: str
    logic_size: int
    allowed_size: int
    message: str


class ModelRepairShareWeek(BaseModel):
    """One row of shares of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    week: str
    node_repairs: int
    canonical_repairs: int


class ModelCanonicalArchitectureCheckResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["passed", "failed"]
    files_judged: int
    findings: list[ModelArchitectureFinding]
    shares: list[ModelRepairShareWeek]
