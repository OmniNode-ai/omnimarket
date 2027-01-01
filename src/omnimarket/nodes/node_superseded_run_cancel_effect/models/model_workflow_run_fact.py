# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One workflow run, as the run list gives it (OMN-17427)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Field -> its name in GitHub's run object.
_GITHUB = {
    "run_id": "id",
    "workflow_name": "name",
    "workflow_id": "workflow_id",
    "event": "event",
    "status": "status",
    "conclusion": "conclusion",
    "head_sha": "head_sha",
    "head_branch": "head_branch",
    "created_at": "created_at",
    "run_started_at": "run_started_at",
    "run_attempt": "run_attempt",
}


class ModelWorkflowRunFact(BaseModel):
    """The fields of a GitHub workflow run the supersede rule reads, and no others."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    run_id: int
    workflow_name: str = ""
    workflow_id: int = Field(default=0, description="0 when the list names none.")
    event: str
    status: str = ""
    head_sha: str = Field(min_length=1)
    head_branch: str = ""
    created_at: str = Field(
        min_length=1, description="ISO-8601 UTC; orders the runs of one PR."
    )
    run_started_at: str = Field(
        default="", description="Start of the newest attempt; a rerun moves it."
    )
    run_attempt: int = 1
    conclusion: str = ""
    pr_numbers: tuple[int, ...] = ()

    @classmethod
    def from_github(cls, body: dict[str, object]) -> ModelWorkflowRunFact | None:
        """Parse one entry of a workflow-runs list; None when it lacks a field the rule needs."""
        fields = {k: body[v] for k, v in _GITHUB.items() if body.get(v) is not None}
        prs = body.get("pull_requests")
        numbers = (
            {p.get("number") for p in prs if isinstance(p, dict)}
            if isinstance(prs, list)
            else set()
        )
        try:
            return cls.model_validate(
                {**fields, "pr_numbers": tuple(sorted(filter(None, numbers)))}
            )
        except ValidationError:
            return None
