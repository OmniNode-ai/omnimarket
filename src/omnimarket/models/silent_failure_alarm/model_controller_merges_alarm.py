# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The controller's own merge and deferral counts in, the verdict out (OMN-26950)."""

from __future__ import annotations

from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ModelControllerMergesRequest(BaseModel):
    """Counts over the window before ``now`` read from the controller's own decisions.jsonl.

    ``merged_in_window`` counts what the controller acted on (merged plus enqueued: a queue repo's
    merge is an enqueue). ``deferred_in_window`` counts distinct PRs held on controller-route gates
    only; the PR-route holds (CRITERIA_DRIFT, needs-proof) are the controller rightly holding a PR
    that has to change, and are not counted. None is a decisions file the caller could not read. ``window_minutes`` is how long the
    controller may merge nothing while it holds merge decisions deferred.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    now: AwareDatetime
    merged_in_window: int | None = Field(default=None, ge=0)
    deferred_in_window: int | None = Field(default=None, ge=0)
    # The detail of the newest kind=merge outcome=deferred row of the window, when there is one.
    newest_deferral_detail: str = ""
    # The controller-route gates of the held PRs, as "gate xN" cells, most frequent first.
    gate_mix: str = ""
    window_minutes: int = Field(default=60, ge=0)


class ModelControllerMergesResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    alarm: bool
    state: Literal["MERGING", "ZERO", "UNKNOWN"]
    fix: str = ""
    friction_cells: str = ""
    alert_text: str = ""
