# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The first verdict of a ticket, kept for a window so duplicate records are covered (OMN-27919).

One ``dod-verify-start`` record is emitted per completed delegation run, so the same ticket is
verified again and again: on 2026-12-18 the consumer held 752 pending records of which 151 named
OMN-17427, 101 OMN-24239 and 90 OMN-21288. Each record re-ran the contract load and every check,
so the consumer committed no faster than one verification per record.

A hosted start command whose ticket and contract were verified to a DECIDED verdict inside the
window is answered with that verdict. The answer keeps the record's own correlation_id and
delegation_correlation_id, so the verdict still joins to the delegation run it judges. A verdict that
is unresolved, or that holds a check that never evaluated for a cause other than its budget, is never
kept: the next record verifies again. A verdict whose undecided checks only ran out of budget is kept,
because the next record would spend the same budget on the same checks (OMN-27905).

The window is declared by the overlay (``DOD_VERIFY_COVERED_WINDOW_S``). There is NO code default: a
runtime that does not declare a usable value verifies every record, as it did before.
"""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from uuid import UUID

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.enums.enum_dod_verify_status import EnumDodVerifyStatus
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_covered_settings import (
    ModelDodVerifyCoveredSettings,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_merge_command import (
    ModelDodVerifyMergeCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceUnverifiableCause,
    ModelDodVerifyState,
)
from omnimarket.nodes.node_dod_verify.services.merge_verdict import matches_merge

COVERED_WINDOW_ENV = "DOD_VERIFY_COVERED_WINDOW_S"

# Bounds the kept verdicts: a ticket not seen for a window is dropped on the next write.
_MAX_KEPT = 512

_Key = tuple[str, str | None, str | None, UUID | None]


def covered_window_s() -> float | None:
    """The declared window, from its typed settings, or None for an absent, malformed or non-positive value."""
    try:
        value = float(ModelDodVerifyCoveredSettings().covered_window_s.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def _now() -> float:
    return time.monotonic()


_LOCK = threading.Lock()
_KEPT: dict[_Key, tuple[float, ModelDodVerifyState]] = {}


def clear() -> None:
    with _LOCK:
        _KEPT.clear()


def is_coverable(command: ModelDodVerifyStartCommand) -> bool:
    """Only a hosted, non-dry, ticket-scoped start command is covered or covers."""
    return (
        command.execution_audience is EnumDodVerifyExecutionAudience.HOSTED
        and not command.dry_run
        and command.goal_id is None
    )


def _key(command: ModelDodVerifyStartCommand) -> _Key:
    # A post-merge check must actually run on that merge. Only redeliveries
    # of the identical event can share a result, never a hosted ticket start.
    merge = (
        command.correlation_id
        if isinstance(command, ModelDodVerifyMergeCommand)
        else None
    )
    return (command.ticket_id, command.contract_path, command.full_contract_path, merge)


def _is_reusable(state: ModelDodVerifyState) -> bool:
    """Whether a repeat inside the window would reach the verdict this state holds.

    A decided verdict is. So is one whose only undecided checks ran out of budget: the checks
    run in a fixed order against the same contract, so the repeat spends the same budget on the
    same checks and stops at the same place (OMN-27905: 536 of the 540 s start budget per record
    of OMN-17427). An unresolved verdict is not kept, because the facts its run read are kept
    for the next dispatch to resume from. Any other unverifiable cause names the host or an input,
    which can change before the next record, so that record verifies again.
    """
    return (
        state.status is not EnumDodVerifyStatus.UNRESOLVED
        and state.unresolved_cause is None
        and all(
            check.unverifiable_cause is None
            or check.unverifiable_cause
            is EnumEvidenceUnverifiableCause.CHECK_BUDGET_EXCEEDED
            for check in state.checks
        )
    )


def covering_verdict(
    command: ModelDodVerifyStartCommand,
) -> tuple[ModelDodVerifyState, UUID] | None:
    """The verdict that covers this record, as its own state, and the correlation id it came from."""
    window = covered_window_s()
    if window is None or not is_coverable(command):
        return None
    with _LOCK:
        kept = _KEPT.get(_key(command))
        if kept is None or _now() - kept[0] > window:
            return None
        first = kept[1]
    if isinstance(command, ModelDodVerifyMergeCommand):
        # Correlation alone cannot attest that a redelivery still names this merge.
        if not matches_merge(command, first):
            return None
        return first, first.correlation_id
    now = datetime.now(tz=UTC)
    covered = first.model_copy(
        update={
            "correlation_id": command.correlation_id,
            "delegation_correlation_id": command.delegation_correlation_id,
            "started_at": now,
            "completed_at": now,
        }
    )
    return covered, first.correlation_id


def keep(
    command: ModelDodVerifyStartCommand,
    state: ModelDodVerifyState,
    *,
    caller_supplied_evidence: bool = False,
) -> None:
    """Keep a reusable verdict of a coverable command for the window; keep nothing else.

    A run whose evidence the caller supplied is never kept.
    """
    window = covered_window_s()
    if (
        caller_supplied_evidence
        or window is None
        or not is_coverable(command)
        or not _is_reusable(state)
        or (
            isinstance(command, ModelDodVerifyMergeCommand)
            and not matches_merge(command, state)
        )
    ):
        return
    now = _now()
    with _LOCK:
        if len(_KEPT) >= _MAX_KEPT:
            for key in [k for k, (at, _) in _KEPT.items() if now - at > window]:
                del _KEPT[key]
            if len(_KEPT) >= _MAX_KEPT:
                _KEPT.pop(next(iter(_KEPT)))
        _KEPT[_key(command)] = (now, state)


__all__: list[str] = [
    "COVERED_WINDOW_ENV",
    "clear",
    "covered_window_s",
    "covering_verdict",
    "is_coverable",
    "keep",
]
