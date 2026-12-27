# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""EvaluatorDharma against recorded Dharma responses (OMN-20088)."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from omnimarket.nodes.node_trajectory_evaluation_effect.evaluators.evaluator_dharma import (
    INSTRUCTIONS,
    EvaluatorDharma,
)
from omnimarket.nodes.node_trajectory_evaluation_effect.models.model_dharma import (
    TASK_MAX_CHARS,
)
from omnimarket.nodes.node_trajectory_evaluation_effect.models.model_trajectory_evaluation import (
    ModelEvaluatorRetry,
)
from omnimarket.nodes.node_trajectory_evaluation_effect.protocols import (
    EvaluatorError,
    EvaluatorRateLimitedError,
    EvaluatorRejectedError,
    EvaluatorTransportError,
    ModelEvaluatorSubmission,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "dharma"
TOKEN = "test-token-not-real-0123456789"
ORG = "org_fixture"
BASE = "https://dharma.example.test"
CAMPAIGNS = f"/api/orgs/{ORG}/managed-evals/campaigns"
# The key whose derived campaign name the recorded BLOCK campaign carries.
RECORDED_KEY = "onex-eval-full-763c3857-4cb0-4c00-9967-c8d3eb50eb1e"
RECORDED_ID = "e0abc39a-bae5-4690-bc71-70aeabf01c1f"
RETRY = ModelEvaluatorRetry(max_retries=3, backoff_seconds=1, max_wait_seconds=30)
EMPTY_LIST: dict[str, Any] = {
    "ok": True,
    "productScope": "evaluation_runs",
    "campaigns": [],
    "sessions": [],
    "tasks": [],
    "results": [],
}


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Dharma:
    """MockTransport that records requests and answers by method."""

    def __init__(
        self,
        *,
        get: Callable[[httpx.Request], httpx.Response] | None = None,
        post: Callable[[httpx.Request], httpx.Response] | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self._get = get or (lambda _r: httpx.Response(200, json=EMPTY_LIST))
        self._post = post or (
            lambda _r: httpx.Response(201, json=fixture("launch_201.json"))
        )

    def evaluator(self) -> EvaluatorDharma:
        def _handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return (self._post if request.method == "POST" else self._get)(request)

        return EvaluatorDharma(
            base_url=BASE,
            org_id=ORG,
            token=SecretStr(TOKEN),
            transport=httpx.MockTransport(_handle),
            sleep=self._sleep,
            retry=RETRY,
        )

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)

    @property
    def posts(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == "POST"]


def submission(**overrides: Any) -> ModelEvaluatorSubmission:
    fields: dict[str, Any] = {
        "idempotency_key": "onex-eval-full-00000000-0000-4000-8000-000000000001",
        "content_mode": "full",
        "prompt_text": "Write add(a, b) returning a + b.",
        "response_text": "def add(a, b):\n    return a - b\n",
    }
    fields.update(overrides)
    return ModelEvaluatorSubmission.model_validate(fields)


def reply(status: int, name: str | None = None, **kw: Any) -> Callable[..., Any]:
    return lambda _r: httpx.Response(status, json=fixture(name) if name else None, **kw)


# -- submit ------------------------------------------------------------------


async def test_submit_looks_up_then_launches_one_campaign() -> None:
    dharma = Dharma()
    receipt = await dharma.evaluator().submit(submission())
    assert receipt.receipt_id == fixture("launch_201.json")["campaignId"]
    assert receipt.duplicate is False
    lookup, launch = dharma.requests
    assert lookup.method == "GET"
    assert lookup.url.path == CAMPAIGNS
    assert lookup.url.params["limit"] == "100"
    assert launch.method == "POST"
    assert launch.url.path == CAMPAIGNS
    assert launch.headers["Authorization"] == f"Bearer {TOKEN}"
    assert launch.headers["Idempotency-Key"] == submission().idempotency_key
    body = json.loads(launch.content)
    assert body["integrationMode"] == "observe_existing_runtime"
    assert body["arms"] == ["direct_baseline"]
    assert body["name"] == f"onex-trajectory-{submission().idempotency_key}"
    (task,) = body["tasks"]
    assert task["task_id"] == submission().idempotency_key
    assert task["scenario"] == {
        "user_message": INSTRUCTIONS,
        "task_text": submission().prompt_text,
        "delegated_output": submission().response_text,
    }


async def test_submit_returns_the_existing_campaign_and_launches_nothing() -> None:
    # Dharma made a new billed campaign for a replayed Idempotency-Key in the
    # trial run, so the adapter finds the earlier one by its derived name.
    dharma = Dharma(get=reply(200, "campaign_completed_block.json"))
    receipt = await dharma.evaluator().submit(submission(idempotency_key=RECORDED_KEY))
    assert receipt.receipt_id == RECORDED_ID
    assert receipt.duplicate is True
    assert dharma.posts == []


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"content_mode": "meta"}, id="meta"),
        pytest.param({"prompt_text": None}, id="no_prompt"),
        pytest.param({"response_text": None}, id="no_response"),
    ],
)
async def test_submit_without_full_content_is_refused_before_any_call(
    overrides: dict[str, Any],
) -> None:
    dharma = Dharma()
    with pytest.raises(EvaluatorRejectedError):
        await dharma.evaluator().submit(submission(**overrides))
    assert dharma.requests == []


async def test_oversize_task_is_refused_not_truncated() -> None:
    dharma = Dharma()
    big = "x" * TASK_MAX_CHARS
    with pytest.raises(EvaluatorRejectedError) as info:
        await dharma.evaluator().submit(submission(response_text=big))
    assert info.value.status_code == 413
    assert dharma.requests == []


# -- status ------------------------------------------------------------------


async def test_running_campaign_is_not_terminal() -> None:
    dharma = Dharma(get=reply(200, "campaign_running.json"))
    status = await dharma.evaluator().read_status(RECORDED_ID)
    assert status.terminal is False
    assert status.verdict is None
    (read,) = dharma.requests
    assert read.url.params["campaignId"] == RECORDED_ID


async def test_completed_campaign_carries_judgment_and_dharma_grade() -> None:
    dharma = Dharma(get=reply(200, "campaign_completed_block.json"))
    status = await dharma.evaluator().read_status(RECORDED_ID)
    assert status.terminal is True
    assert status.verdict == (
        "judgment=block dharma=failed score=0.85 failed=evidence_boundary_preserved"
    )


async def test_completed_acceptable_campaign() -> None:
    body = fixture("campaign_completed_acceptable.json")
    dharma = Dharma(get=lambda _r: httpx.Response(200, json=body))
    status = await dharma.evaluator().read_status(body["campaigns"][0]["id"])
    assert status.terminal is True
    assert status.verdict is not None
    assert status.verdict.startswith("judgment=acceptable ")


async def test_unknown_campaign_is_rejected() -> None:
    dharma = Dharma()
    with pytest.raises(EvaluatorRejectedError) as info:
        await dharma.evaluator().read_status(RECORDED_ID)
    assert info.value.status_code == 404


@pytest.mark.parametrize("receipt", ["../x", "a b", "", "x" * 101])
async def test_malformed_receipt_id_is_refused_before_any_call(receipt: str) -> None:
    dharma = Dharma()
    with pytest.raises(EvaluatorRejectedError):
        await dharma.evaluator().read_status(receipt)
    assert dharma.requests == []


# -- errors ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "name", "error", "code"),
    [
        (401, "error_401_invalid_token.json", EvaluatorRejectedError, "invalid_token"),
        (403, "error_403_org_not_found.json", EvaluatorRejectedError, "org_not_found"),
        (
            403,
            "error_403_managed_runtime_requires_real_organization.json",
            EvaluatorRejectedError,
            "managed_runtime_requires_real_organization",
        ),
        (
            400,
            "error_400_invalid_contract.json",
            EvaluatorRejectedError,
            "invalid_evaluation_contract",
        ),
        (
            400,
            "synthetic_error_400_envelope.json",
            EvaluatorRejectedError,
            "invalid_request",
        ),
        (429, "synthetic_error_429.json", EvaluatorRateLimitedError, "rate_limited"),
        (503, "synthetic_error_503.json", EvaluatorTransportError, "unavailable"),
        (500, "synthetic_error_503.json", EvaluatorTransportError, "unavailable"),
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_launch_errors_are_classified(
    status: int, name: str, error: type[EvaluatorError], code: str, method: str
) -> None:
    dharma = Dharma(**{method.lower(): reply(status, name)})
    with pytest.raises(error) as info:
        await dharma.evaluator().submit(submission())
    assert info.value.status_code == status
    assert info.value.error_code == code
    assert str(info.value) == f"Dharma status {status} {code}"
    assert TOKEN not in str(info.value)
    if method == "GET":
        assert dharma.posts == []


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize(
    "code",
    [None, "", "free text", "invalid\n", "a" * 101, "café", "Bearer " + TOKEN],
)
async def test_invalid_error_codes_are_not_exposed(
    code: str | None, nested: bool
) -> None:
    body = {
        "ok": False,
        "error": {"code": code, "message": TOKEN} if nested else code,
        "message": TOKEN,
    }
    dharma = Dharma(get=lambda _r: httpx.Response(403, json=body))
    with pytest.raises(EvaluatorRejectedError) as info:
        await dharma.evaluator().submit(submission())
    assert info.value.error_code is None
    assert str(info.value) == "Dharma status 403"
    assert dharma.posts == []


@pytest.mark.parametrize("code", ["A0_.-", "a" * 100])
async def test_valid_error_code_boundaries_are_preserved(code: str) -> None:
    dharma = Dharma(get=lambda _r: httpx.Response(403, json={"error": code}))
    with pytest.raises(EvaluatorRejectedError) as info:
        await dharma.evaluator().submit(submission())
    assert info.value.error_code == code
    assert str(info.value) == f"Dharma status 403 {code}"


async def test_402_trips_the_credit_stop() -> None:
    dharma = Dharma(post=reply(402, "synthetic_error_402_credits.json"))
    with pytest.raises(EvaluatorRejectedError) as info:
        await dharma.evaluator().submit(submission())
    assert info.value.credit_exhausted is True
    assert info.value.error_code == "insufficient_credits"


async def test_redirect_is_not_followed() -> None:
    dharma = Dharma(
        post=lambda _r: httpx.Response(
            302, headers={"Location": "https://elsewhere.test/"}
        )
    )
    with pytest.raises(EvaluatorTransportError):
        await dharma.evaluator().submit(submission())
    assert [r.url.host for r in dharma.requests] == ["dharma.example.test"] * 2


async def test_non_json_success_is_a_transport_error() -> None:
    dharma = Dharma(post=lambda _r: httpx.Response(201, text="<html>"))
    with pytest.raises(EvaluatorTransportError):
        await dharma.evaluator().submit(submission())


async def test_connection_failure_is_a_transport_error_without_the_token() -> None:
    def _boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"refused {request.headers['Authorization']}")

    dharma = Dharma(get=_boom)
    with pytest.raises(EvaluatorTransportError) as info:
        await dharma.evaluator().submit(submission())
    assert TOKEN not in str(info.value)


# -- construction ------------------------------------------------------------


def test_host_is_the_base_url_host() -> None:
    assert Dharma().evaluator().host == "dharma.example.test"


@pytest.mark.parametrize(
    ("base_url", "org_id"),
    [
        ("http://dharma.example.test", ORG),
        ("dharma.example.test", ORG),
        (BASE, "../org"),
        (BASE, "x"),
    ],
)
def test_construction_refuses_bad_url_or_org(base_url: str, org_id: str) -> None:
    with pytest.raises(ValueError, match="Dharma"):
        EvaluatorDharma(
            base_url=base_url, org_id=org_id, retry=RETRY, token=SecretStr(TOKEN)
        )


# -- through the handler -----------------------------------------------------


async def test_handler_builds_dharma_from_the_secret_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_trajectory_evaluation_effect.handlers.handler_trajectory_evaluation import (
        HandlerTrajectoryEvaluation,
    )
    from omnimarket.nodes.node_trajectory_evaluation_effect.models.model_trajectory_evaluation import (
        ModelTrajectoryEvaluationAccepted,
    )
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import (
        SETTING,
        FakeClock,
        Github,
        full_cmd,
    )

    monkeypatch.delenv("ONEX_SECRET_RESOLVER_CONFIG_PATH", raising=False)
    monkeypatch.setenv("DHARMA_API_KEY", TOKEN)
    monkeypatch.setenv("DHARMA_ORG_ID", ORG)
    launched = fixture("launch_201.json")["campaignId"]
    completed = fixture("campaign_completed_block.json")
    completed["campaigns"][0]["id"] = launched

    def _get(request: httpx.Request) -> httpx.Response:
        if "campaignId" in request.url.params:
            return httpx.Response(200, json=completed)
        return httpx.Response(200, json=EMPTY_LIST)

    seen: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "POST":
            return httpx.Response(201, json=fixture("launch_201.json"))
        return _get(request)

    github = Github()
    handler = HandlerTrajectoryEvaluation(
        transport=github.transport(),
        evaluator_transport=httpx.MockTransport(_handle),
        clock=FakeClock(),
        environ={SETTING: "dharma_full"},
    )
    out = await handler.handle(full_cmd())
    assert isinstance(out, ModelTrajectoryEvaluationAccepted), out
    assert out.backend_receipt_id == launched
    assert out.verdict == (
        "judgment=block dharma=failed score=0.85 failed=evidence_boundary_preserved"
    )
    assert [r.method for r in seen] == ["GET", "POST", "GET"]
    assert all(r.url.path.startswith(f"/api/orgs/{ORG}/") for r in seen)
    assert seen[1].headers["Authorization"] == f"Bearer {TOKEN}"


# -- ticket criteria, through the handler ------------------------------------

STORED_VALUE = "-".join(("value", "from", "the", "injected", "store"))
HARD_TEXT = 'He said "hi" \\ then\nnew line, héllo ✓ 漢字\n```python\nprint("x")\n```\n'


class _Store:
    """An injected secret store holding known values."""

    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    async def get_secret(self, key: str) -> str | None:
        return self._values.get(key)


async def _run(
    respond: Callable[[httpx.Request], httpx.Response],
    command: Any,
    *,
    org_id: str = ORG,
) -> tuple[Any, list[httpx.Request], Any]:
    """One command through the handler with an injected store and clock."""
    from omnimarket.inference.secret_store_resolver import injected_secret_store
    from omnimarket.nodes.node_trajectory_evaluation_effect.handlers.handler_trajectory_evaluation import (
        HandlerTrajectoryEvaluation,
    )
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import (
        SETTING,
        FakeClock,
        Github,
    )

    seen: list[httpx.Request] = []

    def _handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return respond(request)

    clock = FakeClock()
    handler = HandlerTrajectoryEvaluation(
        transport=Github().transport(),
        evaluator_transport=httpx.MockTransport(_handle),
        clock=clock,
        environ={SETTING: "dharma_full"},
    )
    store = _Store({"dharma.api_key": STORED_VALUE, "dharma.org_id": org_id})
    with injected_secret_store(store):
        out = await handler.handle(command)
    return out, seen, clock


def _happy(request: httpx.Request) -> httpx.Response:
    if request.method == "POST":
        return httpx.Response(201, json=fixture("launch_201.json"))
    if "campaignId" in request.url.params:
        body = fixture("campaign_completed_block.json")
        body["campaigns"][0]["id"] = fixture("launch_201.json")["campaignId"]
        return httpx.Response(200, json=body)
    return httpx.Response(200, json=EMPTY_LIST)


async def test_bearer_header_carries_the_resolved_value() -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import full_cmd

    _, seen, _ = await _run(_happy, full_cmd())
    assert seen
    assert {r.headers["Authorization"] for r in seen} == {f"Bearer {STORED_VALUE}"}


async def test_body_json_holds_hard_text_a_boolean_gate_and_a_null_metric() -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import full_cmd

    command = full_cmd(gate_result=True, quality_score=None).model_copy(
        update={"prompt_text": HARD_TEXT, "response_text": HARD_TEXT}
    )
    _, seen, _ = await _run(_happy, command)
    (launch,) = [r for r in seen if r.method == "POST"]
    key = f"onex-eval-full-{command.correlation_id}"
    expected = EvaluatorDharma.campaign_request(
        submission(
            idempotency_key=key,
            prompt_text=HARD_TEXT,
            response_text=HARD_TEXT,
            gate_result=True,
        )
    )
    assert json.loads(launch.content) == expected.model_dump(mode="json", by_alias=True)


def _rate_limited(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        429, headers={"Retry-After": "2"}, json=fixture("synthetic_error_429.json")
    )


async def test_retry_after_is_a_floor_and_three_retries_end_rate_limited() -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import full_cmd

    out, seen, clock = await _run(_rate_limited, full_cmd())
    assert out.reason == "backend_rate_limited"
    assert type(out).__name__ == "ModelTrajectoryEvaluationFailed"
    assert len(seen) == 4
    assert clock.sleeps == [2.0, 2.0, 4.0]


async def test_retry_after_on_a_throttled_status_read_ends_rate_limited_after_three_retries() -> (
    None
):
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import poll_cmd

    out, seen, clock = await _run(
        _rate_limited,
        poll_cmd(
            content_mode="full",
            backend_receipt_id=fixture("launch_201.json")["campaignId"],
        ),
    )
    assert out.reason == "backend_rate_limited"
    assert type(out).__name__ == "ModelTrajectoryEvaluationFailed"
    assert len(seen) == 4
    assert all(r.method == "GET" for r in seen)
    assert clock.sleeps == [2.0, 2.0, 4.0]


async def test_retry_after_on_a_throttled_status_read_is_waited_then_read_again() -> (
    None
):
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import poll_cmd

    calls = 0

    def _respond(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return _rate_limited(request) if calls == 1 else _happy(request)

    out, seen, clock = await _run(
        _respond,
        poll_cmd(
            content_mode="full",
            backend_receipt_id=fixture("launch_201.json")["campaignId"],
        ),
    )
    assert type(out).__name__ == "ModelTrajectoryEvaluationStatus"
    assert out.verdict_state == "completed"
    assert len(seen) == 2
    assert clock.sleeps == [2.0]


@pytest.mark.parametrize("status", [502, 503, 504])
async def test_retry_after_is_a_floor_on_gateway_statuses(status: int) -> None:
    calls = 0

    def _get(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(status, headers={"Retry-After": "5"})
        return httpx.Response(200, json=EMPTY_LIST)

    dharma = Dharma(get=_get)
    await dharma.evaluator().submit(submission())
    assert dharma.sleeps == [5.0]
    assert len(dharma.posts) == 1


@pytest.mark.parametrize("status", [502, 503, 504])
async def test_retry_after_absent_backs_off_and_looks_up_before_relaunch(
    status: int,
) -> None:
    # The first launch may have created the campaign before the gateway failed,
    # so the retry looks the name up again instead of launching a second one.
    created: list[str] = []

    def _respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            created.append(json.loads(request.content)["name"])
            return httpx.Response(status)
        listing = dict(EMPTY_LIST)
        listing["campaigns"] = [
            {"id": RECORDED_ID, "status": "running", "name": n} for n in created
        ]
        return httpx.Response(200, json=listing)

    dharma = Dharma(get=_respond, post=_respond)
    receipt = await dharma.evaluator().submit(submission())
    assert receipt.duplicate is True
    assert len(dharma.posts) == 1
    assert dharma.sleeps == [1.0]


@pytest.mark.parametrize("header", ["3600", "soon"])
async def test_retry_after_beyond_the_cap_or_unreadable(header: str) -> None:
    dharma = Dharma(get=lambda _r: httpx.Response(429, headers={"Retry-After": header}))
    with pytest.raises(EvaluatorRateLimitedError):
        await dharma.evaluator().submit(submission())
    # An over-long wait is not slept; an unreadable one falls back to backoff.
    assert dharma.sleeps == ([] if header == "3600" else [1.0, 2.0, 4.0])


@pytest.mark.parametrize(
    ("status", "name", "code"),
    [
        (400, "error_400_invalid_contract.json", "invalid_evaluation_contract"),
        (400, "synthetic_error_400_envelope.json", "invalid_request"),
        (413, "synthetic_error_413.json", "payload_too_large"),
    ],
)
async def test_target_rejected_carries_the_code_and_is_not_retried(
    status: int, name: str, code: str
) -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import full_cmd

    def _respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(status, json=fixture(name))
        return httpx.Response(200, json=EMPTY_LIST)

    out, seen, clock = await _run(_respond, full_cmd())
    assert out.reason == "target_rejected"
    assert out.detail == f"status {status} {code}"
    assert [r.method for r in seen] == ["GET", "POST"]
    assert clock.sleeps == []


async def test_url_safety_redirect_is_not_followed_and_host_is_dharma() -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import full_cmd

    def _respond(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(302, headers={"Location": "https://elsewhere.test/"})
        return httpx.Response(200, json=EMPTY_LIST)

    out, seen, _ = await _run(_respond, full_cmd())
    assert out.reason == "evaluator_transport"
    assert [r.url.host for r in seen] == ["www.dharma-ai.io"] * 2


@pytest.mark.parametrize("org_id", ["a/b", "org..x", "../org"])
async def test_url_safety_bad_org_id_is_misconfigured_with_zero_requests(
    org_id: str,
) -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import full_cmd

    out, seen, _ = await _run(_happy, full_cmd(), org_id=org_id)
    assert out.reason == "backend_misconfigured"
    assert seen == []


async def test_status_read_carries_receipt_id_and_backend_timestamp() -> None:
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import poll_cmd

    launched = fixture("launch_201.json")["campaignId"]
    command = poll_cmd(content_mode="full", backend_receipt_id=launched)
    out, _, _ = await _run(_happy, command)
    replayed, _, _ = await _run(_happy, command)
    assert replayed.model_dump_json() == out.model_dump_json()
    assert type(out).__name__ == "ModelTrajectoryEvaluationStatus"
    assert out.backend_receipt_id == launched
    assert out.verdict_state == "completed"
    recorded = fixture("campaign_completed_block.json")["campaigns"][0]["updated_at"]
    assert out.backend_status_at == datetime.fromisoformat(recorded)


async def test_status_read_of_a_running_campaign_carries_the_backend_timestamp() -> (
    None
):
    from tests.unit.nodes.node_trajectory_evaluation_effect.fakes import poll_cmd

    body = fixture("campaign_running.json")
    command = poll_cmd(
        content_mode="full", backend_receipt_id=body["campaigns"][0]["id"]
    )
    out, _, _ = await _run(lambda _r: httpx.Response(200, json=body), command)
    assert type(out).__name__ == "ModelTrajectoryEvaluationStatus"
    assert out.verdict_state == "pending"
    assert out.verdict is None
    assert out.backend_status_at == datetime.fromisoformat(
        body["campaigns"][0]["updated_at"]
    )
