# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The process and bus seams of the harness handler: runner receipts and contract wiring (OMN-26219)."""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from importlib import resources
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    ModelDelegationBackendConfig,
)
from omnimarket.models.model_harness_backend_call import ModelHarnessRunReceipt
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_harness_process_runner as runner_module,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_delegation import (
    HandlerHarnessDelegation,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_process_runner import (
    HandlerHarnessProcessRunner,
)
from tests.unit.delegation.harness_support_omn26219 import (
    AcceptAllGate,
    ListCostSink,
    ScriptedRunner,
    TierSettings,
    call_request,
    load_overlay,
    open_quota,
    receipt,
    tier_row,
)

pytestmark = pytest.mark.unit

PACKAGE = "omnimarket.nodes.node_llm_delegation_call_effect"


class Environment:
    def __init__(self, path: Path) -> None:
        self._path = path

    def environment(self) -> dict[str, str]:
        import os

        return {"PATH": f"{self._path}:{os.environ['PATH']}", "HOME": str(self._path)}


def fake_claude(directory: Path, body: str) -> None:
    script = directory / "claude"
    script.write_text(f"#!{sys.executable}\n" + body)
    script.chmod(0o700)


SETTINGS = TierSettings({"harness-test-claude": tier_row(["subscription"])})


def claude_backend() -> ModelDelegationBackendConfig:
    return ModelDelegationBackendConfig(
        backend_id="harness-test-claude",
        provider="example-provider",
        kind="harness",
        harness="claude",
        surface="internal",
        tenant_scope="house",
        model_name="example-model",
        tier="harness",
    )


async def test_harness_process_runner_reads_the_result_record(tmp_path: Path) -> None:
    fake_claude(
        tmp_path,
        """import json, sys
args = sys.argv[1:]
assert args[args.index("--model") + 1] == "example-model"
assert "--output-format" in args
assert sys.stdin.read() == "the prompt"
print(json.dumps({"type": "result", "result": "the answer", "is_error": False,
                  "total_cost_usd": 0.0123, "usage": {"input_tokens": 11, "output_tokens": 5}}))
""",
    )
    runner = HandlerHarnessProcessRunner(
        environment=Environment(tmp_path), agents={}, settings=SETTINGS
    )
    got = await runner.run(claude_backend(), "the prompt", 20)
    assert got.exit_cause == "completed"
    assert got.answer == "the answer"
    assert (got.tokens_in, got.tokens_out) == (11, 5)
    assert got.cost_usd == Decimal("0.0123")


async def test_harness_process_runner_missing_usage_is_unknown_not_zero(
    tmp_path: Path,
) -> None:
    fake_claude(
        tmp_path,
        'import json, sys\nsys.stdin.read()\nprint(json.dumps({"type": "result", "result": "x"}))\n',
    )
    runner = HandlerHarnessProcessRunner(
        environment=Environment(tmp_path), agents={}, settings=SETTINGS
    )
    got = await runner.run(claude_backend(), "p", 20)
    assert got.exit_cause == "completed"
    assert (got.tokens_in, got.tokens_out, got.cost_usd) == (None, None, None)


async def test_harness_process_runner_error_result_is_a_failed_turn(
    tmp_path: Path,
) -> None:
    fake_claude(
        tmp_path,
        'import json, sys\nsys.stdin.read()\nprint(json.dumps({"type": "result", "result": "boom", "is_error": True}))\n',
    )
    runner = HandlerHarnessProcessRunner(
        environment=Environment(tmp_path), agents={}, settings=SETTINGS
    )
    got = await runner.run(claude_backend(), "p", 20)
    assert got.exit_cause == "turn_failed"
    assert got.answer == ""


async def test_harness_process_runner_deadline_is_a_timeout(tmp_path: Path) -> None:
    fake_claude(tmp_path, "import sys, time\nsys.stdin.read()\ntime.sleep(30)\n")
    runner = HandlerHarnessProcessRunner(
        environment=Environment(tmp_path), agents={}, settings=SETTINGS
    )
    got = await runner.run(claude_backend(), "p", 0.5)
    assert got.exit_cause == "timeout"


async def test_harness_process_runner_glm_without_declared_route_does_not_launch(
    tmp_path: Path,
) -> None:
    """GLM runs only through Claude Code with a declared provider route and credential reference."""
    fake_claude(tmp_path, 'raise SystemExit("must not be launched")\n')
    glm = load_overlay().backend_by_id()["harness-claude-glm-flash"]
    runner = HandlerHarnessProcessRunner(
        environment=Environment(tmp_path), agents={}, settings=SETTINGS
    )
    got = await runner.run(glm, "p", 20)
    assert got.exit_cause == "not_logged_in"


_RESET = "Usage limit reached for 5 hour. Your limit will reset at 2026-12-31 16:37:47"
_WINDOW = f"[1308][{_RESET}]"


async def _run_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: object,
    *,
    is_error: object = True,
    glm: bool = True,
    code: int = 0,
) -> ModelHarnessRunReceipt:
    record = {
        "type": "result",
        "result": result,
        "is_error": is_error,
        "usage": {"input_tokens": 7, "output_tokens": 0},
        "total_cost_usd": 0.005,
        "modelUsage": {"example-model": {}},
    }
    process = Mock(
        returncode=code,
        communicate=AsyncMock(return_value=(json.dumps(record).encode(), None)),
    )
    launch = AsyncMock(return_value=process)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(
        runner_module,
        "resolve_api_key_async",
        AsyncMock(return_value=SecretStr("fake")),
    )
    runner = HandlerHarnessProcessRunner(
        environment=Environment(tmp_path),
        agents={
            "claude-glm": {
                "env": {"ANTHROPIC_BASE_URL": "https://example.test"},
                "secret_env": {"ANTHROPIC_AUTH_TOKEN": "fixture"},
            }
        },
        settings=SETTINGS,
    )
    backend = (
        load_overlay().backend_by_id()["harness-claude-glm-flash"]
        if glm
        else claude_backend()
    )
    got = await runner.run(backend, "the prompt", 20)
    launch.assert_awaited_once()
    return got


@pytest.mark.parametrize(
    "result",
    [
        _WINDOW,
        f"API Error: 429 {_WINDOW}",
        "API Error: 429 " + json.dumps({"code": 1308, "message": _RESET}),
        "API Error: 429 " + json.dumps({"error": {"message": _WINDOW}}),
        "API Error: 429 "
        + json.dumps(
            {"error": {"code": "1308", "message": _RESET, "other": "private-marker"}}
        ),
    ],
)
async def test_glm_quota_is_transient_and_preserves_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    got = await _run_result(tmp_path, monkeypatch, result, code=1)
    assert (got.exit_cause, got.exit_code) == ("provider_quota", 1)
    assert (got.quota_code, got.quota_message) == ("1308", _RESET)
    assert got.answer == got.detail == ""
    assert got.login_reasons == ()
    assert (got.tokens_in, got.tokens_out, got.cost_usd) == (7, 0, Decimal("0.005"))
    assert got.model == "example-model"
    assert got.host == "example.test"
    assert not {"quota_code", "quota_message"} & got.model_dump().keys()
    for rendered in (repr(got), got.model_dump_json()):
        assert "quota_code" not in rendered
        assert "quota_message" not in rendered
        assert _RESET not in rendered
        assert "private-marker" not in rendered


@pytest.mark.parametrize(
    ("result", "is_error", "glm", "expected"),
    [
        (_WINDOW, False, True, "completed"),
        (f"An example: {_WINDOW}", False, True, "completed"),
        (_WINDOW, True, False, "not_logged_in"),
        (_WINDOW, 1, True, "not_logged_in"),
        (_WINDOW, "true", True, "not_logged_in"),
        (f'Example "{_WINDOW}"', True, True, "not_logged_in"),
        (f"{_WINDOW} extra", True, True, "not_logged_in"),
        (f"[1308][{_RESET} extra]", True, True, "not_logged_in"),
        (_RESET, True, True, "not_logged_in"),
        (f"API Error: 500 {_WINDOW}", True, True, "not_logged_in"),
        ("API Error: 429 {broken", True, True, "turn_failed"),
        (
            "API Error: 429 "
            + json.dumps({"error": {"code": "9999", "message": _WINDOW}}),
            True,
            True,
            "not_logged_in",
        ),
    ],
)
async def test_only_an_explicit_glm_error_can_report_a_window(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    result: str,
    is_error: object,
    glm: bool,
    expected: str,
) -> None:
    got = await _run_result(tmp_path, monkeypatch, result, is_error=is_error, glm=glm)
    assert got.exit_cause == expected
    assert got.answer == (result if expected == "completed" else "")
    assert got.quota_code is got.quota_message is None


async def test_harness_delegation_handler_delegates_to_its_bound_call() -> None:
    sink = ListCostSink()
    call = HandlerHarnessBackendCall(
        quota=open_quota(),
        runner=ScriptedRunner([receipt("def add(a, b):\n    return a + b\n")]),
        gate=AcceptAllGate(),
        cost_sink=sink,
        overlay=load_overlay(),
    )
    handler = HandlerHarnessDelegation(call=call)
    result = await handler.handle(call_request("code_generation"))
    assert (result.status, result.ok) == ("completed", True)
    assert len(sink.records) == 1


def test_harness_delegation_is_routed_by_the_contract() -> None:
    contract: dict[str, Any] = yaml.safe_load(
        resources.files(PACKAGE).joinpath("contract.yaml").read_text()
    )
    routed = {h["handler"]["name"]: h for h in contract["handler_routing"]["handlers"]}
    entry = routed["HandlerHarnessDelegation"]
    assert entry["event_model"]["name"] == "ModelHarnessBackendCallRequest"
    topic = "onex.cmd.omnimarket.delegation-harness-execute.v1"
    assert topic in contract["event_bus"]["subscribe_topics"]
    block = contract["harness_backend_call"]
    assert block["attempt_topic"] in contract["event_bus"]["publish_topics"]
    assert block["agents_call_site"] in contract["delegation_adapters"]["call_sites"]
    published = {e["event_type"]: e["topic"] for e in contract["published_events"]}
    assert (
        published["HarnessBackendCallResult"] in contract["event_bus"]["publish_topics"]
    )
