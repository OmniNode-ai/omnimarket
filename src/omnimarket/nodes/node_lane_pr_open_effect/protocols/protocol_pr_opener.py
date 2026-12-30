# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The port the consumer opens a pull request through."""

from typing import Protocol


class ProtocolPrOpener(Protocol):
    def has_open_pr(self, repo: str, branch: str) -> bool: ...

    def create_pr(
        self,
        repo: str,
        branch: str,
        base: str | None,
        title: str,
        body_file: str,
        lane: str,
    ) -> tuple[int, str]: ...
