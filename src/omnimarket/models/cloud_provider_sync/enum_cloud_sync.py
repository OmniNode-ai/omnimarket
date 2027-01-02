# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""How a cloud provider request ended, and why (OMN-28737)."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

__all__ = [
    "CLOUD_ANSWERS",
    "EnumCloudOrderState",
    "EnumCloudSyncStatus",
    "EnumCloudSyncWhy",
]


class EnumCloudSyncStatus(StrEnum):
    DONE = "done"
    #: The cloud holds nothing new: nothing was sent, or it refused.
    NOT_DONE = "not_done"
    #: Sent without a clear answer, and not seen in the list since.
    NOT_KNOWN = "not_known"


class EnumCloudSyncWhy(StrEnum):
    """The reason; the CLI and the TUI put each in their own words."""

    # Nothing was sent.
    TURNED_OFF = "turned_off"
    #: The person's rule: every task stays on models they run.
    KEPT_HERE = "kept_here"
    #: Not a name in onex_environments.yaml, or that file cannot be read.
    UNKNOWN_ENVIRONMENT = "unknown_environment"
    SIGNED_OUT = "signed_out"
    NO_CLOUD_KEY = "no_cloud_key"
    OTHER_ENVIRONMENT = "other_environment"
    #: No yes, or a yes to another key, provider, account or environment, or the account's key is not
    #: the one the question named, or the key of this yes was removed since: ask again.
    NO_YES = "no_yes"
    NO_KEY = "no_key"
    #: The cloud cannot reach an address on this computer.
    NEEDS_ADDRESS = "needs_address"
    #: The cloud does not say whose cloud key this is, so nobody could say yes to an account.
    ACCOUNT_NOT_TOLD = "account_not_told"
    # The cloud's answer.
    CLOUD_KEY_REFUSED = "cloud_key_refused"
    CLOUD_PROBLEM = "cloud_problem"
    #: Nothing came back at all.
    NO_ANSWER = "no_answer"
    #: This environment's server does not have the route yet.
    NOT_THERE_YET = "not_there_yet"
    REFUSED = "refused"
    CHANGED_ELSEWHERE = "changed_elsewhere"
    GONE = "gone"


#: The cloud gave these answers to the key itself, or to the list or the account asked for before it.
CLOUD_ANSWERS: Final = frozenset(
    {
        EnumCloudSyncWhy.ACCOUNT_NOT_TOLD,
        EnumCloudSyncWhy.CLOUD_KEY_REFUSED,
        EnumCloudSyncWhy.CLOUD_PROBLEM,
        EnumCloudSyncWhy.NO_ANSWER,
        EnumCloudSyncWhy.NOT_THERE_YET,
        EnumCloudSyncWhy.REFUSED,
    }
)


class EnumCloudOrderState(StrEnum):
    """One provider's models here, against the cloud's list of them."""

    SAME = "same"
    CHANGED_HERE = "changed_here"
    CHANGED_THERE = "changed_there"
    #: Both sides, or nobody knows which.
    CHANGED_BOTH = "changed_both"
    NOT_IN_BOTH = "not_in_both"
    #: A server from before the list had models and versions.
    NOT_SHOWN = "not_shown"
