# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readiness of the saved models available for delegation (OMN-26620 AC86)."""

import re
from collections.abc import Iterable

from omnimarket.models.model_catalog_entry import ModelCatalogEntry


def models_that_can_run(
    entries: Iterable[ModelCatalogEntry],
) -> tuple[ModelCatalogEntry, ...]:
    """Keep the saved Ready and Not tested entries, in their original order."""
    saved = tuple(entries)
    # A named connection owns its own credential. A classic hosted provider
    # shares one key across its models; an untested sibling cannot bypass a 401.
    refused = {
        (entry.provider, entry.connection_id)
        for entry in saved
        if (entry.deployment == "cloud" or entry.connection_id)
        and entry.status == "failed"
        and _KEY_REFUSAL.search(entry.status_reason or "")
    }
    return tuple(
        entry
        for entry in saved
        if entry.status in ("ready", "untested")
        and (entry.provider, entry.connection_id) not in refused
    )


_KEY_REFUSAL = re.compile(
    r"\b401\b|unauthori[sz]ed|invalid[_ ]api[_ ]key|provider_auth_failed|"
    r"credential_refused|key\b.*refus|refus\w*\b.*\bkey\b",
    re.IGNORECASE,
)
