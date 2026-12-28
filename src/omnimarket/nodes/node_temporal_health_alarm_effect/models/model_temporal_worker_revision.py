# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one reading of the revision a Temporal worker's checkout serves (OMN-26935)."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class ModelTemporalWorkerRevisionRequest(BaseModel):
    """An empty ``loaded_revision`` asks for the start record; a set one asks what moved since it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    project: Path = Field(description="The checkout the workers run from.")
    modules: tuple[str, ...] = Field(description="The hosted worker modules.")
    git_timeout_s: float = Field(gt=0)
    loaded_revision: str = ""
    loaded_files: frozenset[str] = frozenset()


class ModelTemporalWorkerRevisionResult(BaseModel):
    """``error`` is set when the checkout could not be read; nothing is then reported as changed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: str = ""
    loaded_files: frozenset[str] = frozenset()
    changed_files: tuple[str, ...] = ()
    error: str = ""
