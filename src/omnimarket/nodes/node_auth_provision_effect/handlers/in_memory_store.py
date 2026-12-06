# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""An in-memory tenant store with the same atomic get-or-create the database store gives."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from uuid import UUID, uuid4

from omnimarket.models.model_bearer_subject import ModelBearerSubject
from omnimarket.models.model_provisioned_tenant import ModelProvisionedTenant


class InMemoryProvisionStore:
    def __init__(self) -> None:
        self.tenants: dict[UUID, ModelProvisionedTenant] = {}
        self._by_sub: dict[str, UUID] = {}
        self._lock = asyncio.Lock()

    async def get_or_create(
        self, subject: ModelBearerSubject, slug_candidates: Sequence[str]
    ) -> ModelProvisionedTenant:
        async with self._lock:
            existing = self._by_sub.get(subject.sub)
            if existing is not None:
                return self.tenants[existing]
            taken = {t.tenant_slug for t in self.tenants.values()}
            slug = next(s for s in slug_candidates if s not in taken)
            row = ModelProvisionedTenant(
                tenant_id=uuid4(), tenant_slug=slug, provisioning_state="NEEDS_KC_PATCH"
            )
            self.tenants[row.tenant_id] = row
            self._by_sub[subject.sub] = row.tenant_id
            return row
