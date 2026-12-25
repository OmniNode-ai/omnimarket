# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22179: a local model that setup stored and tested counts as the customer's own.

The clean-Mac onboarding walk of 2026-11-02 stored a Local URL through
``onex models add local`` (its model test passed) and the next ``onex delegate``
was refused as ``ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT`` on
``surface=customer_local``. These tests declare the model through the same call
setup makes (``models add local --url --model``, so the store the command
writes, ``bifrost_overrides.yaml``) and delegate on the minted local customer
tenant with no provider key anywhere.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, override
from uuid import uuid4

import pytest
import yaml
from click.testing import CliRunner
from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.adapters.llm.bifrost import config_loader_bifrost_delegation
from omnimarket.cli.cli_secret import models_group
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.handlers.onex_launcher import onex_argv
from omnimarket.handlers.routing import delegation_backend_resolution as resolution_mod
from omnimarket.handlers.routing.customer_key_terminus import (
    CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE,
    CustomerKeyRefusedError,
)
from omnimarket.inference.task_class_authority import load_task_class_authority
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as dispatch,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import (
    _Delegations,
    _OpenAICompatible,
    _serve,
    delegations,
    server,
    state,
)

pytestmark = pytest.mark.unit

__all__ = ["delegations", "server", "state"]

_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "onboarding_walk_2026_11_02"
    / "delegate_refusal.json"
)
_MODEL = "qwen3-coder-30b"
#: What a keyless server answers per class; ``code_generation`` is graded on code.
_ANSWERS = {
    "code_generation": "### ANSWER\n```python\ndef hello() -> str:\n    return 'hello'\n```",
}
_ANSWER = "hello"
#: The task classes the router auto-classes. The contract names them document,
#: code_generation, test and planning; the ticket spells two of them "code" and "plan".
_AUTO_CLASSED = ("document", "code_generation", "test", "planning")


class _RecordingEffect:
    def __init__(self, content: str = _ANSWER) -> None:
        self.calls: list[ModelLlmDelegationCallRequest] = []
        self.content = content

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.calls.append(request)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=self.content,
            tokens_in=5,
            tokens_out=1,
            latency_ms=3,
        )


class _FailingEffect(_RecordingEffect):
    """The declared local model's call fails, as a slow or unwell server's does."""

    def __init__(self, *, transport: bool) -> None:
        super().__init__()
        self.transport = transport

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.calls.append(request)
        if self.transport:
            return ModelLlmDelegationCallResult(
                request_id=request.request_id,
                success=False,
                content="",
                tokens_in=0,
                tokens_out=0,
                failure_class=EnumDelegationFailureClass.MODEL_UNAVAILABLE,
                http_status=503,
                error_message="local server unavailable",
            )
        # The call succeeds and the answer is empty: the quality gate rejects it.
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content="",
            tokens_in=5,
            tokens_out=0,
            latency_ms=3,
        )


@pytest.fixture
def no_key_machine(monkeypatch: pytest.MonkeyPatch, state: Path) -> Iterator[Path]:
    """The shipped contracts, the store ``add local`` writes, and no key anywhere."""
    overlay = state / "bifrost_overrides.yaml"
    for key in (
        "BIFROST_CONTRACT_PATH",
        "DELEGATION_ROUTING_TIERS_PATH",
        "TASK_CLASS_CONTRACT_PATH",
        "ONEX_TENANT_ID",
    ):
        monkeypatch.delenv(key, raising=False)
    # The one seam the routing authority and the dispatch resolver both read.
    monkeypatch.delenv("BIFROST_OVERLAY_PATH", raising=False)
    monkeypatch.setattr(resolution_mod, "_OVERLAY_PATH", overlay)
    # The config loader falls back to its import-time default when no overlay is
    # bound, so redirect it too.
    monkeypatch.setattr(
        config_loader_bifrost_delegation, "_DEFAULT_OVERLAY_PATH", overlay
    )
    monkeypatch.setattr(
        routing, "api_key_ref_available", lambda api_key_ref, **_k: not api_key_ref
    )
    routing._load_bifrost_endpoints.cache_clear()
    yield overlay
    routing._load_bifrost_endpoints.cache_clear()


def _add_local(server_url: str) -> None:
    done = CliRunner().invoke(
        models_group, ["add", "local", "--url", server_url, "--model", _MODEL]
    )
    assert done.exit_code == 0, done.output


def _delegate(
    tmp_path: Path,
    effect: _RecordingEffect,
    task_type: str,
    prompt: str = "Reply with exactly one word: hello",
) -> dict[str, Any]:
    port = LocalDelegationDispatchPort(
        effect_handler=effect,
        evidence_db_path=tmp_path / "delegation.sqlite",
        effect_process_boundary=False,
    )
    # No tenant is passed: on the local path the machine's minted deployment
    # tenant is the customer, exactly as ``onex delegate`` runs it.
    return asyncio.run(
        port.dispatch(
            prompt=prompt,
            task_type=task_type,
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=240,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
        )
    )


@pytest.mark.timeout(300)
def test_unpinned_cli_preserves_the_declared_route(tmp_path: Path) -> None:
    """AC1: a tested local endpoint answers, then fails without losing attribution."""
    calls: list[str] = []
    unavailable = False

    class LocalModel(_OpenAICompatible):
        @override
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append(body["model"])
            if unavailable:
                self.send_error(503)
                return
            self._json(
                {
                    "id": "chatcmpl-local",
                    "object": "chat.completion",
                    "created": 1,
                    "model": _MODEL,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "hello"},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 7,
                        "completion_tokens": 1,
                        "total_tokens": 8,
                    },
                }
            )

    state = tmp_path / "state"

    def cli(*args: str, expected: int = 0) -> str:
        calls.clear()
        result = subprocess.run(
            [*onex_argv(), *args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            env={
                "HOME": str(tmp_path),
                "ONEX_STATE_DIR": str(state),
                "TMPDIR": str(tmp_path),
                "PATH": str(Path(sys.executable).parent) + os.pathsep + os.defpath,
                "PYTHONDONTWRITEBYTECODE": "1",
            },
            check=False,
            timeout=120,
        )
        assert result.returncode == expected, result.stderr
        assert set(calls) == {_MODEL}
        assert (
            CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE not in result.stdout + result.stderr
        )
        if expected == 0:
            assert "UNATTRIBUTED" not in result.stdout + result.stderr
        return result.stdout

    with contextmanager(_serve)(LocalModel) as url:
        cli("models", "add", "local", "--url", url + "/v1", "--model", _MODEL)
        cli("models", "test", "local")
        args = ("delegate", "--json", "Reply with exactly one word: hello")
        success = json.loads(cli(*args))
        assert success["status"] == "success"
        receipt = json.loads(
            (state / "runs" / success["run_id"] / "receipt.json").read_text()
        )
        assert receipt["requested_backend_id"] is None
        assert receipt["backend_id"] == "local-url"
        assert receipt["model"] == _MODEL
        assert receipt["status"] == "success"
        assert {
            (a["backend_id"], a["model_id"], a["http_status"])
            for a in success["result"]["attempts"]
        } == {("local-url", _MODEL, 200)}

        unavailable = True
        failure = json.loads(cli(*args, expected=1))
        assert failure["status"] == "failed"
        # On failure the CLI wraps the terminal. The receipt retains the attempts.
        failed = json.loads(
            (state / "runs" / failure["run_id"] / "receipt.json").read_text()
        )
        assert failed["requested_backend_id"] is None
        assert {
            (a["backend_id"], a["model_id"], a["failure_class"])
            for a in failed["attempts"]
        } == {("local-url", _MODEL, "model_unavailable")}
        assert "503" in failed["attempts"][-1]["error_message"]


@pytest.mark.parametrize(
    ("expected", "prompt", "answer"),
    [
        (
            "document",
            "Explain how a queue works.",
            "A queue stores items in arrival order. The first item added is the first one removed.",
        ),
        (
            "code_generation",
            "Implement a Python function hello that returns 'hello'.",
            _ANSWERS["code_generation"],
        ),
        (
            "test",
            "Write a pytest unit test named test_sum that checks sum([1, 2]) == 3.",
            "```python\ndef test_sum():\n    assert sum([1, 2]) == 3\n```",
        ),
        (
            "planning",
            "Plan the move to a larger office next year. Include the order of the major milestones and the people responsible for each one. Allow time for deciding on the rooms and the furniture and for moving the team without disrupting normal working hours.",
            "1. First the team chooses the rooms and furniture before the move.\n2. After the furniture arrives, the office manager schedules the move outside working hours.",
        ),
    ],
    ids=_AUTO_CLASSED,
)
def test_auto_classed_local_model(
    expected: str,
    prompt: str,
    answer: str,
    server: str,
    delegations: _Delegations,
    no_key_machine: Path,
    tmp_path: Path,
) -> None:
    """AC2: exercise the prompt selector as well as the explicit classes."""
    task = (
        load_task_class_authority().resolve_task_type(prompt, explicit=None).task_type
    )
    assert task == expected
    delegations.answer_model = _MODEL
    _add_local(server)
    effect = _RecordingEffect("### ANSWER\n" + answer.removeprefix("### ANSWER\n"))
    result = _delegate(tmp_path, effect, task, prompt)
    assert result["status"] == "completed", result.get("quality_gates_failed")
    assert {a["backend_id"] for a in result["attempts"]} == {"local-url"}
    assert {(c.model_id, c.secret_ref) for c in effect.calls} == {(_MODEL, None)}


@pytest.mark.parametrize("task_type", _AUTO_CLASSED)
def test_a_local_model_declared_by_add_local_is_the_customers_own(
    task_type: str,
    server: str,
    delegations: _Delegations,
    no_key_machine: Path,
    tmp_path: Path,
) -> None:
    """AC1 + AC2: declared through ``models add local``, served for each class."""
    delegations.answer_model = _MODEL
    _add_local(server)
    assert delegations.pinned == ["local-url"], "setup's own pinned test ran"
    declared = yaml.safe_load(no_key_machine.read_text("utf-8"))["backends"]
    assert [b["backend_id"] for b in declared] == ["local-url"]
    effect = _RecordingEffect(_ANSWERS.get(task_type, _ANSWER))

    try:
        result = _delegate(tmp_path, effect, task_type)
    except CustomerKeyRefusedError as exc:
        pytest.fail(f"declared local model refused: {exc.refusal.boundary_message}")

    assert [c.model_id for c in effect.calls][:1] == [_MODEL]
    assert all(c.secret_ref is None for c in effect.calls)
    attempts = result["attempts"]
    assert isinstance(attempts, list)
    assert attempts[0]["backend_id"] == "local-url"
    assert result["status"] == "completed", result.get("quality_gates_failed")


@pytest.mark.parametrize("task_type", _AUTO_CLASSED)
@pytest.mark.timeout(60)
@pytest.mark.parametrize("guard_only", [False, True], ids=["normal", "guard_only"])
@pytest.mark.parametrize("transport", [True, False], ids=["http_503", "gate_reject"])
def test_walk_2026_11_02_a_declared_local_model_that_fails_is_not_a_missing_key(
    task_type: str,
    transport: bool,
    guard_only: bool,
    monkeypatch: pytest.MonkeyPatch,
    server: str,
    delegations: _Delegations,
    no_key_machine: Path,
    tmp_path: Path,
) -> None:
    """AC4: the walk's refusal, reproduced and then not recurring.

    The declared model is tried first. When its call fails or its answer is
    rejected, the run used to fall through to the ladder's entry rung, a
    platform-owned key the customer holds none for, and the customer-key
    terminus raised the recorded refusal over the local model's own failure:
    no result, so no attempt and a receipt reading "no backend was reached".
    The run now ends on the local model's failure, naming it.
    """
    recorded = json.loads(_FIXTURE.read_text("utf-8"))
    assert CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE in recorded["refusal"]
    assert recorded["setup_choice"] == "Local URL"
    delegations.answer_model = _MODEL
    _add_local(server)
    # Normally selection replaces the ladder entry before the fallback guard runs.
    verdicts: list[bool] = []
    if guard_only:
        monkeypatch.setattr(dispatch, "selected_model_routes", lambda *_a, **_kw: ())
        guard = dispatch.customer_may_run_backend

        def record_guard(**kwargs: Any) -> bool:
            allowed = guard(**kwargs)
            verdicts.append(allowed)
            return allowed

        monkeypatch.setattr(dispatch, "customer_may_run_backend", record_guard)
    effect = _FailingEffect(transport=transport)

    try:
        result = _delegate(tmp_path, effect, task_type)
    except CustomerKeyRefusedError as exc:
        pytest.fail(
            "the walk's refusal recurred over a declared local model: "
            f"{exc.refusal.boundary_message} (recorded surface "
            f"{recorded['surface']}: {recorded['refusal']})"
        )

    if guard_only:
        assert verdicts
        assert not any(verdicts)
    assert result["status"] == "failed"
    attempts = result["attempts"]
    assert isinstance(attempts, list)
    # The declared model's own retries: no attempt was made on any other rung.
    assert {a["backend_id"] for a in attempts} == {"local-url"}
    assert all(c.secret_ref is None for c in effect.calls)


def test_walk_2026_11_02_recorded_refusal_names_the_surface_and_code() -> None:
    """The fixture is the walk's own text: the code and surface the tests key on."""
    recorded = json.loads(_FIXTURE.read_text("utf-8"))
    assert recorded["task_type"] == "document"
    assert f"[{CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE}]" in recorded["refusal"]
    assert "surface=customer_local" in recorded["refusal"]


@pytest.mark.parametrize("task_type", _AUTO_CLASSED)
def test_nothing_declared_and_no_key_is_still_refused(
    task_type: str, no_key_machine: Path, tmp_path: Path
) -> None:
    """AC3: the positive control. An empty store reaches no platform-owned key."""
    no_key_machine.write_text("backends: []\n", encoding="utf-8")
    effect = _RecordingEffect()

    with pytest.raises(ProtocolConfigurationError) as exc:
        _delegate(tmp_path, effect, task_type)

    assert effect.calls == [], "a route reached a backend with nothing declared"
    message = str(exc.value)
    assert "No local model is declared" in message
    assert "no provider key is registered" in message
    assert "register your own provider key" in message
    with closing(sqlite3.connect(tmp_path / "delegation.sqlite")) as db:
        rows = db.execute(
            "SELECT terminal_ok, response_text FROM delegation_events"
        ).fetchall()
    assert rows == [(0, message)]
    assert message.startswith(f"[{CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE}]")
    assert exc.value.error_code == CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE
    assert (
        exc.value.model_dump()["error_code"] == CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE
    )


def test_nothing_declared_no_platform_owned_rung_is_offered_to_a_customer() -> None:
    """AC3: with nothing declared the ladder's platform-owned rung stays unreachable.

    ``customer_may_run_backend`` is the fix's helper; it does not exist before it.
    """
    backend = resolution_mod.ModelResolvedDelegationBackend(
        backend_id="house-entry",
        model_id="m",
        endpoint_ref="https://example.invalid/v1/chat/completions",
        max_tokens=16,
        timeout_ms=1000,
        secret_ref="house-ref",
    )
    refs = frozenset({"house-ref"})
    assert not resolution_mod.customer_may_run_backend(
        tenant_id="customer-tenant", backend=backend, house_refs=refs
    )
    assert resolution_mod.customer_may_run_backend(
        tenant_id=None, backend=backend, house_refs=refs
    )
