# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099: the Claude API backends are routing-overlay declarations, never code.

* the ``claude_api`` section of the delegation routing overlay declares each
  backend with its ordered key slots (store key NAME plus workspace id) and
  resolves a ``--backend-id`` pin; with the section absent nothing resolves;
* the workspace id of a slot rides every call as ``anthropic-workspace-id``;
* every slot absent from the store refuses by name (``credential_absent`` naming
  each slot's key), with no provider call and no local file read;
* the receipt attempt names the key slot (its name, never a value).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import SecretStr, ValidationError

import omnimarket
from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
    load_bifrost_delegation_config,
)
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_secret_source import EnumSecretSource
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.routing.delegation_backend_resolution import (
    _select_backend,
    _select_backend_by_id,
    load_bifrost_backends,
)
from omnimarket.models.delegation.local_credential_refusal import (
    EnumLocalCredentialRefusalReason,
)
from omnimarket.models.delegation.model_delegation_routing_overlay import (
    ModelDelegationRoutingOverlay,
)
from omnimarket.models.secret_store.model_secret_resolution_error import (
    SecretResolutionError,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.claude_credit_guard import (
    ClaudeCreditGuard,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.credential_failover import (
    slot_receipt_fields,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(omnimarket.__file__).resolve().parent / "configs" / "bifrost_delegation.yaml"
)
_KEY = "DELEGATION_ROUTING_OVERLAY_PATH"
_REFS = ("llm.anthropic.api_key_1", "llm.anthropic.api_key_2")
_WORKSPACES = {
    "llm.anthropic.api_key_1": "wrkspc_one",
    "llm.anthropic.api_key_2": "wrkspc_two",
}
_URL = "https://api.anthropic.com/v1/messages"
_MODEL = "claude-fable-5-2"


def _backend(backend_id: str, model: str) -> dict[str, Any]:
    return {
        "backend_id": backend_id,
        "model_name": model,
        "endpoint_url": _URL,
        "tier": "frontier_api",
        "timeout_ms": 600000,
        "max_tokens": 64000,
        "capabilities": ["code_generation", "reasoning"],
        "keys": [{"key_ref": ref, "workspace_id": _WORKSPACES[ref]} for ref in _REFS],
    }


def _document() -> dict[str, Any]:
    return {
        "schema_version": "delegation_routing_overlay.v1",
        "claude_api": {
            "backends": [
                _backend("claude-api-fable", _MODEL),
                _backend("claude-api-opus", "claude-opus-5-5"),
                _backend("claude-api-sonnet", "claude-sonnet-5-5"),
            ]
        },
    }


@pytest.fixture(autouse=True)
def _limit_admits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The spend limit has its own tests; here every call is within it, on the request's keys."""
    monkeypatch.setattr(ClaudeCreditGuard, "run", lambda *args: args[2]())
    monkeypatch.setattr(
        ClaudeCreditGuard, "on_declared_accounts", lambda *args: args[1]
    )


@pytest.fixture
def bound_overlay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "routing_overlay.yaml"
    path.write_text(yaml.safe_dump(_document()), encoding="utf-8")
    monkeypatch.setenv(_KEY, str(path))
    return path


def _backends(tmp_path: Path) -> list[dict[str, Any]]:
    return load_bifrost_backends(
        config_path=CONTRACT, overlay_path=tmp_path / "no_bifrost_overlay.yaml"
    )


@pytest.mark.usefixtures("bound_overlay")
@pytest.mark.parametrize(
    ("backend_id", "model"),
    [
        ("claude-api-fable", "claude-fable-5-2"),
        ("claude-api-opus", "claude-opus-5-5"),
        ("claude-api-sonnet", "claude-sonnet-5-5"),
    ],
)
def test_claude_api_slots_a_pin_resolves_the_declared_backend(
    tmp_path: Path, backend_id: str, model: str
) -> None:
    pinned = _select_backend_by_id(_backends(tmp_path), backend_id)
    assert pinned is not None
    assert pinned["model_name"] == model
    assert pinned["explicit_pin_only"] is True
    assert pinned["inference_protocol"] == "anthropic_messages"
    assert tuple(pinned["credential_refs"]) == _REFS
    assert pinned["credential_workspace_ids"] == _WORKSPACES
    assert pinned["secret_ref"] is None


@pytest.mark.usefixtures("bound_overlay")
def test_claude_api_slots_capability_selection_never_picks_them(
    tmp_path: Path,
) -> None:
    backends = _backends(tmp_path)
    for task_type in ("code_generation", "reasoning"):
        chosen = _select_backend(backends, task_type)
        assert chosen is None or not str(chosen["backend_id"]).startswith("claude-api-")


@pytest.mark.usefixtures("bound_overlay")
def test_claude_api_slots_the_canonical_loader_accepts_the_rows(
    tmp_path: Path,
) -> None:
    config = load_bifrost_delegation_config(
        config_path=CONTRACT, overlay_path=tmp_path / "no_bifrost_overlay.yaml"
    )
    ids = {b.backend_id for b in config.backends}
    assert {"claude-api-fable", "claude-api-opus", "claude-api-sonnet"} <= ids


def test_claude_api_slots_an_undeclared_section_resolves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(_KEY, raising=False)
    assert _select_backend_by_id(_backends(tmp_path), "claude-api-fable") is None


def test_claude_api_slots_a_backend_without_keys_is_refused() -> None:
    document = _document()
    document["claude_api"]["backends"][0]["keys"] = []
    with pytest.raises(ValidationError):
        ModelDelegationRoutingOverlay.model_validate(document)


def test_claude_api_slots_a_key_value_shaped_name_is_refused() -> None:
    document = _document()
    document["claude_api"]["backends"][0]["keys"][0]["key_ref"] = "sk-ant-api03-abc"
    with pytest.raises(ValidationError):
        ModelDelegationRoutingOverlay.model_validate(document)


def test_claude_api_slots_a_duplicate_key_name_is_refused() -> None:
    document = _document()
    keys = document["claude_api"]["backends"][0]["keys"]
    keys[1]["key_ref"] = keys[0]["key_ref"]
    with pytest.raises(ValidationError):
        ModelDelegationRoutingOverlay.model_validate(document)


# --- the call: workspace header per slot, absent slots refuse by name -------------


def _request(**over: Any) -> ModelLlmDelegationCallRequest:
    fields: dict[str, Any] = {
        "request_id": "r1",
        "correlation_id": "c1",
        "causation_id": "c1",
        "model_id": _MODEL,
        "endpoint_ref": _URL,
        "prompt": "say answered",
        "prompt_hash": "h",
        "task_type": "reasoning",
        "timeout_seconds": 30.0,
        "model_tier": "claude",
        "provider": "claude-api-fable",
        "credential_refs": _REFS,
        "credential_workspace_ids": _WORKSPACES,
        "temperature": 1.0,
        "inference_protocol": "anthropic_messages",
    }
    fields.update(over)
    return ModelLlmDelegationCallRequest(**fields)


def _install(
    monkeypatch: pytest.MonkeyPatch, present: dict[str, str]
) -> list[dict[str, str]]:
    sent: list[dict[str, str]] = []

    def post(
        *, endpoint_url: str, extra_headers: dict[str, str], **_: Any
    ) -> transport.ModelTransportResponse:
        sent.append(dict(extra_headers))
        return transport.ModelTransportResponse(
            status_code=200,
            json_body={
                "model": _MODEL,
                "content": [{"type": "text", "text": "answered"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 5},
            },
            latency_ms=3,
        )

    def resolve(ref: str | None, **_: Any) -> tuple[SecretStr, Any]:
        value = present.get(ref or "")
        if value is None:
            raise SecretResolutionError(f"no value for {ref}")
        return SecretStr(value), EnumSecretSource.LOCAL_STORE

    monkeypatch.setattr(transport, "post_chat_completion", post)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(effect, "resolve_api_key_with_source_loop_safe", resolve)
    return sent


def test_claude_api_slots_the_workspace_header_rides_each_slots_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _install(monkeypatch, {"llm.anthropic.api_key_2": "synthetic-value-two"})
    result = effect.HandlerLlmDelegationCall()(_request())
    assert result.success, result.error_message
    assert result.credential_slot == 2
    assert [h["anthropic-workspace-id"] for h in sent] == ["wrkspc_two"]


def test_claude_api_slots_every_slot_absent_refuses_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _install(monkeypatch, {})
    result = effect.HandlerLlmDelegationCall()(_request())
    assert not result.success
    assert sent == []  # no provider call, no other key source read
    assert (
        result.failure_class is EnumDelegationFailureClass.PROVIDER_CREDENTIAL_MISSING
    )
    assert result.credential_refusal is not None
    assert (
        result.credential_refusal.reason
        is EnumLocalCredentialRefusalReason.CREDENTIAL_ABSENT
    )
    for ref in _REFS:
        assert ref in (result.error_message or "")
    assert "credential_absent" in (result.error_message or "")
    assert [(a.slot, a.outcome) for a in result.credential_slots_tried] == [
        (1, "absent"),
        (2, "absent"),
    ]


def test_claude_api_slots_one_absent_one_refused_stays_credentials_exhausted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # slot 1 absent, slot 2 present but the provider refuses it: a mixed pass is
    # exhaustion, not a store miss.
    def post(**_: Any) -> Any:
        import httpx

        raise httpx.HTTPStatusError(
            "401",
            request=httpx.Request("POST", _URL),
            response=httpx.Response(401, text="{}"),
        )

    _install(monkeypatch, {"llm.anthropic.api_key_2": "synthetic-value-two"})
    monkeypatch.setattr(transport, "post_chat_completion", post)
    result = effect.HandlerLlmDelegationCall()(_request())
    assert result.failure_class is EnumDelegationFailureClass.CREDENTIALS_EXHAUSTED


# --- the receipt names the slot ------------------------------------------------


def test_claude_api_slots_receipt_fields_name_the_slot_not_the_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install(monkeypatch, {"llm.anthropic.api_key_2": "synthetic-value-two"})
    result = effect.HandlerLlmDelegationCall()(_request())
    fields = slot_receipt_fields(_REFS, result)
    assert fields["credential_slot"] == 2
    assert fields["credential_slot_ref"] == "llm.anthropic.api_key_2"
    assert [t["ref"] for t in fields["credential_slots_tried"]] == [
        "llm.anthropic.api_key_1",
        "llm.anthropic.api_key_2",
    ]
    assert "synthetic-value" not in repr(fields)


def test_claude_api_slots_receipt_fields_are_empty_for_a_single_key_call() -> None:
    from omnimarket.nodes.node_llm_delegation_call_effect.models.model_llm_delegation_call_result import (
        ModelLlmDelegationCallResult,
    )

    result = ModelLlmDelegationCallResult(
        request_id="r", success=True, endpoint_healthy=True
    )
    assert slot_receipt_fields((), result) == {}


def test_claude_api_slots_a_store_miss_never_falls_back_to_the_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A slot name is a declared store reference: the process environment cannot fill it."""
    from omnimarket.inference.secret_store_resolver import (
        resolve_api_key_with_source_loop_safe,
    )
    from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
        is_node_resolved_ref,
    )

    for ref in _REFS:
        assert is_node_resolved_ref(ref)
        for variant in (
            ref.upper().replace(".", "_"),
            "ANTHROPIC_API_KEY",
            "ANTHROPIC_API_KEY_1",
        ):
            monkeypatch.setenv(variant, "synthetic-env-value")
    monkeypatch.setenv("ONEX_HOME", str(tmp_path))
    with pytest.raises(SecretResolutionError):
        resolve_api_key_with_source_loop_safe(_REFS[0], env_var_fallback=None)


# --- a slot may leave its workspace undeclared (OMN-27099) ---------------------------
# An Anthropic API key belongs to one workspace, and the Messages API serves it with no
# workspace header. A slot that declares no workspace id resolves and sends no header;
# a slot that declares one still sends it.


def test_claude_api_slots_a_slot_without_a_workspace_resolves_without_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    document = _document()
    for backend in document["claude_api"]["backends"]:
        del backend["keys"][0]["workspace_id"]
    path = tmp_path / "routing_overlay.yaml"
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    monkeypatch.setenv(_KEY, str(path))
    pinned = _select_backend_by_id(_backends(tmp_path), "claude-api-sonnet")
    assert pinned is not None
    assert tuple(pinned["credential_refs"]) == _REFS
    assert pinned["credential_workspace_ids"] == {
        "llm.anthropic.api_key_2": "wrkspc_two"
    }


def test_claude_api_slots_a_slot_without_a_workspace_sends_no_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent = _install(monkeypatch, {"llm.anthropic.api_key_1": "synthetic-value-one"})
    result = effect.HandlerLlmDelegationCall()(
        _request(credential_workspace_ids={"llm.anthropic.api_key_2": "wrkspc_two"})
    )
    assert result.success, result.error_message
    assert result.credential_slot == 1
    assert ["anthropic-workspace-id" in h for h in sent] == [False]


def test_claude_api_slots_an_empty_workspace_id_is_refused() -> None:
    document = _document()
    document["claude_api"]["backends"][0]["keys"][0]["workspace_id"] = ""
    with pytest.raises(ValidationError):
        ModelDelegationRoutingOverlay.model_validate(document)
