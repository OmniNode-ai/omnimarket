# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of node_closer_run_verdict_compute, asked by the sprint closer at the end of its run."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict


class ModelCloserRunVerdictRequest(BaseModel):
    """The declared input of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    listed: list[str]
    errors: dict[str, str]
    not_reached: list[str]


class ModelCloserRunVerdictResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verdict: Literal["completed", "degraded", "failed"]
    reason: Literal[
        "nothing_listed",
        "all_checked",
        "none_checked",
        "some_errored",
        "not_all_reached",
    ]
    checked: int
    errored: int
    unreached: int
    common_error: str | None


__all__ = ["ModelCloserRunVerdictRequest", "ModelCloserRunVerdictResult"]
