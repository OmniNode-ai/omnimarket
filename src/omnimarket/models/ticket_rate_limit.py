# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's rate-limit refusal, naming when Linear's allowance returns (OMN-27938)."""

from __future__ import annotations

from datetime import datetime

from omnibase_infra.errors import InfraRateLimitedError


class TicketRateLimitedError(InfraRateLimitedError):
    """Linear's rate limit refused, or would refuse, the request.

    ``retry_at`` is the UTC time the allowance returns; None when Linear named none.
    """

    def __init__(self, retry_at: datetime | None) -> None:
        super().__init__("Linear API rate limit exceeded")
        self.retry_at = retry_at
