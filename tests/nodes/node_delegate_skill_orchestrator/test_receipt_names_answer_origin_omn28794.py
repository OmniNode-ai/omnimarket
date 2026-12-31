# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28794: the origin of an answer is read from the reply and from nothing else.

Three roads, all offline with invented replies: the model call itself, the
in-process ``onex delegate`` command down to ``receipt.json``, and the default
bus road through the second terminal version to the caller's response.

The locked Core record may have no field for the two facts, and its second
terminal version may refuse the evidence block. The expectations follow the
installed models, never a version text. ``_RecordWithOrigin`` stands in for the
record that has the fields, so the call's own reading is checked on either Core.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from collections.abc import Awaitable, Callable, Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import yaml
from click.testing import CliRunner
from omnibase_core.models.delegation.wire import (
    ModelDelegationRawResponse,
    ModelInferenceIntent,
    ModelInferenceResponseData,
    ModelQualityGateIntent,
)
from omnibase_core.models.delegation.wire.model_delegation_terminal_v2 import (
    ModelDelegationTerminalCompletedV2,
    ModelDelegationTerminalFailedRoutedV2,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.cli.cli_delegate import delegate_command
from omnibase_infra.enums import EnumDispatchStatus
from omnibase_infra.models.event_bus.util_event_provenance_seam import (
    dump_envelope_json,
)

from omnimarket.delegation.deliverable_extraction import (
    canonical_deliverable_contract_sha256,
    resolve_task_class_deliverable_contract,
)
from omnimarket.events.delegation import ModelDelegationRequest
from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
    load_runtime_delegation_dispatch_config,
)
from omnimarket.nodes.node_delegation_orchestrator.contract_topics import (
    TOPIC_ID_DELEGATION_COMPLETED_V2,
    TOPIC_ID_DELEGATION_FAILED_ROUTED_V2,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_quality_gate_result import (
    DispatcherQualityGateResult,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_inference_intent,
    transport,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

_ALIAS = "fixture-route-alias"
_BACKEND = "local-coder"
_PROVIDER_ID = "a025a92b-3645-4005-bd4b-17faa41d18f6"
_PROVIDER_MODEL = "fixture-provider/model-revision-42"
_RAW = ' \n{"label":"caf\u00e9"}\n '
_ENDPOINT = "https://fixture.invalid/v1/chat/completions"
_SCHEMA = {
    "type": "object",
    "properties": {"label": {"type": "string"}},
    "required": ["label"],
    "additionalProperties": False,
}
_ORIGIN_FIELDS = ("provider_response_id", "provider_reported_model")
_RECORD_NAMES_ORIGIN = set(_ORIGIN_FIELDS) <= set(
    ModelDelegationRawResponse.model_fields
)
_V2_CARRIES_EVIDENCE = (
    "response_contract_evidence" in ModelDelegationTerminalCompletedV2.model_fields
)


class _RecordWithOrigin(ModelDelegationRawResponse):
    """The record as a Core that has the two fields declares it."""

    provider_response_id: str | None = None
    provider_reported_model: str | None = None


def _as_installed(expected: dict[str, object]) -> dict[str, object]:
    """Drop what the installed record has no field for."""
    fields = ModelDelegationRawResponse.model_fields
    return {
        key: value
        for key, value in expected.items()
        if key not in _ORIGIN_FIELDS or key in fields
    }


def _digest(raw: str) -> dict[str, object]:
    encoded = raw.encode("utf-8")
    return {
        "text": raw if len(encoded) <= 65536 else None,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "utf8_bytes": len(encoded),
        "source_field": "choices[0].message.content",
    }


def _reply(origin: dict[str, object], content: str = _RAW) -> dict[str, object]:
    return {
        **origin,
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 18, "completion_tokens": 9, "total_tokens": 27},
    }


@pytest.mark.parametrize(
    ("origin", "response_id", "reported_model"),
    [
        ({"id": _PROVIDER_ID, "model": _PROVIDER_MODEL}, _PROVIDER_ID, _PROVIDER_MODEL),
        ({"id": _PROVIDER_ID}, _PROVIDER_ID, None),
        ({"model": _PROVIDER_MODEL}, None, _PROVIDER_MODEL),
        ({}, None, None),
        ({"id": "", "model": "   "}, None, None),
        ({"id": 42, "model": ["a", "b"]}, None, None),
        ({"id": None, "model": {"name": "x"}}, None, None),
    ],
    ids=["both", "id-only", "model-only", "neither", "blank", "number-list", "null"],
)
def test_the_call_fills_origin_only_from_the_reply(
    monkeypatch: pytest.MonkeyPatch,
    origin: dict[str, object],
    response_id: str | None,
    reported_model: str | None,
) -> None:
    """The server lists the requested model, which must not fill a missing name."""
    monkeypatch.setattr(
        handler_inference_intent,
        "ModelDelegationRawResponse",
        _RecordWithOrigin,
        raising=False,
    )
    monkeypatch.setattr(transport, "uses_lan_curl_transport", lambda *_a: False)
    monkeypatch.setattr(
        transport, "get_served_model_ids", lambda *_a, **_kw: frozenset({_ALIAS})
    )
    body = _reply(origin)
    monkeypatch.setattr(
        httpx,
        "Client",
        partial(
            httpx.Client,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
        ),
    )

    answer = HandlerInferenceIntent().handle(
        ModelInferenceIntent(
            base_url=_ENDPOINT,
            model=_ALIAS,
            system_prompt="Return only JSON.",
            prompt="Label the venue.",
            max_tokens=4096,
            correlation_id=uuid4(),
            tenant_id="fixture-tenant",
            response_contract_instruction="Return only JSON.",
            response_contract_sha256="a" * 64,
            response_contract_output_shape="json",
        )
    )

    assert answer.error_message == ""
    evidence = answer.response_contract_evidence
    assert evidence is not None
    assert evidence.raw_response is not None
    record = evidence.raw_response
    assert getattr(record, "provider_response_id", None) == response_id
    assert getattr(record, "provider_reported_model", None) == reported_model
    assert record.sha256 == _digest(_RAW)["sha256"]
    assert record.text == _RAW


def test_an_error_reply_keeps_no_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transport, "uses_lan_curl_transport", lambda *_a: False)
    monkeypatch.setattr(
        transport, "get_served_model_ids", lambda *_a, **_kw: frozenset({_ALIAS})
    )
    body = {"id": _PROVIDER_ID, "model": _PROVIDER_MODEL, "error": {"message": "no"}}
    monkeypatch.setattr(
        httpx,
        "Client",
        partial(
            httpx.Client,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
        ),
    )

    answer = HandlerInferenceIntent().handle(
        ModelInferenceIntent(
            base_url=_ENDPOINT,
            model=_ALIAS,
            system_prompt="Return only JSON.",
            prompt="Label the venue.",
            max_tokens=4096,
            correlation_id=uuid4(),
            tenant_id="fixture-tenant",
        )
    )

    assert answer.error_message != ""
    evidence = answer.response_contract_evidence
    assert evidence is None or evidence.raw_response is None


@pytest.fixture
def stand_in_server() -> Iterator[tuple[str, dict[str, object]]]:
    """A local server that answers in the shape of an OpenAI chat reply."""
    body: dict[str, object] = {}

    class Provider(BaseHTTPRequestHandler):
        def reply(self, payload: object) -> None:
            encoded = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            self.reply({"data": [{"id": _ALIAS}]})

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self.reply(body)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions", body
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize(
    "origin",
    [
        {"id": _PROVIDER_ID},
        {"id": _PROVIDER_ID, "model": _PROVIDER_MODEL},
        {},
    ],
    ids=["id-only", "another-model", "neither"],
)
def test_in_process_command_writes_the_origin_into_receipt_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stand_in_server: tuple[str, dict[str, object]],
    origin: dict[str, object],
) -> None:
    endpoint, body = stand_in_server
    body.update(_reply(dict(origin)))
    overlay = tmp_path / "bifrost_overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "backends": [
                    {
                        "backend_id": _BACKEND,
                        "endpoint_url": endpoint,
                        "model_name": _ALIAS,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(overlay))
    monkeypatch.setenv("ONEX_EMIT_EFFECT_SPOOL_DIR", str(tmp_path / "spool"))

    outcome = CliRunner().invoke(
        delegate_command,
        [
            "Label the venue using the JSON schema.",
            "--task-type",
            "document",
            "--backend-id",
            _BACKEND,
            "--response-contract",
            json.dumps(_SCHEMA),
            "--bus",
            "inmemory",
            "--locus",
            "in-process",
            "--state-root",
            str(tmp_path / "state"),
            "--json",
        ],
    )

    assert outcome.exit_code == 0, outcome.output
    (receipt_path,) = (tmp_path / "state" / "runs").glob("*/receipt.json")
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    expected = _digest(_RAW)
    if "id" in origin:
        expected["provider_response_id"] = origin["id"]
    if "model" in origin:
        expected["provider_reported_model"] = origin["model"]
    # One accepted attempt: the body, both copies of the evidence the command
    # wrote, the run, the correlation, the contract digest and the digest of
    # the answer all belong to it.
    evidence = receipt["response_contract_evidence"]
    terminal = receipt["receipt"]["result"]
    assert terminal["response_contract_evidence"] == evidence
    assert evidence["raw_response"] == _as_installed(expected)
    assert evidence["contract_sha256"] == canonical_deliverable_contract_sha256(
        resolve_task_class_deliverable_contract("document", _SCHEMA)
    )
    assert receipt["run_id"] == receipt_path.parent.name
    assert receipt["correlation_id"] == terminal["correlation_id"]


@pytest.mark.parametrize(
    "case",
    [
        "both",
        "id-only",
        "model-only",
        "neither",
        "over-limit",
        "failed",
        "retry",
        "retry-missing",
    ],
)
def test_bus_road_second_terminal_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    monkeypatch.setattr(transport, "uses_lan_curl_transport", lambda *_a: False)
    monkeypatch.setattr(
        transport, "get_served_model_ids", lambda *_a, **_kw: frozenset({_ALIAS})
    )
    raw = _RAW + (" " * 65536 if case == "over-limit" else "")
    success = case != "failed"
    attempts = {"failed": 3, "retry": 2, "retry-missing": 2}.get(case, 1)
    if not success:
        raw = ' \n{"label":42}\n '
    encoded = raw.encode("utf-8")
    expected: dict[str, object] = {
        "text": raw if len(encoded) <= 65536 else None,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "utf8_bytes": len(encoded),
        "source_field": "choices[0].message.content",
    }
    body: dict[str, object] = {
        "choices": [{"message": {"content": raw}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 18, "completion_tokens": 9, "total_tokens": 27},
    }
    if case in {"both", "id-only", "over-limit", "failed", "retry"}:
        body["id"] = _PROVIDER_ID
        expected["provider_response_id"] = _PROVIDER_ID
    if case in {"both", "model-only", "over-limit", "failed", "retry"}:
        body["model"] = _PROVIDER_MODEL
        expected["provider_reported_model"] = _PROVIDER_MODEL

    calls: list[str] = []

    def respond(outbound: httpx.Request) -> httpx.Response:
        assert outbound.method == "POST"
        assert outbound.url.host == "fixture.invalid"
        assert "authorization" not in outbound.headers
        calls.append(json.loads(outbound.content)["model"])
        if len(calls) < attempts:
            return httpx.Response(
                status_code=200,
                json={
                    **body,
                    "id": f"rejected-reply-{len(calls)}",
                    "model": "fixture-provider/rejected-model"
                    if success
                    else _PROVIDER_MODEL,
                    "choices": [
                        {"message": {"content": '{"label":0}'}, "finish_reason": "stop"}
                    ],
                },
            )
        return httpx.Response(status_code=200, json=body)

    monkeypatch.setattr(
        httpx, "Client", partial(httpx.Client, transport=httpx.MockTransport(respond))
    )
    request = ModelDelegateSkillRequest(
        prompt="Label the venue using the JSON schema.",
        task_type="document",
        source="codex",
        backend_id=_BACKEND,
        response_contract=_SCHEMA,
        tenant_id="fixture-tenant",
    )
    config = load_runtime_delegation_dispatch_config()
    assert config.topics.completed == TOPIC_ID_DELEGATION_COMPLETED_V2
    assert config.topics.failed == TOPIC_ID_DELEGATION_FAILED_ROUTED_V2
    expected_topic = config.topics.completed if success else config.topics.failed
    callbacks: dict[str, Callable[[object], Awaitable[None]]] = {}
    deliveries: list[str] = []
    emitted_topics: list[str] = []

    async def subscribe(
        topic: str,
        node_identity: object,
        on_message: Callable[[object], Awaitable[None]],
        **kwargs: object,
    ) -> Callable[[], Awaitable[None]]:
        callbacks[topic] = on_message

        async def remove() -> None:
            callbacks.pop(topic)

        return remove

    async def capture_terminal(
        envelope: ModelEventEnvelope[object], *, topic: str
    ) -> None:
        # No V1 terminal can make the test pass. Only deliver the default V2 topic.
        emitted_topics.append(topic)
        if topic != expected_topic:
            return
        assert isinstance(
            envelope.payload,
            ModelDelegationTerminalCompletedV2
            if success
            else ModelDelegationTerminalFailedRoutedV2,
        )
        assert envelope.correlation_id == request.correlation_id
        serialized = json.dumps(dump_envelope_json(envelope)).encode("utf-8")
        payload = json.loads(serialized)["payload"]
        if _V2_CARRIES_EVIDENCE:
            block = payload["response_contract_evidence"]
            assert block["raw_response"] == _as_installed(expected)
            assert block["validated"] is success
        else:
            assert "response_contract_evidence" not in payload
        deliveries.append(topic)
        await callbacks[topic](SimpleNamespace(value=serialized))

    async def capture_command(
        topic: str, key: object, value: bytes, headers: object
    ) -> None:
        if topic != config.topics.command:
            return
        command = ModelEventEnvelope[ModelDelegationRequest].model_validate_json(value)
        assert command.payload.correlation_id == request.correlation_id
        assert command.payload.response_contract == _SCHEMA
        producer = HandlerDelegationWorkflow(workflows={})
        producer.handle_delegation_request(command.payload)
        route = ModelRoutingDecision(
            correlation_id=request.correlation_id,
            task_type="document",
            selected_model=_ALIAS,
            selected_backend_id=uuid4(),
            selected_backend_ref=_BACKEND,
            endpoint_url=_ENDPOINT,
            cost_tier="low",
            tier_name="local",
            max_context_tokens=65536,
            max_tokens=4096,
            system_prompt="Return a venue label.",
            rationale="Synthetic offline test.",
        )
        dispatcher = DispatcherQualityGateResult(
            handler=producer,
            event_bus=SimpleNamespace(publish_envelope=capture_terminal),
        )
        answered: list[ModelInferenceResponseData] = []
        for ordinal in range(1, attempts + 1):
            (intent,) = producer.handle_routing_decision(route)
            assert isinstance(intent, ModelInferenceIntent)
            assert intent.api_key_ref is None
            assert intent.response_contract_instruction
            answer = await HandlerInferenceIntent().handle_async(intent)
            assert answer.error_message == ""
            evidence = answer.response_contract_evidence
            assert evidence is not None
            assert evidence.raw_response is not None
            if ordinal == attempts:
                assert evidence.raw_response.model_dump(mode="json") == _as_installed(
                    expected
                )
            elif _RECORD_NAMES_ORIGIN:
                assert (
                    getattr(evidence.raw_response, "provider_response_id", None)
                    == f"rejected-reply-{ordinal}"
                )
            (gate_intent,) = producer.handle_inference_response(answer)
            # The same reply twice, and the reply of an attempt already judged,
            # change nothing.
            assert not producer.handle_inference_response(answer)
            if answered:
                assert not producer.handle_inference_response(answered[-1])
            answered.append(answer)
            assert isinstance(gate_intent, ModelQualityGateIntent)
            gate = HandlerQualityGateIntent().handle(gate_intent)
            assert gate.passed is (success and ordinal == attempts), (
                gate.failure_reasons
            )
            status = await dispatcher.handle(
                ModelEventEnvelope(payload=gate, correlation_id=request.correlation_id)
            )
            assert status.status is EnumDispatchStatus.SUCCESS, status.error_message
            if ordinal < attempts:
                assert not deliveries
                assert any(
                    isinstance(event, ModelRoutingIntent)
                    for event in status.output_events
                ), [type(event).__name__ for event in status.output_events]
        assert deliveries == [expected_topic], emitted_topics

    # Callback-only adapters. No transport instance is created or started.
    port = RuntimeDelegationDispatchPort(
        event_bus=SimpleNamespace(subscribe=subscribe, publish=capture_command),
        config=config,
    )
    handler = HandlerDelegateSkill(dispatch_port=port)

    async def run() -> ModelDelegateSkillResponse | None:
        return await asyncio.wait_for(handler.handle(request), timeout=8.0)

    terminal = asyncio.run(run())
    assert isinstance(terminal, ModelDelegateSkillResponse)
    assert terminal.status == ("completed" if success else "failed"), (
        terminal.error_message
    )
    assert calls == [_ALIAS] * attempts, (terminal.error_message, emitted_topics)
    assert deliveries == [expected_topic], (terminal.error_message, emitted_topics)
    assert callbacks == {}
    assert terminal.correlation_id == request.correlation_id
    assert terminal.provider == _BACKEND
    assert len(terminal.attempts) == attempts
    assert terminal.response != raw
    evidence = terminal.response_contract_evidence
    if not _V2_CARRIES_EVIDENCE:
        assert evidence is None
        return
    assert evidence is not None
    assert evidence.conveyed
    assert evidence.validated is success
    assert evidence.raw_response is not None
    assert evidence.raw_response.model_dump(mode="json") == _as_installed(expected)
    restored = ModelDelegateSkillResponse.model_validate_json(
        terminal.model_dump_json()
    )
    assert restored.response_contract_evidence == evidence
