# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether the versions row of one scheduled run reached the work record."""

from __future__ import annotations

from enum import StrEnum


class DeliveryState(StrEnum):
    """One closed set of the protocol."""

    ACCEPTED = "accepted"
    DUPLICATE = "duplicate"
    REFUSED = "refused"
    UNKNOWN_OUTCOME = "unknown_outcome"
    NO_COMMAND = "no_command"
    NO_VERSION_LINES = "no_version_lines"
    NO_HOSTNAME = "no_host_name"
    NOT_ATTEMPTED = "not_attempted"
