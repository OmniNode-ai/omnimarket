# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The charge a provider stated for one call, read from its own usage accounting.

Shared by the local call handler and the cloud inference effect (OMN-23756, OMN-27474), so
both read ``usage.cost`` the same way. A missing, non-numeric or negative figure is no
charge (``None``), never zero.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any


def provider_reported_cost(response_json: dict[str, Any]) -> Decimal | None:
    """The cost the provider reported in its own usage accounting, or ``None``.

    OpenRouter states each call's charge as ``usage.cost`` (USD).
    """
    usage = response_json.get("usage") or {}
    raw = usage.get("cost") if isinstance(usage, dict) else None
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return None
    return value if value.is_finite() and value >= 0 else None
