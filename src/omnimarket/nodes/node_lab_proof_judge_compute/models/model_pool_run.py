# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models for the pool-run verb: the pool driver's own phase text, read by the node."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelPoolFocusedRun(BaseModel):
    """The pool run's focused tests: the tests phase text, what it ran, and where."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tests: str
    test_files: tuple[str, ...] = Field(
        ...,
        description="The ``<repo>:<path>`` entries the tests phase was handed, as its ``TESTS`` parameter holds them.",
    )
    host: str = Field(..., min_length=1)
    host_class: str = Field(..., min_length=1)
    log_path: str = Field(..., min_length=1)


class ModelPoolRunRequest(BaseModel):
    """What the pool driver hands over: the clone phase's text and the probe phase's text, unread."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    clone: str
    probe: str
    focused_run: ModelPoolFocusedRun | None = None
