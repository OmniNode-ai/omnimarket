# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one house identity in both of its forms (ADR-0027). OMN-26220."""

from __future__ import annotations

from omnimarket.projection.tenant_isolation import (
    HOUSE_TENANT_SLUG as HOUSE_TENANT_SLUG,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID

_HOUSE_TENANT_FORMS = frozenset({HOUSE_TENANT_SLUG, str(HOUSE_TENANT_UUID)})


def is_house_tenant(tenant_id: str) -> bool:
    """True for the house slug or the house UUID, whichever the caller carries."""
    return tenant_id.strip() in _HOUSE_TENANT_FORMS
