# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closed sets of the prior-delivery look (OMN-28678); frame written by node_node_frame_compute."""

from __future__ import annotations

from enum import StrEnum


class EnumPriorDeliveryVerdict(StrEnum):
    """What one line's look found."""

    FINDING = "finding"
    NOT_BOUND = "not_bound"
    NOT_JUDGED = "not_judged"
    OBSERVATION_FAILED = "observation_failed"


class EnumPriorDeliveryReason(StrEnum):
    """Why a line has no finding (the closed set)."""

    BASE_NOT_CLEAR = "base_not_clear"
    NO_LABEL_ASKED = "no_label_asked"
    QUOTE_MISSING = "quote_missing"
    TWO_QUOTES = "two_quotes"
    CONTRACT_ABSENT = "contract_absent_at_commit"
    CONTRACT_UNREADABLE = "contract_unreadable"
    NO_TICKET_ID = "no_ticket_id"
    OTHER_TICKET = "other_ticket"
    BARE_ACCEPTANCE_ENTRY = "bare_acceptance_entry"
    TEXT_WOULD_BE_CUT = "text_would_be_cut"
    WORDS_DIFFER = "words_differ"
    UNBOUND = "unbound"
    PROPOSED_ONLY = "proposed_only"
    SELF_ACCEPTED = "self_accepted"
    STALE_HASH = "stale_hash"
    RETIRED = "retired"
    VERIFIER_CANNOT_ASK = "verifier_cannot_ask"
    CONTRACT_READ_FAILED = "contract_read_failed"


class EnumPriorDeliveryContractState(StrEnum):
    """What reading the contract at the pinned commit gave."""

    TEXT = "text"
    ABSENT = "absent_at_commit"
    FAILED = "failed"


class EnumPriorDeliveryLabelState(StrEnum):
    """The shared comparison's answer for one label."""

    BOUND = "bound"
    NOT_BOUND = "not_bound"
    UNREADABLE = "unreadable"
