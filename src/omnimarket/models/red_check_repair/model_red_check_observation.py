# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What one executed step saw."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

ObservationKind = Literal[
    "failure_read",
    "failure_absent",
    "files_picked",
    "no_files",
    "edit_applied",
    "edit_failed",
    "route_missing",
    "test_passed",
    "test_failed",
    "pushed",
    "push_failed",
    "reading_accepted",
    "reading_refused",
    "step_failed",
    "recorded",
]


class ModelRedCheckObservation(BaseModel):
    """One observation, in the order the steps ran."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: ObservationKind
    detail: str = ""
    backend_id: str = ""
    writable: tuple[str, ...] = ()
    context: tuple[str, ...] = ()
    changed_paths: tuple[str, ...] = ()
    head_sha: str = ""
