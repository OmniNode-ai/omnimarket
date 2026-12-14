# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Synthetic compose: bare import of a module with no sibling file."""

import no_such_sibling_anywhere as store

__all__ = ["store"]
