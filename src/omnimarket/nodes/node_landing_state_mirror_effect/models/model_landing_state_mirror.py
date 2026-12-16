# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of one landing state mirror pull (OMN-27594)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field


class ProtocolLandingStateRunner(Protocol):
    """The service the container answers for the handler: run one command with a time bound."""

    def __call__(
        self, argv: Sequence[str], timeout: int
    ) -> subprocess.CompletedProcess[str]: ...


class ModelLandingStateMirrorRequest(BaseModel):
    """What one pull needs: the lab copy, the readers' directory, and whether a Mac controller is loaded."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source: str = Field(
        min_length=1, description="'<ssh host>:<directory>' of the lab copy."
    )
    destination: str = Field(
        min_length=1, description="The directory the Mac readers read."
    )
    controller_loaded: bool = Field(
        description="A Mac landing controller agent is loaded."
    )
    read_timeout_seconds: int = Field(
        default=60, ge=1, description="Bound of the one remote read."
    )
    pull_timeout_seconds: int = Field(
        default=240, ge=1, description="Bound of one file pull."
    )


class ModelLandingStateMirrorResult(BaseModel):
    """What one pull did."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    exit_code: int
    reason: str = ""
    lab_tick: int | None = None
    files: dict[str, str] = Field(default_factory=dict)
