# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure lineage stamping for delegation attempt ladders (OMN-20168)."""

from collections.abc import Mapping, Sequence
from typing import Final
from urllib.parse import urlparse
from uuid import NAMESPACE_URL, UUID, uuid5

from omnimarket.enums.enum_delegation_attempt_kind import EnumDelegationAttemptKind
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)

ATTEMPT_ID_NAMESPACE: UUID = uuid5(NAMESPACE_URL, "omnimarket:delegation-attempt")
#: What an attempt says when its server did not answer whether it is there. The task is
#: sent after that answer only.
NOT_THERE: Final = "failed health probe"
#: The ends of an attempt before its task is sent: no key, and a server that has the
#: named model not in its list.
_NEVER_SENT: Final = frozenset(
    {
        EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING.value,
        EnumDelegationFailureClass.MODEL_ATTRIBUTION_MISMATCH.value,
    }
)


def attempt_id_for(correlation_id: UUID, attempt_index: int) -> UUID:
    """Name one rung deterministically within a delegation."""
    if attempt_index < 0:
        raise ValueError("attempt_index must be nonnegative")
    return uuid5(ATTEMPT_ID_NAMESPACE, f"{correlation_id}:{attempt_index}")


def endpoint_host(endpoint_url: str) -> str | None:
    """The endpoint's lowercase hostname, or None for an unparseable endpoint."""
    try:
        host = urlparse(endpoint_url).hostname
        return host.lower() if host else None
    except (ValueError, TypeError, AttributeError):
        return None


def may_have_got_the_text(attempt: Mapping[str, object]) -> bool:
    """Whether the server of ``attempt`` may have got the task (OMN-26620 AC218). Only an
    end that is known to come before the sending says no."""
    if attempt.get("http_status") is not None:
        return True
    failure, said = attempt.get("failure_class"), attempt.get("error_message")
    if failure == EnumDelegationFailureClass.MODEL_UNAVAILABLE.value:
        return not (isinstance(said, str) and said.endswith(NOT_THERE))
    if failure == EnumDelegationFailureClass.CONTEXT_TOO_LARGE.value:
        # Measured here against the model's size, and not sent.
        return attempt.get("input_tokens_measured") is None
    return failure not in _NEVER_SENT


def _is_config_swap(
    entry: Mapping[str, object], previous: Mapping[str, object]
) -> bool:
    """The same backend and model retried with another configuration."""
    configuration = entry.get("configuration")
    return (
        configuration is not None
        and previous.get("configuration") is not None
        and configuration != previous.get("configuration")
        and entry.get("backend_id") == previous.get("backend_id")
        and entry.get("model_id") == previous.get("model_id")
    )


def stamp_attempt_lineage(
    rungs: Sequence[Mapping[str, object]],
    *,
    correlation_id: UUID,
    size_band: str | None = None,
    configuration: Mapping[str, object] | None = None,
) -> list[dict[str, object]]:
    """Copy the ladder, retaining producer lineage and filling whole-request defaults.

    ``size_band`` and ``configuration`` are the request's own, filled only
    where a rung does not carry one. A rung redelivered with an attempt id
    already in the ladder is the same attempt, and is kept once.
    """
    stamped: list[dict[str, object]] = []
    seen: set[str] = set()
    for rung in rungs:
        index = len(stamped)
        entry = dict(rung)
        entry.setdefault("attempt_id", str(attempt_id_for(correlation_id, index)))
        if isinstance(entry["attempt_id"], UUID):
            entry["attempt_id"] = str(entry["attempt_id"])
        if entry["attempt_id"] is not None and entry["attempt_id"] in seen:
            continue
        if configuration is not None:
            entry.setdefault("configuration", dict(configuration))
        entry.setdefault(
            "attempt_kind",
            EnumDelegationAttemptKind.FIRST_TRY.value
            if index == 0
            else EnumDelegationAttemptKind.CONFIG_SWAP.value
            if _is_config_swap(entry, stamped[-1])
            else EnumDelegationAttemptKind.WHOLE_ESCALATION.value,
        )
        entry.setdefault(
            "parent_attempt_id", None if index == 0 else stamped[-1]["attempt_id"]
        )
        entry.setdefault("split_id", None)
        entry.setdefault("host", None)
        entry.setdefault("size_band", size_band)
        for key in ("parent_attempt_id", "split_id"):
            if isinstance(entry[key], UUID):
                entry[key] = str(entry[key])
        if isinstance(entry["attempt_kind"], EnumDelegationAttemptKind):
            entry["attempt_kind"] = entry["attempt_kind"].value
        if entry["attempt_id"] is not None:
            seen.add(str(entry["attempt_id"]))
        stamped.append(entry)
    return stamped
