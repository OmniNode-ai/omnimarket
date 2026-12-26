# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask whether a process holds the sign-in a harness backend needs, without launching it (OMN-28300)."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.enums.enum_harness_login_reason import EnumHarnessLoginReason
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    ModelDelegationBackendConfig,
)


@runtime_checkable
class ProtocolHarnessSignIn(Protocol):
    """The reasons a backend's sign-in is absent; empty when it is held or cannot be told."""

    async def missing_sign_in(
        self, backend: ModelDelegationBackendConfig
    ) -> tuple[EnumHarnessLoginReason, ...]: ...


__all__: list[str] = ["ProtocolHarnessSignIn"]
