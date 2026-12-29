# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: a cloud task uses the customer's whole model list.

The key page says "onex tries them in this order". On cloud dev on 2026-12-29 a
Google Gemini key with four chosen models answered no task: the first model was
busy (HTTP 503), the second is listed by Google but not offered to this key
(HTTP 404), and the 404 ended the run (first run f34b2dcd).

Each case drives the real workflow with a provider that answers per model, and
reads which models were called, in order.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_DNS, uuid4, uuid5

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.handlers import hosted_model_retry
from omnimarket.handlers.routing.byok_provider_backends import byok_backend_max_retries
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationResult,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_orchestrator.state_codec import decode, encode
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

BACKEND = "byok-gemini"
URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
KEY_REF = "cred_test_gemini_omn28736"
TENANT = "a0ea038d-8538-494c-b004-4ceaf9677fac"

NOT_OFFERED = (
    "provider_model_not_found: This model is no longer available to new users."
)
BUSY = f"provider HTTP 503 Service Unavailable for {URL}"
KEY_REFUSED = f"provider HTTP 401 Unauthorized for {URL}"
ACCOUNT_REFUSED = "provider_account_refused: This account is suspended."
NO_BALANCE = "The provider says this account has no balance left."
ANSWER = ""


class _Run:
    """One cloud task on one key, and the models it called."""

    def __init__(
        self,
        models: tuple[str, ...],
        says: Callable[[str, int], str],
        *,
        stored: Callable[[dict[str, Any], int], None] | None = None,
    ) -> None:
        self.called: list[str] = []
        self.answered_by: str | None = None
        self.ended: ModelDelegationResult | None = None
        self.handler = HandlerDelegationWorkflow()
        self.id = uuid4()
        self.handler.handle_delegation_request(
            ModelDelegationRequest(
                prompt="Reply with the single word OK.",
                task_type="summarization",
                correlation_id=self.id,
                emitted_at=datetime.now(UTC),
                tenant_id=TENANT,
            )
        )
        events = list(self.handler.handle_routing_decision(self._route(models)))
        for _ in range(20):
            calls = [e for e in events if isinstance(e, ModelInferenceIntent)]
            if not calls:
                break
            (call,) = calls
            assert (call.api_key_ref, call.base_url) == (KEY_REF, URL)
            error = says(call.model, self.called.count(call.model))
            self.called.append(call.model)
            if not error:
                self.answered_by = call.model
                break
            if stored is not None:
                # The runtime saves the run after each step and loads it again.
                row = json.loads(encode(self.handler.workflows[self.id]))
                stored(row, len(self.called))
                self.handler.workflows[self.id] = decode(json.dumps(row))
            events = list(
                self.handler.handle_inference_response(
                    ModelInferenceResponseData(
                        correlation_id=self.id,
                        content="",
                        model_used=call.model,
                        latency_ms=40,
                        error_message=error,
                        # The effect sends the class of an empty balance beside
                        # the text, and only there (OMN-20612).
                        failure_class=(
                            "provider_billing" if error == NO_BALANCE else None
                        ),
                    )
                )
            )
        self.ended = next(
            (e for e in events if isinstance(e, ModelDelegationResult)), None
        )

    def _route(self, models: tuple[str, ...]) -> ModelRoutingDecision:
        return ModelRoutingDecision(
            correlation_id=self.id,
            task_type="summarization",
            selected_model=models[0],
            model_candidates=models,
            selected_backend_id=uuid5(NAMESPACE_DNS, f"omninode.ai/backends/{BACKEND}"),
            selected_backend_ref=BACKEND,
            endpoint_url=URL,
            api_key_ref=KEY_REF,
            cost_tier="tenant_byok",
            tier_name=TENANT_OVERLAY_TIER_NAME,
            max_context_tokens=128000,
            timeout_ms=300000,
            max_tokens=65536,
            system_prompt="s",
            rationale="tenant overlay",
        )

    @property
    def recorded(self) -> list[str]:
        return [
            a.model_used for a in self.handler.workflows[self.id].escalation_history
        ]


def _always(**by_model: str) -> Callable[[str, int], str]:
    return lambda model, _nth: by_model[model]


def _budget() -> int:
    budget = byok_backend_max_retries(BACKEND)
    assert budget is not None
    assert budget >= 1
    return budget


def test_two_models_not_offered_then_the_third_answers() -> None:
    run = _Run(("a", "b", "c"), _always(a=NOT_OFFERED, b=NOT_OFFERED, c=ANSWER))

    assert run.called == ["a", "b", "c"]
    assert run.answered_by == "c"
    assert run.recorded == ["a", "b"], "the record names each model that refused"


def test_a_busy_first_model_is_asked_again_after_one_that_is_not_offered() -> None:
    """The f34b2dcd shape: busy for a moment, then a 404 from the next model."""
    run = _Run(
        ("a", "b"),
        lambda model, nth: NOT_OFFERED if model == "b" else (ANSWER if nth else BUSY),
    )

    assert run.called == ["a", "b", "a"]
    assert run.answered_by == "a"


def test_every_model_not_offered_calls_each_one_once_and_nothing_else() -> None:
    run = _Run(("a", "b", "c"), _always(a=NOT_OFFERED, b=NOT_OFFERED, c=NOT_OFFERED))

    assert run.called == ["a", "b", "c"]
    assert run.ended is not None
    assert run.ended.quality_passed is False


def test_the_last_reason_names_every_model_tried_with_its_own_reason() -> None:
    run = _Run(
        ("model-a", "model-b"), lambda m, _n: BUSY if m == "model-a" else NOT_OFFERED
    )

    assert run.ended is not None
    reason = run.ended.failure_reason
    assert "model-a: busy" in reason
    assert "model-b: not offered to this key" in reason
    assert run.called.count("model-b") == 1


def test_a_model_that_stays_busy_is_asked_again_only_within_the_limit() -> None:
    run = _Run(("a", "b"), _always(a=BUSY, b=NOT_OFFERED))

    assert run.called == ["a", "b"] + ["a"] * _budget()
    assert run.ended is not None


def test_when_all_are_busy_the_customers_first_choice_is_asked_again_first() -> None:
    run = _Run(("a", "b", "c"), _always(a=BUSY, b=BUSY, c=BUSY))

    assert run.called[:4] == ["a", "b", "c", "a"]
    assert len(run.called) == 3 + _budget(), "the retry limit itself does not change"
    assert run.ended is not None


@pytest.mark.parametrize(
    "refusal",
    [KEY_REFUSED, ACCOUNT_REFUSED, NO_BALANCE],
    ids=["key", "account", "balance"],
)
def test_a_refused_key_account_or_balance_calls_no_second_model(refusal: str) -> None:
    run = _Run(("a", "b"), _always(a=refusal, b=ANSWER))

    # A refused key keeps its one repeat on the same model (OMN-25827's control).
    assert set(run.called) == {"a"}
    assert run.ended is not None


def test_a_saved_run_still_knows_which_model_was_not_offered() -> None:
    """The run is written to the database and read back between two calls."""
    run = _Run(
        ("a", "b"), _always(a=NOT_OFFERED, b=BUSY), stored=lambda _row, _nth: None
    )

    assert run.called == ["a"] + ["b"] * (1 + _budget())
    assert run.ended is not None
    assert "a: not offered to this key" in run.ended.failure_reason


def test_a_run_waiting_when_the_change_is_installed_goes_on() -> None:
    """Its saved row has no record of the models that failed before."""

    def saved_by_the_old_version(row: dict[str, Any], nth: int) -> None:
        if nth <= 2:
            del row["customer_model_failures"]

    run = _Run(
        ("a", "b"),
        lambda model, nth: NOT_OFFERED if model == "b" else (ANSWER if nth else BUSY),
        stored=saved_by_the_old_version,
    )

    assert run.called == ["a", "b", "a"]
    assert run.answered_by == "a"


def test_one_model_that_is_not_offered_ends_the_task_after_one_call() -> None:
    run = _Run(("a",), _always(a=NOT_OFFERED))

    assert run.called == ["a"]
    assert run.ended is not None


def _next(
    models: tuple[str, ...],
    asked: str,
    *,
    refused: tuple[str, ...] = (),
    blocked: tuple[str, ...] = (),
    said_no: bool = False,
) -> str | None:
    workflow: Any = SimpleNamespace(
        customer_route_retry_count=0,
        customer_route_retry_backend_ref=None,
        current_tier_name=TENANT_OVERLAY_TIER_NAME,
        request=object(),
        routing_decision=SimpleNamespace(
            cost_tier="tenant_byok",
            selected_backend_ref=BACKEND,
            model_candidates=models,
            selected_model=asked,
            model_copy=lambda update: update,
        ),
    )
    step: Any = hosted_model_retry.next_customer_retry(
        workflow,
        max_retries_for=lambda _b: 1,
        is_blocked=lambda m: m in blocked,
        provider_said_do_not_retry=said_no,
        refused_models=refused,
    )
    return None if step is None else step["selected_model"]


def test_do_not_retry_on_one_model_does_not_stop_the_next_model() -> None:
    """Anthropic sends ``x-should-retry: false`` with a 404 for one model."""
    assert _next(("a", "b"), "a", refused=("a",), said_no=True) == "b"
    assert _next(("a", "b"), "a", said_no=True) is None


def test_a_model_over_its_limit_is_passed_by_and_the_one_after_it_is_asked() -> None:
    assert _next(("a", "b", "c"), "a", blocked=("b",)) == "c"
    assert _next(("a", "b"), "a", blocked=("a", "b")) is None


def test_a_run_from_before_model_lists_ends_on_a_model_not_offered() -> None:
    assert _next((), "a", refused=("a",)) is None
