# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Reasons a declared harness rung cannot be selected."""

from __future__ import annotations

from enum import StrEnum, unique


@unique
class EnumHarnessRungRefusal(StrEnum):
    """Reasons a declared harness rung cannot be selected."""

    NOT_PIN_ROUTABLE = "explicit_pin_only"
    NOT_HOUSE_TENANT = "not_house_tenant"
    NOT_INTERNAL_SURFACE = "not_internal_surface"
    NOT_SIGNED_IN = "not_signed_in"


__all__: list[str] = ["EnumHarnessRungRefusal"]
