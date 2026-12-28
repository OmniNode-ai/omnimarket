# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No call on the operator's Claude keys leaves before the shared counter admits it (OMN-27099).

The calls run through the one model caller, ``HandlerLlmDelegationCall``, with a provider
that answers from a script and the real budget authority on a database file.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Lock
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.container.container_claude_credit import (
    Admission,
    pricing_of,
    shared_admission,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    NodeOverlayNotFoundError,
)
from omnimarket.models.claude_review_budget.model_review_budget_admission import (
    ModelReviewBudgetCommand,
    ModelReviewBudgetDecision,
    ModelReviewBudgetReduction,
    ModelReviewBudgetState,
)
from omnimarket.models.overlay_documents.model_claude_api_credits_overlay import (
    ModelClaudeApiCreditsOverlay,
)
from omnimarket.nodes.node_claude_review_budget_admission_effect import (
    HandlerClaudeReviewBudgetAdmission,
    SqliteReviewBudgetStore,
)
from omnimarket.nodes.node_claude_review_budget_admission_effect.handlers.store_review_budget_postgres import (
    PostgresReviewBudgetStore,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.claude_credit_guard import (
    ClaudeCreditGuard,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.credential_failover import (
    slot_receipt_fields,
)

pytestmark = pytest.mark.unit

MODEL = "example-model"
PRICE = {"input_usd_per_million": "2", "output_usd_per_million": "10"}
URL = "https://api.anthropic.com/v1/messages"
A1, A2, B1 = (f"llm.anthropic.api_key_{n}" for n in (1, 2, 3))
CUSTOMER = "cred_11111111-1111-4111-8111-111111111111_anthropic_" + "a" * 32
HOUSE_CATALOGUED = "cred_820272f9-4aaf-5add-a2df-0af942852ab2_anthropic_" + "b" * 32
LOCAL_INSTALL = "cred_localinstall_anthropic_" + "c" * 32


def document(daily: str = "1", **over: Any) -> dict[str, Any]:
    account = {
        "monthly_usd": str(Decimal(daily) * 30),
        "reserve_usd": "0",
        "cycle_anchor_at": "2026-01-01T00:00:00Z",
    }
    return {
        "month_days": 30,
        "counter": {"connect_timeout_seconds": 1, "lock_timeout_ms": 1000},
        "accounts": {
            "one": {**account, "keys": [{"key_ref": A1}, {"key_ref": A2}]},
            "two": {**account, "keys": [{"key_ref": B1}]},
        },
        "prices": {MODEL: PRICE},
        **over,
    }


class Bench:
    """The handler, its scripted provider and the authority over one database file."""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, path: Path, credits: Any = None
    ) -> None:
        self.sent: list[str] = []
        self.status = 200
        self.usage: dict[str, int] = {"input_tokens": 1000, "output_tokens": 1000}
        self.path = path
        self._lock = Lock()
        self.credits = credits or document()
        monkeypatch.setattr(transport, "post_chat_completion", self._post)
        monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
        monkeypatch.setattr(
            effect,
            "resolve_api_key_with_source_loop_safe",
            lambda ref, **_: (
                SecretStr(f"value-of-{ref}"),
                EnumSecretSource.LOCAL_STORE,
            ),
        )

    def _post(
        self, *, endpoint_url: str, extra_headers: dict[str, str], **_: Any
    ) -> transport.ModelTransportResponse:
        with self._lock:
            self.sent.append(extra_headers["x-api-key"].removeprefix("value-of-"))
        if self.status != 200:
            raise httpx.HTTPStatusError(
                str(self.status),
                request=httpx.Request("POST", endpoint_url),
                response=httpx.Response(self.status, text=json.dumps({"error": {}})),
            )
        return transport.ModelTransportResponse(
            status_code=200,
            json_body={
                "model": MODEL,
                "content": [{"type": "text", "text": "answered"}],
                "stop_reason": "end_turn",
                "usage": self.usage,
            },
            latency_ms=9,
        )

    def read(self) -> ModelClaudeApiCreditsOverlay:
        if isinstance(self.credits, Exception):
            raise self.credits
        return ModelClaudeApiCreditsOverlay.model_validate(self.credits)

    def admission(self, credits: ModelClaudeApiCreditsOverlay) -> Admission:
        return HandlerClaudeReviewBudgetAdmission(
            store=SqliteReviewBudgetStore(self.path),
            policy=credits.policy(),
            pricing=pricing_of(credits),
        ).handle

    def call(self, *refs: str, admission: Any = None, **over: Any) -> Any:
        fields: dict[str, Any] = {
            "request_id": "r1",
            "correlation_id": "c1",
            "causation_id": "c1",
            "model_id": MODEL,
            "endpoint_ref": URL,
            "prompt": "an invented question",
            "prompt_hash": "h",
            "task_type": "reasoning",
            "timeout_seconds": 30.0,
            "max_tokens": 40_000,  # 0.40 USD at most, and a little for the prompt
            "model_tier": "claude",
            "provider": "example-backend",
            "temperature": 1.0,
            "inference_protocol": "anthropic_messages",
            **({"credential_refs": refs} if len(refs) > 1 else {"secret_ref": refs[0]}),
            **over,
        }
        guard = ClaudeCreditGuard(
            credits=self.read, admission=admission or self.admission
        )
        return effect.HandlerLlmDelegationCall(credit_guard=guard)(
            ModelLlmDelegationCallRequest(**fields)
        )

    def state(self) -> ModelReviewBudgetState:
        seen: list[ModelReviewBudgetState] = []

        def read(state: ModelReviewBudgetState) -> ModelReviewBudgetReduction:
            seen.append(state)
            raise LookupError

        with pytest.raises(LookupError):
            SqliteReviewBudgetStore(self.path).transact(read)
        return seen[0]

    def held(self) -> list[tuple[str, str]]:
        return [(r.api_key_ref, r.status) for r in self.state().reservations.values()]


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path / "budget.db")


def test_a_full_account_hands_the_call_to_the_next_account(bench: Bench) -> None:
    # Each answer costs 0.602 of the account's 1 USD day, so a second one does not fit.
    bench.usage = {"input_tokens": 1000, "output_tokens": 60_000}
    order = (A1, A2, B1)
    first, second, third = (bench.call(*order, max_tokens=70_000) for _ in range(3))
    assert first.success
    assert second.success
    assert bench.sent == [
        A1,
        B1,
    ]  # A2 is the same account as A1: its credit is spent too
    assert not third.success
    assert third.failure_class is EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED
    assert "claude_credit_limit: account two has 0.60 USD" in third.error_message


def test_an_ordered_request_runs_on_the_settings_accounts(bench: Bench) -> None:
    """A backend row that names slots of before the setting spends the declared accounts."""
    refs = ("llm.anthropic.old_1", "llm.anthropic.old_2")
    result = bench.call(*refs)
    assert result.success
    assert slot_receipt_fields(refs, result)["credential_slot_ref"] == A1
    assert bench.sent == [A1]
    assert bench.held() == [("one", "settled")]


def test_the_counter_holds_the_measured_cost(bench: Bench) -> None:
    bench.usage = {
        "input_tokens": 1000,
        "cache_creation_input_tokens": 2000,
        "cache_read_input_tokens": 10_000,
        "output_tokens": 1000,
    }
    assert bench.call(A1).success
    state = bench.state()
    # 1000 x 2 + 2000 x 2.5 + 10000 x 0.2 + 1000 x 10, per million
    assert state.settled_usd["one"] == Decimal("0.019")
    assert list(state.day_settled_usd["one"].values()) == [Decimal("0.019")]


def test_parallel_callers_never_pass_the_limit_together(bench: Bench) -> None:
    callers = 10
    bench.usage = {"input_tokens": 10, "output_tokens": 40_000}
    barrier = Barrier(callers)

    def go(_: int) -> bool:
        barrier.wait()
        return bool(bench.call(A1, B1).success)

    with ThreadPoolExecutor(max_workers=callers) as pool:
        answered = list(pool.map(go, range(callers)))
    assert answered.count(True) == len(bench.sent) == 4  # two in each account
    settled = bench.state().settled_usd
    assert all(spent <= Decimal(1) for spent in settled.values())


@pytest.mark.parametrize(
    ("status", "left"), [(429, "released"), (400, "released"), (500, "started")]
)
def test_a_failed_call_keeps_its_worst_cost_unless_it_was_free(
    bench: Bench, status: int, left: str
) -> None:
    bench.status = status
    assert not bench.call(A1).success
    assert [s for _, s in bench.held()] == [left]


def test_a_timeout_keeps_its_worst_cost(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    def late(**_: Any) -> None:
        raise httpx.ReadTimeout("late")

    monkeypatch.setattr(transport, "post_chat_completion", late)
    assert not bench.call(A1).success
    assert bench.held() == [("one", "started")]


def test_a_model_with_no_price_is_refused_and_a_declared_price_admits_it(
    bench: Bench,
) -> None:
    refused = bench.call(A1, B1, model_id="example-model-unpriced")
    assert refused.failure_class is EnumDelegationFailureClass.PRICING_UNKNOWN
    assert bench.sent == []
    bench.credits = document(
        prices={
            "example-model-unpriced": {
                "input_usd_per_million": "8",
                "output_usd_per_million": "20",
            }
        }
    )
    assert bench.call(A1, model_id="example-model-unpriced").success


@pytest.mark.parametrize(
    "options",
    [
        {"service_tier": "auto"},
        {"speed": "fast"},
        {"inference_geo": "us"},
        {"tools": [{"type": "web_search_20260209", "name": "web_search"}]},
        {"model": "example-model-other"},
    ],
)
def test_an_option_that_can_add_a_charge_is_not_sent(
    bench: Bench, options: dict[str, Any]
) -> None:
    result = bench.call(A1, provider_request_options=options)
    assert result.failure_class is EnumDelegationFailureClass.PRICING_UNKNOWN
    assert "claude_credit_cost_not_bounded" in result.error_message
    assert bench.sent == []


def test_a_larger_output_limit_in_the_options_is_the_one_counted(bench: Bench) -> None:
    result = bench.call(A1, provider_request_options={"max_tokens": 200_000})
    assert "claude_credit_limit" in result.error_message
    assert bench.sent == []


@pytest.mark.parametrize("refs", [(A1,), (A1, B1)])
def test_no_counter_means_no_call(bench: Bench, refs: tuple[str, ...]) -> None:
    def unreachable(_: ModelClaudeApiCreditsOverlay) -> Admission:
        raise ConnectionError("no database")

    result = bench.call(*refs, admission=unreachable)
    assert not result.success
    assert "claude_credit_counter_unavailable" in result.error_message
    assert bench.sent == []


def test_the_shared_counter_needs_its_address(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OMNINODE_INTERNAL_DB_URL", raising=False)
    result = bench.call(A1, admission=shared_admission)
    assert "claude_credit_counter_unavailable" in result.error_message
    assert bench.sent == []


def test_the_shared_counter_needs_the_name_of_its_database(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An address alone can point at any database, and each one is a total of its own."""
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://invented.invalid/x")
    with pytest.raises(ValueError, match="names no database for the counter"):
        shared_admission(bench.read())


class OtherDatabase:
    """A connection to a healthy counter that is not the one the setting names."""

    def __init__(self) -> None:
        self.statements: list[str] = []
        self.ended = ""

    def cursor(self) -> OtherDatabase:
        return self

    def __enter__(self) -> OtherDatabase:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, statement: str, _: object = None) -> None:
        self.statements.append(statement)

    def fetchone(self) -> tuple[str]:
        return ("2/invented",)

    def commit(self) -> None:
        self.ended = "commit"

    def rollback(self) -> None:
        self.ended = "rollback"

    def close(self) -> None:
        return None


def test_a_counter_on_another_database_admits_nothing(bench: Bench) -> None:
    other = OtherDatabase()

    def admission(credits: ModelClaudeApiCreditsOverlay) -> Admission:
        store = PostgresReviewBudgetStore(
            lambda: other, lock_timeout_ms=1000, database="1/invented"
        )
        return HandlerClaudeReviewBudgetAdmission(
            store=store,
            policy=credits.policy(),
            pricing=pricing_of(credits),
            clock=store.clock,
        ).handle

    result = bench.call(A1, admission=admission)
    assert "WrongCounterDatabaseError" in result.error_message
    assert bench.sent == []
    assert other.ended == "rollback"
    assert not [s for s in other.statements if "claude_review_budget_authority" in s]


def test_an_unreadable_or_unfinished_setting_refuses(bench: Bench) -> None:
    for broken in (NodeOverlayError("no answer"), {"accounts": document()["accounts"]}):
        bench.credits = broken
        assert "claude_credit_counter_unavailable" in bench.call(A1).error_message
    assert bench.sent == []


@pytest.mark.parametrize("refs", [(A1,), (HOUSE_CATALOGUED,), (A1, B1)])
def test_with_no_setting_no_house_key_is_used(
    bench: Bench, refs: tuple[str, ...]
) -> None:
    """A single key too: a process that cannot see the limit must not spend past it."""
    bench.credits = NodeOverlayNotFoundError("none", overlay_id="claude_api_credits")
    result = bench.call(*refs)
    assert not result.success
    assert "the claude_api_credits setting is not set" in result.error_message
    assert bench.sent == []


@pytest.mark.parametrize("ref", [CUSTOMER, LOCAL_INSTALL])
def test_with_no_setting_a_customers_own_key_still_works(
    bench: Bench, ref: str
) -> None:
    bench.credits = NodeOverlayNotFoundError("none", overlay_id="claude_api_credits")
    assert bench.call(ref).success
    assert bench.sent == [ref]


@pytest.mark.parametrize("status", [404, 429])
def test_a_call_sent_again_on_another_model_is_counted_too(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    """Every send of the handler is behind the guard, the re-aimed second one too.

    No shipped provider row picks the model for its caller; this row is made to, so
    that the handler's own second call on a house key is reached.
    """
    row = effect.resolve_byok_backend_by_endpoint(URL)
    assert row is not None
    picked = row.model_copy(update={"customer_chooses_model": False})
    monkeypatch.setattr(effect, "resolve_byok_backend_by_endpoint", lambda _: picked)
    monkeypatch.setattr(
        effect,
        "discover_byok_model_sync",
        lambda *_, **__: SimpleNamespace(model="example-model-other"),
    )
    monkeypatch.setattr(effect, "record_local_byok_model", lambda *_: None)
    account = document()["accounts"]["one"]
    bench.credits = document(
        accounts={"one": {**account, "keys": [{"key_ref": HOUSE_CATALOGUED}]}},
        prices={MODEL: PRICE, "example-model-other": PRICE},
    )
    bench.status = status
    started: list[str] = []

    def recording(credits: ModelClaudeApiCreditsOverlay) -> Admission:
        admit = bench.admission(credits)

        def go(command: ModelReviewBudgetCommand) -> ModelReviewBudgetDecision:
            if command.operation == "started":
                started.append(command.model_id)
            return admit(command)

        return go

    assert not bench.call(HOUSE_CATALOGUED, admission=recording).success
    assert bench.sent == [HOUSE_CATALOGUED] * 2
    assert started == [MODEL, "example-model-other"]


def test_a_customers_own_key_is_never_counted(bench: Bench) -> None:
    bench.credits = NodeOverlayError("no answer")
    assert bench.call(CUSTOMER).success
    assert bench.sent == [CUSTOMER]


def test_a_house_key_in_no_account_is_refused(bench: Bench) -> None:
    result = bench.call(HOUSE_CATALOGUED)
    assert result.failure_class is EnumDelegationFailureClass.PROVIDER_BILLING
    assert bench.sent == []


@pytest.mark.parametrize(
    "broken",
    [
        {"routes": {"code_review": "example-backend"}},
        {"accounts": {n: document()["accounts"]["two"] for n in ("x", "y")}},
        {
            "accounts": {
                "x": {**document()["accounts"]["two"], "keys": [{"key_ref": CUSTOMER}]}
            }
        },
        {
            "accounts": {
                "x": {**document()["accounts"]["two"], "keys": [{"key_ref": "sk-x"}]}
            }
        },
    ],
)
def test_the_setting_refuses_what_would_miscount(broken: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ModelClaudeApiCreditsOverlay.model_validate(document(**broken))


def test_seven_accounts_of_200_a_month_are_46_67_a_day() -> None:
    account = {**document()["accounts"]["two"], "monthly_usd": "200"}
    credits = ModelClaudeApiCreditsOverlay.model_validate(
        document(
            accounts={
                f"a{n}": {**account, "keys": [{"key_ref": f"llm.anthropic.k{n}"}]}
                for n in range(7)
            }
        )
    )
    daily = [limit.daily_limit_usd for limit in credits.policy().key_limits.values()]
    assert daily == [Decimal("6.666666")] * 7
    assert round(sum(d for d in daily if d is not None), 2) == Decimal("46.67")
