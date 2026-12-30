# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Operations of node_pr_landing_github_effect (OMN-19826)."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingGithubOperation(StrEnum):
    """The GitHub operations the PR landing workflow may request.

    Order matches the contract's ``operations`` list. ``read_pr_state`` was
    added by contract 1.1.0 (OMN-19831, plan revision 1 section 6). The last six
    are the landing controller's post-decision writes (contract 1.5.0, OMN-27675):
    close (with its comment), comment, retarget, and the re-run of a cancelled
    job, of the summary job alone, and of a named check-run copy's run.
    """

    RERUN_RUNS = "rerun_runs"
    UPDATE_BRANCH = "update_branch"
    ARM_AUTO_MERGE = "arm_auto_merge"
    ENQUEUE = "enqueue"
    DISARM = "disarm"
    READ_HEAD_CHECKS = "read_head_checks"
    READ_PR_STATE = "read_pr_state"
    CLOSE = "close"
    COMMENT = "comment"
    RETARGET = "retarget"
    RERUN_CANCELLED_JOB = "rerun_cancelled_job"
    RERUN_SUMMARY_JOB = "rerun_summary_job"
    RERUN_CHECK_COPY = "rerun_check_copy"
    SETTLE_WINDOW = "settle_window"
