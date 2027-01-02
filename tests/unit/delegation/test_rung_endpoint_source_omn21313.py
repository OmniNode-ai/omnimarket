# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-21313 AC4: provenance names the source of the endpoint a rung actually calls.

The routing overlay's ``local_endpoints`` are bound after the
``BIFROST_OVERLAY_PATH`` file and win over it (OMN-23871). The field provenance
must then name ``local_endpoints`` for every field that declaration supplied,
and keep naming the file for the fields only the file supplied.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
import yaml

import omnimarket
from omnimarket.adapters.llm.bifrost import (
    config_loader_bifrost_delegation as loader,
)
from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
    load_bifrost_delegation_config,
)
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
    load_bifrost_backends_with_provenance,
    resolve_delegation_backend,
)
from omnimarket.handlers.routing.local_endpoint_bindings import (
    LOCAL_ENDPOINTS_OVERLAY_SOURCE,
)
from omnimarket.models.delegation.model_earlier_model_attempt import (
    ModelEarlierModelAttempt,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.dispatch_progress import (
    budget_cancelled_result,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.models.model_delegation_dispatch_progress import (
    ModelDelegationDispatchProgress,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch_port,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_observation import (
    ModelLlmDelegationCallObservation,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_SLUG
from tests.helpers.tenant_registry import mirror_tenant_in_store

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(omnimarket.__file__).resolve().parent / "configs" / "bifrost_delegation.yaml"
)
_HANDLER_MODULE = (
    "omnimarket.nodes.node_llm_delegation_call_effect.handlers"
    ".handler_llm_delegation_call"
)
_BACKEND = "local-coder"
_DECLARED_MODEL = "declared-model"
_FILE_MODEL = "file-model"
_FILE_TIMEOUT_MS = 111000
# An answer the ``document`` gate accepts, so the dispatched rung succeeds.
_ANSWER = (
    "### ANSWER\n"
    "The sky is blue because Rayleigh scattering by air molecules scatters "
    "short blue wavelengths of sunlight far more strongly than red ones."
)


class _Rung(ThreadingHTTPServer):
    """A loopback model server that records the chat POSTs it receives."""

    def __init__(self, served_model: str) -> None:
        super().__init__(("127.0.0.1", 0), _RungHandler)
        self.served_model = served_model
        self.chat_status = 200
        self.posts: list[dict[str, Any]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/v1/chat/completions"


class _RungHandler(BaseHTTPRequestHandler):
    server: _Rung

    def _reply(self, body: dict[str, Any], status: int = 200) -> None:
        payload = json.dumps(body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        self._reply({"data": [{"id": self.server.served_model}]})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        self.server.posts.append(json.loads(self.rfile.read(length)))
        if self.server.chat_status != 200:
            self._reply({"error": "refused"}, self.server.chat_status)
            return
        self._reply(
            {
                "model": self.server.served_model,
                "choices": [
                    {
                        "message": {"role": "assistant", "content": _ANSWER},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 1,
                    "completion_tokens": 1,
                    "total_tokens": 2,
                },
            }
        )

    def log_message(self, format: str, *args: Any) -> None:
        return None


def _serve(served_model: str) -> Iterator[_Rung]:
    server = _Rung(served_model)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def declared_rung() -> Iterator[_Rung]:
    yield from _serve(_DECLARED_MODEL)


@pytest.fixture
def file_rung() -> Iterator[_Rung]:
    yield from _serve(_FILE_MODEL)


def _bind_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, endpoint_url: str
) -> Path:
    path = tmp_path / "bifrost_overrides.yaml"
    row = {
        "backend_id": _BACKEND,
        "endpoint_url": endpoint_url,
        "model_name": _FILE_MODEL,
        "timeout_ms": _FILE_TIMEOUT_MS,
    }
    path.write_text(yaml.safe_dump({"backends": [row]}), encoding="utf-8")
    monkeypatch.setenv("BIFROST_CONTRACT_PATH", str(CONTRACT))
    monkeypatch.setenv("BIFROST_OVERLAY_PATH", str(path))
    return path


def _declare_local_endpoint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    endpoint_url: str,
    model_name: str = _DECLARED_MODEL,
) -> None:
    path = tmp_path / "routing_overlay.yaml"
    row = {
        "backend_id": _BACKEND,
        "provider": "local",
        "tier": "local",
        "endpoint_url": endpoint_url,
        "model_name": model_name,
    }
    path.write_text(
        yaml.safe_dump(
            {
                "schema_version": "delegation_routing_overlay.v1",
                "local_endpoints": {"backends": [row]},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("DELEGATION_ROUTING_OVERLAY_PATH", str(path))


def _resolve() -> ModelResolvedDelegationBackend:
    """Resolve from the environment bindings, as the in-process dispatch does."""
    # Explicit None: this suite's conftest replaces the keyword default with an
    # absent path, which would hide the BIFROST_OVERLAY_PATH binding.
    return resolve_delegation_backend(
        "research", backend_id=_BACKEND, overlay_path=None
    )


def _call(backend: ModelResolvedDelegationBackend) -> Any:
    request = ModelLlmDelegationCallRequest(
        request_id="req-omn21313",
        correlation_id="corr-omn21313",
        causation_id="caus-omn21313",
        model_id=backend.model_id,
        model_id_source=backend.model_id_source,
        endpoint_ref=backend.endpoint_ref,
        prompt="summarise this",
        prompt_hash="",
        task_type="research",
        model_tier="local",
        provider=backend.backend_id,
        timeout_seconds=30.0,
    )
    with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
        return HandlerLlmDelegationCall()(request)


def test_the_rung_calls_the_declared_endpoint_and_provenance_names_its_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
) -> None:
    file_path = _bind_file(tmp_path, monkeypatch, file_rung.url)
    _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)

    backend = _resolve()
    result = _call(backend)

    assert result.success is True, result.error_message
    assert len(declared_rung.posts) == 1
    assert file_rung.posts == []
    assert LOCAL_ENDPOINTS_OVERLAY_SOURCE in backend.model_id_source
    assert str(file_path) not in backend.model_id_source

    merged, provenance = load_bifrost_backends_with_provenance()
    row = next(b for b in merged if b["backend_id"] == _BACKEND)
    for field_name in ("endpoint_url", "model_name"):
        record = provenance.source_for(_BACKEND, field_name)
        assert record is not None
        assert record.value == row[field_name]
        assert record.source_ref == LOCAL_ENDPOINTS_OVERLAY_SOURCE

    # The file still wins the field only it declares, and is still named for it.
    timeout = provenance.source_for(_BACKEND, "timeout_ms")
    assert timeout is not None
    assert row["timeout_ms"] == _FILE_TIMEOUT_MS
    assert timeout.source_ref == str(file_path)


def test_a_refused_call_names_the_declared_source_in_its_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
) -> None:
    """The attempt's error message is the text a delegation receipt carries."""
    file_path = _bind_file(tmp_path, monkeypatch, file_rung.url)
    _declare_local_endpoint(
        tmp_path, monkeypatch, declared_rung.url, model_name="not-served-model"
    )

    result = _call(_resolve())

    assert result.success is False
    message = result.error_message or ""
    assert LOCAL_ENDPOINTS_OVERLAY_SOURCE in message
    assert str(file_path) not in message
    assert declared_rung.posts == []
    assert file_rung.posts == []


def test_with_no_declared_endpoint_the_file_is_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    file_rung: _Rung,
) -> None:
    file_path = _bind_file(tmp_path, monkeypatch, file_rung.url)
    monkeypatch.delenv("DELEGATION_ROUTING_OVERLAY_PATH", raising=False)

    backend = _resolve()

    assert backend.endpoint_ref == file_rung.url
    assert str(file_path) in backend.model_id_source
    _, provenance = load_bifrost_backends_with_provenance()
    record = provenance.source_for(_BACKEND, "endpoint_url")
    assert record is not None
    assert record.source_ref == str(file_path)


def test_the_bifrost_loader_provenance_names_the_declared_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
) -> None:
    """The record the canonical loader builds for its shadow warning agrees."""
    file_path = _bind_file(tmp_path, monkeypatch, file_rung.url)
    _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)

    with patch.object(
        loader,
        "warn_overlay_shadowed_authoritative_fields",
        wraps=loader.warn_overlay_shadowed_authoritative_fields,
    ) as warn:
        config = load_bifrost_delegation_config(
            config_path=CONTRACT, overlay_path=file_path
        )

    bound = next(b for b in config.backends if b.backend_id == _BACKEND)
    assert bound.endpoint_url == declared_rung.url
    (provenance,) = warn.call_args.args
    for field_name in ("endpoint_url", "model_name"):
        record = provenance.source_for(_BACKEND, field_name)
        assert record is not None
        assert record.source_ref == LOCAL_ENDPOINTS_OVERLAY_SOURCE


def _dispatch(tmp_path: Path, effect_handler: Any = None) -> dict[str, Any]:
    """Run the in-process dispatch port on the real call handler."""
    mirror_tenant_in_store(tmp_path / "evidence.sqlite", HOUSE_TENANT_SLUG)
    port = LocalDelegationDispatchPort(
        effect_handler=effect_handler or HandlerLlmDelegationCall(),
        evidence_db_path=tmp_path / "evidence.sqlite",
        effect_process_boundary=False,
    )
    with patch(f"{_HANDLER_MODULE}._is_endpoint_healthy", return_value=True):
        return asyncio.run(
            port.dispatch(
                prompt="Why is the sky blue?",
                task_type="document",
                correlation_id=uuid4(),
                max_tokens=256,
                source_file_path=None,
                source_session_id=None,
                wait=True,
                execution_timeout_seconds=240,
                terminal_delivery_margin_seconds=60,
                quality_contract_mode="extend_task_class",
                acceptance_criteria=(),
                tenant_id=HOUSE_TENANT_SLUG,
                backend_id=_BACKEND,
            )
        )


@pytest.mark.parametrize(
    ("declare_local", "expected"),
    [(True, "local_endpoints"), (False, "bifrost_overlay")],
)
def test_the_receipt_of_a_successful_rung_names_the_endpoint_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
    declare_local: bool,
    expected: str,
) -> None:
    _bind_file(tmp_path, monkeypatch, file_rung.url)
    # As in ``_resolve``: this suite's conftest replaces the default overlay path.
    kwdefaults = resolve_delegation_backend.__kwdefaults__
    assert kwdefaults is not None
    monkeypatch.setitem(kwdefaults, "overlay_path", None)
    if declare_local:
        _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)
    else:
        monkeypatch.delenv("DELEGATION_ROUTING_OVERLAY_PATH", raising=False)

    result = _dispatch(tmp_path)

    called = declared_rung if declare_local else file_rung
    assert called.posts, result.get("error_message")
    assert result["status"] == "completed", result.get("error_message")
    attempt = result["attempts"][0]
    assert attempt["quality_gate_passed"] is True
    assert f"endpoint_source={expected}" in attempt["acceptance_detail"].split()
    # The pinned consumer refuses an unknown key, so none is emitted yet.
    assert "endpoint_source" not in attempt
    record = ModelDelegateSkillAttemptRecord.model_validate(
        {
            "tier": attempt["tier"],
            "backend_id": attempt["backend_id"],
            "model_id": attempt["model_id"],
            "quality_gate_passed": attempt["quality_gate_passed"],
            "acceptance_detail": attempt["acceptance_detail"],
        }
    )
    assert f"endpoint_source={expected}" in record.acceptance_detail


def test_a_successful_split_unit_rung_names_the_endpoint_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared_rung: _Rung
) -> None:
    """A split unit is a rung of its own and its receipt names the source too."""
    _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)
    backend = _resolve()
    outcome = MagicMock()
    outcome.recorded_backend.return_value = backend
    outcome.result.actual_cost_usd = 0
    outcome.result.latency_ms = 5
    outcome.result.content = "answer"
    ports = object.__new__(dispatch_port._LocalShrinkPorts)
    ports.__dict__.update(
        _run_attempt=AsyncMock(return_value=outcome),
        _is_accepted=lambda *_: True,
        _caps=MagicMock(),
        _task_type="document",
        _correlation_id=uuid4(),
        _max_tokens=256,
        _temperature=None,
        _quality_contract_mode="extend_task_class",
        _acceptance_criteria=(),
        _system_prompt=None,
        _response_format=None,
        _files_read=(),
    )
    unit = MagicMock()
    unit.size_band.value = "S"

    with (
        patch.object(dispatch_port, "unit_slice_text", return_value="text"),
        patch.object(dispatch_port, "record_attempt_rubric_verdict") as verdict,
        patch.object(dispatch_port, "apply_measured_rubric") as gate,
    ):
        verdict.return_value.model_dump.return_value = {}
        gate.return_value.quality_score = 1.0
        gate.return_value.failure_reasons = ()
        unit_outcome = asyncio.run(ports._run(backend, unit))

    assert unit_outcome.passed is True
    assert unit_outcome.attempt["acceptance_detail"] == (
        "endpoint_source=local_endpoints"
    )


def _bind_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
    declare_local: bool,
) -> _Rung:
    """Bind the file and, when asked, the declaration; return the rung to be called."""
    _bind_file(tmp_path, monkeypatch, file_rung.url)
    kwdefaults = resolve_delegation_backend.__kwdefaults__
    assert kwdefaults is not None
    monkeypatch.setitem(kwdefaults, "overlay_path", None)
    if not declare_local:
        monkeypatch.delenv("DELEGATION_ROUTING_OVERLAY_PATH", raising=False)
        return file_rung
    _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)
    return declared_rung


@pytest.mark.parametrize(
    ("declare_local", "expected"),
    [(True, "local_endpoints"), (False, "bifrost_overlay")],
)
def test_the_receipt_of_a_rung_answering_http_500_names_the_endpoint_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
    declare_local: bool,
    expected: str,
) -> None:
    called = _bind_dispatch(
        tmp_path, monkeypatch, declared_rung, file_rung, declare_local
    )
    called.chat_status = 500

    result = _dispatch(tmp_path)

    assert called.posts, result.get("error_message")
    assert result["status"] != "completed"
    attempt = result["attempts"][-1]
    assert attempt["failure_class"] == "model_unavailable"
    assert f"endpoint_source={expected}" in attempt["acceptance_detail"].split()
    assert "endpoint_source" not in attempt


class _ReAimedCall:
    """The real call, reporting one failed earlier model before its answer."""

    def __call__(self, request: ModelLlmDelegationCallRequest) -> Any:
        earlier = ModelEarlierModelAttempt(
            model_id="throttled-model",
            failure_class=EnumDelegationFailureClass.RATE_LIMITED,
            error_message="429",
            http_status=429,
        )
        return HandlerLlmDelegationCall()(request).model_copy(
            update={"earlier_model_attempts": (earlier,)}
        )


def test_an_earlier_failed_model_call_names_the_endpoint_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    file_rung: _Rung,
) -> None:
    _bind_dispatch(tmp_path, monkeypatch, declared_rung, file_rung, True)

    result = _dispatch(tmp_path, _ReAimedCall())

    earlier = result["attempts"][0]
    assert earlier["model_id"] == "throttled-model", result.get("error_message")
    assert "endpoint_source=local_endpoints" in earlier["acceptance_detail"].split()


def test_a_local_model_fall_through_record_names_the_endpoint_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared_rung: _Rung
) -> None:
    _declare_local_endpoint(
        tmp_path, monkeypatch, declared_rung.url, model_name="not-served-model"
    )
    backend = _resolve()
    result = _call(backend)
    assert result.success is False

    attempt = dispatch_port._local_rung_attempt(
        backend,
        result,
        EnumDelegationFailureClass.MODEL_UNAVAILABLE,
        "refused",
        configuration={},
        size_band=None,
    )

    assert attempt["acceptance_detail"] == "endpoint_source=local_endpoints"


def test_a_split_unit_with_no_answer_names_the_endpoint_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, declared_rung: _Rung
) -> None:
    _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)
    backend = _resolve()
    outcome = MagicMock()
    outcome.recorded_backend.return_value = backend
    outcome.result = None
    outcome.failure_message = "timed out"
    ports = object.__new__(dispatch_port._LocalShrinkPorts)
    ports.__dict__.update(
        _run_attempt=AsyncMock(return_value=outcome),
        _caps=MagicMock(),
        _task_type="document",
        _correlation_id=uuid4(),
        _max_tokens=256,
        _temperature=None,
        _quality_contract_mode="extend_task_class",
        _acceptance_criteria=(),
        _system_prompt=None,
        _response_format=None,
        _files_read=(),
    )
    unit = MagicMock()
    unit.size_band.value = "S"

    with patch.object(dispatch_port, "unit_slice_text", return_value="text"):
        unit_outcome = asyncio.run(ports._run(backend, unit))

    assert unit_outcome.attempt["acceptance_detail"] == (
        "endpoint_source=local_endpoints"
    )


@pytest.mark.parametrize("call_failed", [False, True])
def test_a_rung_cancelled_mid_call_names_the_endpoint_source(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared_rung: _Rung,
    call_failed: bool,
) -> None:
    """The budget cancels the run: the in-flight rung and its failed calls."""
    _declare_local_endpoint(tmp_path, monkeypatch, declared_rung.url)
    progress = ModelDelegationDispatchProgress()
    dispatch_port._start_in_flight_attempt(progress, _resolve())
    if call_failed:
        progress.in_flight_calls.append(
            ModelLlmDelegationCallObservation(
                phase="finished",
                model_id=_DECLARED_MODEL,
                success=False,
                failure_class=EnumDelegationFailureClass.RATE_LIMITED,
                http_status=429,
                error_message="429",
            )
        )

    result = budget_cancelled_result(
        progress, cancel_message="cancelled", cancelled_stage="dispatch"
    )

    assert result["attempts"]
    for attempt in result["attempts"]:
        assert "endpoint_source=local_endpoints" in attempt["acceptance_detail"].split()
