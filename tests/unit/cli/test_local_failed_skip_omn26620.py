# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Routing skips a local model whose own last test failed (OMN-26620 AC97).

The operator 2026-12-04: "do it in best way". A provider key that failed its
last test is already skipped; a local model now follows the same rule, by one
check the Models page and routing share.

Failure modes:
  L1  routing keeps a model whose own test failed, or drops one never tested,
      or one whose record cannot be read.
  L2  one server's record is applied to another server or another model.
  L3  a passing test does not bring the model back, or something is deleted.
  L4  a failed first choice is still tried first.
  L5  an explicit pin of the failed model is refused.
  L6  with every local model skipped the run does not go on to the key, or
      reaches an unselected rung, or does not say what it skipped and why.
  L7  the Models page and routing disagree.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group, secret_group
from omnimarket.handlers.delegation_first_choice import (
    first_choice_route,
    selected_model_routes,
)
from omnimarket.handlers.model_catalog import (
    shipped_pricing_index,
    stored_entries,
)
from omnimarket.handlers.routing import byok_model_discovery, local_byok_route
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
    resolve_delegation_backend,
)
from omnimarket.handlers.routing.local_byok_route import (
    local_model_test_failed,
    registered_local_model_routes,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
    ModelLlmDelegationCallResult,
)
from tests.unit.cli.test_model_setup_local_url_omn21162 import server

pytestmark = pytest.mark.unit

__all__ = ["server"]

_HANDLER = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"
_A = "qwen3-coder-30b"
_B = "llama-3.3-8b"
_KEY_MODEL = "openai/gpt-5-nano"
_ENDS = "/v1/chat/completions"
_ANSWER = (
    "### ANSWER\nAccording to Smith (2020) and the theorem in section 3, the "
    "tradeoff is significant because the evidence shows X; therefore we conclude "
    "Y. See references [12] for the methodical analysis and the risk profile this "
    "approach carries in practice."
)


class _Pinned:
    """The pinned test delegation: fails the backends named in ``failing``."""

    def __init__(self, tmp_path: Path, state: Path) -> None:
        self.tmp_path = tmp_path
        self.state = state
        self.failing: set[str] = set()

    def __call__(self, backend_id: str) -> tuple[int, str, str]:
        if backend_id in self.failing:
            return 1, "", "onex delegate failed: connection refused\n"
        own = next(
            (b for b in _backends(self.state) if b["backend_id"] == backend_id), {}
        )
        receipt = self.tmp_path / f"run-{uuid4().hex}" / "receipt.json"
        receipt.parent.mkdir()
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": backend_id,
                    "model": own.get("model_name", _KEY_MODEL),
                    # Amended 2026-12-23 (OMN-26620 AC189): a run names the server it
                    # asked, and since AC185 a test counts for that one only.
                    "endpoint": own.get("endpoint_url", "stub"),
                }
            ),
            encoding="utf-8",
        )
        return 0, "hello\n", f"receipt: {receipt}\n"


@pytest.fixture
def state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    db_path = state_dir / "delegation.sqlite"
    monkeypatch.setattr(f"{_HANDLER}.default_evidence_db_path", lambda: db_path)
    monkeypatch.setattr(
        "omnimarket.inference.local_byok_credential_adapter.default_evidence_db_path",
        lambda: db_path,
    )
    monkeypatch.setenv(
        "BIFROST_OVERLAY_PATH", str(state_dir / "bifrost_overrides.yaml")
    )
    monkeypatch.setattr(
        byok_model_discovery,
        "get_models_json",
        lambda **_: {"data": [{"id": _KEY_MODEL}]},
    )
    return state_dir


@pytest.fixture
def pinned(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: Path) -> _Pinned:
    fake = _Pinned(tmp_path, state)
    monkeypatch.setattr(f"{_HANDLER}.run_pinned_delegation", fake)
    return fake


def _models(*args: str) -> Any:
    done = CliRunner().invoke(models_group, list(args))
    return done


def _backends(state: Path) -> list[dict[str, Any]]:
    data = yaml.safe_load((state / "bifrost_overrides.yaml").read_text("utf-8"))
    return list(data.get("backends") or [])


def _rows() -> list[dict[str, Any]]:
    shown = _models("list", "--json")
    assert shown.exit_code == 0, shown.output
    return [json.loads(line) for line in shown.output.splitlines()]


def _local_row() -> dict[str, Any]:
    return next(row for row in _rows() if row["provider"] == "local")


def _two_models(server: str) -> None:
    for model in (_A, _B):
        added = _models("add", "local", "--url", server, "--model", model)
        assert added.exit_code == 0, added.output


def _test_local(pinned: _Pinned, *failing: str) -> None:
    pinned.failing = set(failing)
    _models("test", "local")
    pinned.failing = set()


def _key() -> None:
    stored = CliRunner().invoke(
        secret_group,
        ["set", "llm.openrouter.api_key", "--model", _KEY_MODEL],
        input="sk-or-v1-synthetic-omn26620-key-never-printed",
    )
    assert stored.exit_code == 0, stored.output


def _routed() -> list[str]:
    return [route.model_id for route in registered_local_model_routes("research")]


def _endpoint(server: str) -> str:
    return f"{server.rstrip('/').removesuffix('/v1')}{_ENDS}"


def test_a_failed_model_is_left_out_and_the_others_stay(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """L1."""
    _two_models(server)
    assert _routed() == [_A, _B]
    _test_local(pinned, "local-url")
    assert local_model_test_failed(_endpoint(server), _A)
    assert not local_model_test_failed(_endpoint(server), _B)
    assert _routed() == [_B]
    assert [r.model_id for r in selected_model_routes("research")] == [_B]
    ladder = _models("list", "--ladder", "--json").output
    assert _A not in ladder, ladder


@pytest.mark.parametrize("record", [None, "not json", "[]"])
def test_never_tested_or_unreadable_stays_routable(
    server: str, pinned: _Pinned, state: Path, record: str | None
) -> None:
    """L1: the key rule's fallback."""
    _two_models(server)
    path = state / "model_tests.json"
    if record is None:
        path.unlink()
    else:
        path.write_text(record, encoding="utf-8")
    assert not local_model_test_failed(_endpoint(server), _A)
    assert _routed() == [_A, _B]


def test_a_record_is_for_its_own_server_and_model(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """L2: a record left under a reused backend id does not follow it."""
    _two_models(server)
    _test_local(pinned, "local-url")
    assert not local_model_test_failed(f"http://192.0.2.10:8000{_ENDS}", _A)
    path = state / "model_tests.json"
    data = json.loads(path.read_text("utf-8"))
    assert data["local:local-url"]["endpoint"] == _endpoint(server)
    data["local:local-url"]["endpoint"] = f"http://192.0.2.10:8000{_ENDS}"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _routed() == [_A, _B]
    data["local:local-url"].update(endpoint=None, model="another-model")
    path.write_text(json.dumps(data), encoding="utf-8")
    assert _routed() == [_A, _B]


def test_a_passing_test_brings_it_back(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """L3."""
    _two_models(server)
    before = _backends(state)
    _test_local(pinned, "local-url")
    assert _backends(state) == before
    assert _routed() == [_B]
    _test_local(pinned)
    assert _routed() == [_A, _B]


def test_a_failed_first_choice_is_ignored(
    server: str, pinned: _Pinned, state: Path
) -> None:
    """L4."""
    _two_models(server)
    chosen = _models("first", "local", _A)
    assert chosen.exit_code == 0, chosen.output
    assert first_choice_route("research") is not None
    _test_local(pinned, "local-url")
    assert first_choice_route("research") is None
    assert _local_row()["tried_first"] is False
    _test_local(pinned)
    assert first_choice_route("research") is not None
    assert _local_row()["tried_first"] is True


class _Effect:
    """Records each model called; every one answers."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(
        self, request: ModelLlmDelegationCallRequest
    ) -> ModelLlmDelegationCallResult:
        self.calls.append(request.model_id)
        return ModelLlmDelegationCallResult(
            request_id=request.request_id,
            success=True,
            content=_ANSWER,
            tokens_in=11,
            tokens_out=22,
        )


def _dispatch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    effect: _Effect,
    *,
    backend_id: str | None = None,
) -> dict[str, Any]:
    # The run's ladder starts on the first declared local model, failed or not.
    def ladder(
        self: LocalDelegationDispatchPort, task_type: str, **kwargs: Any
    ) -> ModelResolvedDelegationBackend:
        del self
        return resolve_delegation_backend(
            task_type, backend_id=kwargs.get("backend_id") or "local-url"
        )

    monkeypatch.setattr(LocalDelegationDispatchPort, "_resolve_initial_backend", ladder)
    port = LocalDelegationDispatchPort(
        effect_handler=effect,
        evidence_db_path=tmp_path / "delegation.sqlite",
        effect_process_boundary=False,
    )
    result: dict[str, Any] = asyncio.run(
        port.dispatch(
            prompt="explain the tradeoff",
            task_type="research",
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
            **({"backend_id": backend_id} if backend_id else {}),
        )
    )
    return result


def _skips(result: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (str(s["model_id"]), str(s["reason"]))
        for s in result.get("skipped_rungs") or []
    ]


def test_an_unpinned_run_does_not_attempt_the_failed_model(
    server: str,
    pinned: _Pinned,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The first falsifier: A failed, B passed; A is not attempted."""
    _two_models(server)
    _test_local(pinned, "local-url")
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    assert effect.calls == [_B], result
    assert [model for model, _ in _skips(result)] == [_A], result
    assert "failed its last test" in _skips(result)[0][1]


def test_a_pin_still_runs_the_failed_model(
    server: str,
    pinned: _Pinned,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """L5."""
    _two_models(server)
    _test_local(pinned, "local-url")
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect, backend_id="local-url")
    assert effect.calls == [_A], result
    assert _skips(result) == [], result


def test_with_every_local_model_skipped_the_key_answers(
    server: str,
    pinned: _Pinned,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """L6."""
    _two_models(server)
    _key()
    _test_local(pinned, "local-url", "local-url-2")
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    assert effect.calls == [_KEY_MODEL], result
    assert [model for model, _ in _skips(result)] == [_A, _B], result


def test_with_nothing_left_the_run_fails_and_says_what_it_skipped(
    server: str,
    pinned: _Pinned,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """L6: no key, so no model is called, selected or not.

    Amended 2026-12-24 (AC211): with nothing else to ask, the server is asked again at
    once, so it has to be off here.
    """
    _two_models(server)
    _test_local(pinned, "local-url", "local-url-2")
    monkeypatch.setattr(local_byok_route, "_listed_models", lambda _: frozenset())
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    assert effect.calls == [], result
    assert result["status"] == "failed", result
    assert [model for model, _ in _skips(result)] == [_A, _B], result
    assert "still not answering" in str(result["error_message"]), result
    assert _A in str(result["error_message"])


def test_the_page_and_routing_agree(server: str, pinned: _Pinned, state: Path) -> None:
    """The second falsifier (L7)."""
    _two_models(server)
    _test_local(pinned, "local-url")
    entries = stored_entries(
        _rows(),
        index=shipped_pricing_index(),
        deployment_of=lambda _: "local",
        label_of=lambda provider, _: provider,
    )
    skipped = {e.model_id for e in entries if e.status == "failed"}
    assert skipped == {_A}
    assert not skipped & set(_routed())
    assert {e.model_id for e in entries} - skipped == set(_routed())


def test_a_plain_test_retests_every_local_model(server: str, pinned: _Pinned) -> None:
    """L3: a skipped second model must be able to come back."""
    _two_models(server)
    _test_local(pinned, "local-url-2")
    assert _routed() == [_A]
    _test_local(pinned)
    assert _routed() == [_A, _B]
