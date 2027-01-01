# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build loop, demo fanout and rung eval send no model call of their own (OMN-28894).

A moved call put back as a direct call is refused by the gate, and each place
is driven to show where its request now goes.
"""

from __future__ import annotations

import importlib
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.nodes.node_direct_model_call_check_effect.runtime_direct_model_call import (
    main,
)
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.nodes.node_demo_fanout_orchestrator.handlers import handler_fanout
from omnimarket.nodes.node_demo_fanout_orchestrator.models.model_fanout_request import (
    ModelDemoFanoutRequest,
    ModelDemoModelConfig,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NODES = "src/omnimarket/nodes"
MOVED = (
    f"{NODES}/node_build_loop_orchestrator/assemble_live.py",
    f"{NODES}/node_demo_fanout_orchestrator/handlers/handler_fanout.py",
    "src/omnimarket/delegation/rung_eval/runner.py",
)
DIRECT_CALLS = {
    "http": """

def _put_back(base: str) -> None:
    import httpx

    httpx.post(f"{base}/v1/chat/completions", json={"messages": [], "model": "m"})
""",
    "cli": """

def _put_back_cli(task: str) -> None:
    import subprocess

    subprocess.run(["claude", "-p", task], check=False)
""",
}


def _gate(tree: Path, relative: str, source: str) -> int:
    planted = tree / relative
    planted.parent.mkdir(parents=True)
    planted.write_text(source, "utf-8")
    for args in (("init", "-q"), ("add", "src")):
        subprocess.run(
            ["git", *args], cwd=tree, check=True, env=scrub_git_location_env()
        )
    return main(["--repo", "omnimarket", "--repo-root", str(tree)])


@pytest.mark.parametrize("relative", MOVED)
def test_moved_place_passes_as_it_stands(tmp_path: Path, relative: str) -> None:
    assert _gate(tmp_path, relative, (ROOT / relative).read_text("utf-8")) == 0


@pytest.mark.parametrize("kind", sorted(DIRECT_CALLS))
@pytest.mark.parametrize("relative", MOVED)
def test_direct_call_put_back_is_refused(
    tmp_path: Path, relative: str, kind: str
) -> None:
    source = (ROOT / relative).read_text("utf-8") + DIRECT_CALLS[kind]
    assert _gate(tmp_path, relative, source) == 1


@pytest.fixture
def assemble_live(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> ModuleType:
    """Import the module under a set folder: it reads OMNI_HOME at import."""
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    return importlib.import_module(
        "omnimarket.nodes.node_build_loop_orchestrator.assemble_live"
    )


@pytest.fixture
def sent(
    monkeypatch: pytest.MonkeyPatch, assemble_live: ModuleType
) -> list[dict[str, Any]]:
    """Capture what the inference effect's handler hands its transport."""
    calls: list[dict[str, Any]] = []

    async def _execute(_self: object, **kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        content = (
            '{"src/a.py": "x = 1"}' if kwargs["payload"]["model"] == "coder" else "skip"
        )
        return {
            "model": "m",
            "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }

    monkeypatch.setattr(
        assemble_live.TransportHolderLlmHttp,
        "_execute_llm_http_call",
        _execute,
    )
    return calls


async def test_build_loop_classify_goes_through_the_inference_effect(
    monkeypatch: pytest.MonkeyPatch,
    assemble_live: ModuleType,
    sent: list[dict[str, Any]],
) -> None:
    monkeypatch.setattr(assemble_live, "LLM_FAST_URL", "http://inference.invalid:8001")
    monkeypatch.setattr(assemble_live, "LLM_FAST_MODEL_NAME", "fast")
    ticket = assemble_live.ScoredTicket(ticket_id="T-1", title="t", rsd_score=1.0)

    answer = await assemble_live.LiveTicketClassifyHandler()._classify_one(ticket)

    assert answer == ("skip", "llm_classifier", "skip")
    assert sent[0]["url"] == "http://inference.invalid:8001/v1/chat/completions"
    assert sent[0]["payload"]["chat_template_kwargs"] == {"enable_thinking": False}


async def test_build_loop_codegen_goes_through_the_inference_effect(
    monkeypatch: pytest.MonkeyPatch,
    assemble_live: ModuleType,
    sent: list[dict[str, Any]],
) -> None:
    costs: list[dict[str, object]] = []
    monkeypatch.setattr(
        assemble_live.LiveBuildDispatchHandler,
        "_record_llm_cost",
        staticmethod(lambda **kwargs: costs.append(kwargs)),
    )

    files = await assemble_live.LiveBuildDispatchHandler()._call_llm(
        url="http://inference.invalid:8000/v1/chat/completions",
        model="coder",
        prompt="You are an autonomous coding agent.",
    )

    assert files == {"src/a.py": "x = 1"}
    assert sent[0]["url"] == "http://inference.invalid:8000/v1/chat/completions"
    assert (costs[0]["usage"].tokens_input, costs[0]["usage"].tokens_output) == (3, 2)


class _Delegate:
    def __init__(self, code: int = 0) -> None:
        self.argv: list[list[str]] = []
        self.code = code

    def __call__(
        self, argv: Sequence[str], stdin: str, timeout: float
    ) -> tuple[int, str, str]:
        self.argv.append(list(argv))
        receipt = {
            "result": {
                "response": f"answer to {stdin}",
                "model_name": "served",
                "metrics": {"input_tokens": 7, "output_tokens": 4},
            }
        }
        return self.code, json.dumps(receipt), "refused" if self.code else ""


def _request(**config: Any) -> ModelDemoFanoutRequest:
    return ModelDemoFanoutRequest(
        run_id=uuid4(),
        correlation_id=uuid4(),
        tasks=["ping"],
        model_configs=[ModelDemoModelConfig(endpoint_url="label://x", **config)],
    )


@pytest.mark.parametrize("provider", ["openai_compatible", "claude_cli"])
async def test_demo_live_providers_both_delegate(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    delegate = _Delegate()
    monkeypatch.setattr(handler_fanout, "_run_subprocess", delegate)

    result = await handler_fanout.HandlerDemoFanoutOrchestrator().handle(
        _request(model_id="m1", provider=provider, backend_id="b1")
    )

    argv = delegate.argv[0]
    assert argv[1] == "delegate"
    assert argv[argv.index("--backend-id") + 1] == "b1"
    only = result.results[0]
    assert only.output_text == "answer to ping"
    assert (only.prompt_tokens, only.completion_tokens, only.error) == (7, 4, None)


async def test_demo_failed_delegation_is_reported_on_the_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handler_fanout, "_run_subprocess", _Delegate(code=1))

    result = await handler_fanout.HandlerDemoFanoutOrchestrator().handle(
        _request(model_id="m1", backend_id="b1")
    )

    assert result.results[0].error == "onex delegate exited with status 1: refused"


def _record(*backend_ids: str) -> ModelDelegationRoutingOverlay:
    backends = [
        {
            "backend_id": backend_id,
            "kind": "endpoint",
            "endpoint_url": "http://inference.invalid:8000/v1/chat/completions",
            "model_name": "m",
            "tier": "local",
        }
        for backend_id in backend_ids
    ]
    data: dict[str, Any] = {"schema_version": "delegation_routing_overlay.v1"}
    if backends:
        data["local_endpoints"] = {"backends": backends}
    return ModelDelegationRoutingOverlay.model_validate(data)


async def test_demo_request_without_backend_id_takes_the_records_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delegate = _Delegate()
    monkeypatch.setattr(handler_fanout, "_run_subprocess", delegate)
    monkeypatch.setattr(
        handler_fanout,
        "load_delegation_routing_overlay",
        lambda: _record("first", "second"),
    )

    result = await handler_fanout.HandlerDemoFanoutOrchestrator().handle(
        _request(model_id="m1")
    )

    argv = delegate.argv[0]
    assert argv[argv.index("--backend-id") + 1] == "first"
    assert result.results[0].error is None


async def test_demo_without_any_declared_backend_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    delegate = _Delegate()
    monkeypatch.setattr(handler_fanout, "_run_subprocess", delegate)
    monkeypatch.setattr(handler_fanout, "load_delegation_routing_overlay", _record)

    with pytest.raises(RuntimeError, match="backend_id"):
        await handler_fanout.HandlerDemoFanoutOrchestrator().handle(
            _request(model_id="m1")
        )

    assert delegate.argv == []
