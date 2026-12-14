# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The refusal text the snapshot writer gives a host, shared with the readers of the snapshot.

A reader that tells a host whose account read failed from a host that offers nothing matches the writer's prefix, so
the writer and every reader take it from here and no test spells it again.
"""

from __future__ import annotations

# The refusal of a host whose token pool (account) read failed: its slots are 0 but unknown, not 0 free.
ACCOUNTS_UNREAD_PREFIX = "accounts-unread"

# The refusal of a host when the open claims were not read in the tick budget and no last good claims stand: its slots are 0 but
# unknown, not 0 free. A host's running lanes are unknown, so no free figure is claimed for it.
OPEN_CLAIMS_UNREAD_PREFIX = "open-claims-unread"

# In the record's provenance when the open-claims part of the pass was not read: the marker a later pass tells such a record by.
OPEN_CLAIMS_UNREAD_PROVENANCE = "ledger-open-claims(unread)"

# What every reader of the snapshot counts as an unread pool, never as zero free slots.
UNREAD_REFUSAL_PREFIXES: tuple[str, ...] = (
    ACCOUNTS_UNREAD_PREFIX,
    OPEN_CLAIMS_UNREAD_PREFIX,
)

__all__: list[str] = [
    "ACCOUNTS_UNREAD_PREFIX",
    "OPEN_CLAIMS_UNREAD_PREFIX",
    "OPEN_CLAIMS_UNREAD_PROVENANCE",
    "UNREAD_REFUSAL_PREFIXES",
]
