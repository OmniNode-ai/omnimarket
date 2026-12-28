# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The owner door of the integration batch (OMN-27837).

A reading in an unintegrated state names who moves it on. The owner is a role of the closed set or a lane with an
open CLAIM; any other text (an ended lane, an English word) is refused. Only the new batch is read: the rows a
publish retains from the previous snapshot are never judged, and the door never rewrites an owner.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.models.integration_reading import (
    UNINTEGRATED_STATES,
    ModelIntegrationReadingBatch,
)

CLOSED_ROLES = frozenset(
    {"operator", "cloud", "orchestrator-31d9-swarm", "landing-controller", "none"}
)
CLAIM_READER = "pr-duplicate-guard-claims"
CLAIM_WINDOW_HOURS = 48
_OPEN_CLAIM = re.compile(r"^OPEN-CLAIM lane=(?P<lane>\S+)")


def _candidates(batch: ModelIntegrationReadingBatch) -> list[tuple[str, str]]:
    """``(key, owner)`` of each unintegrated reading whose owner is not a role; a blank owner is not one."""
    return [
        (reading.key, reading.owner)
        for reading in batch.readings
        if reading.state in UNINTEGRATED_STATES and reading.owner not in CLOSED_ROLES
    ]


def owner_refusals(
    batch: ModelIntegrationReadingBatch, open_claim_lanes: Iterable[str]
) -> tuple[str, ...]:
    """One line per unintegrated reading whose owner is not a role and not a lane with an open CLAIM."""
    live = frozenset(open_claim_lanes)
    return tuple(
        f"OWNER-NOT-LIVE: {key} names {owner if owner.strip() else 'no owner'}; "
        "fix: name a role or a lane with an open CLAIM"
        for key, owner in _candidates(batch)
        if owner not in live
    )


def lanes_of(lines: Iterable[str]) -> frozenset[str]:
    """The lanes of the open-claims answer's ``OPEN-CLAIM lane=<lane> ...`` lines."""
    return frozenset(
        match["lane"] for line in lines if (match := _OPEN_CLAIM.match(line))
    )


def load_open_claim_lanes(environ: Mapping[str, str]) -> frozenset[str]:
    """The lanes with an open CLAIM in the last 48 hours, from the ledger's open-claims point read."""
    reader = SubprocessLedgerRowsReader(environ)
    return lanes_of(
        reader.open_claims(reader=CLAIM_READER, window_hours=CLAIM_WINDOW_HOURS)
    )


def check_owners(
    batch: ModelIntegrationReadingBatch,
    load_lanes: Callable[[], frozenset[str]],
) -> tuple[str, ...]:
    """The refusals of the batch; the ledger is read only when some owner could be a lane."""
    named = any(owner.strip() for _, owner in _candidates(batch))
    return owner_refusals(batch, load_lanes() if named else ())


__all__ = [
    "CLOSED_ROLES",
    "check_owners",
    "lanes_of",
    "load_open_claim_lanes",
    "owner_refusals",
]
