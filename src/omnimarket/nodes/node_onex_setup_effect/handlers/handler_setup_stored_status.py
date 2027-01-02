# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The stored status of the models that the onex TUI finds (OMN-26620)."""

from __future__ import annotations

from collections.abc import Sequence

from omnimarket.models.model_catalog_entry import ModelCatalogEntry

__all__ = ["HandlerSetupStoredStatus"]


class HandlerSetupStoredStatus:
    """A found model already set up shows its stored status, not "listed"."""

    def handle(
        self, entry: ModelCatalogEntry, kept: Sequence[ModelCatalogEntry], server: str
    ) -> ModelCatalogEntry:
        """``kept`` is what is set up; ``server`` the address the model was found on."""
        stored = next(
            (
                e
                for e in kept
                if e.provider == entry.provider
                and e.model_id == entry.model_id
                and (e.server_url is None or e.server_url == server)
            ),
            None,
        )
        if stored is None:
            return entry
        return entry.model_copy(
            update={"status": stored.status, "status_reason": stored.status_reason}
        )
