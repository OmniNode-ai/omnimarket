# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily limit of one Claude account in the shared review budget authority (OMN-27099)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest

from omnimarket.models.claude_review_budget.model_claude_review_usage import (
    ModelClaudeReviewUsage,
)
from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetCommand,
    ModelReviewBudgetPolicy,
    ModelReviewBudgetQuote,
    ModelReviewBudgetReduction,
    ModelReviewBudgetState,
)
from omnimarket.nodes.node_claude_review_budget_admission_effect import (
    HandlerClaudeReviewBudgetAdmission,
    SqliteReviewBudgetStore,
)
from omnimarket.nodes.node_claude_review_budget_compute import HandlerClaudeReviewBudget

pytestmark = pytest.mark.unit

MODEL = "example-model"  # 2 USD in and 10 USD out per million tokens.
NOON = datetime(2026, 12, 26, 12, tzinfo=UTC)


def policy(
    daily: str | None = "1", allowance: str = "30", keys: tuple[str, ...] = ("a1", "a2")
) -> ModelReviewBudgetPolicy:
    limit = {
        "allowance_usd": allowance,
        "reserve_usd": "0",
        "daily_limit_usd": daily,
    }
    return ModelReviewBudgetPolicy.model_validate(
        {
            "version": "v1",
            "cycle_anchor_at": datetime(2026, 1, 1, tzinfo=UTC),
            "aggregate_limit_usd": "1000",
            "pacing_reserve_usd": "0",
            "key_limits": dict.fromkeys(keys, limit),
            "personas": {"delegation": {"tier": "delegation", "enforce_pacing": False}},
        }
    )


def reserve(key: str = "a1", out: int = 40_000) -> ModelReviewBudgetCommand:
    """A call whose worst cost is ``out`` output tokens: 40,000 is 0.40 USD."""
    return ModelReviewBudgetCommand(
        operation="reserve",
        call_id=uuid4(),
        api_key_ref=key,
        model_id=MODEL,
        persona_id="delegation",
        policy_version="v1",
        quote=ModelReviewBudgetQuote(model_id=MODEL, blocks=(), max_tokens=out),
    )


class Authority:
    """The authority over one database file, with a clock the test moves."""

    def __init__(self, path: Path, cfg: ModelReviewBudgetPolicy | None = None) -> None:
        self.now = NOON
        self.store = SqliteReviewBudgetStore(path)
        self.handler = HandlerClaudeReviewBudgetAdmission(
            store=self.store,
            policy=cfg or policy(),
            pricing=HandlerClaudeReviewBudget(
                declared_prices={MODEL: (Decimal(2), Decimal(10))}
            ),
            clock=lambda: self.now,
        )

    def start(self, command: ModelReviewBudgetCommand) -> None:
        assert self.handler.handle(command).admitted
        assert self.handler.handle(
            command.model_copy(update={"operation": "started"})
        ).admitted

    def settle(self, command: ModelReviewBudgetCommand, out: int) -> None:
        self.handler.handle(
            command.model_copy(
                update={
                    "operation": "settle",
                    "usage": ModelClaudeReviewUsage(
                        call_id=command.call_id,
                        api_key_ref=command.api_key_ref or "",
                        model_id=MODEL,
                        observed_at=self.now,
                        input_tokens=0,
                        cache_creation_input_tokens=0,
                        cache_read_input_tokens=0,
                        output_tokens=out,
                    ),
                }
            )
        )

    def state(self) -> ModelReviewBudgetState:
        seen: list[ModelReviewBudgetState] = []

        def read(state: ModelReviewBudgetState) -> ModelReviewBudgetReduction:
            seen.append(state)
            raise LookupError

        with pytest.raises(LookupError):
            self.store.transact(read)
        return seen[0]


def test_a_call_past_the_days_limit_is_refused_and_the_other_account_serves(
    tmp_path: Path,
) -> None:
    authority = Authority(tmp_path / "b.db")
    assert authority.handler.handle(reserve()).admitted
    assert authority.handler.handle(reserve()).admitted
    refused = authority.handler.handle(reserve())
    assert (refused.admitted, refused.reason) == (False, "key_day_limit")
    assert refused.key_day_committed_usd == Decimal("0.8")
    assert authority.handler.handle(reserve("a2")).admitted


def test_a_new_day_starts_at_zero_and_carries_nothing_over(tmp_path: Path) -> None:
    authority = Authority(tmp_path / "b.db")
    authority.now += timedelta(days=1)
    first = reserve(out=100_000)
    authority.start(first)
    authority.settle(first, 100_000)
    assert authority.handler.handle(reserve(out=1)).reason == "key_day_limit"
    authority.now += timedelta(days=1)
    assert authority.handler.handle(reserve(out=100_001)).reason == "key_day_limit"
    assert authority.handler.handle(reserve(out=100_000)).admitted


def test_a_call_with_no_known_end_is_charged_at_its_worst_cost_that_day(
    tmp_path: Path,
) -> None:
    authority = Authority(tmp_path / "b.db", policy(allowance="1.1"))
    authority.start(reserve(out=60_000))  # sent, and its worker died
    assert authority.handler.handle(reserve(out=30_000)).admitted  # never sent
    authority.now += timedelta(days=1)
    kept = authority.handler.handle(reserve(out=50_000))
    assert kept.admitted
    assert kept.key_day_committed_usd == Decimal("0.5")
    state = authority.state()
    assert state.day_settled_usd["a1"][date(2026, 12, 26)] == Decimal("0.6")
    # The month still holds the lost call, so the monthly amount is never passed either.
    assert authority.handler.handle(reserve(out=1)).reason == "key_limit"


def test_measured_spend_replaces_the_reservation_and_ended_calls_leave_the_state(
    tmp_path: Path,
) -> None:
    authority = Authority(tmp_path / "b.db")
    for _ in range(20):
        call = reserve()
        authority.start(call)
        authority.settle(call, 2_000)
    state = authority.state()
    assert state.day_settled_usd["a1"] == {date(2026, 12, 26): Decimal("0.4")}
    assert len(state.reservations) <= 1


def test_parallel_callers_cannot_pass_the_days_limit(tmp_path: Path) -> None:
    path = tmp_path / "b.db"
    authorities = [Authority(path) for _ in range(12)]
    barrier = Barrier(len(authorities))

    def go(authority: Authority) -> bool:
        barrier.wait()
        return authority.handler.handle(reserve(out=30_000)).admitted

    with ThreadPoolExecutor(max_workers=len(authorities)) as pool:
        admitted = list(pool.map(go, authorities))
    assert admitted.count(True) == 3
