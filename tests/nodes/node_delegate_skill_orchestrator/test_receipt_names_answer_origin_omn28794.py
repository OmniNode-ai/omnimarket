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
from datetime import UTC, datetime
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
import yaml
from click.testing import CliRunner
from omnibase_core.enums.enum_delegation_output_shape import (
    EnumDelegationOutputShape,
)
from omnibase_core.models.delegation.wire import (
    ModelDelegationContractEvidence,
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
from omnibase_infra.runtime.boundary_failure_terminal import (
    ModelBoundaryFailureTerminal,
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
    TOPIC_ID_INFERENCE_REQUEST,
    TOPIC_ID_QUALITY_GATE_REQUEST,
    TOPIC_ID_ROUTING_REQUEST,
)
from omnimarket.nodes.node_delegation_orchestrator.dispatchers.dispatcher_quality_gate_result import (
    DispatcherQualityGateResult,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers import (
    handler_delegation_workflow as hw,
)
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_result import (
    ModelDelegationFailed,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_quality_gate_intent import (
    HandlerQualityGateIntent,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_quality_gate_result import (
    ModelQualityGateResult,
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
        "second-names-no-model",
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
    # The final reply of this case names its own id and no model: nothing of
    # the first reply's model may reach the receipt's record.
    final_names_no_model = case == "second-names-no-model"
    if final_names_no_model:
        attempts = 2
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
    if case in {"both", "id-only", "over-limit", "failed", "retry"} or (
        final_names_no_model
    ):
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


# ---------------------------------------------------------------------------
# OMN-28794 follow-up: an answer put together from parts carries no record of
# the rejected reply it replaced.
# ---------------------------------------------------------------------------

_LOCAL_BACKEND_ROW = {
    "backend_id": "local-coder-mlx",
    "endpoint_url": "http://lab.invalid/v1/chat/completions",
    "model_name": "stand-in",
    "tier": "local",
    "max_tokens": 65536,
    "timeout_ms": 300000,
    "capabilities": ["document", "research", "summarization"],
}
_SETTINGS_FILE = "conf/settings.py"
_REJECTED_WHOLE = (
    "Region: `delta-north`.\n\nThe retries setting is described in conf/settings.py."
)
#: Five sections put the request in the medium band, the smallest band whose
#: document requests may shrink into units.
_TWO_PART_QUESTION = (
    "User message:\nAnswer the 2 questions.\n\n"
    "## Region\n\nWhich region does conf/settings.py set?\n\n"
    "## Retries\n\nHow many retries does conf/settings.py set?\n\n"
    + "".join(
        f"## Note {count}\n\nWhat does note-{count} say about the deployment?\n\n"
        for count in (1, 2, 3)
    )
)


class _ScriptedLocalRun:
    """The real local dispatch port over a small project, replies scripted.

    The same shape the grounding harness of OMN-28676 uses: the port, the
    read-only file tools and the gate are real, only the provider's replies are
    invented, and every reply names its own id and model.
    """

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        terminal_publisher: object | None = None,
    ) -> None:
        from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
            port_local_delegation_dispatch as local_port,
        )
        from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
            handler_llm_delegation_call as effect,
        )
        from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
            transport,
        )

        self._local_port = local_port
        self._monkeypatch = monkeypatch
        project = tmp_path / "project"
        (project / "conf").mkdir(parents=True)
        (project / "conf" / "settings.py").write_text(
            "REGION = 'delta-north'\nRETRIES = 4\n", encoding="utf-8"
        )
        self.prompts: list[str] = []
        self.model: Callable[[str], tuple[tuple[tuple[str, str], ...], str]] = (
            lambda _: ((), "")
        )
        self._turn: tuple[tuple[tuple[str, str], ...], str] = ((), "")

        def reply(*, payload: dict[str, object], **_: object) -> object:
            messages = payload["messages"]
            results = [m["content"] for m in messages if m["role"] == "tool"]
            if not results:
                user = next(m["content"] for m in messages if m["role"] == "user")
                self.prompts.append(user)
                self._turn = self.model(user)
            calls, answer = self._turn
            text = "### ANSWER\n" + answer.removeprefix("### ANSWER\n")
            message: dict[str, object] = {"role": "assistant", "content": text}
            if len(results) < len(calls):
                name, path = calls[len(results)]
                message = {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "1",
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": json.dumps({"path": path}),
                            },
                        }
                    ],
                }
            return transport.ModelTransportResponse(
                status_code=200,
                json_body={
                    "id": _PROVIDER_ID,
                    "model": _PROVIDER_MODEL,
                    "choices": [{"message": message, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 9},
                },
                latency_ms=1,
            )

        from omnimarket.handlers.routing import delegation_backend_resolution

        monkeypatch.setattr(
            delegation_backend_resolution,
            "load_bifrost_backends",
            lambda **_: [_LOCAL_BACKEND_ROW],
        )
        monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
        monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
        monkeypatch.setattr(transport, "post_chat_completion", reply)
        self.port = local_port.LocalDelegationDispatchPort(
            evidence_db_path=tmp_path / "evidence.sqlite",
            effect_process_boundary=False,
            file_tools_root=project,
            terminal_publisher=terminal_publisher,
        )

    def fail_the_rejected_whole_answer_on_the_rubric_only(
        self, rejected_answer: str, criterion: str
    ) -> None:
        """One measured rule refuses the rejected whole answer and nothing else.

        The shipped measured rubrics refuse this stand-in, so the verdict and its
        application are scripted to the one behaviour the port reads on this
        road: a gate that passed its deterministic checks is turned back with
        ``rubric_failed``, which is the only way into the shrink retry. The
        recombined whole and every unit answer keep the verdict PASS, so the
        settle accepts the recombined whole.
        """
        from omnimarket.models.delegation.wire.model_attempt_rubric_verdict import (
            ModelAttemptRubricVerdict,
        )

        def verdict_for(
            *, task_class: str, request_text: str, answer_text: str
        ) -> object:
            rejected = rejected_answer in answer_text
            return ModelAttemptRubricVerdict(
                rubric_version="fixture-1",
                task_class=task_class,
                outcome="FAIL" if rejected else "PASS",
                failed_criteria=(criterion,) if rejected else (),
            )

        self._monkeypatch.setattr(
            self._local_port, "record_attempt_rubric_verdict", verdict_for
        )
        self._monkeypatch.setattr(
            self._local_port,
            "refuse_above_measured_correct_ceiling",
            lambda gate, _verdict, **__: gate,
        )

        def applied(gate: object, verdict: object, *, task_class: str) -> object:
            if task_class != "document" or not getattr(gate, "passed", False):
                return gate
            if getattr(verdict, "outcome", "PASS") == "PASS":
                return gate
            return gate.model_copy(
                update={
                    "passed": False,
                    "fail_category": "rubric_failed",
                    "failure_reasons": (f"rubric_failed: {criterion}",),
                    "fallback_recommended": True,
                }
            )

        self._monkeypatch.setattr(self._local_port, "apply_measured_rubric", applied)

    async def delegate(self, prompt: str) -> ModelDelegateSkillResponse:
        response = await HandlerDelegateSkill(dispatch_port=self.port).handle(
            ModelDelegateSkillRequest(
                prompt=prompt,
                task_type="document",
                source="external-client",
            )
        )
        assert isinstance(response, ModelDelegateSkillResponse)
        return response


def _two_part_answers(user: str) -> tuple[tuple[tuple[str, str], ...], str]:
    """The whole question answers with no number; each part answers its own.

    The whole answer states no number, so the gate's deterministic checks pass
    and only the measured rule refuses it. The retries part reads the file, so
    the recombined whole is grounded and the shrink settle accepts it.
    """
    if "## Region" in user and "## Retries" in user:
        return (), _REJECTED_WHOLE
    if "## Retries" in user:
        return ((("read_file", _SETTINGS_FILE),), "The file sets 4 retries.")
    if "## Region" in user:
        return (), "The region is `delta-north`."
    return (), "The note says the deployment follows the recorded conventions."


async def test_receipt_names_answer_origin_recombined_whole_carries_no_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OMN-28794: the shrink path's recombined whole keeps no record of a reply.

    The rejected whole reply named its own id and model; the answer the caller
    gets is put together from the parts' answers, and no server sent that text,
    so the receipt's record is absent, never the rejected reply's and never one
    built from the recombined text.
    """
    run = _ScriptedLocalRun(tmp_path, monkeypatch)
    run.fail_the_rejected_whole_answer_on_the_rubric_only(
        _REJECTED_WHOLE, "fixture_criterion"
    )
    run.model = _two_part_answers

    response = await run.delegate(_TWO_PART_QUESTION)

    assert response.status == "completed", response.error_message
    assert "4 retries" in response.response
    assert any(
        "## Retries" in prompt and "## Region" not in prompt for prompt in run.prompts
    )
    evidence = response.response_contract_evidence
    assert evidence is not None
    assert evidence.raw_response is None, evidence.raw_response


_NATIVE_ENDPOINT = "https://api.anthropic.com/v1/messages"


def _native_intent_monkeypatches(monkeypatch: pytest.MonkeyPatch) -> None:
    """The intent road of an address that takes Anthropic's own format only.

    The shipped catalogue row of the native endpoint is routable, so the real
    resolver already answers it; only the transport is a stand-in.
    """
    monkeypatch.setattr(transport, "uses_lan_curl_transport", lambda *_a: False)
    monkeypatch.setattr(
        transport, "get_served_model_ids", lambda *_a, **_kw: frozenset({_ALIAS})
    )


def _native_reply(content: list[dict[str, object]]) -> dict[str, object]:
    return {
        "id": _PROVIDER_ID,
        "model": _PROVIDER_MODEL,
        "content": content,
        "stop_reason": "end_turn",
        "usage": {"input_tokens": 18, "output_tokens": 9},
    }


def _handle_native_reply(
    monkeypatch: pytest.MonkeyPatch, body: dict[str, object]
) -> object:
    _native_intent_monkeypatches(monkeypatch)
    monkeypatch.setattr(
        httpx,
        "Client",
        partial(
            httpx.Client,
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body)),
        ),
    )
    return HandlerInferenceIntent().handle(
        ModelInferenceIntent(
            base_url=_NATIVE_ENDPOINT,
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


def test_receipt_names_answer_origin_native_digest_keeps_whitespace_around_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The native road's digest covers the whole text, whitespace included.

    The deliverable is extracted from the text block, but the record keeps what
    the server sent: the digest fits the raw text with the whitespace around the
    answer, never the stripped deliverable, and the reply's own id and model
    stand beside it.
    """
    monkeypatch.setattr(
        handler_inference_intent,
        "ModelDelegationRawResponse",
        _RecordWithOrigin,
        raising=False,
    )
    answer = _handle_native_reply(
        monkeypatch, _native_reply([{"type": "text", "text": _RAW}])
    )

    assert answer.error_message == ""
    record = answer.response_contract_evidence.raw_response
    assert record is not None
    assert record.sha256 == _digest(_RAW)["sha256"]
    assert record.text == _RAW
    assert record.utf8_bytes == len(_RAW.encode("utf-8"))
    assert getattr(record, "provider_response_id", None) == _PROVIDER_ID
    assert getattr(record, "provider_reported_model", None) == _PROVIDER_MODEL


def test_receipt_names_answer_origin_native_tool_input_names_its_source_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A native reply of one tool call reads its text from the tool's input.

    The record names the provider body field the text was read from, so a reply
    whose only block is a tool use says ``content[].input``, and the digest fits
    that input exactly as the reader assembled it.
    """
    monkeypatch.setattr(
        handler_inference_intent,
        "ModelDelegationRawResponse",
        _RecordWithOrigin,
        raising=False,
    )
    tool_input = '{"path":"conf/settings.py"}'
    answer = _handle_native_reply(
        monkeypatch,
        _native_reply(
            [
                {
                    "type": "tool_use",
                    "id": "tool-1",
                    "name": "read_file",
                    "input": {"path": "conf/settings.py"},
                }
            ]
        ),
    )

    assert answer.error_message == ""
    record = answer.response_contract_evidence.raw_response
    assert record is not None
    assert record.source_field == "content[].input"
    assert record.text == tool_input
    assert record.sha256 == _digest(tool_input)["sha256"]


# ---------------------------------------------------------------------------
# OMN-28794 second gap: a gate leg that died at its consume boundary still
# names, on the failed terminal it emits, the reply the run already folded.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("origin", "response_id", "reported_model"),
    [
        ({"id": _PROVIDER_ID, "model": _PROVIDER_MODEL}, _PROVIDER_ID, _PROVIDER_MODEL),
        ({"id": _PROVIDER_ID}, _PROVIDER_ID, None),
    ],
    ids=["both", "id-only"],
)
def test_receipt_names_answer_origin_boundary_failed_gate_keeps_first_reply(
    monkeypatch: pytest.MonkeyPatch,
    origin: dict[str, object],
    response_id: str | None,
    reported_model: str | None,
) -> None:
    """The boundary terminal keeps the first reply's record (OMN-28794).

    The first reply broke the response contract and the quality gate's consume
    boundary failed before any verdict came back, so no second try follows and
    the run ends on the terminal this handler emits. Its receipt still holds
    that reply's own id, the model it reported and the digest of its text. A
    reply that names no model keeps the name absent.
    """
    monkeypatch.setattr(transport, "uses_lan_curl_transport", lambda *_a: False)
    monkeypatch.setattr(
        transport, "get_served_model_ids", lambda *_a, **_kw: frozenset({_ALIAS})
    )
    raw = ' \n{"label":42}\n '
    encoded = raw.encode("utf-8")
    monkeypatch.setattr(
        httpx,
        "Client",
        partial(
            httpx.Client,
            transport=httpx.MockTransport(
                lambda _: httpx.Response(200, json=_reply(origin, content=raw))
            ),
        ),
    )

    producer = HandlerDelegationWorkflow(workflows={})
    correlation_id = uuid4()
    producer.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Label the venue using the JSON schema.",
            task_type="document",
            correlation_id=correlation_id,
            emitted_at=datetime.now(UTC),
            response_contract=_SCHEMA,
            tenant_id="fixture-tenant",
        )
    )
    route = ModelRoutingDecision(
        correlation_id=correlation_id,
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
    (intent,) = producer.handle_routing_decision(route)
    answer = asyncio.run(HandlerInferenceIntent().handle_async(intent))
    assert answer.error_message == ""
    folded = producer.handle_inference_response(answer)
    assert len(folded) == 1, [type(event).__name__ for event in folded]

    events = producer.handle_boundary_failure_terminal(
        ModelBoundaryFailureTerminal(
            correlation_id=correlation_id,
            failure_class="ProtocolConfigurationError",
            failure_code="FIXTURE_BOUNDARY",
            retryable=False,
            failure_reason="the gate leg's consume boundary failed the record",
            origin_topic=TOPIC_ID_QUALITY_GATE_REQUEST,
        )
    )
    # A boundary run carries no gate verdict, so it states no v2 quality-bar
    # evaluation and no v2 terminal is representable (unchanged, pre-existing);
    # the failed terminal the boundary road returns is the canonical v1 one.
    terminals = [event for event in events if isinstance(event, ModelDelegationFailed)]
    assert len(terminals) == 1, [type(event).__name__ for event in events]
    evidence = terminals[0].response_contract_evidence
    assert evidence is not None
    record = evidence.raw_response
    assert record is not None
    assert record.sha256 == hashlib.sha256(encoded).hexdigest()
    assert record.utf8_bytes == len(encoded)
    assert record.text == raw
    if _RECORD_NAMES_ORIGIN:
        assert getattr(record, "provider_response_id", None) == response_id
        assert getattr(record, "provider_reported_model", None) == reported_model


# ---------------------------------------------------------------------------
# OMN-28794 gate repair: the two older places the handler-di-gate names are
# given through the container, and a caller that swaps the part sees it answer.
# ---------------------------------------------------------------------------


async def test_omn28794_usage_projection_runs_through_the_injected_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The by-model-day projection is asked, never built in place.

    The port asks the handler the container module holds; a caller that swaps
    that part must see its swap answer. The recording subclass keeps the real
    projection behaviour, so the run is unchanged and the event it was fed is
    the run's own deciding call.
    """
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_local_delegation_dispatch as dispatch_module,
    )
    from omnimarket.nodes.node_projection_usage_by_model_day.handlers.handler_projection_usage_by_model_day import (
        HandlerProjectionUsageByModelDay,
    )
    from omnimarket.nodes.node_projection_usage_by_model_day.models import (
        ModelUsageCallDelta,
        ModelUsageCallEvent,
    )

    seen: list[object] = []

    class _Recording(HandlerProjectionUsageByModelDay):
        def handle(self, event: ModelUsageCallEvent) -> ModelUsageCallDelta:
            seen.append(event)
            return super().handle(event)

    monkeypatch.setattr(
        dispatch_module,
        "HandlerProjectionUsageByModelDay",
        _Recording,
        raising=False,
    )
    monkeypatch.setattr(
        dispatch_module,
        "USAGE_PROJECTION_BY_MODEL_DAY",
        _Recording(),
        raising=False,
    )

    run = _ScriptedLocalRun(tmp_path, monkeypatch)
    run.model = _two_part_answers
    response = await run.delegate(_TWO_PART_QUESTION)

    assert response.status == "completed", response.error_message
    assert seen, "the usage projection must run through the part a caller can inject"
    assert all(isinstance(getattr(event, "model_name", None), str) for event in seen), (
        seen
    )


async def test_omn28794_terminal_topic_comes_through_the_injected_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The declared terminal topic is asked for, never read from ``__file__``.

    The port asks the handler the container module holds; a caller that swaps
    that part must see its swap answer, and the terminal lands on the topic the
    swap names rather than on one the module picked for itself.
    """
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_local_delegation_dispatch as dispatch_module,
    )

    marker = "fixture-injected-terminal-topic"
    published: list[str] = []

    class _Publisher:
        def publish(self, *, topic: str, event_type: str, **_rest: object) -> bool:
            published.append(f"{event_type} {topic}")
            return True

    class _Topics:
        def handle(self, *, success: bool) -> str | None:
            return marker

    monkeypatch.setattr(
        dispatch_module,
        "_local_terminal_topic",
        lambda **_kw: marker,
        raising=False,
    )
    monkeypatch.setattr(
        dispatch_module,
        "TERMINAL_TOPICS",
        _Topics(),
        raising=False,
    )

    run = _ScriptedLocalRun(tmp_path, monkeypatch, terminal_publisher=_Publisher())
    run.model = _two_part_answers
    response = await run.delegate(_TWO_PART_QUESTION)

    assert response.status == "completed", response.error_message
    terminals_published = [
        entry for entry in published if entry.startswith("delegate_skill.")
    ]
    assert terminals_published == [f"delegate_skill.completed {marker}"], published


# ---------------------------------------------------------------------------
# OMN-28794 second gap, in-process road: a failed terminal reached after a reply
# that broke the response contract still names the reply its answer came from.
# ---------------------------------------------------------------------------


def _script_contract_breaking_replies(
    monkeypatch: pytest.MonkeyPatch,
    replies: list[tuple[int, dict[str, object]]],
) -> list[int]:
    """Answer the provider calls from ``replies``; the last one repeats."""
    calls: list[int] = []

    def post(*, payload: dict[str, object], **_: object) -> object:
        status, body = replies[min(len(calls), len(replies) - 1)]
        calls.append(status)
        return transport.ModelTransportResponse(
            status_code=status, json_body=body, latency_ms=1
        )

    monkeypatch.setattr(transport, "post_chat_completion", post)
    return calls


async def _delegate_with_schema(
    run: _ScriptedLocalRun, source: str
) -> ModelDelegateSkillResponse:
    response = await HandlerDelegateSkill(dispatch_port=run.port).handle(
        ModelDelegateSkillRequest(
            prompt="Label the venue using the JSON schema.",
            task_type="document",
            source=source,
            response_contract=_SCHEMA,
        )
    )
    assert isinstance(response, ModelDelegateSkillResponse)
    return response


def _assert_record_is_of(
    response: ModelDelegateSkillResponse,
    raw: str,
    response_id: str,
    reported_model: str | None,
) -> None:
    evidence = response.response_contract_evidence
    assert evidence is not None
    record = evidence.raw_response
    assert record is not None
    assert record.sha256 == hashlib.sha256(raw.encode("utf-8")).hexdigest()
    if _RECORD_NAMES_ORIGIN:
        assert getattr(record, "provider_response_id", None) == response_id
        assert getattr(record, "provider_reported_model", None) == reported_model


@pytest.mark.parametrize(
    ("origin", "reported_model"),
    [
        ({"id": _PROVIDER_ID, "model": _PROVIDER_MODEL}, _PROVIDER_MODEL),
        ({"id": _PROVIDER_ID}, None),
    ],
    ids=["both", "id-only"],
)
@pytest.mark.parametrize("source", ["external-client", "codex"])
async def test_receipt_names_answer_origin_failed_call_keeps_first_reply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    origin: dict[str, object],
    reported_model: str | None,
    source: str,
) -> None:
    """The first reply breaks the contract and no second reply ever arrives.

    The run ends on the transport-failure terminal, whose answer is the first
    reply's text, so its receipt holds that reply's id, reported model and
    digest.
    """
    run = _ScriptedLocalRun(tmp_path, monkeypatch)
    raw = ' \n{"label":42}\n '
    calls = _script_contract_breaking_replies(
        monkeypatch,
        [
            (200, _reply(origin, content=raw)),
            (400, {"error": {"message": "fixture refusal"}}),
        ],
    )

    response = await _delegate_with_schema(run, source)

    assert response.status == "failed"
    assert calls[:2] == [200, 400], calls
    _assert_record_is_of(response, raw, _PROVIDER_ID, reported_model)


@pytest.mark.parametrize("source", ["external-client", "codex"])
async def test_receipt_names_answer_origin_returned_draft_keeps_its_own_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """A later, no better reply never lends its record to an earlier draft.

    Every attempt is turned back after the gate scored it, so the failed
    terminal hands back the first, best-scoring draft. The record beside it is
    that draft's, not the record of the reply that came last.
    """
    run = _ScriptedLocalRun(tmp_path, monkeypatch)
    monkeypatch.setattr(run.port, "_is_quality_accepted", lambda *_a, **_kw: False)
    first = "The deployment region recorded in the settings file is delta-north."
    later = "The deployment region recorded in the settings file is delta-south."
    calls = _script_contract_breaking_replies(
        monkeypatch,
        [
            (200, _reply({"id": _PROVIDER_ID, "model": _PROVIDER_MODEL}, first)),
            (200, _reply({"id": "later-reply", "model": "fixture/other"}, later)),
        ],
    )

    response = await HandlerDelegateSkill(dispatch_port=run.port).handle(
        ModelDelegateSkillRequest(
            prompt="Which region does the deployment use?",
            task_type="document",
            source=source,
        )
    )

    assert isinstance(response, ModelDelegateSkillResponse)
    assert response.status == "failed"
    assert len(calls) > 1, calls
    _assert_record_is_of(response, first, _PROVIDER_ID, _PROVIDER_MODEL)


@pytest.mark.parametrize("source", ["external-client", "codex"])
@pytest.mark.parametrize(
    ("origin", "reported_model"),
    [
        ({"id": _PROVIDER_ID, "model": _PROVIDER_MODEL}, _PROVIDER_MODEL),
        ({"id": _PROVIDER_ID}, None),
    ],
    ids=["both", "id-only"],
)
async def test_receipt_names_answer_origin_no_second_try_keeps_first_reply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    origin: dict[str, object],
    reported_model: str | None,
    source: str,
) -> None:
    """One reply breaks the contract and the ladder has no other try to give."""
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_local_delegation_dispatch as dispatch_module,
    )

    monkeypatch.setattr(dispatch_module, "tier_max_retries", lambda _tier: 0)
    run = _ScriptedLocalRun(tmp_path, monkeypatch)
    raw = ' \n{"label":42}\n '
    calls = _script_contract_breaking_replies(
        monkeypatch, [(200, _reply(origin, content=raw))]
    )

    response = await _delegate_with_schema(run, source)

    assert response.status == "failed"
    assert calls == [200], calls
    _assert_record_is_of(response, raw, _PROVIDER_ID, reported_model)


@pytest.mark.parametrize("source", ["external-client", "codex"])
async def test_receipt_names_answer_origin_second_try_never_sent_keeps_first_reply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """The redraft is over the input budget, so no second try is ever sent.

    The run ends on the input-budget terminal, and its receipt still holds the
    only reply there was.
    """
    from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
        port_local_delegation_dispatch as dispatch_module,
    )

    run = _ScriptedLocalRun(tmp_path, monkeypatch)
    raw = ' \n{"label":42}\n '
    calls = _script_contract_breaking_replies(
        monkeypatch,
        [(200, _reply({"id": _PROVIDER_ID, "model": _PROVIDER_MODEL}, raw))],
    )
    monkeypatch.setattr(
        dispatch_module,
        "resolve_backend_grounding_budget",
        lambda *_a, **_kw: 1 if calls else 100_000,
    )

    response = await _delegate_with_schema(run, source)

    assert response.status == "failed"
    assert calls == [200], calls
    _assert_record_is_of(response, raw, _PROVIDER_ID, _PROVIDER_MODEL)


# ---------------------------------------------------------------------------
# OMN-28794 G2: a failed answer carries the origin of the reply it came from,
# or no record at all. Two replies, the second with no deliverable text; the
# boundary way out of each leg must not pair the first reply's retained draft
# with the second reply's record.
# ---------------------------------------------------------------------------

_FIRST_DRAFT = ' \n{"label":"first"}\n '
_SECOND_MUSING = "the second reply mused at length and returned no JSON at all"


def _workflow_evidence(raw: str) -> ModelDelegationContractEvidence:
    """One reply's contract record, as the inference leg folds it."""
    encoded = raw.encode("utf-8")
    return ModelDelegationContractEvidence(
        conveyed=True,
        validated=False,
        output_shape=EnumDelegationOutputShape.JSON,
        contract_sha256="a" * 64,
        channel="messages[0].content",
        raw_response=ModelDelegationRawResponse(
            text=raw,
            sha256=hashlib.sha256(encoded).hexdigest(),
            utf8_bytes=len(encoded),
            source_field="choices[0].message.content",
        ),
    )


def _boundary_route(correlation_id: UUID) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=correlation_id,
        task_type="document",
        selected_model=_ALIAS,
        selected_backend_id=uuid4(),
        selected_backend_ref=_BACKEND,
        endpoint_url=_ENDPOINT,
        cost_tier="low",
        tier_name="local",
        max_context_tokens=65536,
        max_tokens=4096,
        system_prompt="Return only JSON.",
        rationale="Synthetic offline test.",
    )


def _boundary_failure(cid: UUID, origin_topic: str) -> ModelBoundaryFailureTerminal:
    return ModelBoundaryFailureTerminal(
        correlation_id=cid,
        failure_class="ProtocolConfigurationError",
        failure_code="FIXTURE_BOUNDARY",
        retryable=False,
        failure_reason="the leg's consume boundary failed",
        origin_topic=origin_topic,
    )


def _workflow_through_silent_second_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[HandlerDelegationWorkflow, UUID]:
    """Reply 1 answered and the gate refused it; reply 2 folded with no text.

    The second reply carried prose with no schema-conforming JSON, so the
    deliverable extraction withheld the caller's output and the workflow folded
    an empty ``inference_content`` beside the second reply's own contract
    record. The only text the run could still hand back is the first reply's
    retained draft.
    """
    monkeypatch.setattr(hw, "is_free_tier", lambda tier: tier == "local")
    monkeypatch.setattr(hw, "tier_max_retries", lambda _tier: 9)
    monkeypatch.setattr(hw, "next_eligible_tier", lambda *_a, **_k: None)
    monkeypatch.setattr(hw, "lead_backend_refs", lambda: frozenset({_BACKEND}))
    producer = HandlerDelegationWorkflow(workflows={})
    cid = uuid4()
    producer.handle_delegation_request(
        ModelDelegationRequest(
            prompt="Label the venue using the JSON schema.",
            task_type="document",
            correlation_id=cid,
            emitted_at=datetime.now(UTC),
            response_contract=_SCHEMA,
            tenant_id="fixture-tenant",
        )
    )
    producer.handle_routing_decision(_boundary_route(cid))
    producer.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content=_FIRST_DRAFT,
            model_used=_ALIAS,
            latency_ms=42,
            prompt_tokens=10,
            completion_tokens=5,
            total_tokens=15,
            response_contract_evidence=_workflow_evidence(_FIRST_DRAFT),
        )
    )
    (routing,) = [
        event
        for event in producer.handle_gate_result(
            ModelQualityGateResult(
                correlation_id=cid,
                passed=False,
                quality_score=0.4,
                failure_reasons=("WEAK_OUTPUT: the label is thin",),
                fallback_recommended=True,
            )
        )
        if isinstance(event, ModelRoutingIntent)
    ]
    assert routing is not None
    producer.handle_routing_decision(_boundary_route(cid))
    producer.handle_inference_response(
        ModelInferenceResponseData(
            correlation_id=cid,
            content=_SECOND_MUSING,
            model_used=_ALIAS,
            latency_ms=43,
            prompt_tokens=11,
            completion_tokens=6,
            total_tokens=17,
            response_contract_evidence=_workflow_evidence(_SECOND_MUSING),
        )
    )
    return producer, cid


def _refuse_the_silent_reply(producer: HandlerDelegationWorkflow, cid: UUID) -> None:
    """The gate refuses the second reply and the run waits for a new decision."""
    intents = producer.handle_gate_result(
        ModelQualityGateResult(
            correlation_id=cid,
            passed=False,
            quality_score=0.0,
            failure_reasons=("WEAK_OUTPUT: nothing to grade",),
            fallback_recommended=True,
        )
    )
    routing = [event for event in intents if isinstance(event, ModelRoutingIntent)]
    assert [type(event).__name__ for event in routing] == ["ModelRoutingIntent"], [
        type(event).__name__ for event in intents
    ]


def _boundary_terminal_of(
    producer: HandlerDelegationWorkflow, cid: UUID, origin_topic: str
) -> ModelDelegationFailed:
    events = producer.handle_boundary_failure_terminal(
        _boundary_failure(cid, origin_topic)
    )
    (terminal,) = [
        event for event in events if isinstance(event, ModelDelegationFailed)
    ]
    return terminal


def test_receipt_names_answer_origin_boundary_gate_leg_pairs_one_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate leg dies after the silent second reply folded (OMN-28794).

    The terminal hands back the first reply's retained draft, so it carries no
    record: the only record the workflow holds is the second reply's, and
    content and record belong to one reply or there is no record.
    """
    producer, cid = _workflow_through_silent_second_reply(monkeypatch)
    terminal = _boundary_terminal_of(producer, cid, TOPIC_ID_QUALITY_GATE_REQUEST)
    assert terminal.content, terminal.content
    assert terminal.response_contract_evidence is None


def test_receipt_names_answer_origin_boundary_routing_leg_pairs_one_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The routing leg dies waiting for the round-three decision (OMN-28794).

    The run has folded a silent second reply and refused it, so it waits for a
    fresh routing decision while holding the first reply's draft and the second
    reply's record. The terminal keeps the draft and carries no record.
    """
    producer, cid = _workflow_through_silent_second_reply(monkeypatch)
    _refuse_the_silent_reply(producer, cid)
    terminal = _boundary_terminal_of(producer, cid, TOPIC_ID_ROUTING_REQUEST)
    assert terminal.content, terminal.content
    assert terminal.response_contract_evidence is None


def test_receipt_names_answer_origin_boundary_inference_leg_pairs_one_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The inference leg dies waiting for the round-three call (OMN-28794).

    The round-three decision is in hand and the run waits for its inference
    response, holding the first reply's draft and the second reply's record.
    The terminal keeps the draft and carries no record.
    """
    producer, cid = _workflow_through_silent_second_reply(monkeypatch)
    _refuse_the_silent_reply(producer, cid)
    producer.handle_routing_decision(_boundary_route(cid))
    terminal = _boundary_terminal_of(producer, cid, TOPIC_ID_INFERENCE_REQUEST)
    assert terminal.content, terminal.content
    assert terminal.response_contract_evidence is None
