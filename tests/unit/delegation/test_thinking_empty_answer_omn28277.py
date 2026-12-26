# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28277: thinking that spends the whole output budget is not an answer.

A reasoning model served locally can spend every output token on its thinking
and return no answer text. Three things are held here: a sampling value can be
scoped to one served model (``<task_class>@<model_id>``), so a bound or a
thinking switch never reaches a provider it was not meant for; an attempt that
ends that way is a named failure that is asked once more with thinking off when
no other rung is left; and a ladder rung with neither thinking off nor a bound
is reported.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_DNS, UUID, uuid4, uuid5

import pytest
import yaml
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.cli import cli_explain_routing
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.handlers import delegation_sampling_reader as reader
from omnimarket.handlers import delegation_thinking_control as thinking_control
from omnimarket.handlers.delegation_thinking_control import (
    REASONING_ONLY_TRUNCATION_ERROR_MESSAGE,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
)
from omnimarket.handlers.routing.measured_correct_ceiling import CODE_BUDGET_OVERLAY_ID
from omnimarket.handlers.routing.routing_tiers_path import (
    ROUTING_TIERS_PACKAGED_DEFAULT_PATH,
)
from omnimarket.inference.provider_finish_reason import (
    TRUNCATED_RESPONSE_ERROR_MESSAGE,
)
from omnimarket.models.delegation.wire import parse_delegation_config_yaml
from omnimarket.models.model_delegation_code_budget import ModelClassSampling
from omnimarket.models.routing.model_escalation_decision_result import (
    ModelEscalationDecisionResult,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegation_orchestrator.enums import EnumDelegationState
from omnimarket.nodes.node_delegation_orchestrator.handlers.handler_delegation_workflow import (
    HandlerDelegationWorkflow,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_orchestrator.models.model_inference_response_data import (
    ModelInferenceResponseData,
)
from omnimarket.nodes.node_delegation_routing_reducer.models.model_routing_decision import (
    ModelRoutingDecision,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_inference_intent import (
    HandlerInferenceIntent,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]

CLASS = "reasoning"
MODEL = "served-reasoner"
OTHER = "remote-reasoner"
LOCAL_URL = "http://127.0.0.1:8000/v1/chat/completions"
REMOTE_URL = "https://provider.example/v1/chat/completions"
ANSWER = "### ANSWER\nThe second train arrives first, because it leaves earlier."
BOUND = 640

_BASE_OVERLAY = (
    "class_budgets_s:\n"
    "  reasoning: 600\n"
    "sizing_margin: 1.5\n"
    "round_up_to_s: 60\n"
    "min_completed_samples: 3\n"
    "ceiling_s: 600\n"
    "input_ceilings:\n"
    "  local-coder:\n"
    "    reasoning: 65536\n"
    "  local-heavy-reasoning:\n"
    "    reasoning: 65536\n"
)


@pytest.fixture
def overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path))

    def write(class_sampling: str) -> None:
        path = tmp_path / CODE_BUDGET_OVERLAY_ID / "overlay.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_BASE_OVERLAY + class_sampling, encoding="utf-8")

    write("")
    return write


_SCOPED = (
    "class_sampling:\n"
    f"  {CLASS}@{MODEL}:\n"
    "    enable_thinking: true\n"
    f"    thinking_token_budget: {BOUND}\n"
)


def test_the_model_entry_goes_over_the_class_entry(overlay: Any) -> None:
    overlay(
        "class_sampling:\n"
        f"  {CLASS}:\n    enable_thinking: true\n    top_p: 0.5\n"
        f"  {CLASS}@{MODEL}:\n    thinking_token_budget: {BOUND}\n"
    )
    both = reader.read_model_sampling_settings(
        CLASS, MODEL, class_wide=True, files=False
    )
    assert both == ModelClassSampling(
        enable_thinking=True, top_p=0.5, thinking_token_budget=BOUND
    )
    assert reader.read_model_sampling_settings(
        CLASS, MODEL, class_wide=False, files=False
    ) == ModelClassSampling(thinking_token_budget=BOUND)
    assert (
        reader.read_model_sampling_settings(CLASS, OTHER, class_wide=False, files=False)
        is None
    )


@pytest.mark.parametrize("field", ["temperature: 0.2", "max_tokens: 64"])
def test_a_model_entry_refuses_a_value_it_would_not_apply(
    overlay: Any, field: str
) -> None:
    overlay(f"class_sampling:\n  {CLASS}@{MODEL}:\n    {field}\n")
    with pytest.raises(NodeOverlayError):
        reader.read_model_sampling_settings(CLASS, MODEL, class_wide=True, files=False)


# ---------------------------------------------------------------------------
# The bus path
# ---------------------------------------------------------------------------


def _request(cid: UUID) -> ModelDelegationRequest:
    return ModelDelegationRequest(
        prompt="Which train arrives first?",
        task_type=CLASS,
        correlation_id=cid,
        emitted_at=datetime.now(UTC),
        max_tokens=8192,
    )


def _routing(
    cid: UUID, model: str, url: str, tier: str = "local"
) -> ModelRoutingDecision:
    return ModelRoutingDecision(
        correlation_id=cid,
        task_type=CLASS,
        selected_model=model,
        selected_backend_id=uuid5(NAMESPACE_DNS, "omninode.ai/backends/local"),
        endpoint_url=url,
        cost_tier="low",
        max_context_tokens=65536,
        max_tokens=8192,
        system_prompt="You are an analyst.",
        rationale="fixture",
        tier_name=tier,
    )


def _dispatched(
    model: str, url: str = LOCAL_URL, tier: str = "local"
) -> tuple[HandlerDelegationWorkflow, UUID, ModelInferenceIntent]:
    handler = HandlerDelegationWorkflow()
    cid = uuid4()
    handler.handle_delegation_request(_request(cid))
    events = handler.handle_routing_decision(_routing(cid, model, url, tier))
    (intent,) = [e for e in events if isinstance(e, ModelInferenceIntent)]
    return handler, cid, intent


def _last_rung(monkeypatch: pytest.MonkeyPatch, handler: Any) -> None:
    monkeypatch.setattr(handler, "_maybe_retry_sibling_backend", lambda *_a, **_k: None)
    monkeypatch.setattr(
        handler,
        "_decide_escalation",
        lambda *_a, **_k: ModelEscalationDecisionResult(
            can_escalate=False, terminal_failure_reason="fixture_no_higher_tier"
        ),
    )


def _failed(cid: UUID, message: str) -> ModelInferenceResponseData:
    return ModelInferenceResponseData(
        correlation_id=cid,
        content="",
        model_used=MODEL,
        latency_ms=10,
        error_message=message,
        completion_tokens=8192,
    )


def _intents(events: Any) -> list[ModelInferenceIntent]:
    return [e for e in events if isinstance(e, ModelInferenceIntent)]


def test_the_bus_sends_the_value_scoped_to_the_routed_model_only(
    overlay: Any,
) -> None:
    overlay(_SCOPED)
    _, _, intent = _dispatched(MODEL)
    options = intent.provider_request_options
    assert options["thinking_budget_tokens"] == BOUND
    assert options["thinking_token_budget"] == BOUND
    assert options["chat_template_kwargs"] == {"enable_thinking": True}

    _, _, other = _dispatched(OTHER, REMOTE_URL)
    assert "thinking_budget_tokens" not in (other.provider_request_options or {})


def test_the_bus_does_not_start_applying_class_wide_entries(overlay: Any) -> None:
    overlay(f"class_sampling:\n  {CLASS}:\n    top_p: 0.5\n")
    _, _, intent = _dispatched(MODEL)
    assert "top_p" not in (intent.provider_request_options or {})


@pytest.mark.parametrize(
    "message",
    [REASONING_ONLY_TRUNCATION_ERROR_MESSAGE, "API returned empty message content"],
)
def test_the_last_rung_is_asked_once_more_with_thinking_off(
    overlay: Any, monkeypatch: pytest.MonkeyPatch, message: str
) -> None:
    handler, cid, first = _dispatched(MODEL)
    assert "chat_template_kwargs" not in (first.provider_request_options or {})
    _last_rung(monkeypatch, handler)

    (second,) = _intents(handler.handle_inference_response(_failed(cid, message)))
    assert second.provider_request_options["chat_template_kwargs"] == {
        "enable_thinking": False
    }
    assert handler.workflows[cid].escalation_history[-1].failure_reasons == (message,)

    events = handler.handle_inference_response(_failed(cid, message))
    assert _intents(events) == []
    assert handler.workflows[cid].state is EnumDelegationState.FAILED


@pytest.mark.parametrize(
    ("url", "tier", "message"),
    [
        (LOCAL_URL, "local", TRUNCATED_RESPONSE_ERROR_MESSAGE),
        (REMOTE_URL, "local", REASONING_ONLY_TRUNCATION_ERROR_MESSAGE),
        (LOCAL_URL, "claude", REASONING_ONLY_TRUNCATION_ERROR_MESSAGE),
    ],
)
def test_no_thinking_off_retry_for_a_cut_answer_or_another_rung(
    overlay: Any, monkeypatch: pytest.MonkeyPatch, url: str, tier: str, message: str
) -> None:
    handler, cid, _ = _dispatched(MODEL, url, tier)
    _last_rung(monkeypatch, handler)

    events = handler.handle_inference_response(_failed(cid, message))
    assert _intents(events) == []
    assert handler.workflows[cid].state is EnumDelegationState.FAILED


@contextmanager
def _served(completion: dict[str, Any]) -> Iterator[str]:
    """A real loopback model server that answers every completion with ``completion``."""

    class _ModelServer(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._reply({"data": [{"id": MODEL}]})

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers["Content-Length"]))
            self._reply(completion)

        def _reply(self, body: dict[str, Any]) -> None:
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ModelServer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/v1/chat/completions"
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, REASONING_ONLY_TRUNCATION_ERROR_MESSAGE),
        ("   ", REASONING_ONLY_TRUNCATION_ERROR_MESSAGE),
        ("half an ans", TRUNCATED_RESPONSE_ERROR_MESSAGE),
    ],
)
def test_the_effect_names_a_cut_with_no_answer(
    overlay: Any, content: str | None, expected: str
) -> None:
    response_body = {
        "id": "chatcmpl-cut",
        "choices": [{"finish_reason": "length", "message": {"content": content}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 64, "total_tokens": 74},
    }
    intent = ModelInferenceIntent(
        base_url=LOCAL_URL,
        model=MODEL,
        system_prompt="s",
        prompt="p",
        max_tokens=64,
        temperature=0.3,
        timeout_seconds=30.0,
        correlation_id=uuid4(),
    )
    with _served(response_body) as url:
        result = HandlerInferenceIntent().handle(
            intent.model_copy(update={"base_url": url})
        )

    assert result.error_message.endswith(expected)


# ---------------------------------------------------------------------------
# The in-process path
# ---------------------------------------------------------------------------


class _ThinksUntilTold:
    """Spends every token on thinking unless thinking is switched off."""

    def __init__(self) -> None:
        self.calls: list[ModelLlmDelegationCallRequest] = []

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.calls.append(request)
        off = thinking_control.thinking_is_off(request.provider_request_options)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=ANSWER if off else "",
            finish_reason=(
                EnumProviderFinishReason.STOP
                if off
                else EnumProviderFinishReason.LENGTH
            ),
            tokens_in=11,
            tokens_out=22 if off else 4096,
            latency_ms=5,
            actual_cost_usd=Decimal("0"),
            savings_usd=Decimal("0"),
        )


def test_the_in_process_path_asks_once_more_with_thinking_off(
    overlay: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    backend = ModelResolvedDelegationBackend(
        backend_id="local-coder",
        model_id=MODEL,
        endpoint_ref=LOCAL_URL,
        tier="local",
        max_tokens=4096,
        timeout_ms=30000,
    )
    monkeypatch.setattr(
        port_mod, "resolve_delegation_backend", lambda *_a, **_k: backend
    )
    effect = _ThinksUntilTold()
    port = port_mod.LocalDelegationDispatchPort(
        effect_handler=effect,
        effect_process_boundary=False,
        evidence_db_path=tmp_path / "evidence.sqlite",
    )

    result = asyncio.run(
        port.dispatch(
            prompt="Which train arrives first?",
            task_type=CLASS,
            correlation_id=uuid4(),
            max_tokens=None,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=600,
            terminal_delivery_margin_seconds=10,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            backend_id="local-coder",
        )
    )

    off = [
        thinking_control.thinking_is_off(c.provider_request_options)
        for c in effect.calls
    ]
    assert off.count(True) == 1, off
    assert off[-1] is True
    assert result["status"] == "completed", result


# ---------------------------------------------------------------------------
# The ladder check
# ---------------------------------------------------------------------------

_LADDER_YAML = """
tiers:
  - name: local
    models:
      - id: NewModel-30B
        backend_id: local-new
        max_context_tokens: 32768
        use_for: [reasoning, research]
"""


def _unbounded(scoped: dict[str, ModelClassSampling]) -> list[tuple[str, str, str]]:
    return thinking_control.unbounded_thinking_rungs(
        parse_delegation_config_yaml(_LADDER_YAML),
        served_models={},
        scoped_sampling=lambda task, model: scoped.get(f"{task}@{model}"),
    )


def test_a_model_with_neither_off_nor_bound_is_reported() -> None:
    assert _unbounded({}) == [
        ("reasoning", "local-new", "NewModel-30B"),
        ("research", "local-new", "NewModel-30B"),
    ]
    assert (
        _unbounded(
            {
                "reasoning@NewModel-30B": ModelClassSampling(
                    thinking_token_budget=BOUND
                ),
                "research@NewModel-30B": ModelClassSampling(enable_thinking=False),
            }
        )
        == []
    )


def test_the_shipped_ladder_has_no_rung_that_can_think_without_end(
    overlay: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    """The ratchet: a shipped model or task class without off or bound fails here."""
    assert cli_explain_routing.main(["--fail-on-unbounded-thinking"]) == 0
    assert "0 self-served rung(s)" in capsys.readouterr().out


def test_the_command_fails_on_a_new_model_with_neither(
    overlay: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ladder = tmp_path / "routing_tiers.yaml"
    shipped = yaml.safe_load(ROUTING_TIERS_PACKAGED_DEFAULT_PATH.read_text())
    local = next(tier for tier in shipped["tiers"] if tier["name"] == "local")
    local["models"].append(yaml.safe_load(_LADDER_YAML)["tiers"][0]["models"][0])
    ladder.write_text(yaml.safe_dump(shipped), encoding="utf-8")
    monkeypatch.setenv("DELEGATION_ROUTING_TIERS_PATH", str(ladder))

    assert cli_explain_routing.main(["--fail-on-unbounded-thinking"]) == 1
    assert "reasoning on local-new (NewModel-30B)" in capsys.readouterr().out
