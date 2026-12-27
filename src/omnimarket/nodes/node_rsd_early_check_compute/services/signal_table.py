# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tables that map codes to signals and signals to columns (OMN-28584)."""

from __future__ import annotations

from collections.abc import Iterable

from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_early_check import (
    EnumEarlyVerdict,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_local_check import (
    EnumLocalCode,
)
from omnimarket.nodes.node_rsd_early_check_compute.models.model_rsd_observed import (
    EnumColumn,
    EnumSignal,
    EnumTruth,
)

_S = EnumSignal

VERDICT_SIGNALS: dict[EnumEarlyVerdict, EnumSignal] = {
    EnumEarlyVerdict.CONTRADICTION: _S.FLAG_STOP,
    EnumEarlyVerdict.WARNING: _S.FLAG_WARN,
    EnumEarlyVerdict.AGREES: _S.CLEAR,
    EnumEarlyVerdict.PENDING: _S.NOT_JUDGED,
    EnumEarlyVerdict.NOT_APPLICABLE: _S.EXEMPT,
    EnumEarlyVerdict.NOT_JUDGED: _S.NOT_JUDGED,
    EnumEarlyVerdict.NOT_SCORABLE: _S.NOT_SCORABLE,
}

LOCAL_SIGNALS: dict[EnumLocalCode, EnumSignal] = {
    EnumLocalCode.UNREADABLE: _S.NOT_SCORABLE,
    EnumLocalCode.ID_MISMATCH: _S.FLAG_STOP,
    EnumLocalCode.LIVE_SCOPE_UNKNOWN: _S.NOT_JUDGED,
    EnumLocalCode.BAD_LABEL: _S.FLAG_STOP,
    EnumLocalCode.DUPLICATE_SCOPE: _S.FLAG_STOP,
    EnumLocalCode.DISTINCT_SCOPE: _S.CLEAR,
    EnumLocalCode.BAD_BIND_LABEL: _S.FLAG_STOP,
    EnumLocalCode.FORBIDDEN_BIND_KIND: _S.FLAG_STOP,
    EnumLocalCode.BAD_CARRY_LABEL: _S.FLAG_STOP,
    EnumLocalCode.UNBOUND: _S.FLAG_STOP,
    EnumLocalCode.ALL_REFERENCED: _S.CLEAR,
    EnumLocalCode.COVERAGE_UNKNOWN: _S.NOT_JUDGED,
    EnumLocalCode.NO_ITEMS: _S.FLAG_STOP,
    EnumLocalCode.INTEGRATED_FLAG_MISSING: _S.FLAG_STOP,
    EnumLocalCode.INTEGRATION_LINK: _S.CLEAR,
    EnumLocalCode.NO_INTEGRATION_LINK: _S.FLAG_STOP,
    EnumLocalCode.REPLAY_UNAVAILABLE: _S.NOT_JUDGED,
}

# Several signals of one check give the first of these that occurs.
PRECEDENCE: tuple[EnumSignal, ...] = (
    _S.FLAG_STOP,
    _S.FLAG_WARN,
    _S.NOT_SCORABLE,
    _S.NOT_JUDGED,
    _S.CLEAR,
    _S.EXEMPT,
)

# A flag or a clear is placed by the truth; the other signals keep their own column.
TRUTH_COLUMNS: dict[tuple[EnumSignal, EnumTruth], EnumColumn] = {
    (_S.FLAG_STOP, EnumTruth.FAULT): EnumColumn.CAUGHT,
    (_S.FLAG_STOP, EnumTruth.CLEAN): EnumColumn.WOULD_STOP_GOOD,
    (_S.FLAG_WARN, EnumTruth.FAULT): EnumColumn.CAUGHT,
    (_S.FLAG_WARN, EnumTruth.CLEAN): EnumColumn.WARNED_GOOD,
    (_S.CLEAR, EnumTruth.FAULT): EnumColumn.MISSED,
    (_S.CLEAR, EnumTruth.CLEAN): EnumColumn.RIGHTLY_CLEAR,
}
OWN_COLUMNS: dict[EnumSignal, EnumColumn] = {
    _S.EXEMPT: EnumColumn.EXEMPT,
    _S.NOT_JUDGED: EnumColumn.NOT_JUDGED,
    _S.NOT_SCORABLE: EnumColumn.NOT_SCORABLE,
}


def combine(signals: Iterable[EnumSignal]) -> EnumSignal:
    found = set(signals)
    return next(s for s in PRECEDENCE if s in found)


def column_of(signal: EnumSignal, truth: EnumTruth) -> EnumColumn:
    """A missing truth never counts as right."""
    if signal in OWN_COLUMNS:
        return OWN_COLUMNS[signal]
    return TRUTH_COLUMNS.get((signal, truth), EnumColumn.TRUTH_UNKNOWN)
