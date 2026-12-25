# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one boundary of the refresh: send a verdict command and get its answer."""

from __future__ import annotations

from typing import Protocol


class ProtocolVerdictDispatch(Protocol):
    def request_verdict(self, payload: dict[str, object]) -> dict[str, object] | None:
        """The verdict result for one command payload; None when no answer came."""
        ...
