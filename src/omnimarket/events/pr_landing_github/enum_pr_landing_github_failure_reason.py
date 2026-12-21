# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed failure reasons of node_pr_landing_github_effect (OMN-19826)."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingGithubFailureReason(StrEnum):
    """A failure identifies the stage at which the operation stopped.

    Identity and quota refusals can precede any request. A policy read can
    reject a draft, hold, moved head or incompatible merge method. Only
    GATE_WITHHELD confirms that the gate stopped an otherwise eligible write.
    """

    QUOTA_FLOOR = "quota_floor"
    PRIMARY_RATE_LIMIT = "primary_rate_limit"
    SECONDARY_RATE_LIMIT = "secondary_rate_limit"
    UPDATE_BRANCH_CONFLICT = "update_branch_conflict"
    HEAD_MOVED = "head_moved"
    AUTO_MERGE_NOT_ALLOWED = "auto_merge_not_allowed"
    MERGE_QUEUE_NOT_ENABLED = "merge_queue_not_enabled"
    NOT_FOUND = "not_found"
    FORBIDDEN = "forbidden"
    VALIDATION_FAILED = "validation_failed"
    GRAPHQL_ERROR = "graphql_error"
    SERVER_ERROR = "server_error"
    TRANSPORT_ERROR = "transport_error"
    DRAFT = "draft"
    HELD = "held"
    # The ledger or proof gate stopped the operation before a mutation.
    GATE_WITHHELD = "gate_withheld"
    PR_NOT_OPEN = "pr_not_open"
    MERGE_QUEUE_REQUIRED = "merge_queue_required"
    # Contract 1.4.0 (OMN-23777): refusals made before any request. A mutation is
    # sent only with the writer App's repository-scoped installation token. No
    # such token is the first; a token lacking pull request or contents write,
    # or not narrowed to the one repository, is the second.
    LANDING_IDENTITY_NOT_APP = "landing_identity_not_app"
    MINTED_PERMISSIONS_INSUFFICIENT = "minted_permissions_insufficient"
