# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The places the builder of OMN-28694 wires into the checks: nothing else here states a behaviour.

``decide`` asks the node's handler. ``apply_setting`` hands the serve the value of ``lane_open_claims``
(``off``, ``refuse``, or ``None`` for an absent setting).
"""

from __future__ import annotations

import importlib
from collections.abc import Mapping, Sequence
from typing import Any

_NODE = "omnimarket.nodes.node_lane_open_claim_compute.handlers.handler_lane_open_claim_compute"
_MODELS = "omnimarket.models.model_lane_open_claim"
_HANDLER = "omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect"


def decide(
    rows: Sequence[Mapping[str, Any]], asked_run: str, history_read: bool
) -> tuple[str, tuple[str, ...]]:
    """The verdict and the outstanding runs the node's handler gives for these rows."""
    try:
        handler = importlib.import_module(_NODE).HandlerLaneOpenClaimCompute()
        models = importlib.import_module(_MODELS)
    except ModuleNotFoundError as exc:
        raise AssertionError(
            f"the decision node is not on this tree ({exc.name})"
        ) from exc
    facts = models.ModelLaneAdmissionFacts(
        rows=tuple(models.ModelLaneRow(**row) for row in rows),
        asked_run=asked_run,
        history_read=history_read,
    )
    answer = handler.handle(models.ModelLaneOpenClaimComputeRequest(facts=facts)).admit
    return str(answer.verdict), tuple(answer.outstanding_runs)


def apply_setting(serve: Any, lane_open_claims: str | None) -> None:
    """Give the serve the setting's value, as the serve's follower does from the stored record."""
    # A serve with no such setting reads none, so the checks show what it does with a second CLAIM.
    bind = getattr(serve, "bind_lane_open_claim", None)
    if bind is not None:
        local = importlib.import_module(_HANDLER)
        bind(local._lane_open_claim_container(), lambda: lane_open_claims)


def apply_unreadable_setting(serve: Any) -> None:
    """Give the serve a setting that cannot be read."""
    errors = importlib.import_module("omnimarket.handlers.overlay_store.overlay_errors")

    def unreadable() -> str | None:
        raise errors.NodeOverlayError("work_ledger_serve_mode: unreadable")

    local = importlib.import_module(_HANDLER)
    serve.bind_lane_open_claim(local._lane_open_claim_container(), unreadable)


def count_setting_reads(serve: Any, lane_open_claims: str | None) -> list[None]:
    """As ``apply_setting``; the returned list grows by one at each read of the setting."""
    reads: list[None] = []

    def counted() -> str | None:
        reads.append(None)
        return lane_open_claims

    local = importlib.import_module(_HANDLER)
    serve.bind_lane_open_claim(local._lane_open_claim_container(), counted)
    return reads


def replace_history_reads(monkeypatch: Any, store: Any, read: Any) -> None:
    """Intercept the shared store read with ``read(lane, original)``."""
    history = store.lane_history
    monkeypatch.setattr(
        store, "lane_history", lambda lanes: read(lanes[0], lambda: history(lanes))
    )
