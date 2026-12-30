# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Check-tree request/result models (OMN-25856)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelCheckTreeRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    cwd: str
    #: Names this run's scratch folder, so a peer run's clone is never touched.
    run_token: str
    #: The check's command text; a sibling tree it names as ../<name> is checked out too.
    command: str = ""


class ModelCheckTree(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The directory in the clone; None means the check runs where it is.
    cwd: str | None = None
    #: Why the tree is not judged.
    refusal: str | None = None
    #: Why no clone could be made, so the check was not run.
    problem: str | None = None
