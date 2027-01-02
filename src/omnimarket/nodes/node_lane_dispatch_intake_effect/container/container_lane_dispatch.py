# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which implementation hands the dispatcher its contract section."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)

CONTRACT_SECTION: Final = load_packaged_contract_section

__all__ = ["CONTRACT_SECTION"]
