# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure evidence precedence and terminal outcome consistency (OMN-19559)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid5

from omnibase_core.enums.enum_delegation_content_verdict import (
    EnumDelegationContentVerdict,
)
from omnibase_core.enums.enum_delegation_operational_outcome import (
    EnumDelegationOperationalOutcome,
)
from omnibase_core.enums.enum_delegation_terminal_failure_cause import (
    EnumDelegationTerminalFailureCause,
)
from omnibase_core.enums.enum_delegation_traffic_class import EnumDelegationTrafficClass

from omnimarket.projection.envelope import DATA_SOURCE_EXPERIMENT, DATA_SOURCE_REAL

HANDLER_LOCAL_FAILURE_CAUSES: frozenset[str] = frozenset(
    {
        EnumDelegationTerminalFailureCause.TIMEOUT.value,
        EnumDelegationTerminalFailureCause.NO_TERMINAL.value,
        EnumDelegationTerminalFailureCause.RUNTIME_SHUTDOWN.value,
    }
)

_OUTCOME_COLUMNS = (
    "terminal_ok",
    "terminal_failure_cause",
    "quality_gate_passed",
    "model_name",
    "delegated_to",
    "operational_outcome",
    "content_verdict",
    "attempt_history",
    "escalation_count",
    "quality_gates_checked",
    "quality_gates_failed",
    "quality_gates_checked_jsonb",
    "quality_gates_failed_jsonb",
    "quality_gate_detail",
    "response_text",
)

# The columns a terminal owns as one unit: who answered, what it scored, when it
# ended and what it concluded. A stored failure keeps all of them together when a
# later event is not allowed to replace it, so the row never states a failure
# next to another event's model, score or time.
_TERMINAL_OWNED_COLUMNS = (
    *_OUTCOME_COLUMNS,
    "actual_score",
    "timestamp",
    "routed_model",
    "answering_backend",
    "backend_id",
    "host",
    "requested_model",
    "queue_wait_ms",
    "execution_ms",
    "turn_count",
)


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _flag(value: object) -> bool | None:
    """Read a stored boolean the way each adapter returns it.

    Postgres and the in-memory adapter return a bool; SQLite returns 1 or 0.
    Anything else is unknown, never coerced into a verdict.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return value == 1
    if isinstance(value, str) and value.strip().lower() in {"t", "true", "f", "false"}:
        return value.strip().lower() in {"t", "true"}
    return None


def _attempt_history(value: object) -> list[object]:
    """Normalize an adapter's JSON text or list without inventing evidence."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    return value if isinstance(value, list) else []


#: OMN-26623 AC9: an attempt derived from a canonical terminal's escalation_history
#: has the id uuid5(this, "<correlation_id>:<index>"), so its list is recognisable.
DERIVED_ATTEMPT_NAMESPACE = UUID("5b0c1f0e-6a2d-4c55-9d4e-26623a0c0a09")


def derived_attempt_id(correlation_id: object, index: int) -> UUID:
    """The id of rung ``index`` of a run's derived attempt history (OMN-26623 AC9)."""
    return uuid5(DERIVED_ATTEMPT_NAMESPACE, f"{correlation_id}:{index}")


def is_derived_attempt_history(history: object, correlation_id: object) -> bool:
    """True for a list derived from a canonical terminal's rungs (OMN-26623 AC9)."""
    attempts = _attempt_history(history)
    first = attempts[0] if attempts else None
    return (
        correlation_id is not None
        and isinstance(first, Mapping)
        and first.get("attempt_id") == str(derived_attempt_id(correlation_id, 0))
    )


def _provider_attempts(row: Mapping[str, object]) -> list[object]:
    """The attempts a delegate-skill terminal reported for this row.

    A list derived from the canonical terminal's rungs counts the run for weekly
    quality (OMN-26623 AC9) but is not provider evidence: a canonical completion
    still loses to a handler timeout, as OMN-19559 decided.
    """
    history = row.get("attempt_history")
    if is_derived_attempt_history(history, row.get("correlation_id")):
        return []
    return _attempt_history(history)


# OMN-19448: what a failed run that was never routed reads for its model; the
# reason follows in parentheses. It names no model, so it is never evidence.
NOT_ROUTED = "not routed"

# OMN-23381: what a failed run that was routed, but whose every try ended before a model
# answered, reads for its host; the cause follows in parentheses.
NOT_REACHED = "no model reached"


def names_no_model(value: object) -> bool:
    """True for a model column that is blank or reads ``not routed`` (OMN-19448)."""
    return _is_blank(value) or str(value).strip().startswith(NOT_ROUTED)


def is_unevidenced_handler_failure(row: Mapping[str, object]) -> bool:
    """Recognize a handler's budget/cancellation failure with no provider evidence."""
    cause = row.get("terminal_failure_cause")
    return (
        isinstance(cause, str)
        and cause in HANDLER_LOCAL_FAILURE_CAUSES
        and not _provider_attempts(row)
        and names_no_model(row.get("model_name"))
    )


def is_evidenced_success(row: Mapping[str, object]) -> bool:
    """Require a successful terminal, a model, and an accepted attempt."""
    return (
        _flag(row.get("terminal_ok")) is True
        and not names_no_model(row.get("model_name"))
        and any(
            isinstance(attempt, Mapping)
            and _flag(attempt.get("quality_gate_passed")) is True
            and _is_blank(attempt.get("failure_class"))
            for attempt in _provider_attempts(row)
        )
    )


def is_failure_terminal(row: Mapping[str, object]) -> bool:
    """A row or event that states a typed failure cause and does not claim success."""
    return (
        not _is_blank(row.get("terminal_failure_cause"))
        and _flag(row.get("terminal_ok")) is not True
    )


def _event_instant(value: object) -> datetime | None:
    """Read an event time as an aware instant, or None when it cannot be read.

    Adapters hand back a datetime or an ISO string. A naive value is taken as
    UTC, the only zone the projection writes.
    """
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _is_out_of_order(existing: Mapping[str, object], row: Mapping[str, object]) -> bool:
    """True when the incoming event is strictly older than the stored one.

    An unreadable or missing time on either side is never out of order, so the
    arrival order decides exactly as it did before times were consulted.
    """
    incoming = _event_instant(row.get("timestamp"))
    stored = _event_instant(existing.get("timestamp"))
    return incoming is not None and stored is not None and incoming < stored


def stored_terminal_owns_outcome(
    existing: Mapping[str, object], row: Mapping[str, object]
) -> bool:
    """Decide by each event's own terminal meaning, never by arrival order alone.

    A stored typed failure is a terminal. It is replaced as a whole by exactly
    two things: an accepted provider attempt over a handler-local failure
    (``supersedes_handler_failure``, either order), and a later failure terminal
    whose own time is not older than the stored one. Everything else is a
    non-terminal or out-of-order event for this row and replaces none of it: a
    late completion that proves no accepted attempt, an evidenced success after a
    provider-evidenced failure, a failure terminal that happened before the one
    stored.
    """
    if not is_failure_terminal(existing) or supersedes_handler_failure(existing, row):
        return False
    return not is_failure_terminal(row) or _is_out_of_order(existing, row)


def keep_stored_terminal(
    existing: Mapping[str, object], row: dict[str, object]
) -> None:
    """Drop every terminal-owned column from an event that may not replace them.

    The upsert leaves a column the row does not name untouched, so the stored
    terminal stays whole. A terminal that never stated an outcome or verdict
    (the delegate-skill failure names a cause only) gets the ones its cause maps
    to, so the row reads one failure rather than a cause beside a blank outcome.
    Metering and attribution columns are not terminal state and are merged by the
    writer's own rules.
    """
    for column in _TERMINAL_OWNED_COLUMNS:
        row.pop(column, None)
    outcome, verdict = outcome_for_failure_cause(
        str(existing.get("terminal_failure_cause"))
    )
    if _is_blank(existing.get("operational_outcome")):
        row["operational_outcome"] = outcome
    if _is_blank(existing.get("content_verdict")):
        row["content_verdict"] = verdict


def keep_stored_experiment(
    existing: Mapping[str, object], row: dict[str, object]
) -> None:
    """Keep a run stored as ``experiment`` when a later terminal states no provenance (OMN-24874).

    A later terminal for the same correlation that carries no provenance folds to the
    envelope default ``real``; that rewrite made a synthetic run read organic and count in
    the tenant totals. Any other incoming value, a fixture seed included, wins.
    """
    if (
        existing.get("data_source") == DATA_SOURCE_EXPERIMENT
        and row.get("data_source") == DATA_SOURCE_REAL
    ):
        row["data_source"] = DATA_SOURCE_EXPERIMENT


def keep_undetermined_verdict(
    existing: Mapping[str, object], row: dict[str, object]
) -> None:
    """Keep an accepted answer nobody tested from reading as passed (OMN-28293).

    Run it last: it overrides the usable verdict and the score the other merge
    rules state or restore. A failure terminal keeps its own verdict, and the
    construction-failure pair is not this one.
    """
    marked = any(
        source.get("content_verdict") == EnumDelegationContentVerdict.UNDETERMINED.value
        and source.get("operational_outcome")
        != EnumDelegationOperationalOutcome.TERMINAL_CONSTRUCTION_FAILED.value
        for source in (existing, row)
    )
    if not marked or _flag(row.get("terminal_ok")) is False:
        return
    row["content_verdict"] = EnumDelegationContentVerdict.UNDETERMINED.value
    row["quality_gate_passed"] = None
    row["actual_score"] = None


def fold_terminal_ownership(
    existing: Mapping[str, object], row: dict[str, object]
) -> bool:
    """Make exactly one terminal own the outcome columns of ``row`` (OMN-17427).

    Returns whether the stored score may still fill a blank incoming one.

    * The stored failure owns the row: every terminal-owned column is dropped.
    * A failure terminal over a non-failure row owns the score too. A failed run's
      score is its own, so a stored completion's score never fills it and a
      failure that states none writes none rather than leaving the stored one.
    * A failure that replaces another failure states the outcome its own cause
      maps to, so the older cause's outcome does not outlive it.
    """
    keep_stored_experiment(existing, row)
    if stored_terminal_owns_outcome(existing, row):
        keep_stored_terminal(existing, row)
        return True
    if not is_failure_terminal(row):
        return True
    if not is_failure_terminal(existing):
        row.setdefault("actual_score", None)
        return False
    if _is_blank(row.get("operational_outcome")):
        row["operational_outcome"], failure_verdict = outcome_for_failure_cause(
            str(row.get("terminal_failure_cause"))
        )
        if _is_blank(row.get("content_verdict")):
            row["content_verdict"] = failure_verdict
    return True


def outcome_for_failure_cause(cause: str) -> tuple[str, str]:
    """Map a terminal failure onto the core outcome and content vocabulary."""
    outcomes = {
        EnumDelegationTerminalFailureCause.TIMEOUT.value: (
            EnumDelegationOperationalOutcome.TIMEOUT,
            EnumDelegationContentVerdict.NOT_APPLICABLE,
        ),
        EnumDelegationTerminalFailureCause.NO_TERMINAL.value: (
            EnumDelegationOperationalOutcome.TIMEOUT,
            EnumDelegationContentVerdict.NOT_APPLICABLE,
        ),
        EnumDelegationTerminalFailureCause.RUNTIME_SHUTDOWN.value: (
            EnumDelegationOperationalOutcome.CANCELLED,
            EnumDelegationContentVerdict.NOT_APPLICABLE,
        ),
        EnumDelegationTerminalFailureCause.PROVIDER_QUOTA_EXHAUSTED.value: (
            EnumDelegationOperationalOutcome.PROVIDER_QUOTA,
            EnumDelegationContentVerdict.NOT_APPLICABLE,
        ),
        EnumDelegationTerminalFailureCause.QUALITY_GATE_REFUSED.value: (
            EnumDelegationOperationalOutcome.QUALITY_REJECTED,
            EnumDelegationContentVerdict.UNUSABLE,
        ),
    }
    outcome, verdict = outcomes.get(
        cause,
        (
            EnumDelegationOperationalOutcome.INFERENCE_FAILED,
            EnumDelegationContentVerdict.NOT_APPLICABLE,
        ),
    )
    return outcome.value, verdict.value


def _state_unstated_outcome(
    existing: Mapping[str, object], row: dict[str, object]
) -> None:
    """OMN-19448: give an unstated terminal pair the meaning its evidence decides.

    Harness and in-process delegate-skill terminals and a first-written failure
    get their own pair. Completed/usable is the canonical producer's pair for a
    gate-passed answer. A stated pair is never replaced.
    """
    if not all(
        _is_blank(row.get(column)) and _is_blank(existing.get(column))
        for column in ("operational_outcome", "content_verdict")
    ):
        return
    merged = {**existing, **row}
    cause = merged.get("terminal_failure_cause")
    if _flag(merged.get("terminal_ok")) is False and not _is_blank(cause):
        row["operational_outcome"], row["content_verdict"] = outcome_for_failure_cause(
            str(cause)
        )
    elif _flag(merged.get("terminal_ok")) is True and is_evidenced_success(merged):
        row["operational_outcome"] = EnumDelegationOperationalOutcome.COMPLETED.value
        row["content_verdict"] = EnumDelegationContentVerdict.USABLE.value


def apply_terminal_precedence(
    existing: Mapping[str, object], row: dict[str, object]
) -> None:
    """Keep evidenced success and reconcile a failed row's effective outcome."""
    if is_evidenced_success(existing) and is_unevidenced_handler_failure(row):
        for column in _OUTCOME_COLUMNS:
            row.pop(column, None)
        return

    terminal_ok = _flag(row.get("terminal_ok", existing.get("terminal_ok")))
    cause = row.get("terminal_failure_cause", existing.get("terminal_failure_cause"))
    outcome = row.get("operational_outcome", existing.get("operational_outcome"))
    verdict = row.get("content_verdict", existing.get("content_verdict"))
    reaper_failure = cause == EnumDelegationTerminalFailureCause.NO_TERMINAL.value
    if (
        terminal_ok is False
        and not _is_blank(cause)
        and (outcome == "completed" or (reaper_failure and _is_blank(outcome)))
    ):
        failure_outcome, failure_verdict = outcome_for_failure_cause(str(cause))
        row["operational_outcome"] = failure_outcome
        if verdict in ("usable", "correct") or (reaper_failure and _is_blank(verdict)):
            row["content_verdict"] = failure_verdict
    _state_unstated_outcome(existing, row)


# OMN-19448: the only column a rung's quality verdict may still add to its run's
# row. The verdict is one rung's result and the terminal carries every rung on
# its ladder, so the run's verdict, detail and score are the terminal's.
_RUNG_VERDICT_FILL_COLUMNS = ("score_source",)


def rung_verdict_fill(
    existing: Mapping[str, object] | None, verdict: Mapping[str, object]
) -> dict[str, object]:
    """The columns a rung's ``quality-gate-result`` may write on its run's row.

    OMN-19448. The delegation workflow publishes one verdict per rung, before
    the run's terminal. Run 0c94d119 on the dev lane passed on its second rung,
    but its first rung's refusal arrived first and created the row with no task
    type, model, tokens or tier and ``quality_gate_passed`` false, so the
    dashboard showed a failed run with an unknown model until the terminal
    landed. A verdict therefore never creates the row, and on a stored row it
    never states the run's verdict, detail or score: it only fills a blank
    ``score_source``. An empty result means the verdict writes nothing.
    """
    if not existing:
        return {}
    return {
        column: verdict[column]
        for column in _RUNG_VERDICT_FILL_COLUMNS
        if not _is_blank(verdict.get(column)) and _is_blank(existing.get(column))
    }


def supersedes_handler_failure(
    existing: Mapping[str, object], row: Mapping[str, object]
) -> bool:
    """An accepted provider attempt supersedes an unevidenced handler failure."""
    return is_unevidenced_handler_failure(existing) and is_evidenced_success(row)


def canonical_terminal_data_source(payload: Mapping[str, object]) -> str | None:
    """The experiment label a canonical terminal's own typed provenance owes its row, else None (OMN-23175)."""
    provenance = payload.get("provenance")
    if (
        isinstance(provenance, Mapping)
        and provenance.get("traffic_class") == EnumDelegationTrafficClass.SYNTHETIC
    ):
        return DATA_SOURCE_EXPERIMENT
    return None


__all__ = [
    "HANDLER_LOCAL_FAILURE_CAUSES",
    "NOT_ROUTED",
    "apply_terminal_precedence",
    "canonical_terminal_data_source",
    "fold_terminal_ownership",
    "is_evidenced_success",
    "is_failure_terminal",
    "is_unevidenced_handler_failure",
    "keep_stored_terminal",
    "names_no_model",
    "outcome_for_failure_cause",
    "rung_verdict_fill",
    "stored_terminal_owns_outcome",
    "supersedes_handler_failure",
]
