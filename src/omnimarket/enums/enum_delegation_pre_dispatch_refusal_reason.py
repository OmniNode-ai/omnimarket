# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The typed reason a delegation was refused before any rung was dispatched."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumDelegationPreDispatchRefusalReason(StrEnum):
    """Carried on ``terminal_failure_reason`` beside ``refused_before_dispatch``."""

    SETTINGS_STORE_UNANSWERED = "settings_store_unanswered"
    """A settings read got no answer from the store (OMN-21370).

    No provider was at fault, so the run is never ``provider_error``.
    """


__all__: list[str] = ["EnumDelegationPreDispatchRefusalReason"]
