# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""May a command that merges, or lets GitHub merge later, go out now (OMN-28609)."""

from __future__ import annotations

from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
)

#: Operations that neither merge nor let GitHub merge later. Every other one,
#: a new one included, is governed by the merge lane.
_UNGOVERNED_OPERATIONS = frozenset(
    {
        EnumPrLandingGithubOperation.RERUN_RUNS,
        EnumPrLandingGithubOperation.UPDATE_BRANCH,
        EnumPrLandingGithubOperation.DISARM,
        EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
        EnumPrLandingGithubOperation.READ_PR_STATE,
        EnumPrLandingGithubOperation.CLOSE,
        EnumPrLandingGithubOperation.COMMENT,
        EnumPrLandingGithubOperation.RETARGET,
        EnumPrLandingGithubOperation.RERUN_CANCELLED_JOB,
        EnumPrLandingGithubOperation.RERUN_SUMMARY_JOB,
        EnumPrLandingGithubOperation.RERUN_CHECK_COPY,
        EnumPrLandingGithubOperation.SETTLE_WINDOW,
    }
)


def merge_send_refusal(
    lane: str | None,
    operation: EnumPrLandingGithubOperation,
    window_number: int | None,
    setting: ModelPrLandingWindowSetting | None,
    setting_unreadable: bool,
) -> EnumPrLandingWindowRefusal | None:
    """Why this command may not be sent now, or None when it may."""
    if operation in _UNGOVERNED_OPERATIONS:
        return None
    if setting_unreadable:
        return EnumPrLandingWindowRefusal.SETTING_UNREADABLE
    window_on = setting is not None and setting.active is True
    if lane != "ordinary":
        if window_number is not None and window_on:
            return None
        return EnumPrLandingWindowRefusal.WRITE_OUTSIDE_WINDOW
    if window_number is None:
        if window_on:
            return EnumPrLandingWindowRefusal.WRITE_OUTSIDE_WINDOW
        return None
    if window_on:
        return None
    return EnumPrLandingWindowRefusal.WRITE_OUTSIDE_WINDOW


__all__: list[str] = ["merge_send_refusal"]
