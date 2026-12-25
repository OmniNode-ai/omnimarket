# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: one honest typed failure per request, and no Coding Plan rung.

Two defects, one live run (cloud-glm pinned, 32 s, exit 1):

1. The provider failure reached the receipt as ``[REDACTED - potentially
   sensitive data]``. The infra sanitizer withholds a whole message that holds
   words such as ``credential``, ``auth`` or ``secret``, and the refusal text for
   a rejected key held ``credential`` (the effect's own message) so the cause
   was gone, and with no HTTP status in the text the terminal cause read
   ``provider_error`` instead of the auth class. The nearest exemplar is
   ``test_omn18696_local_typed_credential_refusals``: a real local provider
   that answers 401, the real handler, no mock of the classification. Here the
   REAL sanitizer is applied to what the handler returns.

2. The routing overlay could bind an endpoint onto the parked GLM Coding Plan
   rungs (``cloud-glm``, ``cloud-glm-5-3``), which made them callable rungs.
   The plan's terms allow its quota only inside Claude Code, so no overlay may
   give a backend an endpoint on the coding surface.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_infra.utils.util_error_sanitization import sanitize_error_message

import omnimarket
from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
from omnimarket.handlers.routing.delegation_backend_resolution import (
    _select_backend_by_id,
    load_bifrost_backends,
)
from omnimarket.inference.provider_response_error import describe_provider_refusal
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    resolve_terminal_failure_cause,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_llm_delegation_call import (
    HandlerLlmDelegationCall,
)
from tests.unit.delegation.test_operational_outcome_content_verdict_omn18925 import (
    _assert_no_response_shape,
    _inference_failure_terminal,
)

pytestmark = pytest.mark.unit

REDACTED = "[REDACTED - potentially sensitive data]"
PLANTED_KEY = "planted-omn18925-key-value-7731"
KEY_ENV = "OMN18925_PLANTED_PROVIDER_KEY"
MODEL = "omn18925-stub-model"
CODING_URL = "https://api.z.ai/api/coding/paas/v4/chat/completions"
CONTRACT = (
    Path(omnimarket.__file__).resolve().parent / "configs" / "bifrost_delegation.yaml"
)


class _Provider401(BaseHTTPRequestHandler):
    """A real provider that answers 401 and echoes the key it was sent."""

    def log_message(self, *args: object) -> None:
        return

    def do_GET(self) -> None:
        self._respond(200, {"data": [{"id": MODEL}]})

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        sent = self.headers.get("Authorization", "")
        self._respond(401, {"error": {"message": f"bad key {sent}"}})

    def _respond(self, status: int, body: dict[str, object]) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@pytest.fixture
def provider_401() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Provider401)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _request(endpoint: str) -> ModelLlmDelegationCallRequest:
    return ModelLlmDelegationCallRequest(
        request_id=str(uuid.uuid4()),
        correlation_id=str(uuid.uuid4()),
        causation_id=str(uuid.uuid4()),
        model_id=MODEL,
        endpoint_ref=endpoint,
        prompt="say hi",
        prompt_hash="0" * 64,
        timeout_seconds=15.0,
        secret_ref=None,
        api_key_env=KEY_ENV,
    )


def test_a_rejected_key_names_its_class_through_the_real_sanitizer(
    provider_401: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_ENV, PLANTED_KEY)
    result = HandlerLlmDelegationCall().handle(_request(provider_401))

    assert result.success is False
    assert result.failure_class is EnumDelegationFailureClass.PROVIDER_AUTH_FAILED
    shown = sanitize_error_message(Exception(result.error_message))
    assert REDACTED not in shown, "the receipt would carry no cause at all"
    assert "key_rejected" in shown
    assert "HTTP 401" in shown
    assert PLANTED_KEY not in shown
    assert PLANTED_KEY not in result.error_message


def test_the_sanitizer_still_withholds_a_message_with_a_key_in_it() -> None:
    """Positive control: the check above can fail."""
    shown = sanitize_error_message(
        Exception("credential_rejected for llm.glm.api_key (HTTP 401)")
    )
    assert shown.endswith(REDACTED)


def test_a_rejected_key_resolves_the_auth_terminal_cause(
    provider_401: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_ENV, PLANTED_KEY)
    result = HandlerLlmDelegationCall().handle(_request(provider_401))
    cause = resolve_terminal_failure_cause([], error_message=result.error_message)
    assert cause is not None
    assert cause.value == "auth_failed"


def test_a_rejected_key_ends_as_an_unscored_non_success_terminal(
    provider_401: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC-1 shape for a typed failure: the provider answered nothing usable.

    The receipt line the handler really produced for a 401 is driven through the
    orchestrator to its terminal: a non-success operational outcome, a
    not-applicable content verdict and no quality score key at all.
    """
    monkeypatch.setenv(KEY_ENV, PLANTED_KEY)
    result = HandlerLlmDelegationCall().handle(_request(provider_401))

    terminal = _inference_failure_terminal(result.error_message)

    _assert_no_response_shape(terminal, terminal.operational_outcome)
    assert terminal.operational_outcome is not None
    assert terminal.operational_outcome.value != "completed"
    assert terminal.content == ""


@pytest.mark.parametrize(
    ("failure_class", "status", "label"),
    [
        (EnumDelegationFailureClass.PROVIDER_AUTH_FAILED, 401, "KEY_REJECTED"),
        (EnumDelegationFailureClass.PROVIDER_BILLING, 402, "PROVIDER_BILLING"),
        (
            EnumDelegationFailureClass.PROVIDER_ACCOUNT_REFUSED,
            403,
            "PROVIDER_ACCOUNT_REFUSED",
        ),
        (
            EnumDelegationFailureClass.PROVIDER_MODEL_NOT_FOUND,
            404,
            "PROVIDER_MODEL_NOT_FOUND",
        ),
        (EnumDelegationFailureClass.RATE_LIMITED, 429, "RATE_LIMITED"),
    ],
)
def test_every_typed_refusal_names_its_class_after_sanitizing(
    failure_class: EnumDelegationFailureClass, status: int, label: str
) -> None:
    message = describe_provider_refusal(
        failure_class,
        status_code=status,
        provider_text=f"bad key {PLANTED_KEY}",
        model_id=MODEL,
    )
    shown = sanitize_error_message(Exception(message))
    assert REDACTED not in shown
    assert label in shown
    assert f"HTTP {status}" in shown
    assert PLANTED_KEY not in shown


def _overlay_binding_coding_plan(tmp_path: Path) -> Path:
    path = tmp_path / "bifrost_overrides.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "backends": [
                    {"backend_id": "cloud-glm", "endpoint_url": CODING_URL},
                    {"backend_id": "cloud-glm-5-3", "endpoint_url": CODING_URL},
                ]
            }
        )
    )
    return path


def test_an_overlay_cannot_bind_the_coding_plan_to_a_glm_rung(tmp_path: Path) -> None:
    merged = load_bifrost_backends(
        config_path=CONTRACT, overlay_path=_overlay_binding_coding_plan(tmp_path)
    )
    for backend_id in ("cloud-glm", "cloud-glm-5-3"):
        assert _select_backend_by_id(merged, backend_id) is None, backend_id
    assert not [b for b in merged if "/api/coding/" in str(b.get("endpoint_url") or "")]


def test_an_overlay_may_still_bind_an_ordinary_endpoint(tmp_path: Path) -> None:
    """Positive control: the guard parks the coding surface, nothing else."""
    path = tmp_path / "bifrost_overrides.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "backends": [
                    {
                        "backend_id": "local-coder",
                        "endpoint_url": "http://gpu.example:8000/v1/chat/completions",
                    }
                ]
            }
        )
    )
    merged = load_bifrost_backends(config_path=CONTRACT, overlay_path=path)
    assert _select_backend_by_id(merged, "local-coder") is not None


def test_the_overlay_guard_ignores_nothing_in_the_unmerged_contract() -> None:
    contract: dict[str, Any] = yaml.safe_load(CONTRACT.read_text())
    assert not [
        b
        for b in contract["backends"]
        if "/api/coding/" in str(b.get("endpoint_url") or "")
    ]
