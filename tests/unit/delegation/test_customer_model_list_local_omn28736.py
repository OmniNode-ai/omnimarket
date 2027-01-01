# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28736: a task on the user's own computer uses their whole model list.

The local half of ``test_customer_model_list_omn28736``: a real local run on a
real stored key, with only the provider's HTTP answers prepared. The ladder has
house rungs after the customer's key, so a run that leaves the key is seen.
"""

from __future__ import annotations

import json
import logging
from itertools import chain
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest

from omnimarket.inference import local_byok_credential_adapter as credentials
from omnimarket.inference.secret_store_resolver import (
    resolve_api_key_with_source_loop_safe,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    transport,
)
from tests.chains.local.harness import (
    house_openrouter_rung,
    run_local_delegation,
    use_local_store,
)
from tests.chains.local.test_chain_l6_typed_credential_refusals_omn18698 import (
    _ladder_with_every_successor,
)
from tests.test_omn20157_byok_model_discovery_and_typed_refusals import (
    KEY,
    SUCCESSOR_URL,
    FakeProvider,
    _bind_effect,
    _request,
    _row,
)
from tests.unit.delegation.test_customer_model_list_omn28736 import (
    HALF_KNOWN_KEYS,
    OUR_OWN_WORD,
)

pytestmark = pytest.mark.unit

FIRST, SECOND, THIRD = "vendor/first", "vendor/second", "vendor/third"


#: A status, or a status and the body that the provider writes with it, or a whole
#: response of its own, or what a broken connection raises.
Answered = int | tuple[int, dict[str, Any]] | httpx.Response | Exception


class _Provider(FakeProvider):
    """The fake provider, which can also answer with a body of its own."""

    def response(
        self, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        if url == SUCCESSOR_URL:
            return super().response(url, payload, headers)
        said: Answered | None = next(self.statuses, None)
        if said is None:
            self.calls.append((url, payload["model"]))
            raise AssertionError("one call more than the test prepared")
        if isinstance(said, int):
            self.statuses = chain([said], self.statuses)
            return super().response(url, payload, headers)
        self.calls.append((url, payload["model"]))
        if isinstance(said, Exception):
            raise said
        if isinstance(said, httpx.Response):
            said.request = httpx.Request("POST", url)
            return said
        status, body = said
        return httpx.Response(status, request=httpx.Request("POST", url), json=body)


@pytest.fixture(autouse=True)
def _no_health_check_of_a_real_host(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every host counts as reachable without a question, except the next house rung."""
    monkeypatch.setattr(
        effect, "_is_endpoint_healthy", lambda url: url != SUCCESSOR_URL
    )


async def _no_wait(_seconds: float) -> None:
    """The provider row waits 20 s before it asks a busy model again."""


async def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    statuses: list[Any],
    models: tuple[str, ...] = (FIRST, SECOND, THIRD),
    provider_name: str = "openrouter",
    key: str = KEY,
    file_tools_root: Path | None = None,
) -> tuple[ModelDelegateSkillResponse, FakeProvider]:
    _bind_effect(monkeypatch, [])
    provider = _Provider(statuses)
    monkeypatch.setattr(transport, "post_chat_completion", provider.post)
    db_path = use_local_store(monkeypatch, tmp_path)
    monkeypatch.setattr(
        effect,
        "resolve_api_key_with_source_loop_safe",
        resolve_api_key_with_source_loop_safe,
    )
    credentials.register_local_byok_credential(
        provider_name,
        key,
        models=models,
        model_chosen_by="customer",
        db_path=db_path,
    )
    _ladder_with_every_successor(
        monkeypatch,
        first_rung=house_openrouter_rung(monkeypatch),
        next_rung_url=SUCCESSOR_URL,
    )
    response = await run_local_delegation(
        prompt="write a function that parses a semver string",
        db_path=db_path,
        correlation_id=uuid4(),
        # No pin: a pinned run never moves, on any failure.
        backend_id=None,
        sleep=_no_wait,
        file_tools_root=file_tools_root,
    )
    return response, provider


def _on_the_key(provider: FakeProvider, provider_name: str = "openrouter") -> list[str]:
    url = _row(provider_name).endpoint_url
    assert all(called == url for called, _ in provider.calls), (
        "the task left the customer's own key"
    )
    return [model for _, model in provider.calls]


async def test_two_models_not_offered_then_the_third_is_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    response, provider = await _run(monkeypatch, tmp_path, [404, 404, 200, 200, 200])

    assert _on_the_key(provider)[:3] == [FIRST, SECOND, THIRD]
    attempts = response.attempts
    assert [a.model_id for a in attempts][:3] == [FIRST, SECOND, THIRD]
    assert [a.failure_class for a in attempts[:2]] == ["provider_model_not_found"] * 2


async def test_every_model_not_offered_calls_each_one_once_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    response, provider = await _run(monkeypatch, tmp_path, [404, 404, 404])

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST, SECOND, THIRD]
    reason = response.error_message or ""
    for model in (FIRST, SECOND, THIRD):
        assert f"{model}: not offered to this key" in reason


async def test_a_busy_first_model_keeps_its_retries_and_the_404_after_it_is_asked_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    budget = _row("openrouter").max_retries
    response, provider = await _run(
        monkeypatch, tmp_path, [503] * (budget + 1) + [404], models=(FIRST, SECOND)
    )

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST] * (budget + 1) + [SECOND]


async def test_a_model_that_was_busy_once_answers_and_no_other_is_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    response, provider = await _run(monkeypatch, tmp_path, [503, 200])

    assert _on_the_key(provider) == [FIRST, FIRST]
    assert response.status == "completed", response.error_message
    assert [(a.model_id, a.failure_class) for a in response.attempts] == [
        (FIRST, "model_unavailable"),
        (FIRST, None),
    ]


async def test_a_model_removed_from_the_list_during_the_task_is_not_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The person takes the second model off the list while the first one is asked."""
    answer = _Provider.response

    def remove_the_second(
        self: _Provider, url: str, payload: dict[str, Any], headers: dict[str, str]
    ) -> httpx.Response:
        if payload["model"] == FIRST:
            credentials.register_local_byok_credential(
                "openrouter",
                KEY,
                models=(FIRST, THIRD),
                model_chosen_by="customer",
            )
        return answer(self, url, payload, headers)

    monkeypatch.setattr(_Provider, "response", remove_the_second)
    response, provider = await _run(monkeypatch, tmp_path, [404, 200])

    assert _on_the_key(provider) == [FIRST, THIRD]
    assert response.status == "completed", response.error_message


async def test_the_last_reason_names_a_refused_and_a_busy_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    budget = _row("openrouter").max_retries
    response, provider = await _run(
        monkeypatch, tmp_path, [404] + [503] * (budget + 1), models=(FIRST, SECOND)
    )

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST] + [SECOND] * (budget + 1)
    reason = response.error_message or ""
    assert f"{FIRST}: not offered to this key" in reason
    assert f"{SECOND}: busy" in reason


@pytest.mark.parametrize("status", [401, 403, 402], ids=["key", "account", "balance"])
async def test_a_refused_key_or_account_or_an_empty_balance_ends_after_one_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, status: int
) -> None:
    response, provider = await _run(monkeypatch, tmp_path, [status])

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST]


async def test_only_the_busy_model_uses_the_repeats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The same end as in the cloud: too long, a refused request, then busy once."""
    response, provider = await _run(
        monkeypatch, tmp_path, [413, 400, 503, 200, 200, 200]
    )

    assert _on_the_key(provider)[:4] == [FIRST, SECOND, THIRD, THIRD]
    assert [a.model_id for a in response.attempts][:3] == [FIRST, SECOND, THIRD]


async def test_the_last_reason_uses_the_same_words_as_the_cloud(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    response, provider = await _run(monkeypatch, tmp_path, [400, 404, 413])

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST, SECOND, THIRD]
    reason = response.error_message or ""
    assert f"{FIRST}: it refused this request" in reason
    assert f"{SECOND}: not offered to this key" in reason
    assert f"{THIRD}: the task is too long for it" in reason


@pytest.mark.parametrize(
    ("statuses", "models"),
    [
        ([400], (FIRST,)),
        ([400, 400], (FIRST, SECOND)),
        ([404, 400], (FIRST, SECOND)),
    ],
    ids=["the only model", "two models", "after one not offered"],
)
async def test_a_refused_request_is_sent_once_to_the_last_model_too(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    statuses: list[int],
    models: tuple[str, ...],
) -> None:
    response, provider = await _run(monkeypatch, tmp_path, statuses, models)

    assert response.status == "failed"
    assert _on_the_key(provider) == list(models)


def _error(message: str, **error: object) -> dict[str, Any]:
    return {"error": {"message": message, **error}}


@pytest.mark.parametrize(
    ("provider_name", "refused"),
    [
        ("openai", (403, _error("Project p may not use it", code="model_not_found"))),
        ("openrouter", (403, _error("This model is not available in your region."))),
        ("glm", (429, _error("Your plan does not yet include it", code="1311"))),
        ("glm", (400, _error("Unknown Model", code="1211"))),
        # A LiteLLM server and a good key. "API key" and "invalid" are not about the key.
        (
            "openrouter",
            (
                403,
                _error(
                    "The requested model 'a' is not available for this API key, or the "
                    "model name is invalid.",
                    type="key_model_access_denied",
                ),
            ),
        ),
        (
            "openrouter",
            (401, _error("key not allowed", type="key_model_access_denied")),
        ),
    ],
    ids=["openai", "openrouter", "z.ai plan", "z.ai", "litellm 403", "litellm 401"],
)
async def test_a_model_this_key_may_not_use_is_passed_by(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider_name: str,
    refused: Answered,
) -> None:
    response, provider = await _run(
        monkeypatch, tmp_path, [refused, refused], (FIRST, SECOND), provider_name
    )

    assert response.status == "failed"
    assert _on_the_key(provider, provider_name) == [FIRST, SECOND]
    assert f"{FIRST}: not offered to this key" in (response.error_message or "")


@pytest.mark.parametrize("models", [(FIRST,), (FIRST, SECOND)], ids=["one", "two"])
async def test_a_refused_request_inside_a_200_is_sent_once_to_each_model(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, models: tuple[str, ...]
) -> None:
    refused = (200, _error("This parameter is not known", code=400))
    response, provider = await _run(
        monkeypatch, tmp_path, [refused] * len(models), models
    )

    assert response.status == "failed"
    assert _on_the_key(provider) == list(models)
    if len(models) == 2:
        reason = response.error_message or ""
        assert f"{FIRST}: it refused this request" in reason


async def test_a_word_in_an_error_inside_a_200_does_not_make_a_refused_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    busy = (200, _error("too many keys in flight, try again"))
    _, provider = await _run(monkeypatch, tmp_path, [busy, 200, 200, 200], (FIRST,))

    assert _on_the_key(provider)[:2] == [FIRST, FIRST]


#: A made-up key whose form is no provider's, so only the exact value tells it.
UNKNOWN_FORM = "acme.customer.41f7c2d9e0"


@pytest.mark.parametrize(
    "answered",
    [
        (200, _error(f"Unknown key {UNKNOWN_FORM}", code=400)),
        (200, _error(f"Unknown key {UNKNOWN_FORM}")),
        (200, _error(f"Unknown key {UNKNOWN_FORM}", code=401)),
        (400, _error(f"Unknown key {UNKNOWN_FORM}")),
    ],
    ids=["400 inside a 200", "no code", "401 inside a 200", "400"],
)
async def test_the_key_that_was_sent_is_never_shown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    answered: Answered,
) -> None:
    recorded: list[str] = []
    monkeypatch.setattr(
        port.EmitEffectQuotaObservationSink,
        "emit",
        lambda _self, seen: recorded.append(seen.model_dump_json()),
    )
    response, provider = await _run(
        monkeypatch, tmp_path, [answered] * 9, (FIRST,), key=UNKNOWN_FORM
    )

    assert response.status == "failed"
    assert set(_on_the_key(provider)) == {FIRST}
    assert UNKNOWN_FORM not in response.model_dump_json()
    assert UNKNOWN_FORM not in caplog.text
    assert recorded
    assert UNKNOWN_FORM not in "".join(recorded)


@pytest.mark.parametrize("code", [400, 401, 429, 502, None])
@pytest.mark.parametrize(("key", "rest"), HALF_KNOWN_KEYS, ids=["dot", "slash"])
async def test_no_part_is_left_of_a_key_that_begins_like_a_known_one(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    key: str,
    rest: str,
    code: int | None,
) -> None:
    limits: list[str] = []
    monkeypatch.setattr(
        port.EmitEffectQuotaObservationSink,
        "emit",
        lambda _self, seen: limits.append(seen.model_dump_json()),
    )
    said = _error(
        f"Unknown key {key}, bad header Bearer {key}", code=code, type=f"bad_{key}"
    )
    response, _ = await _run(
        monkeypatch, tmp_path, [(200, said)] * 9, (FIRST,), key=key
    )

    assert response.status == "failed"
    assert rest not in response.model_dump_json()
    assert limits
    assert rest not in "".join(limits)
    assert rest not in caplog.text


async def test_a_key_that_is_a_word_of_our_own_sentence_changes_no_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused = (200, _error("This model does not support this parameter.", code=400))
    response, provider = await _run(
        monkeypatch, tmp_path, [refused] * 9, (FIRST,), key=OUR_OWN_WORD
    )

    assert response.status == "failed"
    assert _on_the_key(provider) == [FIRST]


#: Every field of an error in which a server can repeat the key, and two odd forms.
_PLACES: dict[str, dict[str, Any]] = {
    "code": {"code": UNKNOWN_FORM},
    "part of the code": {"code": f"bad-{UNKNOWN_FORM}-limit"},
    "masked in the code": {"code": f"{UNKNOWN_FORM[:4]}****{UNKNOWN_FORM[-4:]}"},
    "status": {"status": UNKNOWN_FORM},
    "type": {"type": UNKNOWN_FORM},
    "message": {"message": f"rate limit for {UNKNOWN_FORM}"},
    "metadata": {
        "metadata": {"error_type": UNKNOWN_FORM, "limit_source": UNKNOWN_FORM}
    },
    "list in the code": {"code": [UNKNOWN_FORM]},
    "name in the code": {"code": {UNKNOWN_FORM: 1}},
}


async def _everything_kept(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    answered: Answered,
    key: str = UNKNOWN_FORM,
) -> dict[str, str]:
    """The record of the limits, the result with its reason, and the log of one run."""
    limits: list[str] = []
    monkeypatch.setattr(
        port.EmitEffectQuotaObservationSink,
        "emit",
        lambda _self, seen: limits.append(seen.model_dump_json()),
    )
    caplog.set_level(logging.DEBUG)
    response, provider = await _run(
        monkeypatch, tmp_path, [answered] * 9, (FIRST,), key=key
    )
    assert response.status == "failed"
    assert set(_on_the_key(provider)) == {FIRST}
    assert limits
    return {
        "limits": "".join(limits),
        "result": response.model_dump_json(),
        "log": caplog.text,
    }


@pytest.mark.parametrize("place", _PLACES)
@pytest.mark.parametrize("status", [429, 400, 503, 200])
async def test_no_field_of_an_error_brings_the_key_into_what_is_kept(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    status: int,
    place: str,
) -> None:
    said = {"message": "rate limit reached", **_PLACES[place]}
    kept = await _everything_kept(
        monkeypatch, tmp_path, caplog, (status, {"error": said})
    )

    shown = [UNKNOWN_FORM, f"{UNKNOWN_FORM[:4]}****"]
    assert [where for where, text in kept.items() if any(s in text for s in shown)] == (
        []
    )


@pytest.mark.parametrize("status", [429, 200])
async def test_a_key_of_digits_that_comes_back_as_a_number_is_cut_out(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    status: int,
) -> None:
    key = "4071" * 4
    kept = await _everything_kept(
        monkeypatch,
        tmp_path,
        caplog,
        (status, _error("rate limit reached", code=int(key))),
        key,
    )

    assert [where for where, text in kept.items() if key in text] == []


@pytest.mark.parametrize(
    "answered",
    [
        httpx.Response(302, headers={"Location": f"https://x.test/{UNKNOWN_FORM}"}),
        httpx.Response(
            503, extensions={"reason_phrase": f"No {UNKNOWN_FORM}".encode()}
        ),
        httpx.RemoteProtocolError(f"illegal status line: {UNKNOWN_FORM}"),
        RuntimeError(f"malformed output: {UNKNOWN_FORM}"),
    ],
    ids=["address of a redirect", "words of the status", "broken answer", "other"],
)
async def test_no_text_outside_the_body_brings_the_key_into_what_is_kept(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    answered: Answered,
) -> None:
    kept = await _everything_kept(monkeypatch, tmp_path, caplog, answered)

    assert [where for where, text in kept.items() if UNKNOWN_FORM in text] == []


@pytest.mark.parametrize("sign", ["/", '"', "\\", "+"])
@pytest.mark.parametrize("status", [429, 503])
async def test_a_key_that_json_writes_in_another_way_is_cut_out(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    status: int,
    sign: str,
) -> None:
    """The text of an HTTP error is kept as the server wrote it: PHP writes ``\\/`` for a
    slash and .NET writes ``\\u002B`` for a plus."""
    key = sign.join(["acme", "customer", "41f7c2d9e0"])
    written = json.dumps(_error("rate limit for " + key, code=key))
    written = written.replace("/", "\\/").replace("+", "\\u002B")
    kept = await _everything_kept(
        monkeypatch, tmp_path, caplog, httpx.Response(status, text=written), key
    )

    assert [where for where, text in kept.items() if "41f7c2d9e0" in text] == []


#: Z.AI's answer when the plan is used up: a number, a sentence with the time, a reset.
_USED_UP = "Usage limit reached. Your limit will reset at 2099-08-30 20:32:52"


def _observed(message: str, **more: Any) -> tuple[Any, Any]:
    """What a call that hands over the provider's raw words gets back."""
    return effect.HandlerLlmDelegationCall()._observe_quota(
        _request(),
        _row("glm").endpoint_url,
        succeeded=False,
        latency_ms=0,
        error_message=message,
        http_status=429,
        **more,
    )


def test_the_rule_for_a_limit_is_the_same_when_the_key_stands_beside_it() -> None:
    said = _error(f"{_USED_UP} for {UNKNOWN_FORM}", code=1310)
    seen, verdict = _observed("busy", body=said, sent_keys=(UNKNOWN_FORM,))
    _, plain = _observed("busy", body=_error(_USED_UP, code=1310), sent_keys=())

    assert plain.provider_code == "1310"
    assert (verdict.disposition, verdict.provider_code, verdict.disabled_until) == (
        plain.disposition,
        plain.provider_code,
        plain.disabled_until,
    )
    assert UNKNOWN_FORM not in seen.model_dump_json()


def test_a_body_without_the_key_stays_as_the_provider_sent_it() -> None:
    body = {
        "error": {
            "code": 1310,
            "message": "risk" + "-free-models-per-day-high-balance",
            "param": None,
            "details": [{"retryDelay": "37s", "final": False, "limit": 1.5}],
        }
    }

    cut = effect.SENT_KEY_REMOVAL.cut(body, (UNKNOWN_FORM,))
    assert repr(cut) == repr(body)


def test_a_new_call_cannot_forget_the_key() -> None:
    """The raw words of the provider are safe, and leaving out the keys is an error."""
    seen, _ = effect.HandlerLlmDelegationCall()._observe_quota(
        _request(),
        _row("glm").endpoint_url,
        sent_keys=(UNKNOWN_FORM,),
        succeeded=False,
        latency_ms=0,
        error_message=f"Unknown key {UNKNOWN_FORM}",
    )
    assert seen is not None
    assert "Unknown key" in (seen.reason or "")
    assert UNKNOWN_FORM not in seen.model_dump_json()

    with pytest.raises(TypeError, match="sent_keys"):
        _observed("busy")
