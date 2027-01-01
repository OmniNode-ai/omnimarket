# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26688 AC13 and AC14: what onex says about a Z.AI key before it saves it.

AC13: a good key without credit is not called a wrong key.

Z.AI answers HTTP 429 with code 1113 when the account has no balance or resource
package (docs.z.ai/api-reference/api-code, read 2026-12-30). The plan check read
that as "this key is refused" and told the person to copy the key again.

What can go wrong, one test or row for each:

F1. A key that both addresses answer with 1113 is refused, or its text says that
    it was copied wrong.
F2. The person is not told that credit is missing.
F3. A Coding Plan key slips through: 1113 on the general address, and a normal
    answer (or a used-up window) on the Coding Plan address.
F4. The key is saved although the Coding Plan address gave no usable answer.
F5. A really wrong key (401, code 1000) is saved.
F6. "Too many requests" (1302) is read as "no credit".
F7. The cloud intake refuses the key, or saves it under another plan.
F2b. The last lines of ``onex models add`` or of the setup step name another cause,
    such as "rate limited, wait a minute", or show onex's own code for the cause. Or
    a provider that is really busy is said to miss credit.
F8. Z.AI says 1113 already for its model list, and the text says that Z.AI could
    not be reached.

AC14: a Coding Plan key is not used as a normal key. Z.AI marks such a key with
code 1315 (HTTP 429, same page). A key that answers normally can still be one: only
Z.AI's own console shows the kind (docs.z.ai/devpack/notice/api-key-management), so
the person is told.

F9.  A key that Z.AI marks with 1315, on either address, is saved, or its text is
     not the one for a Coding Plan key.
F10. The refusal waits for the Coding Plan address, which may not answer.
F11. A normal key is refused. That includes an older one that both addresses answer.
F12. The person is not told, before the key is saved, that only a Standard API Key
     may be used and why, by ``onex secret set`` or by ``onex models add``. Or another
     provider's key gets that sentence.

A plan that the person names (``--plan general_api``, or ``plan`` in the cloud) says
where the key goes. It does not say what kind of key it is.

F13. With a named plan Z.AI is not asked, so a key that it marks with 1315, or that
     answers only on the Coding Plan address, is saved.
F14. With a named plan the person is not told that credit is missing.
F15. A named plan no longer saves a key when Z.AI is busy or not reached. onex itself
     names ``--plan`` as the way out of that case.
F16. With a named plan the person reads that onex tries to find the plan, or that credit
     is missing although the address of that plan did not say so.

The stand-in for Z.AI sits below the real HTTP client: the model list, the
one-token request, the reading of the answer, the command and the cloud intake
are the shipped code. No request leaves this process.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from click.testing import CliRunner, Result
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from pydantic import SecretStr

from omnimarket.cli.cli_secret import models_group, secret_group
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_plan_detection import detect_byok_plan
from omnimarket.handlers.routing.byok_provider_backends import (
    ByokPlanNotPermittedError,
    resolve_byok_provider_backend,
)
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_plan,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_onex_setup import (
    StepFailedError,
    prove_model,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_onex_setup import (
    ModelOnexSetupRequest,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)
from omnimarket.projection.credential_publisher import (
    CredentialPlanUndeterminedError,
    ModelInferenceCredentialCreateRequest,
    register_inference_credential,
)

pytestmark = pytest.mark.unit

_KEY = "made-up-zai-key-0123456789"
_ROW = resolve_byok_provider_backend("glm")
assert _ROW is not None
#: The model that the catalogue itself offers for this provider.
_MODEL = _ROW.default_models[0]
_REF = "llm.glm.api_key"
_WHY_NOT_A_PLAN_KEY = (
    "A Coding Plan key may not be used here: Z.AI allows it only in the coding tools "
    "it supports."
)
_GENERAL = "/api/paas/v4"
_CODING = "/api/coding/paas/v4"
#: Taken at import, before the suite's fixture that refuses every list read.
_REAL_LIST_READ = byok_model_discovery.get_models_json

Answer = Callable[[httpx.Request], httpx.Response]


def _error(status: int, code: str) -> Answer:
    return lambda _request: httpx.Response(
        status, json={"error": {"code": code, "message": "words of the provider"}}
    )


def _answers(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, json={"choices": [{"message": {"role": "assistant", "content": "."}}]}
    )


def _lists_one_model(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"data": [{"id": _MODEL}]})


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("not reached", request=request)


NO_CREDIT = _error(429, "1113")
TOO_MANY = _error(429, "1302")
WRONG_KEY = _error(401, "1000")
PLAN_KEY = _error(429, "1315")


class FakeZai:
    """Both Z.AI addresses. Their model lists answer; each chat address as told."""

    def __init__(self) -> None:
        self.general: Answer = NO_CREDIT
        self.coding: Answer = NO_CREDIT
        self.models: Answer = _lists_one_model
        self.asked: list[str] = []

    def __call__(
        self, _transport: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        assert request.url.host == "api.z.ai", request.url
        assert request.headers["authorization"] == f"Bearer {_KEY}"
        path = request.url.path
        self.asked.append(path)
        if path.endswith("/models"):
            return self.models(request)
        chat = {
            f"{_GENERAL}/chat/completions": self.general,
            f"{_CODING}/chat/completions": self.coding,
        }[path]
        return chat(request)


@pytest.fixture
def zai(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeZai:
    fake = FakeZai()
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        lambda self, request: fake(self, request),
    )
    monkeypatch.setattr(byok_model_discovery, "get_models_json", _REAL_LIST_READ)
    # The curl transport of one Mac profile would not meet the stand-in.
    monkeypatch.setattr(transport, "uses_lan_curl_transport", lambda *_: False)
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: tmp_path / "delegation.sqlite",
    )
    return fake


def _secret_set(*options: str) -> Result:
    return CliRunner().invoke(
        secret_group, ["set", _REF, "--model", _MODEL, *options], input=f"{_KEY}\n"
    )


def _stored() -> list[str]:
    return asyncio.run(LocalByokCredentialStore().list_keys())


def _never_called_wrong(said: str) -> None:
    for words in ("copied", "copy the", "refused that key", "refused this key"):
        assert words not in said.lower(), said


# --- the plan check ---------------------------------------------------------


async def test_ac13_no_credit_on_both_addresses_is_a_general_key(zai: FakeZai) -> None:
    found = await detect_byok_plan("glm", _KEY)

    assert (found.outcome, found.plan) == ("no_credit", "general_api")
    assert found.model == _MODEL
    assert found.refused_plan is None
    assert [path for path in zai.asked if path.endswith("completions")] == [
        f"{_GENERAL}/chat/completions",
        f"{_CODING}/chat/completions",
    ]


@pytest.mark.parametrize(
    ("general", "coding", "outcome"),
    [
        pytest.param(NO_CREDIT, _answers, "not_permitted", id="F3-plan-key"),
        *(
            pytest.param(
                NO_CREDIT, _error(429, spent), "not_permitted", id=f"F3-{spent}"
            )
            for spent in ("1308", "1310", "1316", "1317")
        ),
        pytest.param(NO_CREDIT, _unreachable, "inconclusive", id="F4-unreachable"),
        pytest.param(NO_CREDIT, TOO_MANY, "inconclusive", id="F4-too-many"),
        pytest.param(NO_CREDIT, WRONG_KEY, "inconclusive", id="F4-refused-there"),
        pytest.param(WRONG_KEY, WRONG_KEY, "rejected", id="F5-wrong-key"),
        pytest.param(_error(403, "0"), _error(403, "0"), "rejected", id="F5-403"),
        pytest.param(WRONG_KEY, NO_CREDIT, "inconclusive", id="F5-only-plan-knows-it"),
        pytest.param(TOO_MANY, NO_CREDIT, "inconclusive", id="F6-general-too-many"),
        pytest.param(TOO_MANY, TOO_MANY, "inconclusive", id="F6-both-too-many"),
    ],
)
async def test_ac13_only_no_credit_on_both_addresses_gives_a_plan(
    zai: FakeZai, general: Answer, coding: Answer, outcome: str
) -> None:
    zai.general, zai.coding = general, coding

    found = await detect_byok_plan("glm", _KEY)

    assert (found.outcome, found.plan) == (outcome, None)


def _answers_with_an_error(_request: httpx.Request) -> httpx.Response:
    choices = [{"message": {"role": "assistant", "content": ""}}]
    return httpx.Response(200, json={"choices": choices, "error": {"code": "1113"}})


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(_error(200, "1113"), id="inside-a-200"),
        pytest.param(_error(400, "1113"), id="with-a-400"),
        pytest.param(_answers_with_an_error, id="next-to-choices"),
    ],
)
async def test_ac13_no_credit_is_read_by_its_code(zai: FakeZai, answer: Answer) -> None:
    zai.general = zai.coding = answer

    found = await detect_byok_plan("glm", _KEY)

    assert (found.outcome, found.plan) == ("no_credit", "general_api")


@pytest.mark.parametrize(
    ("general", "coding"),
    [
        pytest.param(PLAN_KEY, _answers, id="F9-general-marks-it"),
        pytest.param(PLAN_KEY, _unreachable, id="F10-plan-address-silent"),
        pytest.param(PLAN_KEY, NO_CREDIT, id="F10-plan-address-no-credit"),
        pytest.param(NO_CREDIT, PLAN_KEY, id="F9-plan-address-marks-it"),
        pytest.param(WRONG_KEY, PLAN_KEY, id="F9-only-plan-address-knows-it"),
        pytest.param(_error(200, "1315"), _unreachable, id="F9-inside-a-200"),
        pytest.param(_error(400, "1315"), _unreachable, id="F9-with-a-400"),
    ],
)
async def test_ac14_a_key_zai_marks_as_a_plan_key_is_refused(
    zai: FakeZai, general: Answer, coding: Answer
) -> None:
    zai.general, zai.coding = general, coding

    found = await detect_byok_plan("glm", _KEY)

    assert (found.outcome, found.plan) == ("not_permitted", None)
    assert found.refused_plan == "coding_plan"
    assert found.refusal_code == "BYOK_CODING_PLAN_NOT_PERMITTED"


async def test_ac14_a_key_both_addresses_answer_is_a_normal_key(zai: FakeZai) -> None:
    zai.general = zai.coding = _answers

    found = await detect_byok_plan("glm", _KEY)

    assert (found.outcome, found.plan) == ("detected", "general_api")


# --- the command ------------------------------------------------------------


def test_ac13_the_command_saves_the_key_and_says_credit_is_missing(
    zai: FakeZai,
) -> None:
    done = _secret_set()

    assert done.exit_code == 0, done.output
    assert resolve_local_byok_credential_plan("glm") == "general_api"
    assert _REF in _stored()
    assert "Z.AI accepted your key, but this account has no credit" in done.output
    _never_called_wrong(done.output)
    assert _KEY not in done.output


def test_ac13_the_command_saves_nothing_when_the_plan_address_is_not_reached(
    zai: FakeZai,
) -> None:
    zai.coding = _unreachable

    done = _secret_set()

    assert done.exit_code != 0
    assert _stored() == []
    assert "could not be reached" in done.output
    _never_called_wrong(done.output)


def test_ac13_a_model_list_that_says_no_credit_is_named_as_that(
    zai: FakeZai,
) -> None:
    """With no list the model cannot be checked, so the key is not saved."""
    zai.models = NO_CREDIT

    done = _secret_set()

    assert done.exit_code != 0
    assert _stored() == []
    assert "Z.AI says this account has no credit" in done.output
    assert "could not be reached" not in done.output
    _never_called_wrong(done.output)


def test_ac13_the_command_still_refuses_a_plan_key(zai: FakeZai) -> None:
    zai.coding = _answers

    done = _secret_set()

    assert done.exit_code != 0
    assert _stored() == []
    assert "Coding Plan" in done.output


def test_ac14_the_command_refuses_a_key_zai_marks_as_a_plan_key(zai: FakeZai) -> None:
    zai.general, zai.coding = PLAN_KEY, _unreachable

    done = _secret_set()

    assert done.exit_code != 0
    assert _stored() == []
    assert "That key is a z.ai GLM Coding Plan key" in done.output


@pytest.mark.parametrize("plan", [None, "general_api"])
def test_ac14_the_command_says_which_key_may_be_used_before_it_saves(
    zai: FakeZai, plan: str | None
) -> None:
    zai.general = _answers

    done = _secret_set(*(("--plan", plan) if plan else ()))

    assert done.exit_code == 0, done.output
    said = done.output.index("Create a Standard API Key")
    assert _WHY_NOT_A_PLAN_KEY in done.output
    assert said < done.output.index(f"Stored {_REF}")


def test_ac14_models_add_says_which_key_may_be_used_before_it_tests_it(
    zai: FakeZai, monkeypatch: pytest.MonkeyPatch
) -> None:
    zai.general = _answers

    said = _models_add(monkeypatch, "zai", _MODEL, RUN_TOO_MANY)

    assert _WHY_NOT_A_PLAN_KEY in said
    assert said.index("Create a Standard API Key") < said.index("Waiting for")


def test_ac14_models_add_does_not_say_it_for_opencode(
    zai: FakeZai, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = resolve_byok_provider_backend("opencode")
    assert row is not None
    model = row.default_models[0]
    monkeypatch.setattr(
        httpx.HTTPTransport,
        "handle_request",
        lambda _self, _request: httpx.Response(200, json={"data": [{"id": model}]}),
    )

    said = _models_add(monkeypatch, "opencode", model, RUN_TOO_MANY)

    assert "Coding Plan" not in said
    assert "Standard API Key" not in said


def test_ac14_only_the_hint_of_zai_speaks_of_a_plan_key() -> None:
    offered = setup_provider_traits().offered()

    assert len(offered) == 10
    assert [p.provider for p in offered if "Coding Plan" in p.hint] == ["glm"]
    assert [p.provider for p in offered if "Standard API Key" in p.hint] == ["glm"]


def test_ac13_the_command_still_refuses_a_wrong_key(zai: FakeZai) -> None:
    zai.general = zai.coding = WRONG_KEY

    done = _secret_set()

    assert done.exit_code != 0
    assert _stored() == []
    assert "Check that you copied the whole key" in done.output
    assert "no credit" not in done.output


def test_ac13_a_key_with_credit_is_not_told_that_credit_is_missing(
    zai: FakeZai,
) -> None:
    zai.general = _answers

    done = _secret_set()

    assert done.exit_code == 0, done.output
    assert "Detected plan: general_api." in done.output
    assert "no credit" not in done.output


def _delegate_ends_with(
    failure_class: str,
    code: str,
    error: str,
    *,
    status: int = 429,
    why: str = "every_rung_rate_limited",
) -> tuple[int, str, str]:
    """What the ``onex delegate --json`` child gave on 2026-12-30 for a 429 of Z.AI.

    Taken from a real child against a stand-in, less the fields that nobody reads here.
    The run says "rate limited" for each 429; only the attempt knows the cause.
    """
    terminal = {
        "status": "failed",
        "terminal_failure_cause": "returned_to_caller",
        "terminal_failure_reason": why,
        "provider": f"https://api.z.ai{_GENERAL}/chat/completions",
        "model_name": _MODEL,
        "error_message": f"no model you chose finished the task; {error}",
        "attempts": [
            {
                "model_id": _MODEL,
                "failure_class": failure_class,
                "http_status": status,
                "provider_code": code,
                "error_message": error,
            }
        ],
    }
    envelope = {
        "status": "failed",
        "exit_code": 1,
        "result": {"workflow_result": "failed", "terminal_payload": terminal},
    }
    said = "No model answered: the provider is limiting requests right now."
    return 1, json.dumps(envelope) + "\n", said


RUN_WITHOUT_CREDIT = _delegate_ends_with(
    "provider_billing",
    "1113",
    f"PROVIDER_BILLING (HTTP 429 for model {_MODEL!r}): The provider refused on "
    "your account's billing.",
)
#: Another provider's answer for the same cause, such as OpenRouter's.
RUN_PAYMENT_REQUIRED = _delegate_ends_with(
    "provider_billing",
    "402",
    f"PROVIDER_BILLING (HTTP 402 for model {_MODEL!r}): The provider refused on "
    "your account's billing.",
    status=402,
    why="every_rung_failed",
)
RUN_TOO_MANY = _delegate_ends_with(
    "rate_limited", "1302", f"RATE_LIMITED (HTTP 429 for model {_MODEL!r})"
)


def _models_add(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    model: str,
    run: tuple[int, str, str],
) -> str:
    """What ``onex models add`` prints when its one test of the key ends with ``run``."""
    monkeypatch.setattr(
        handler_model_setup, "run_pinned_delegation", lambda *_args, **_kw: run
    )
    done = CliRunner().invoke(
        models_group, ["add", provider, "--model", model], input=f"{_KEY}\n"
    )
    assert done.exit_code == 1
    assert f"Waiting for {model} to answer" in done.output, done.output
    return done.output


@pytest.mark.parametrize(
    "run",
    [
        pytest.param(RUN_WITHOUT_CREDIT, id="1113-with-a-429"),
        pytest.param(RUN_PAYMENT_REQUIRED, id="a-402"),
    ],
)
def test_ac13_models_add_ends_with_the_missing_credit(
    zai: FakeZai, monkeypatch: pytest.MonkeyPatch, run: tuple[int, str, str]
) -> None:
    """``models add`` tests each key once and keeps none that fails (OMN-26620 AC52)."""
    said = _models_add(monkeypatch, "glm", _MODEL, run)

    assert _stored() == []
    assert "Z.AI accepted your key, but this account has no credit" in said
    cause, closing = said.strip().splitlines()[-2:]
    assert cause.endswith(f"{_MODEL}: Z.AI says this account has no credit.")
    assert closing == (
        "Nothing was saved. Add credit with the provider, then run onex models add "
        "glm again."
    )
    _never_called_wrong(said)


def test_ac13_models_add_still_says_when_the_provider_is_busy(
    zai: FakeZai, monkeypatch: pytest.MonkeyPatch
) -> None:
    zai.general = _answers

    said = _models_add(monkeypatch, "glm", _MODEL, RUN_TOO_MANY)

    assert "(rate limited)" in said
    assert "credit" not in said


def test_ac13_the_setup_step_names_the_missing_credit(
    zai: FakeZai, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        handler_model_setup,
        "run_pinned_delegation",
        lambda *_args, **_kw: RUN_WITHOUT_CREDIT,
    )

    with pytest.raises(StepFailedError) as stopped:
        prove_model(
            ModelOnexSetupRequest(
                provider="glm", model=_MODEL, key=SecretStr(_KEY), onex_home=tmp_path
            )
        )

    said = str(stopped.value)
    assert "this account has no credit. Add credit with the provider" in said
    for words in ("throttl", "busy", "PROVIDER_BILLING", "HTTP"):
        assert words not in said, said


# --- a plan that the person names -------------------------------------------

#: Z.AI's two answers that mean "a Coding Plan key", the general address first.
_PLAN_KEYS = [
    pytest.param(PLAN_KEY, _unreachable, id="general-marks-it"),
    pytest.param(NO_CREDIT, PLAN_KEY, id="plan-address-marks-it"),
    pytest.param(NO_CREDIT, _answers, id="only-the-plan-address-answers"),
]
_NO_CLEAR_ANSWER = [
    pytest.param(TOO_MANY, TOO_MANY, id="too-many-requests"),
    pytest.param(_unreachable, _unreachable, id="not-reached"),
    pytest.param(NO_CREDIT, _unreachable, id="plan-address-not-reached"),
]


@pytest.mark.parametrize(("general", "coding"), _PLAN_KEYS)
def test_ac14_a_named_plan_does_not_save_a_plan_key(
    zai: FakeZai, general: Answer, coding: Answer
) -> None:
    zai.general, zai.coding = general, coding

    done = _secret_set("--plan", "general_api")

    assert done.exit_code != 0, done.output
    assert _stored() == []
    assert "That key is a z.ai GLM Coding Plan key" in done.output


@pytest.mark.parametrize(
    "coding",
    [
        pytest.param(NO_CREDIT, id="both-addresses-say-it"),
        pytest.param(_unreachable, id="plan-address-not-reached"),
        pytest.param(WRONG_KEY, id="plan-address-refuses-the-key"),
    ],
)
def test_ac13_a_named_plan_says_that_credit_is_missing(
    zai: FakeZai, coding: Answer
) -> None:
    zai.coding = coding

    done = _secret_set("--plan", "general_api")

    assert done.exit_code == 0, done.output
    assert _REF in _stored()
    assert "Z.AI accepted your key, but this account has no credit" in done.output
    _never_called_wrong(done.output)


@pytest.mark.parametrize(("general", "coding"), _NO_CLEAR_ANSWER)
def test_ac14_a_named_plan_still_saves_when_zai_gives_no_clear_answer(
    zai: FakeZai, general: Answer, coding: Answer
) -> None:
    zai.general, zai.coding = general, coding

    done = _secret_set("--plan", "general_api")

    assert done.exit_code == 0, done.output
    assert resolve_local_byok_credential_plan("glm") == "general_api"
    assert _REF in _stored()


@pytest.mark.parametrize(
    ("general", "coding"),
    [
        pytest.param(_answers, NO_CREDIT, id="a-normal-key"),
        pytest.param(TOO_MANY, TOO_MANY, id="too-many-requests"),
        pytest.param(_unreachable, _unreachable, id="not-reached"),
        pytest.param(WRONG_KEY, NO_CREDIT, id="only-the-plan-address-says-it"),
    ],
)
def test_ac13_a_named_plan_says_only_what_the_general_address_said(
    zai: FakeZai, general: Answer, coding: Answer
) -> None:
    zai.general, zai.coding = general, coding

    done = _secret_set("--plan", "general_api")

    assert done.exit_code == 0, done.output
    assert "no credit" not in done.output
    assert "find what kind of key it is" in done.output


# --- the cloud intake -------------------------------------------------------


async def _register(
    store: AsyncMock, bus: AsyncMock, plan: str | None = None
) -> str | None:
    saved = await register_inference_credential(
        ModelInferenceCredentialCreateRequest(
            name="k", provider="glm", key_value=_KEY, models=[_MODEL], plan=plan
        ),
        tenant_id="t1",
        secret_store=store,
        event_bus=bus,
    )
    return saved.plan


async def test_ac13_the_cloud_intake_saves_the_key_as_general_api(
    zai: FakeZai,
) -> None:
    store, bus = AsyncMock(), AsyncMock(spec=EventBusKafka)

    assert await _register(store, bus) == "general_api"

    store.set_secret.assert_awaited_once()
    payload = bus.publish_envelope.await_args.args[0].payload
    assert payload.metadata["plan"] == "general_api"


@pytest.mark.parametrize(
    ("general", "coding", "refusal"),
    [
        pytest.param(NO_CREDIT, _answers, ByokPlanNotPermittedError, id="plan-key"),
        pytest.param(
            NO_CREDIT, _unreachable, CredentialPlanUndeterminedError, id="unreachable"
        ),
        pytest.param(
            WRONG_KEY, WRONG_KEY, CredentialPlanUndeterminedError, id="wrong-key"
        ),
        pytest.param(
            PLAN_KEY, _unreachable, ByokPlanNotPermittedError, id="AC14-marked"
        ),
    ],
)
async def test_ac13_the_cloud_intake_still_saves_no_other_key(
    zai: FakeZai, general: Answer, coding: Answer, refusal: type[Exception]
) -> None:
    zai.general, zai.coding = general, coding
    store, bus = AsyncMock(), AsyncMock(spec=EventBusKafka)

    with pytest.raises(refusal):
        await _register(store, bus)

    store.set_secret.assert_not_awaited()
    bus.publish_envelope.assert_not_awaited()


@pytest.mark.parametrize(("general", "coding"), _PLAN_KEYS)
async def test_ac14_the_cloud_saves_no_plan_key_under_a_named_plan(
    zai: FakeZai, general: Answer, coding: Answer
) -> None:
    zai.general, zai.coding = general, coding
    store, bus = AsyncMock(), AsyncMock(spec=EventBusKafka)

    with pytest.raises(ByokPlanNotPermittedError):
        await _register(store, bus, "general_api")

    store.set_secret.assert_not_awaited()
    bus.publish_envelope.assert_not_awaited()


@pytest.mark.parametrize(
    ("general", "coding"),
    [*_NO_CLEAR_ANSWER, pytest.param(_answers, _answers, id="a-normal-key")],
)
async def test_ac14_the_cloud_still_saves_under_a_named_plan(
    zai: FakeZai, general: Answer, coding: Answer
) -> None:
    zai.general, zai.coding = general, coding
    store, bus = AsyncMock(), AsyncMock(spec=EventBusKafka)

    assert await _register(store, bus, "general_api") == "general_api"

    store.set_secret.assert_awaited_once()
