# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Hostile Reviewer job log: its tail, and the verdict the tail names."""

from __future__ import annotations

from typing import Protocol


class ProtocolHostileJobLog(Protocol):
    def job_log_tail(self, short: str, job: str) -> str | None: ...

    def verdict_of(self, text: str | None) -> str | None: ...
