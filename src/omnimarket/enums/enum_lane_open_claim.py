# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Closed sets of the one-open-claim decisions (OMN-28694); written by node_node_frame_compute."""

from __future__ import annotations

from enum import StrEnum


class EnumLaneRowKind(StrEnum):
    """One closed set of the protocol."""

    CLAIM = "claim"
    CLOSING = "closing"


class EnumLaneAdmission(StrEnum):
    """One closed set of the protocol."""

    ACCEPT = "accept"
    REFUSE = "refuse"


class EnumLaneSetting(StrEnum):
    """One closed set of the protocol."""

    NOT_READ = "not-read"
    REFUSE = "refuse"
    OFF = "off"
    ABSENT = "absent"
    UNREAD = "unread"


class EnumLaneStorage(StrEnum):
    """One closed set of the protocol."""

    DATABASE = "database"
    FILE = "file"


class EnumLanePrior(StrEnum):
    """One closed set of the protocol."""

    NONE = "none"
    REFUSED = "refused"
    RETRY = "retry"


class EnumLanePlanAction(StrEnum):
    """One closed set of the protocol."""

    READ_SETTING = "read-setting"
    CHECK = "check"
    BYPASS = "bypass"
    RETRY = "retry"
    REFUSE = "refuse"


class EnumLaneReason(StrEnum):
    """One closed set of the protocol."""

    NONE = "none"
    NO_CLAIM_ASKED = "no-claim-asked"
    RULE_OFF = "rule-off"
    SETTING_UNREAD = "setting-unread"
    NOT_JUDGED_HERE = "not-judged-here"
    PRIOR_REFUSAL = "prior-refusal"
    PRIOR_RETRY = "prior-retry"
    OPEN_CLAIM = "open-claim"
    HISTORY_UNREAD = "history-unread"
    STORE_UNAVAILABLE = "store-unavailable"


class EnumLaneRead(StrEnum):
    """One closed set of the protocol."""

    READ = "read"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class EnumLanePrepared(StrEnum):
    """One closed set of the protocol."""

    READY = "ready"
    RESOLVE = "resolve"
    UNREAD = "unread"
    UNAVAILABLE = "unavailable"


class EnumLaneAction(StrEnum):
    """One closed set of the protocol."""

    READ_NEXT = "read-next"
    ACCEPT = "accept"
    REFUSE = "refuse"
    RETRY = "retry"
