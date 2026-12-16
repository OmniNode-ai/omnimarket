# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""State of the hygiene refresh's automation branch and its pull requests."""

from pydantic import BaseModel, ConfigDict


class ModelKbRefreshState(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    automation_branch: str
    branch_exists: bool
    # Numbers of OPEN pull requests whose head is the automation branch. A closed
    # pull request on an old branch is not listed and never blocks a new one.
    open_pr_numbers: tuple[int, ...] = ()
