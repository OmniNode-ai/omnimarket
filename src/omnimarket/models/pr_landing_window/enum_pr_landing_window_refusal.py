# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every reason the limited mode sends nothing or claims no merge. An unlisted reason is uncertain."""

from __future__ import annotations

from enum import StrEnum


class EnumPrLandingWindowRefusal(StrEnum):
    """Every reason the limited mode sends nothing or claims no merge. An unlisted reason is uncertain."""

    SETTING_UNREADABLE = "setting_unreadable"
    WRITE_OUTSIDE_WINDOW = "write_outside_window"
    STORE_UNREADABLE = "store_unreadable"
    NOT_MINE = "not_mine"
    NOT_THE_WINDOWS_CHANGE = "not_the_windows_change"
    BINDING_UNREADABLE = "binding_unreadable"
    WINDOW_NOT_OPEN = "window_not_open"
    NO_GRANT = "no_grant"
    GRANT_CHANGED = "grant_changed"
    MISMATCH_WINDOW_NUMBER = "mismatch_window_number"
    ROW_UNREADABLE = "row_unreadable"
    NUMBER_NOT_NEXT = "number_not_next"
    EARLIER_NOT_SETTLED = "earlier_window_not_settled"
    ARCHIVE_DIFFERS = "archive_differs"
    EXPIRED_GRANT = "expired_grant"
    MISMATCH_REPOSITORY = "mismatch_repository"
    MISMATCH_PR_NUMBER = "mismatch_pr_number"
    MISMATCH_PR_NODE_ID = "mismatch_pr_node_id"
    MISMATCH_HEAD_SHA = "mismatch_head_sha"
    MISMATCH_BASE_REF = "mismatch_base_ref"
    MISMATCH_BASE_SHA = "mismatch_base_sha"
    MISMATCH_TICKET = "mismatch_ticket"
    MISMATCH_METHOD = "mismatch_method"
    NOT_AN_IMMEDIATE_SQUASH = "not_an_immediate_squash"
    NOT_OPEN = "not_open"
    IS_DRAFT = "is_draft"
    HEAD_MOVED = "head_moved"
    NOT_CLEAN = "not_clean"
    ARMED = "armed"
    QUEUED = "queued"
    MERGE_QUEUE_REQUIRED = "merge_queue_required"
    ARMED_STATE_UNREADABLE = "armed_state_unreadable"
    ADMISSION_UNREAD = "admission_unread"
    ADMISSION_CHANGED = "admission_changed"
    KILL_SWITCH = "kill_switch"
    PROOF_MISSING = "proof_missing"
    GATE_REFUSED = "gate_refused"
    MARK_LOST = "mark_lost"
    OUTCOME_UNCERTAIN = "outcome_uncertain"
