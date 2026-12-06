# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tenant table as the provision route sees it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from omnimarket.models.model_bearer_subject import ModelBearerSubject
from omnimarket.models.model_provisioned_tenant import ModelProvisionedTenant


class ProvisionStoreUnavailableError(Exception):
    """The tenant store could not be reached; carries a class name only."""


@runtime_checkable
class ProtocolProvisionStore(Protocol):
    """get_or_create is atomic per subject: any number of calls yield one tenant row."""

    async def get_or_create(
        self, subject: ModelBearerSubject, slug_candidates: Sequence[str]
    ) -> ModelProvisionedTenant: ...


__all__: list[str] = ["ProtocolProvisionStore", "ProvisionStoreUnavailableError"]
