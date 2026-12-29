# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Says which of the customer's chosen models a task asks next."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Protocol, runtime_checkable

from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)


@runtime_checkable
class ProtocolCustomerModelList(Protocol):
    """Says which of the customer's chosen models a task asks next."""

    def handle(
        self,
        models: tuple[str, ...],
        *,
        asked: str,
        refused_models: Collection[str],
        key_refused: bool,
        is_blocked: Callable[[str], bool],
        retries_used: int,
        max_retries: int,
    ) -> tuple[str, int] | None: ...

    def name_the_models_tried(
        self, reason: str, failures: Mapping[str, EnumDelegationFailureClass]
    ) -> str: ...
