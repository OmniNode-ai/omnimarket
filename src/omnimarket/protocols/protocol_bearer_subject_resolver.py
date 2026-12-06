# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve the verified bearer subject of a request that may not have a tenant yet."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from omnimarket.models.model_bearer_subject import ModelBearerSubject


@runtime_checkable
class ProtocolBearerSubjectResolver(Protocol):
    """None means the request carries no valid bearer token; an unreadable key set raises."""

    async def resolve(
        self, headers: Mapping[str, str]
    ) -> ModelBearerSubject | None: ...


__all__: list[str] = ["ProtocolBearerSubjectResolver"]
