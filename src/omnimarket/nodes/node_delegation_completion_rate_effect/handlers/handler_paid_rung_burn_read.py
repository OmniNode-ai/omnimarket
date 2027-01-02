# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerPaidRungBurnRead: how fast the hosted-model credit goes (OMN-23756).

Reads the provider's own credits through the injected reader, the paid-rung calls through the injected source, and builds
the reading with ``build_paid_rung_burn_reading``. It writes nothing. Credits that cannot be read are a failed run (the
balance and the spend are the reading); calls that cannot be read leave the reading in place and say per-model is unread.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime

from omnimarket.handlers.routing.paid_rungs import build_paid_rung_burn_reading
from omnimarket.models.delegation.model_paid_rung_burn import (
    ModelPaidRungCallRecord,
    ModelProviderCreditsReading,
)
from omnimarket.models.delegation.model_paid_rungs_overlay import (
    ModelPaidRungsOverlay,
    ModelPaidRungSpendSource,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.models.model_paid_rung_burn_run import (
    ModelPaidRungBurnRunResult,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.protocols import (
    ProtocolPaidRungCallSource,
)

CreditsReader = Callable[[ModelPaidRungSpendSource], ModelProviderCreditsReading]


class HandlerPaidRungBurnRead:
    """EFFECT handler: reads credits and calls through its ports and takes its clock as a parameter."""

    def __init__(
        self,
        *,
        paid: ModelPaidRungsOverlay,
        credits_reader: CreditsReader,
        calls: ProtocolPaidRungCallSource,
        clock: Callable[[], datetime],
    ) -> None:
        self._paid = paid
        self._credits_reader = credits_reader
        self._calls = calls
        self._clock = clock

    def handle(self) -> ModelPaidRungBurnRunResult:
        now = self._clock()
        try:
            credits = self._credits_reader(self._paid.spend_source)
        except Exception as exc:  # any credential, transport or shape failure
            return ModelPaidRungBurnRunResult(
                status="failed",
                read_at=now,
                reading=None,
                per_model_unread_reason=None,
                failure=f"credits-unreadable-{type(exc).__name__}",
            )
        unread: str | None = None
        calls: tuple[ModelPaidRungCallRecord, ...] = ()
        if self._paid.enabled_at is None:
            unread = "switch-off-no-calls-since-switch-on"
        else:
            read = self._calls.read(
                self._paid.enabled_at,
                tuple(rung.slug for rung in self._paid.rungs),
            )
            if read.error is not None:
                unread = read.error
            else:
                calls = read.calls
        reading = build_paid_rung_burn_reading(self._paid, credits, calls, now=now)
        return ModelPaidRungBurnRunResult(
            status="read",
            read_at=now,
            reading=reading,
            per_model_unread_reason=unread,
            failure=None,
        )


def format_burn(result: ModelPaidRungBurnRunResult, as_json: bool) -> str:
    """The burn reading as the command prints it; ``result.reading`` is present."""
    r = result.reading
    assert r is not None
    if as_json:
        return (
            json.dumps(
                {
                    **json.loads(r.model_dump_json()),
                    "per_model": "unread"
                    if result.per_model_unread_reason
                    else json.loads(r.model_dump_json())["per_model"],
                    "per_model_unread_reason": result.per_model_unread_reason,
                },
                indent=2,
            )
            + "\n"
        )

    def _n(value: object) -> str:
        return (
            "n/a"
            if value is None
            else f"{value:.2f}"
            if hasattr(value, "quantize")
            else str(value)
        )

    models = (
        f"unread({result.per_model_unread_reason})"
        if result.per_model_unread_reason
        else ";".join(
            f"{m.model_id}:calls={m.calls},in={m.tokens_in},out={m.tokens_out},booked={m.booked_cost_usd}"
            for m in r.per_model
        )
        or "none"
    )
    return (
        f"BURN read_at={r.read_at.strftime('%Y-%m-%dT%H:%M:%SZ')} enabled={str(r.enabled).lower()} "
        f"balance_usd={_n(r.balance_usd)} spent_since_switch_on_usd={_n(r.spent_since_switch_on_usd)} "
        f"usd_per_hour={_n(r.usd_per_hour)} hours_until_balance_gone={_n(r.hours_until_balance_gone)} "
        f"hours_until_cap_reached={_n(r.hours_until_cap_reached)} cap_usd={_n(r.spend_cap_usd)} per_model={models}\n"
    )


__all__ = ["HandlerPaidRungBurnRead", "format_burn"]
