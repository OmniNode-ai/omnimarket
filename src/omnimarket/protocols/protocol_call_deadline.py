# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The monotonic deadline shared by a single orchestration call."""

from typing import Protocol, runtime_checkable


@runtime_checkable
class ProtocolCallDeadline(Protocol):
    def expires_at(self) -> float: ...
