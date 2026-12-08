# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The review a gateway dry run plans (moved out of the secret command)."""

from __future__ import annotations

#: OMN-21014: the review a dry run plans. It carries no sampling fields: the
#: plan shows the gateway's own temperature and default max_tokens.
DRY_RUN_PAYLOAD: dict[str, object] = {
    "messages": [
        {"role": "system", "content": "You are a hostile code reviewer."},
        {"role": "user", "content": "Dry run: no diff is sent."},
    ],
}


__all__ = ["DRY_RUN_PAYLOAD"]
