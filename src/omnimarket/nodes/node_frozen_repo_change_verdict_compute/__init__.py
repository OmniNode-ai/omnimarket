# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the finish-or-port verdict on a change aimed at a frozen repository."""

from .handlers.handler_frozen_repo_change_verdict import (
    HandlerFrozenRepoChangeVerdict,
)

__all__ = ["HandlerFrozenRepoChangeVerdict"]
