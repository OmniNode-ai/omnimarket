# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26220: the house identity is recognised in both forms, and only those."""

from __future__ import annotations

import pytest

from omnimarket.models.model_house_tenant import is_house_tenant


@pytest.mark.unit
@pytest.mark.parametrize(
    "value", ["omninode", " omninode ", "820272f9-4aaf-5add-a2df-0af942852ab2"]
)
def test_house_forms_are_house(value: str) -> None:
    assert is_house_tenant(value) is True


@pytest.mark.unit
@pytest.mark.parametrize("value", ["beta-business-proof", "", "OMNINODE"])
def test_other_tenants_are_not_house(value: str) -> None:
    assert is_house_tenant(value) is False
