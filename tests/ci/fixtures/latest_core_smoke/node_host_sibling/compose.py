# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Synthetic compose: bare sibling import, resolved only when the host directory is on sys.path."""

import host_sibling_store as store  # sibling module; the host dir is on sys.path

__all__ = ["store"]
