# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prebuilt reader of the code draft in its scratch worktree."""

from omnimarket.nodes.node_code_contract_score_effect.handlers.handler_read_code_draft import (
    HandlerReadCodeDraft,
)

READ_CODE_DRAFT = HandlerReadCodeDraft()

__all__ = ["READ_CODE_DRAFT"]
