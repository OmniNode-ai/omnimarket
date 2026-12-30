# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Delegation request default shared by wire and adapter request models.

There is no output ceiling here: each model's own documented maximum output
(model_catalog.yaml) is the only cap, applied where the route is resolved.
"""

DELEGATION_DEFAULT_MAX_TOKENS = 8192

__all__: list[str] = [
    "DELEGATION_DEFAULT_MAX_TOKENS",
]
