# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: a cloud task uses the customer's whole model list.

The key page says "onex tries them in this order". On cloud dev on 2026-12-29 a
Google Gemini key with four chosen models answered no task: the first model was
busy (HTTP 503), the second is listed by Google but not offered to this key
(HTTP 404), and the 404 ended the run (first run f34b2dcd).

Each case drives the real workflow with a provider that answers per model, and
reads which models were called, in order. An answer given as a status and a body
goes through the real call step first.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import NAMESPACE_DNS, uuid4, uuid5

import httpx
import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.handlers.provider_no_retry_marker import NO_RETRY_MARKER
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_backend_max_retries,
    resolve_byok_backend_by_id,
)
from omnimarket.inference import provider_quota_state
from omnimarket.inference.provider_finish_reason import (
    TRUNCATED_RESPONSE_ERROR_MESSAGE,
)
from omnimarket.inference.provider_quota_observation import (
    ModelProviderQuotaObserved,
)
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
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_orchestrator.state_codec import decode, encode
from omnimarket.nodes.node_delegation_routing_reducer.handlers.handler_delegation_routing import (
    TENANT_OVERLAY_TIER_NAME,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent as call_step,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

BACKEND = "byok-gemini"
URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
KEY_REF = "cred_test_gemini_omn28736"
TENANT = "a0ea038d-8538-494c-b004-4ceaf9677fac"
#: The made-up key of every call. Its form is no provider's, so only the exact value
#: tells that it is a key.
KEY = "acme.customer.41f7c2d9e0"
#: Two more, made of parts so that no line here looks like a real key, each with the
#: part that is left when only a known key form is cut out of it: one begins like an
#: OpenAI key and goes on after a dot, one has a slash in the middle.
HALF_KNOWN_KEYS = [
    ("sk" + "-" + "a1B2" * 5 + "." + "c3" * 5, "c3" * 5),
    ("d4E5" * 4 + "/" + "f6G7" * 3 + "h8I", "f6G7" * 3 + "h8I"),
]
#: A made-up key that is also a word of the sentence that onex writes.
OUR_OWN_WORD = "provider"

NOT_OFFERED = (
    "provider_model_not_found: This model is no longer available to new users."
)
BUSY = f"provider HTTP 503 Service Unavailable for {URL}"
KEY_REFUSED = f"provider HTTP 401 Unauthorized for {URL}"
ACCOUNT_REFUSED = "provider_account_refused: This account is suspended."
NO_BALANCE = "The provider says this account has no balance left."
TOO_LONG = (
    f"provider HTTP 413 Request Entity Too Large for {URL}; response_body=too large"
)
TOO_LONG_400 = (
    f"provider HTTP 400 Bad Request for {URL}; response_body="
    '{"error": {"message": "This model\'s maximum context length is 8192 tokens."}}'
)
REQUEST_REFUSED = (
    f"provider HTTP 400 Bad Request for {URL}; response_body="
    '{"error": {"message": "This model does not support this parameter."}}'
)
#: A gateway's page is long, so the call step cuts it and says so.
BAD_GATEWAY = (
    f"provider HTTP 502 Bad Gateway for {URL}; response_body=<html>...[truncated]"
)
CUT_ANSWER = TRUNCATED_RESPONSE_ERROR_MESSAGE
ANSWER = ""

#: A status and a body, as the provider writes them, a whole response, or a call that
#: got no answer.
Answered = tuple[int, str] | httpx.Response | httpx.TransportError
GOOGLE_BAD_KEY: Answered = (
    400,
    '[{"error": {"code": 400, "message": "API key not valid. Please pass a valid API '
    'key.", "status": "INVALID_ARGUMENT"}}]',
)
OPENAI_BAD_KEY: Answered = (
    400,
    '{"error": {"message": "Incorrect API key provided: test."}}',
)


def _through_the_call_step(
    call: ModelInferenceIntent, answered: Answered, key: str
) -> ModelInferenceResponseData:
    """What the real call step sends on when the provider answers this."""
    client = MagicMock()
    post = client.return_value.__enter__.return_value.post
    if isinstance(answered, httpx.TransportError):
        post.side_effect = answered
    elif isinstance(answered, httpx.Response):
        answered.request = httpx.Request("POST", call.base_url)
        post.return_value = answered
    else:
        status, body = answered
        post.return_value = httpx.Response(
            status, text=body, request=httpx.Request("POST", call.base_url)
        )
    with (
        patch.object(call_step.httpx, "Client", client),
        patch.object(call_step, "_resolve_api_key", return_value=key),
    ):
        return call_step.HandlerInferenceIntent().handle(call)


class _Run:
    """One cloud task on one key, and the models it called."""

    def __init__(
        self,
        models: tuple[str, ...],
        says: Callable[[str, int], str | Answered],
        *,
        stored: Callable[[dict[str, Any], int], None] | None = None,
        knows_the_list: bool = True,
        backend: str = BACKEND,
        key: str = KEY,
        handler: HandlerDelegationWorkflow | None = None,
        limit_s: int | None = None,
        call_takes_s: int = 0,
    ) -> None:
        self.backend = backend
        row = resolve_byok_backend_by_id(backend)
        assert row is not None
        self.url = row.endpoint_url
        self.called: list[str] = []
        self.limits: list[str] = []
        self.answered_by: str | None = None
        self.ended: ModelDelegationResult | None = None
        self.asked_for_another_route = False
        self.handler = handler or HandlerDelegationWorkflow()
        self.id = uuid4()
        self.handler.handle_delegation_request(
            ModelDelegationRequest(
                prompt="Reply with the single word OK.",
                task_type="summarization",
                correlation_id=self.id,
                emitted_at=datetime.now(UTC),
                tenant_id=TENANT,
                requested_timeout_seconds=limit_s,
            )
        )
        route = self._route(models)
        if not knows_the_list:
            route = route.model_copy(update={"model_candidates": ()})
        events = list(self.handler.handle_routing_decision(route))
        for _ in range(20):
            calls = [e for e in events if isinstance(e, ModelInferenceIntent)]
            if not calls:
                break
            (call,) = calls
            assert (call.api_key_ref, call.base_url) == (KEY_REF, self.url)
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
            if call_takes_s:
                # The call took this long: the task began so much earlier.
                task = self.handler.workflows[self.id]
                assert task.request is not None
                task.started_at_ns -= call_takes_s * 1_000_000_000
                task.request = task.request.model_copy(
                    update={
                        "emitted_at": task.request.emitted_at
                        - timedelta(seconds=call_takes_s)
                    }
                )
            events = list(
                self.handler.handle_inference_response(
                    _through_the_call_step(call, error, key)
                    if not isinstance(error, str)
                    else ModelInferenceResponseData(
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
            self.limits += [
                e.model_dump_json()
                for e in events
                if isinstance(e, ModelProviderQuotaObserved)
            ]
            self.asked_for_another_route |= any(
                isinstance(e, ModelRoutingIntent) for e in events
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
            selected_backend_id=uuid5(
                NAMESPACE_DNS, f"omninode.ai/backends/{self.backend}"
            ),
            selected_backend_ref=self.backend,
            endpoint_url=self.url,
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


def _always(**by_model: str | Answered) -> Callable[[str, int], str | Answered]:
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
def test_a_refused_key_or_account_or_an_empty_balance_ends_after_one_call(
    refusal: str,
) -> None:
    run = _Run(("a", "b"), _always(a=refusal, b=ANSWER))

    assert run.called == ["a"]
    assert run.ended is not None


def test_a_key_refused_later_in_the_list_ends_the_task_there() -> None:
    """Not even the busy model before it is asked again: the key is the same."""
    run = _Run(("a", "b", "c"), _always(a=BUSY, b=KEY_REFUSED, c=ANSWER))

    assert run.called == ["a", "b"]
    assert run.ended is not None
    assert run.ended.terminal_failure_reason == "provider_key_rejected"


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (TOO_LONG, REQUEST_REFUSED),
        (TOO_LONG, TOO_LONG),
        (TOO_LONG_400, REQUEST_REFUSED),
    ],
    ids=["too long, refused", "both too long", "too long as a 400, refused"],
)
def test_only_the_busy_model_is_asked_again(first: str, second: str) -> None:
    """Asking the first two again cannot help, and it used up the busy one's turns."""

    def says(model: str, nth: int) -> str:
        return {"a": first, "b": second}.get(model, ANSWER if nth else BUSY)

    run = _Run(("a", "b", "c"), says)

    assert run.called == ["a", "b", "c", "c"]
    assert run.answered_by == "c"


def test_a_cut_answer_is_not_asked_for_again_before_a_busy_model() -> None:
    def says(model: str, nth: int) -> str:
        return CUT_ANSWER if model in "ab" else (ANSWER if nth else BUSY)

    run = _Run(("a", "b", "c"), says)

    assert run.called == ["a", "b", "c", "c"]
    assert run.answered_by == "c"


@pytest.mark.parametrize("error", [BAD_GATEWAY, "connection reset by peer"])
def test_a_short_outage_is_asked_again(error: str) -> None:
    run = _Run(
        ("a", "b"),
        lambda model, nth: NOT_OFFERED if model == "b" else (ANSWER if nth else error),
    )

    assert run.called == ["a", "b", "a"]
    assert run.answered_by == "a"


def test_a_task_too_long_for_the_only_model_is_sent_once() -> None:
    """As onex on the user's own computer does (OMN-26620 AC208)."""
    run = _Run(("a",), _always(a=TOO_LONG))

    assert run.called == ["a"]
    assert run.ended is not None


def test_each_reason_is_the_true_one() -> None:
    says = {
        "model-a": TOO_LONG,
        "model-b": TOO_LONG_400,
        "model-c": CUT_ANSWER,
        "model-d": REQUEST_REFUSED,
        "model-e": BAD_GATEWAY,
    }
    run = _Run(tuple(says), lambda model, _nth: says[model])

    assert run.ended is not None
    reason = run.ended.failure_reason
    assert "model-a: the task is too long for it" in reason
    assert "model-b: the task is too long for it" in reason
    assert "model-c: its answer was cut at the length limit" in reason
    assert "model-d: it refused this request" in reason
    assert "model-e: busy" in reason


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
            row.pop("customer_model_failures", None)

    run = _Run(
        ("a", "b"),
        lambda model, nth: NOT_OFFERED if model == "b" else (ANSWER if nth else BUSY),
        stored=saved_by_the_old_version,
    )

    assert run.called == ["a", "b", "a"]
    assert run.answered_by == "a"


@pytest.mark.parametrize(
    ("limit_s", "call_takes_s"),
    [(180, 100), (None, 500)],
    ids=["the limit of the request", "the limit of every task"],
)
def test_slow_models_end_at_the_time_limit_and_are_named(
    limit_s: int | None, call_takes_s: int
) -> None:
    """The third model is not asked after the limit, and the reason names the others."""
    run = _Run(
        ("a", "b", "c"),
        lambda _model, _nth: httpx.ReadTimeout("too slow"),
        limit_s=limit_s,
        call_takes_s=call_takes_s,
    )

    assert run.called == ["a", "b"]
    assert run.ended is not None
    assert run.ended.operational_outcome == "timeout"
    assert run.ended.failure_reason.endswith(
        "Models tried: a: no answer in time; b: no answer in time."
    )


@pytest.mark.parametrize(
    ("limit_s", "call_takes_s"),
    [(180, 200), (None, 1000)],
    ids=["the limit of the request", "the limit of every task"],
)
def test_one_model_that_used_the_whole_time_is_named(
    limit_s: int | None, call_takes_s: int
) -> None:
    run = _Run(
        ("a", "b"),
        lambda _model, _nth: httpx.ReadTimeout("too slow"),
        limit_s=limit_s,
        call_takes_s=call_takes_s,
    )

    assert run.called == ["a"]
    assert run.ended is not None
    assert run.ended.failure_reason.endswith("Models tried: a: no answer in time.")


def test_a_refusal_that_comes_after_the_limit_keeps_its_own_reason() -> None:
    """Asking again cannot help when the provider does not offer the model."""
    run = _Run(
        ("a", "b"),
        lambda model, _nth: BUSY if model == "a" else NOT_OFFERED,
        call_takes_s=500,
    )

    assert run.called == ["a", "b"]
    assert run.ended is not None
    assert run.ended.failure_reason.endswith(
        "Models tried: a: busy; b: not offered to this key."
    )


def test_an_answer_after_the_limit_is_named_as_the_customer_chose_it() -> None:
    """Providers write a dated name into an answer; the customer never chose that name."""
    late = json.dumps(
        {
            "model": "b-2026-12-01",
            "choices": [
                {
                    "message": {"role": "assistant", "content": "OK."},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11},
        }
    )
    run = _Run(
        ("a", "b", "c"),
        lambda model, _nth: (
            httpx.ReadTimeout("too slow") if model == "a" else (200, late)
        ),
        call_takes_s=500,
    )

    assert run.called == ["a", "b"]
    assert run.ended is not None
    assert run.ended.failure_reason.endswith(
        "Models tried: a: no answer in time; b: no answer in time."
    )


def test_a_model_name_in_any_script_and_length_is_asked_and_named_in_full() -> None:
    names = ("供应商/模型-一", "поставщик/модель", "vendor/" + "a-very-long-name-" * 11)
    run = _Run(
        names, lambda _model, _nth: NOT_OFFERED, stored=lambda _row, _calls: None
    )

    assert run.called == list(names)
    assert run.ended is not None
    assert run.ended.failure_reason.endswith(
        "Models tried: "
        + "; ".join(f"{name}: not offered to this key" for name in names)
        + "."
    )


def test_two_tasks_at_once_keep_their_own_record_of_refused_models() -> None:
    """The second task runs to its end while the first one waits for its first answer."""
    both = HandlerDelegationWorkflow()
    second: list[_Run] = []

    def first_task_hears(model: str, _nth: int) -> str:
        if not second:
            second.append(
                _Run(("b", "a"), _always(a=NOT_OFFERED, b=NOT_OFFERED), handler=both)
            )
        return BUSY if model == "a" else ANSWER

    first = _Run(("a", "b"), first_task_hears, handler=both)

    # The second task was refused b. That says nothing about b for the first task here.
    assert (first.called, first.answered_by) == (["a", "b"], "b")
    assert second[0].called == ["b", "a"]
    assert second[0].ended is not None
    assert second[0].ended.failure_reason.endswith(
        "Models tried: b: not offered to this key; a: not offered to this key."
    )


def test_one_model_that_is_not_offered_ends_the_task_after_one_call() -> None:
    run = _Run(("a",), _always(a=NOT_OFFERED))

    assert run.called == ["a"]
    assert run.ended is not None


def test_do_not_retry_on_one_model_does_not_stop_the_next_model() -> None:
    """Anthropic sends ``x-should-retry: false`` with a 404 for one model."""
    run = _Run(("a", "b"), _always(a=f"{NOT_OFFERED} {NO_RETRY_MARKER}", b=ANSWER))

    assert run.called == ["a", "b"]
    assert run.answered_by == "b"


def test_do_not_retry_on_a_busy_model_still_ends_the_task() -> None:
    run = _Run(("a", "b"), _always(a=f"{BUSY} {NO_RETRY_MARKER}", b=ANSWER))

    assert run.called == ["a"]
    assert run.ended is not None


def _over_its_limit(model: str) -> provider_quota_state.ModelProviderQuotaBlock:
    domain = provider_quota_state.quota_domain_for_endpoint(URL)
    assert domain is not None
    return provider_quota_state.ModelProviderQuotaBlock(
        credential_ref=provider_quota_state.credential_ref_for(KEY_REF),
        provider_id=domain,
        model_scope=model,
        disposition="cooldown",
        blocked_until=datetime.now(UTC) + timedelta(hours=1),
    )


def test_a_model_over_its_limit_is_passed_by_and_the_one_after_it_is_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        provider_quota_state,
        "resolve_provider_quota_reader",
        lambda **_: provider_quota_state.StaticProviderQuotaReader(
            (_over_its_limit("b"),)
        ),
    )
    run = _Run(("a", "b", "c"), _always(a=BUSY, b=ANSWER, c=ANSWER))

    assert run.called == ["a", "c"]
    assert run.answered_by == "c"


def test_a_run_from_before_model_lists_ends_on_a_model_not_offered() -> None:
    run = _Run(("a",), _always(a=NOT_OFFERED), knows_the_list=False)

    assert run.called == ["a"]
    assert run.ended is not None


@pytest.mark.parametrize(
    "refusal",
    [
        GOOGLE_BAD_KEY,
        OPENAI_BAD_KEY,
        (401, "Unauthorized"),
        (403, "Your API key was reported as leaked. Please use another API key."),
    ],
    ids=["google 400", "openai 400", "401", "403 leaked"],
)
def test_a_refused_key_is_known_by_what_the_provider_answered(
    refusal: Answered,
) -> None:
    run = _Run(("a", "b", "c"), _always(a=refusal, b=ANSWER, c=ANSWER))

    assert run.called == ["a"]
    assert run.ended is not None
    assert run.ended.terminal_failure_reason == "provider_key_rejected"
    assert refusal[1] not in run.ended.failure_reason


@pytest.mark.parametrize(
    "outage",
    [
        (502, "bad gateway, ray 8f401abc"),
        (500, "upstream said unauthorized"),
        (503, "overloaded, request 401-unauthorized-7"),
        f"All connection attempts failed for {URL}:44011",
    ],
    ids=["502", "500", "503", "no connection"],
)
def test_an_outage_that_mentions_401_is_not_a_refused_key(
    outage: str | Answered,
) -> None:
    run = _Run(("a",), lambda _model, nth: ANSWER if nth else outage)

    assert run.called == ["a", "a"]
    assert run.answered_by == "a"


def test_a_refused_request_that_mentions_401_is_not_a_refused_key() -> None:
    refused = (400, "max_tokens must be under 4010")
    run = _Run(("a", "b"), _always(a=refused, b=ANSWER))
    alone = _Run(("a",), _always(a=refused))

    assert (run.called, run.answered_by) == (["a", "b"], "b")
    assert alone.called == ["a"]
    assert alone.ended is not None
    assert alone.ended.terminal_failure_reason != "provider_key_rejected"


@pytest.mark.usefixtures("frontier_unconfigured_bifrost")
@pytest.mark.parametrize(
    "failure",
    [BUSY, NOT_OFFERED, REQUEST_REFUSED, KEY_REFUSED, ACCOUNT_REFUSED, NO_BALANCE],
    ids=["busy", "not offered", "refused request", "key", "account", "balance"],
)
def test_no_failure_sends_the_task_to_a_house_model(failure: str) -> None:
    """With house models that could answer, the task still ends on the customer's key."""
    run = _Run(("a", "b"), _always(a=failure, b=failure))

    assert not run.asked_for_another_route
    assert run.ended is not None


def _in_a_200(message: str, **error: object) -> Answered:
    """An error that the provider puts inside a 200 answer."""
    return 200, json.dumps({"error": {"message": message, **error}})


@pytest.mark.parametrize(
    "error",
    [
        _in_a_200("Invalid schema: extra keys not allowed", code=400),
        _in_a_200("Unsupported keyword 'minLength' in response schema", code=400),
        _in_a_200("model monkey-7b is loading", code=409),
        _in_a_200("too many keys in flight, try again"),
        _in_a_200("author service busy", type="authentication_unavailable"),
    ],
    ids=["keys", "keyword", "monkey", "no code", "type of an outage"],
)
def test_a_word_in_an_error_inside_a_200_does_not_make_a_refused_key(
    error: Answered,
) -> None:
    run = _Run(("a", "b"), _always(a=error, b=ANSWER))

    assert (run.called, run.answered_by) == (["a", "b"], "b")


@pytest.mark.parametrize(
    "error",
    [
        _in_a_200("No auth credentials found", code=401),
        _in_a_200("API key not valid. Please pass a valid API key.", code=400),
        _in_a_200("Incorrect API key provided: test."),
        _in_a_200("User not found.", metadata={"error_type": "authentication"}),
        _in_a_200("invalid x-api-key", type="authentication_error"),
        # Only the type says it. "rate" stands in the first sentence by chance.
        _in_a_200("Failed to generate a session", type="authentication_error"),
        _in_a_200("Denied.", type="invalid_api_key"),
    ],
    ids=[
        "401",
        "google",
        "openai",
        "openrouter type",
        "anthropic type",
        "only the type",
        "only openai's type",
    ],
)
def test_a_refused_key_inside_a_200_ends_after_one_call(error: Answered) -> None:
    run = _Run(("a", "b"), _always(a=error, b=ANSWER))

    assert run.called == ["a"]
    assert run.ended is not None
    assert run.ended.terminal_failure_reason == "provider_key_rejected"


@pytest.mark.parametrize(
    "message", ["Failed to generate: unknown parameter", "This parameter is not known"]
)
def test_a_refused_request_inside_a_200_ends_like_one_with_that_status(
    message: str,
) -> None:
    inside = _in_a_200(message, code=400)
    as_status = (400, json.dumps({"error": {"message": message, "code": 400}}))
    one, one_by_status = (_Run(("a",), _always(a=e)) for e in (inside, as_status))
    two = _Run(("a", "b"), _always(a=inside, b=inside))

    assert (one.called, two.called) == (["a"], ["a", "b"])
    assert one.ended is not None
    assert one_by_status.ended is not None
    assert two.ended is not None
    assert one.ended.operational_outcome == one_by_status.ended.operational_outcome
    reason = two.ended.failure_reason
    assert "a: it refused this request; b: it refused this request" in reason


def test_a_task_too_long_inside_a_200_says_so() -> None:
    error = _in_a_200("maximum context length is 8192 tokens", code=400)
    run = _Run(("a", "b"), _always(a=error, b=(400, "not known")))

    assert run.called == ["a", "b"]
    assert run.ended is not None
    assert "a: the task is too long for it" in run.ended.failure_reason


def test_a_proxy_that_answers_401_is_not_a_refused_key() -> None:
    """The proxy refused; the provider never saw the key."""
    refused = httpx.ProxyError("401 Unauthorized")
    run = _Run(("a", "b"), _always(a=refused, b=ANSWER))

    assert (run.called, run.answered_by) == (["a", "b"], "b")


@pytest.mark.parametrize(
    ("answered", "outcome"),
    [
        ((500, "broken"), "provider_unavailable"),
        ((502, "broken"), "provider_unavailable"),
        ((504, "broken"), "timeout"),
        ((429, "slow down"), "provider_quota"),
        (httpx.ReadTimeout("too slow"), "timeout"),
    ],
    ids=["500", "502", "504", "429", "no answer in time"],
)
def test_a_failure_that_can_pass_is_asked_again_and_named(
    answered: Answered, outcome: str
) -> None:
    passes = _Run(("a",), lambda _model, nth: ANSWER if nth else answered)
    stays = _Run(("a",), _always(a=answered))

    assert (passes.called, passes.answered_by) == (["a", "a"], "a")
    assert stays.called == ["a"] * (1 + _budget())
    assert stays.ended is not None
    assert stays.ended.operational_outcome == outcome


@pytest.mark.parametrize(
    ("answered", "word"),
    [
        ((408, "x"), "no answer in time"),
        ((504, "x"), "no answer in time"),
        ((409, "x"), "busy"),
        ((425, "x"), "busy"),
        ((200, '{"choices": []}'), "no usable answer"),
        ((200, '{"choices": [{"message": {"content": ""}}]}'), "no usable answer"),
    ],
    ids=["408", "504", "409", "425", "no choices", "empty answer"],
)
def test_each_of_these_is_asked_again_and_has_its_own_reason(
    answered: Answered, word: str
) -> None:
    passes = _Run(("a",), lambda _model, nth: ANSWER if nth else answered)
    stays = _Run(("a", "b"), _always(a=answered, b=NOT_OFFERED))

    assert (passes.called, passes.answered_by) == (["a", "a"], "a")
    assert stays.ended is not None
    assert f"a: {word}" in stays.ended.failure_reason


def _error(answered: int, message: str, **error: object) -> Answered:
    return answered, json.dumps({"error": {"message": message, **error}})


#: What each provider's own documents say, read on 2026-12-29: a refused key, a busy
#: model and a model that this key may not use. OpenCode names no text for the last.
_ZAI = (
    _error(401, "Authentication Failed", code="1000"),
    _error(429, "The service may be temporarily overloaded", code="1305"),
    _error(429, "Your current subscription plan does not yet include", code="1311"),
    _error(400, "Unknown Model, please check the model code.", code="1211"),
)
_ANTHROPIC = (
    _error(401, "invalid x-api-key", type="authentication_error"),
    _error(529, "Overloaded", type="overloaded_error"),
    _error(404, "model: a", type="not_found_error"),
)
_OPENCODE = (_error(401, "Invalid key"), _error(503, "Provider outage"))
_BY_PROVIDER: dict[str, tuple[Answered, ...]] = {
    "byok-gemini": (
        GOOGLE_BAD_KEY,
        _error(503, "The model is overloaded.", status="UNAVAILABLE"),
        _error(404, "The specified model was not found.", code="model_not_found"),
    ),
    "byok-openai": (
        _error(401, "Incorrect API key provided", code="invalid_api_key"),
        _error(503, "The engine is currently overloaded"),
        _error(403, "Project p may not use model a", code="model_not_found"),
    ),
    "byok-openrouter": (
        _error(401, "User not found.", code=401),
        _in_a_200("Upstream error", code=502),
        _error(403, "This model is not available in your region.", code=403),
    ),
    "byok-reflection": (
        _error(401, "bad", type="authentication_error", code="invalid_api_key"),
        _error(503, "overloaded", code="overloaded"),
        _error(404, "not available to you", code="model_not_found"),
    ),
    "byok-anthropic": _ANTHROPIC,
    "byok-anthropic-native": _ANTHROPIC,
    "byok-glm-general": _ZAI,
    "byok-opencode": _OPENCODE,
    "byok-opencode-go": _OPENCODE,
    "byok-openai-compatible": (
        _error(401, "Unauthorized"),
        _error(503, "Loading model"),
        _error(404, "The model a does not exist", code="model_not_found"),
    ),
}


@pytest.mark.parametrize("backend", list(_BY_PROVIDER))
def test_every_provider_is_treated_the_same(backend: str) -> None:
    refused_key, busy, *not_offered = _BY_PROVIDER[backend]

    ended = _Run(("a", "b"), _always(a=refused_key, b=ANSWER), backend=backend)
    assert ended.called == ["a"]
    assert ended.ended is not None
    assert ended.ended.terminal_failure_reason == "provider_key_rejected"

    again = _Run(("a",), lambda _m, nth: ANSWER if nth else busy, backend=backend)
    assert (again.called, again.answered_by) == (["a", "a"], "a")

    for answered in not_offered:
        run = _Run(("a", "b"), _always(a=answered, b=answered), backend=backend)
        assert run.called == ["a", "b"]
        assert run.ended is not None
        assert "a: not offered to this key; b: not" in run.ended.failure_reason


#: What a LiteLLM server says when a good key may not use one model (its v1.115.1, file
#: litellm/proxy/auth/model_access_denied.py, read 2026-12-30). It is a common server
#: behind OpenAI-Compatible. "API key" and "invalid" stand in it, but not about the key.
LITELLM_DENIES = (
    "The requested model 'a' is not available for this API key, or the model name is "
    "invalid. Check the models available to you and try again."
)


@pytest.mark.parametrize(
    "answered",
    [
        _error(403, LITELLM_DENIES, type="key_model_access_denied", code="403"),
        _error(
            401,
            "key not allowed to access model. This key can only access models=['b']",
            type="key_model_access_denied",
            code="401",
        ),
        _error(403, LITELLM_DENIES, type="auth_error", code="403"),
        _in_a_200(LITELLM_DENIES, type="key_model_access_denied", code="403"),
        *(
            _error(403, "Not in the allowed models.", type=f"{who}_model_access_denied")
            for who in ("team", "user", "customer", "org", "project", "agent")
        ),
    ],
    ids=[
        "403",
        "401",
        "only the sentence",
        "inside a 200",
        "team",
        "user",
        "customer",
        "org",
        "project",
        "agent",
    ],
)
def test_a_good_key_goes_on_when_litellm_denies_one_model(answered: Answered) -> None:
    compatible = "byok-openai-compatible"
    run = _Run(("a", "b"), _always(a=answered, b=ANSWER), backend=compatible)
    none = _Run(("a", "b"), _always(a=answered, b=answered), backend=compatible)

    assert (run.called, run.answered_by) == (["a", "b"], "b")
    assert none.called == ["a", "b"]
    assert none.ended is not None
    assert "a: not offered to this key; b: not" in none.ended.failure_reason


@pytest.mark.parametrize(
    "answered",
    [
        _in_a_200(f"Unknown key {KEY}", code=400),
        _in_a_200(f"Unknown key {KEY}"),
        _in_a_200(f"Unknown key {KEY}", code=401),
        _error(400, f"Unknown key {KEY}"),
    ],
    ids=["400 inside a 200", "no code", "401 inside a 200", "400"],
)
def test_the_key_that_was_sent_is_never_shown(
    answered: Answered, caplog: pytest.LogCaptureFixture
) -> None:
    run = _Run(("a", "b"), _always(a=answered, b=answered))

    assert run.ended is not None
    assert KEY not in run.ended.model_dump_json()
    assert "HandlerInferenceIntent failed" in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize("code", [400, 401, 429, 502, None])
@pytest.mark.parametrize(("key", "rest"), HALF_KNOWN_KEYS, ids=["dot", "slash"])
def test_no_part_is_left_of_a_key_that_begins_like_a_known_one(
    key: str, rest: str, code: int | None, caplog: pytest.LogCaptureFixture
) -> None:
    said = _in_a_200(
        f"Unknown key {key}, bad header Bearer {key}", code=code, type=f"bad_{key}"
    )
    run = _Run(("a", "b"), _always(a=said, b=said), key=key)

    assert run.ended is not None
    assert rest not in run.ended.model_dump_json()
    assert run.limits
    assert rest not in "".join(run.limits)
    assert "HandlerInferenceIntent failed" in caplog.text
    assert rest not in caplog.text


#: Made-up keys with a sign that JSON can write in another way, each with a text in
#: which a server wrote it so. The last one is JSON inside a JSON text.
KEYS_THAT_JSON_REWRITES = {
    "slash": ("acme/41f7c2d9e0", r"acme\/41f7c2d9e0"),
    "plus": ("acme+41f7c2d9e0", r"acme\u002B41f7c2d9e0"),
    "quote": ('acme"41f7c2d9e0', r"acme\"41f7c2d9e0"),
    "backslash": ("acme\\41f7c2d9e0", r"acme\\41f7c2d9e0"),
    "twice": ("acme/41f7c2d9e0", r"acme\\\/41f7c2d9e0"),
}
KEY_OF_DIGITS = "4071" * 4


def _json_rewrites() -> list[Any]:
    return [
        pytest.param(
            key,
            (status, f'{{"error": {{"message": "limit for {written}"}}}}'),
            id=f"json {name} {status}",
        )
        for name, (key, written) in KEYS_THAT_JSON_REWRITES.items()
        for status in (429, 400, 503)
    ]


@pytest.mark.parametrize(
    ("key", "answered"),
    [
        *_json_rewrites(),
        pytest.param(
            KEY_OF_DIGITS,
            _in_a_200("rate limit reached", code=int(KEY_OF_DIGITS)),
            id="a number inside a 200",
        ),
        *(
            pytest.param(
                KEY,
                httpx.Response(
                    status, extensions={"reason_phrase": f"No {KEY}".encode()}
                ),
                id=f"the words of a {status}",
            )
            for status in (429, 503)
        ),
        *(
            pytest.param(
                KEY,
                httpx.Response(status, headers={"Retry-After": KEY}),
                id=f"Retry-After of a {status}",
            )
            for status in (429, 503)
        ),
        pytest.param(
            KEY,
            httpx.LocalProtocolError(f"Illegal header value b'Bearer {KEY} '"),
            id="a broken connection",
        ),
        pytest.param(KEY, httpx.ReadTimeout(f"No answer to {KEY}"), id="a timeout"),
    ],
)
def test_the_key_is_nowhere_in_what_the_cloud_keeps(
    key: str,
    answered: Answered,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The result, the limits, the log, and the error that is raised again with its cause."""
    raised: list[str] = []
    call = call_step.HandlerInferenceIntent._call_llm

    def watched(*args: Any, **kwargs: Any) -> Any:
        try:
            return call(*args, **kwargs)
        except Exception as exc:
            raised.append("".join(traceback.format_exception(exc)))
            raise

    monkeypatch.setattr(call_step.HandlerInferenceIntent, "_call_llm", watched)
    run = _Run(("a",), _always(a=answered), key=key)

    assert run.ended is not None
    assert raised
    assert run.limits
    assert "HandlerInferenceIntent failed" in caplog.text
    kept = {
        "result": run.ended.model_dump_json(),
        "limits": "".join(run.limits),
        "log": caplog.text,
        "error": "".join(raised),
    }
    assert [where for where, text in kept.items() if key[-10:] in text] == []


def test_a_key_that_is_a_word_of_our_own_sentence_changes_no_rule() -> None:
    refused = _in_a_200("This model does not support this parameter.", code=400)
    run = _Run(("a",), _always(a=refused), key=OUR_OWN_WORD)

    assert run.called == ["a"]
    assert run.ended is not None


@pytest.mark.parametrize(
    "answered",
    [
        _error(403, "You are out of credits", code="model_not_found"),
        _error(429, "Insufficient balance or no resource package. Please recharge."),
    ],
    ids=["with the code of a model", "only z.ai's sentence"],
)
def test_an_empty_balance_ends_the_task_whatever_stands_beside_it(
    answered: Answered,
) -> None:
    run = _Run(("a", "b"), _always(a=answered, b=ANSWER), backend="byok-glm-general")

    assert run.called == ["a"]
    assert run.ended is not None
    assert "not offered" not in run.ended.failure_reason


def test_a_403_that_names_no_model_still_ends_after_one_call() -> None:
    refused = _error(403, "Your project has been denied access.")
    run = _Run(("a", "b"), _always(a=refused, b=ANSWER))

    assert run.called == ["a"]
