# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Classify command and typed refusal for the repo-health repair lane (OMN-27777).

Kept beside, not inside, ``omnimarket.events.repo_health`` so the baselined events
module does not grow.
"""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ModelRepoHealthClassifyRequest(BaseModel):
    """Inbound classify command as it arrives off the bus (OMN-27777).

    The same fields as ``ModelRepoHealthFailureEnvelope``, except that ``branch``,
    ``failing_command`` and ``exit_code`` may be absent, so that a short command
    reaches the handler and is answered with a typed ``ModelRepoHealthRefusal``
    instead of a boundary validation failure.

    Carries everything the deterministic classifier needs: the failing command
    and its exit code, the paths the failure implicated, the PR's changed-file
    set, the dev-baseline known-failing paths (OMN-13027; empty if unknown), and
    any external-dependency markers extracted upstream (empty if none). The model
    is a pure data envelope — no clock fields — so classification is deterministic.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    correlation_id: UUID = Field(
        ..., description="Correlation ID threading this failure through the lane."
    )
    repo: str = Field(
        ..., description="Repository slug, e.g. 'OmniNode-ai/omnimarket'."
    )
    pr_number: int | None = Field(
        default=None,
        description="GitHub PR number under repair, or None for a non-PR run.",
    )
    branch: str | None = Field(
        default=None, description="Branch the failure was observed on."
    )
    failing_command: str | None = Field(
        default=None,
        description="The command whose non-zero exit produced the failure.",
    )
    exit_code: int | None = Field(
        default=None, description="Exit code of the failing command."
    )
    failing_paths: tuple[str, ...] = Field(
        default_factory=tuple,
        description="Paths the failure implicated (empty if no path is attributable).",
    )
    pr_changed_paths: tuple[str, ...] = Field(
        default_factory=tuple,
        description="Files changed by the PR vs its merge-base.",
    )
    dev_baseline_paths: tuple[str, ...] = Field(
        default_factory=tuple,
        description=(
            "Paths known-failing on the dev baseline (OMN-13027); empty if the "
            "baseline is unknown."
        ),
    )
    external_markers: tuple[str, ...] = Field(
        default_factory=tuple,
        description=(
            "External-dependency tokens extracted upstream (e.g. 'connection "
            "refused', 'EHOSTUNREACH', 'missing secret'); empty if none."
        ),
    )


class EnumRepoHealthRefusalReason(StrEnum):
    """Why a repo-health node refused an incomplete command."""

    MISSING_REQUIRED_FIELDS = "missing_required_fields"


class ModelRepoHealthRefusal(BaseModel):
    """Typed refusal returned for an incomplete classify or repair command."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: EnumRepoHealthRefusalReason = Field(..., description="Refusal reason.")
    node: str = Field(..., description="Node that refused the command.")
    missing_fields: tuple[str, ...] = Field(
        ..., description="Required fields absent from the command."
    )
    correlation_id: UUID = Field(
        ..., description="Correlation ID carried from the refused command."
    )
