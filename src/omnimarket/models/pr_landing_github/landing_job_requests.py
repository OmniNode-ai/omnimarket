# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Job-level re-run request builder of the landing GitHub effect (OMN-27675)."""

from __future__ import annotations

from omnimarket.github_landing.github_landing_requests import _repo_path
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
)


def rerun_job_request(repository: str, job_id: int) -> ModelGithubHttpRequest:
    """POST re-run for one job and its dependents (OMN-27675)."""
    return ModelGithubHttpRequest(
        method="POST",
        path=f"{_repo_path(repository)}/actions/jobs/{job_id}/rerun",
    )
