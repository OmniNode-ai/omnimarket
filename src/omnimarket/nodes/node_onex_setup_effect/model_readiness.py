# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readiness of the saved models available for delegation (OMN-26620 AC86)."""

from collections.abc import Iterable

from omnimarket.models.model_catalog_entry import ModelCatalogEntry


def models_that_can_run(
    entries: Iterable[ModelCatalogEntry],
) -> tuple[ModelCatalogEntry, ...]:
    """Keep the saved Ready and Not tested entries, in their original order."""
    return tuple(entry for entry in entries if entry.status in ("ready", "untested"))
