# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the BYOK credential-intake thin publisher (OMN-16316).

Covers the ticket's hard security constraints:
- the key value never appears in any log record produced during a register call
- the published credential-registered event structurally cannot carry a
  value/key_value field (extra="forbid" + explicit field-set assertion)
- api_key_ref is minted (tenant-scoped, collision-safe), never caller-supplied
- set_secret is called with the minted ref + the submitted value, exactly once
- the response body never contains the value
- revoke publishes credential-revoked FIRST, then calls delete_secret
- a failed delete raises CredentialStoreDeleteRejectedError with no event published
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from pydantic import SecretStr, ValidationError

from omnimarket.enums.enum_credential_expiry_warning import (
    EnumCredentialExpiryWarning,
)
from omnimarket.events.topics import (
    CREDENTIAL_REGISTERED_TOPIC_V1,
    CREDENTIAL_REVOKED_TOPIC_V1,
)
from omnimarket.projection.credential_publisher import (
    ModelCredentialRegisteredEvent,
    ModelCredentialRevokedEvent,
    ModelInferenceCredentialCreateRequest,
    ModelInferenceCredentialResponse,
    ModelInferenceCredentialRevokeResponse,
    credential_expiry_warning,
    mint_api_key_ref,
    register_inference_credential,
    revoke_inference_credential,
)

pytestmark = pytest.mark.unit

_SECRET_VALUE = "sk-super-secret-do-not-leak-abc123"  # onex-allow-test-fixture OMN-16316 reason="synthetic BYOK key literal asserted to never appear in any response/event/log, not a real credential"


def _make_request(**overrides: object) -> ModelInferenceCredentialCreateRequest:
    fields: dict[str, object] = {
        "name": "my-openrouter-key",
        "provider": "openrouter",
        "key_value": _SECRET_VALUE,
        # OMN-20844: the customer chooses the OpenRouter model their key runs.
        "model": "openai/gpt-5-nano",
    }
    fields.update(overrides)
    return ModelInferenceCredentialCreateRequest(**fields)


def test_topics_are_canonical_evt_shape() -> None:
    assert (
        CREDENTIAL_REGISTERED_TOPIC_V1 == "onex.evt.omnimarket.credential-registered.v1"
    )
    assert CREDENTIAL_REVOKED_TOPIC_V1 == "onex.evt.omnimarket.credential-revoked.v1"


def test_mint_api_key_ref_is_tenant_scoped_and_collision_safe() -> None:
    a = mint_api_key_ref("tenant-1", "openrouter")
    b = mint_api_key_ref("tenant-1", "openrouter")
    assert a != b
    assert a.startswith("cred_tenant-1_openrouter_")
    assert "tenant-1" in a


def test_create_request_key_value_is_secret_str() -> None:
    req = _make_request()
    assert isinstance(req.key_value, SecretStr)
    # repr/str must never leak the raw value — this is the class-level guard
    # pydantic.SecretStr provides; asserted here so a future field-type
    # change (e.g. someone "simplifying" to a plain str) fails this test.
    assert _SECRET_VALUE not in repr(req)
    assert _SECRET_VALUE not in str(req)


def test_create_request_rejects_empty_name_and_provider() -> None:
    with pytest.raises(ValidationError):
        _make_request(name="")
    with pytest.raises(ValidationError):
        _make_request(provider="")


@pytest.mark.parametrize(
    "bad_provider",
    [
        "open router",  # whitespace
        "openrouter\n",  # control byte (newline)
        "openrouter\t",  # control byte (tab)
        "../openrouter",  # path traversal via mint_api_key_ref -> Infisical path
        "openrouter/../other-tenant",  # path traversal
        "openrouter\x00",  # NUL byte
    ],
)
def test_create_request_rejects_unsafe_provider_charset(bad_provider: str) -> None:
    """``provider`` is interpolated unencoded into ``mint_api_key_ref``'s
    output, which becomes both the Infisical secret path segment and the
    Kafka message key -- whitespace, control bytes, or path separators must
    be rejected at the request boundary, not reach either downstream
    identifier (CodeRabbit finding, omnimarket#2117)."""
    with pytest.raises(ValidationError):
        _make_request(provider=bad_provider)


def test_create_request_charset_pattern_admits_hyphen_and_underscore() -> None:
    """The safe-charset pattern must not regress legitimate provider ids.

    Since OMN-17939 the field carries a SECOND constraint -- membership in
    ``customer_provider_catalogue()`` -- so a well-formed id is no longer
    accepted outright, and asserting acceptance would now be asserting the
    catalogue's contents rather than the charset. The original guarantee is
    pinned directly instead: a hyphen/underscore id must get past the PATTERN
    and be refused only on membership. Pydantic discriminates the two --
    ``string_pattern_mismatch`` vs the validator's ``value_error`` -- so this
    fails if the charset ever narrows to exclude ``-`` or ``_``.
    """
    with pytest.raises(ValidationError) as excinfo:
        _make_request(provider="open-router_v2")

    error_types = {error["type"] for error in excinfo.value.errors()}
    assert error_types == {"value_error"}, (
        "'open-router_v2' was refused by the charset pattern, not by the "
        f"catalogue check; the safe-charset pattern has regressed: {error_types}"
    )


def test_credential_registered_event_never_carries_a_secret_field() -> None:
    """Structural guard: the event model's field set can never include a
    value/key_value field, and extra="forbid" means any accidental attempt
    to construct it with one raises immediately."""
    # OMN-19985 adds fingerprint (8 hex characters of sha256 of the value, which
    # cannot recover it) and set_at (a time). Neither is the value.
    allowed_fields = {
        "tenant_id",
        "provider",
        "name",
        "api_key_ref",
        "metadata",
        "models",
        "expected_version",
        "fingerprint",
        "set_at",
        # OMN-20991: the key's expiry date, so routing can skip a lapsed key.
        "expires_at",
        # OMN-21012: the lab host whose Claude account owns the key.
        "bound_host",
        # OMN-20967: the Anthropic workspace id, an id and not a credential.
        "workspace_id",
        # OMN-26992 AC16: the key slot and the writer's revision for it; a
        # slot name, a member id and a number, none of them the key.
        "key_slot",
        "member_id",
        "winner_revision",
    }
    assert set(ModelCredentialRegisteredEvent.model_fields) == allowed_fields

    with pytest.raises(ValidationError):
        ModelCredentialRegisteredEvent(
            tenant_id="t1",
            provider="openrouter",
            name="k1",
            api_key_ref="cred_t1_openrouter_x",
            key_value=_SECRET_VALUE,  # type: ignore[call-arg]
        )


def test_credential_revoked_event_never_carries_a_secret_field() -> None:
    allowed_fields = {"tenant_id", "api_key_ref"}
    assert set(ModelCredentialRevokedEvent.model_fields) == allowed_fields


@pytest.mark.asyncio
async def test_register_calls_set_secret_with_minted_ref_and_submitted_value() -> None:
    secret_store = AsyncMock()
    event_bus = AsyncMock(spec=EventBusKafka)
    req = _make_request()

    resp = await register_inference_credential(
        req, tenant_id="tenant-42", secret_store=secret_store, event_bus=event_bus
    )

    secret_store.set_secret.assert_awaited_once()
    args, _ = secret_store.set_secret.await_args
    ref_arg, value_arg = args[0], args[1]
    assert ref_arg == resp.api_key_ref
    assert value_arg == _SECRET_VALUE
    assert ref_arg.startswith("cred_tenant-42_openrouter_")


@pytest.mark.asyncio
async def test_register_response_never_contains_the_value() -> None:
    secret_store = AsyncMock()
    event_bus = AsyncMock(spec=EventBusKafka)
    req = _make_request()

    resp = await register_inference_credential(
        req, tenant_id="tenant-42", secret_store=secret_store, event_bus=event_bus
    )

    assert isinstance(resp, ModelInferenceCredentialResponse)
    wire = resp.model_dump_json()
    assert _SECRET_VALUE not in wire
    assert "key_value" not in wire


@pytest.mark.asyncio
async def test_register_publishes_credential_registered_event_without_value() -> None:
    secret_store = AsyncMock()
    event_bus = AsyncMock(spec=EventBusKafka)
    req = _make_request()

    resp = await register_inference_credential(
        req, tenant_id="tenant-42", secret_store=secret_store, event_bus=event_bus
    )

    event_bus.publish_envelope.assert_awaited_once()
    args, kwargs = event_bus.publish_envelope.await_args
    envelope, topic = args[0], args[1]
    assert topic == CREDENTIAL_REGISTERED_TOPIC_V1
    assert isinstance(envelope, ModelEventEnvelope)
    assert kwargs["key"] == resp.api_key_ref.encode("utf-8")

    payload = envelope.payload
    assert isinstance(payload, ModelCredentialRegisteredEvent)
    assert payload.tenant_id == "tenant-42"
    assert payload.provider == "openrouter"
    assert payload.name == "my-openrouter-key"
    assert payload.api_key_ref == resp.api_key_ref

    # Full wire serialization — the value must be structurally absent, not
    # merely omitted by convention.
    wire = json.loads(envelope.model_dump_json())
    wire_str = json.dumps(wire)
    assert _SECRET_VALUE not in wire_str
    assert "key_value" not in wire_str
    assert "value" not in wire["payload"]


@pytest.mark.asyncio
async def test_register_never_logs_the_secret_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Log-scrubbing assertion required by OMN-16316 AC5: the key value must
    never appear in any log record emitted during a register call."""
    secret_store = AsyncMock()
    event_bus = AsyncMock(spec=EventBusKafka)
    req = _make_request()

    with caplog.at_level(logging.DEBUG):
        await register_inference_credential(
            req, tenant_id="tenant-42", secret_store=secret_store, event_bus=event_bus
        )

    for record in caplog.records:
        assert _SECRET_VALUE not in record.getMessage()
        assert _SECRET_VALUE not in repr(record.__dict__)


@pytest.mark.asyncio
async def test_owned_event_bus_lifecycle_uses_start_then_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import omnimarket.projection.credential_publisher as cp

    owned_bus = AsyncMock(spec=EventBusKafka)
    secret_store = AsyncMock()
    monkeypatch.setattr(cp, "_build_event_bus", lambda: owned_bus)
    req = _make_request()

    await register_inference_credential(req, tenant_id="t1", secret_store=secret_store)

    owned_bus.start.assert_awaited_once()
    owned_bus.publish_envelope.assert_awaited_once()
    owned_bus.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_broker_raises_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import omnimarket.projection.credential_publisher as cp

    def _raise() -> object:
        raise RuntimeError("no broker configured")

    monkeypatch.setattr(cp, "_build_event_bus", _raise)
    secret_store = AsyncMock()
    req = _make_request()

    with pytest.raises(RuntimeError):
        await register_inference_credential(
            req, tenant_id="t1", secret_store=secret_store
        )


@pytest.mark.asyncio
async def test_revoke_publishes_credential_revoked_then_deletes_secret() -> None:
    """publish_envelope is called before delete_secret."""
    import inspect

    call_log: list[str] = []

    event_bus = AsyncMock(spec=EventBusKafka)
    event_bus.publish_envelope.side_effect = lambda *_, **__: call_log.append(
        "publish_envelope"
    )

    secret_store = AsyncMock()
    secret_store.delete_secret.side_effect = lambda _: (
        call_log.append("delete_secret") or True
    )

    resp = await revoke_inference_credential(
        "cred_t1_openrouter_abc",
        tenant_id="t1",
        secret_store=secret_store,
        event_bus=event_bus,
    )

    assert isinstance(resp, ModelInferenceCredentialRevokeResponse)
    assert resp.status == "revocation-published"
    assert resp.api_key_ref == "cred_t1_openrouter_abc"

    assert call_log == ["publish_envelope", "delete_secret"], (
        f"Expected publish before delete; got: {call_log}"
    )

    args, _kwargs = event_bus.publish_envelope.await_args
    envelope, topic = args[0], args[1]
    assert topic == CREDENTIAL_REVOKED_TOPIC_V1
    payload = envelope.payload
    assert isinstance(payload, ModelCredentialRevokedEvent)
    assert payload.tenant_id == "t1"
    assert payload.api_key_ref == "cred_t1_openrouter_abc"

    sig = inspect.signature(revoke_inference_credential)
    assert "secret_store" in sig.parameters


@pytest.mark.asyncio
async def test_revoke_refused_publish_keeps_the_secret() -> None:
    """A refused publish raises and the stored secret is not deleted."""
    event_bus = AsyncMock(spec=EventBusKafka)
    event_bus.publish_envelope.side_effect = RuntimeError("broker refused")
    secret_store = AsyncMock()

    with pytest.raises(RuntimeError, match="broker refused"):
        await revoke_inference_credential(
            "cred_t1_openrouter_abc",
            tenant_id="t1",
            secret_store=secret_store,
            event_bus=event_bus,
        )

    secret_store.delete_secret.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoke_failed_delete_after_publish_raises_rejected() -> None:
    """A failed delete_secret after the publish raises CredentialStoreDeleteRejectedError."""
    from omnimarket.projection.credential_publisher import (
        CredentialStoreDeleteRejectedError,
    )

    event_bus = AsyncMock(spec=EventBusKafka)
    secret_store = AsyncMock()
    secret_store.delete_secret.side_effect = RuntimeError("Infisical unreachable")

    with pytest.raises(CredentialStoreDeleteRejectedError):
        await revoke_inference_credential(
            "cred_t1_openrouter_abc",
            tenant_id="t1",
            secret_store=secret_store,
            event_bus=event_bus,
        )

    event_bus.publish_envelope.assert_awaited_once()


@pytest.mark.asyncio
async def test_revoke_retry_succeeds_when_secret_already_absent() -> None:
    """Retry after (publish ok, delete failed) completes: delete is idempotent."""
    event_bus = AsyncMock(spec=EventBusKafka)
    secret_store = AsyncMock()
    secret_store.delete_secret.return_value = True

    resp = await revoke_inference_credential(
        "cred_t1_openrouter_abc",
        tenant_id="t1",
        secret_store=secret_store,
        event_bus=event_bus,
    )

    assert isinstance(resp, ModelInferenceCredentialRevokeResponse)
    assert resp.status == "revocation-published"
    secret_store.delete_secret.assert_awaited_once_with("cred_t1_openrouter_abc")
    event_bus.publish_envelope.assert_awaited_once()


# ---------------------------------------------------------------------------
# OMN-20991: every key carries an expiry, and a non-January-1 date is flagged.
# ---------------------------------------------------------------------------

_JAN_1 = datetime(2099, 1, 1, tzinfo=UTC)


def test_create_request_expires_at_refuses_a_naive_timestamp() -> None:
    with pytest.raises(ValidationError, match="timezone"):
        _make_request(expires_at=datetime(2099, 1, 1))


def test_create_request_expires_at_refuses_a_past_date() -> None:
    with pytest.raises(ValidationError, match="already passed"):
        _make_request(expires_at=datetime(2001, 1, 1, tzinfo=UTC))


@pytest.mark.asyncio
async def test_register_refused_expires_at_stores_nothing() -> None:
    """The refusal happens at request validation, before the store is touched."""
    secret_store = AsyncMock()
    with pytest.raises(ValidationError):
        await register_inference_credential(
            _make_request(expires_at=datetime(2001, 1, 1, tzinfo=UTC)),
            tenant_id="tenant-42",
            secret_store=secret_store,
            event_bus=AsyncMock(spec=EventBusKafka),
        )
    secret_store.set_secret.assert_not_awaited()


@pytest.mark.asyncio
async def test_register_carries_expires_at_on_the_event_and_the_response() -> None:
    event_bus = AsyncMock(spec=EventBusKafka)
    resp = await register_inference_credential(
        _make_request(expires_at=_JAN_1),
        tenant_id="tenant-42",
        secret_store=AsyncMock(),
        event_bus=event_bus,
    )
    assert resp.expires_at == _JAN_1
    payload = event_bus.publish_envelope.await_args.args[0].payload
    assert payload.expires_at == _JAN_1
    assert (
        _SECRET_VALUE
        not in event_bus.publish_envelope.await_args.args[0].model_dump_json()
    )


@pytest.mark.parametrize(
    ("expires_at", "expected"),
    [
        (_JAN_1, None),
        # Midnight Eastern on January 1 is still January 1 in UTC.
        (datetime(2099, 1, 1, 0, 0, tzinfo=timezone(timedelta(hours=-5))), None),
        (
            datetime(2099, 3, 1, tzinfo=UTC),
            EnumCredentialExpiryWarning.EXPIRY_NOT_JANUARY_1,
        ),
        (
            datetime(2098, 12, 31, tzinfo=UTC),
            EnumCredentialExpiryWarning.EXPIRY_NOT_JANUARY_1,
        ),
        (None, EnumCredentialExpiryWarning.EXPIRY_ABSENT),
    ],
)
def test_expiry_warning_codes(
    expires_at: datetime | None, expected: EnumCredentialExpiryWarning | None
) -> None:
    assert credential_expiry_warning(expires_at) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("expires_at", "expected"),
    [
        (_JAN_1, None),
        (datetime(2099, 6, 30, tzinfo=UTC), "EXPIRY_NOT_JANUARY_1"),
        (None, "EXPIRY_ABSENT"),
    ],
)
async def test_register_response_carries_the_expiry_warning(
    expires_at: datetime | None, expected: str | None
) -> None:
    resp = await register_inference_credential(
        _make_request(expires_at=expires_at),
        tenant_id="tenant-42",
        secret_store=AsyncMock(),
        event_bus=AsyncMock(spec=EventBusKafka),
    )
    assert resp.expiry_warning == expected
    # A warning never blocks the key: it is stored and published either way.
    assert resp.api_key_ref.startswith("cred_tenant-42_openrouter_")
