# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Why a delegation attempt ended, in the words a reader of the receipt uses."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumDelegationStopReason(StrEnum):
    """The stop reason a delegation receipt records, so an empty answer says why."""

    MAX_TOKENS = "max_tokens"
    """The output budget ran out before the model finished."""

    TIMEOUT = "timeout"
    """The call's time budget ran out before the provider answered."""

    END_TURN = "end_turn"
    """The model finished its answer."""

    OTHER = "other"
    """The provider stopped for another reason (filter, tool call, unrecognised)."""


__all__ = ["EnumDelegationStopReason"]
