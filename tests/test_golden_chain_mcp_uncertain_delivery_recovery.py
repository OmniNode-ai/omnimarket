# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain for the caller-side recovery of a ``delivery_uncertain`` call.

Every fixture is synthetic: the receipt is signed with a key generated here.
"""

from __future__ import annotations

import base64
import hashlib
import importlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from omnibase_core.enums.enum_workflow_result import EnumWorkflowResult
from pydantic import ValidationError

from omnimarket.nodes.node_mcp_uncertain_delivery_recovery_effect.handlers import (
    handler_mcp_uncertain_delivery_recovery as recovery,
)
from omnimarket.nodes.node_mcp_uncertain_delivery_recovery_effect.models.model_uncertain_delivery_recovery import (
    EnumRecoveryReason,
    EnumRecoveryState,
    ModelUncertainDeliveryRecoveryRequest,
    ModelUncertainDeliveryRecoveryResult,
)
from tests.mcp_uncertain_delivery_broken_echo_plugin import naive_echo_mismatch
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit

_CONTRACT = Path(recovery.__file__).parent.parent / "contract.yaml"
_INVOCATION = "idm-synthetic-0001"
_TOOL = "ticket.create"
_KEY = "idem:synthetic:0001"
_RESULT = {"content": [{"type": "text", "text": "created"}], "isError": False}
_COMPLETED_TOPIC = "onex.evt.omnimarket.mcp-uncertain-delivery-recovery-completed.v1"

_KEY_PAIR = Ed25519PrivateKey.generate()
_PUBLIC_KEY_B64 = base64.b64encode(
    _KEY_PAIR.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
).decode()


def _receipt(**overrides: str) -> str:
    """A signed portable receipt, spaced so that any re-serialization shows."""
    signing_input = json.dumps(
        {
            "idempotency_record_id": _INVOCATION,
            "outcome": "delivery_uncertain",
            "tool": _TOOL,
            **overrides,
        },
        separators=(",", ":"),
    )
    signature = base64.b64encode(_KEY_PAIR.sign(signing_input.encode())).decode()
    return (
        '{ "note": "caf\u00e9",\n  "signing_input": '
        + json.dumps(signing_input)
        + ',\n  "signature":   "'
        + signature
        + '" }\n'
    )


def _completed(**overrides: object) -> dict[str, object]:
    return {
        "invocation_id": _INVOCATION,
        "status": "completed",
        "tool": _TOOL,
        "idempotency_key": _KEY,
        "result": _RESULT,
        **overrides,
    }


_WRONG_IDENTITY = {
    "wrong_invocation": (
        _completed(invocation_id="idm-synthetic-9999"),
        EnumRecoveryReason.INVOCATION_ECHO_MISMATCH,
    ),
    "wrong_tool": (
        _completed(tool="ticket.delete"),
        EnumRecoveryReason.TOOL_ECHO_MISMATCH,
    ),
    "wrong_key": (
        _completed(idempotency_key="idem:synthetic:9999"),
        EnumRecoveryReason.IDEMPOTENCY_KEY_ECHO_MISMATCH,
    ),
}


class OutboundBoundary:
    """Counts every HTTP request the process sends; a write is anything but a GET."""

    def __init__(self) -> None:
        self.reads: list[str] = []
        self.writes: list[str] = []
        self.status_code = 200
        self.body: object = _completed()

    def record(self, request: httpx.Request) -> None:
        if request.method == "GET" and not request.content:
            self.reads.append(str(request.url))
        else:
            self.writes.append(f"{request.method} {request.url}")

    def answer(self, request: httpx.Request) -> httpx.Response:
        if isinstance(self.body, Exception):
            raise self.body
        content = (
            self.body
            if isinstance(self.body, bytes)
            else json.dumps(self.body).encode()
        )
        return httpx.Response(self.status_code, content=content, request=request)


@pytest.fixture
def boundary(monkeypatch: pytest.MonkeyPatch) -> Iterator[OutboundBoundary]:
    """Stand in for the network: every request the process sends ends here."""
    counter = OutboundBoundary()

    async def counting_async_send(
        client: httpx.AsyncClient, request: httpx.Request, **kwargs: Any
    ) -> httpx.Response:
        counter.record(request)
        return counter.answer(request)

    def counting_send(
        client: httpx.Client, request: httpx.Request, **kwargs: Any
    ) -> httpx.Response:
        counter.record(request)
        return counter.answer(request)

    monkeypatch.setattr(httpx.AsyncClient, "send", counting_async_send)
    monkeypatch.setattr(httpx.Client, "send", counting_send)
    yield counter
    assert counter.writes == [], "recovery sent a write"


def _handler() -> recovery.HandlerMcpUncertainDeliveryRecovery:
    """A new instance, as after a restart; its only memory is the state directory."""
    return recovery.HandlerMcpUncertainDeliveryRecovery()


def _request(state: Path, **overrides: object) -> ModelUncertainDeliveryRecoveryRequest:
    values: dict[str, object] = {
        "correlation_id": uuid4(),
        "signed_receipt": _receipt(),
        "receipt_public_key_b64": _PUBLIC_KEY_B64,
        "tool_name": _TOOL,
        "idempotency_key": _KEY,
        "status_url_template": "https://gateway.invalid/dispatch-status/{invocation_id}",
        "state_dir": state,
        "status_timeout_seconds": 4,
        "max_status_response_bytes": 65536,
        **overrides,
    }
    return ModelUncertainDeliveryRecoveryRequest.model_validate(values)


def _files(state: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(state)): path.read_bytes()
        for path in sorted(state.rglob("*"))
        if path.is_file()
    }


def _observations(state: Path) -> list[bytes]:
    return [data for name, data in _files(state).items() if "observations" in name]


def test_contract_declares_this_handler_and_its_models() -> None:
    contract = yaml.safe_load(_CONTRACT.read_text())
    module = importlib.import_module(contract["handler"]["module"])
    assert getattr(module, contract["handler"]["class"]) is (
        recovery.HandlerMcpUncertainDeliveryRecovery
    )
    for key, model in (
        ("input_model", ModelUncertainDeliveryRecoveryRequest),
        ("output_model", ModelUncertainDeliveryRecoveryResult),
    ):
        declared = contract[key]
        assert getattr(
            importlib.import_module(declared["module"]), declared["name"]
        ) is (model)


async def test_a_command_through_the_runtime_ends_on_the_completed_topic(
    tmp_path: Path, boundary: OutboundBoundary
) -> None:
    command = tmp_path / "request.json"
    command.write_text(_request(tmp_path / "caller").model_dump_json())
    runtime = RuntimeLocal(
        workflow_path=_CONTRACT,
        input_path=command,
        state_root=tmp_path / "runtime",
        backend_overrides={"event_bus": "inmemory"},
        timeout=10,
    )

    ended = await runtime.run_async()

    assert yaml.safe_load(_CONTRACT.read_text())["terminal_event"] == _COMPLETED_TOPIC
    assert ended is EnumWorkflowResult.COMPLETED
    outcome = runtime.handler_result
    assert isinstance(outcome, ModelUncertainDeliveryRecoveryResult)
    assert outcome.state is EnumRecoveryState.RESOLVED
    assert len(boundary.reads) == 1


async def test_matching_completed_resolves_once(
    tmp_path: Path, boundary: OutboundBoundary
) -> None:
    handler = _handler()

    first = await handler.handle(_request(tmp_path))
    second = await handler.handle(_request(tmp_path))

    assert first.state is EnumRecoveryState.RESOLVED
    assert first.newly_resolved is True
    assert first.result == _RESULT
    assert second.state is EnumRecoveryState.RESOLVED
    assert second.newly_resolved is False
    assert second.result == _RESULT
    assert boundary.reads == [f"https://gateway.invalid/dispatch-status/{_INVOCATION}"]
    assert len(_observations(tmp_path)) == 1


async def test_receipt_is_kept_byte_for_byte_and_the_result_is_separate(
    tmp_path: Path, boundary: OutboundBoundary
) -> None:
    receipt = _receipt().encode("utf-8")

    outcome = await _handler().handle(_request(tmp_path))

    digest = hashlib.sha256(receipt).hexdigest()
    files = _files(tmp_path)
    assert outcome.receipt_sha256 == digest
    assert files[f"mcp-uncertain-delivery/receipts/{digest}.json"] == receipt
    (observation,) = _observations(tmp_path)
    assert json.loads(observation)["receipt_sha256"] == digest
    assert len(files) == 2


@pytest.mark.parametrize(
    ("status_code", "body", "reason"),
    [
        (404, {"detail": "gone"}, EnumRecoveryReason.STATUS_HTTP_404),
        (200, _completed(status="not_found"), EnumRecoveryReason.STATUS_NOT_COMPLETED),
        (
            200,
            _completed(status="in_progress"),
            EnumRecoveryReason.STATUS_NOT_COMPLETED,
        ),
        (200, _completed(result=None), EnumRecoveryReason.STATUS_INVALID_RESPONSE),
        (200, b"not json", EnumRecoveryReason.STATUS_INVALID_RESPONSE),
        (200, b"x" * 70000, EnumRecoveryReason.STATUS_UNREACHABLE),
        (503, _completed(), EnumRecoveryReason.STATUS_HTTP_ERROR),
        (302, _completed(), EnumRecoveryReason.STATUS_HTTP_ERROR),
        (200, httpx.ConnectError("down"), EnumRecoveryReason.STATUS_UNREACHABLE),
    ],
    ids=[
        "404",
        "not_found",
        "in_progress",
        "no_result",
        "not_json",
        "over_cap",
        "503",
        "redirect",
        "unreachable",
    ],
)
async def test_anything_but_a_completed_answer_stays_unresolved(
    tmp_path: Path,
    boundary: OutboundBoundary,
    status_code: int,
    body: object,
    reason: EnumRecoveryReason,
) -> None:
    boundary.status_code, boundary.body = status_code, body

    outcome = await _handler().handle(_request(tmp_path))

    assert outcome.state is EnumRecoveryState.UNRESOLVED
    assert outcome.reason is reason
    assert outcome.result is None
    assert _observations(tmp_path) == []


@pytest.mark.parametrize("case", list(_WRONG_IDENTITY))
async def test_completed_answer_for_another_identity_stays_unresolved(
    tmp_path: Path, boundary: OutboundBoundary, case: str
) -> None:
    boundary.body, reason = _WRONG_IDENTITY[case]

    outcome = await _handler().handle(_request(tmp_path))

    assert outcome.state is EnumRecoveryState.UNRESOLVED
    assert outcome.reason is reason
    assert _observations(tmp_path) == []


@pytest.mark.parametrize("echo", ["invocation_id", "tool", "idempotency_key"])
async def test_a_missing_echo_stays_unresolved(
    tmp_path: Path, boundary: OutboundBoundary, echo: str
) -> None:
    boundary.body = {k: v for k, v in _completed().items() if k != echo}

    outcome = await _handler().handle(_request(tmp_path))

    assert outcome.state is EnumRecoveryState.UNRESOLVED
    assert _observations(tmp_path) == []


@pytest.mark.parametrize("case", list(_WRONG_IDENTITY))
async def test_negative_control_a_lookup_without_echo_checks_resolves_wrong_identity(
    tmp_path: Path,
    boundary: OutboundBoundary,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
) -> None:
    monkeypatch.setattr(recovery, "echo_mismatch", naive_echo_mismatch)
    boundary.body, _ = _WRONG_IDENTITY[case]

    outcome = await _handler().handle(_request(tmp_path))

    assert outcome.state is EnumRecoveryState.RESOLVED


async def test_restart_after_resolution_neither_reads_nor_resolves_again(
    tmp_path: Path, boundary: OutboundBoundary
) -> None:
    await _handler().handle(_request(tmp_path))
    persisted = _files(tmp_path)
    boundary.reads.clear()
    boundary.body = _completed(result={"content": [], "isError": True})

    outcome = await _handler().handle(_request(tmp_path))

    assert outcome.newly_resolved is False
    assert outcome.result == _RESULT
    assert outcome.status_reads == 0
    assert boundary.reads == []
    assert _files(tmp_path) == persisted


async def test_restart_while_unresolved_reads_again_and_keeps_the_receipt(
    tmp_path: Path, boundary: OutboundBoundary
) -> None:
    boundary.status_code = 404
    await _handler().handle(_request(tmp_path))
    persisted = _files(tmp_path)
    boundary.status_code = 200

    outcome = await _handler().handle(_request(tmp_path))

    assert outcome.newly_resolved is True
    assert len(boundary.reads) == 2
    assert persisted.items() <= _files(tmp_path).items()


async def test_a_stored_result_is_not_handed_to_a_different_request(
    tmp_path: Path, boundary: OutboundBoundary
) -> None:
    await _handler().handle(_request(tmp_path))

    outcome = await _handler().handle(
        _request(tmp_path, idempotency_key="idem:synthetic:9999")
    )

    assert outcome.state is EnumRecoveryState.UNRESOLVED
    assert outcome.reason is EnumRecoveryReason.REQUEST_IDENTITY_MISMATCH
    assert outcome.result is None


@pytest.mark.parametrize(
    ("receipt", "reason"),
    [
        (
            _receipt().replace("delivery_uncertain", "success"),
            EnumRecoveryReason.RECEIPT_INVALID,
        ),
        ("not a receipt", EnumRecoveryReason.RECEIPT_INVALID),
        (_receipt(outcome="success"), EnumRecoveryReason.RECEIPT_NOT_UNCERTAIN),
        (_receipt(tool="ticket.delete"), EnumRecoveryReason.RECEIPT_TOOL_MISMATCH),
    ],
    ids=["tampered", "garbage", "not_uncertain", "other_tool"],
)
async def test_an_unusable_receipt_is_kept_and_never_looked_up(
    tmp_path: Path,
    boundary: OutboundBoundary,
    receipt: str,
    reason: EnumRecoveryReason,
) -> None:
    outcome = await _handler().handle(_request(tmp_path, signed_receipt=receipt))

    assert outcome.reason is reason
    assert boundary.reads == []
    assert list(_files(tmp_path).values()) == [receipt.encode("utf-8")]


def test_the_request_cannot_carry_tool_arguments(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        _request(tmp_path, arguments={"title": "again"})


async def test_the_boundary_counter_sees_a_write() -> None:
    counter = OutboundBoundary()
    counter.record(httpx.Request("POST", "https://gateway.invalid/mcp", json={}))
    assert counter.writes == ["POST https://gateway.invalid/mcp"]
