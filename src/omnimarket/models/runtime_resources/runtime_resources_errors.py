# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The refusal of a runtime resources render (OMN-28109)."""


class RuntimeResourcesRefusedError(ValueError):
    """The manifest, the contract default or the store override cannot be rendered; nothing is written."""


__all__ = ["RuntimeResourcesRefusedError"]
