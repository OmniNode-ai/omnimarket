# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27008: a hosted provider key save publishes a fingerprint and a set time.

The hosted publisher built credential-registered without them, so the writer
stored NULL for both on every hosted save. The local path already sends
sha256(value)[:8] and a set time (OMN-19985); the hosted path now does too.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from pydantic import SecretStr

from omnimarket.models.model_inference_credential_create_request import (
    ModelInferenceCredentialCreateRequest,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_store import (
    CREDENTIALS_TABLE,
    apply_credential_registered,
)
from omnimarket.projection.credential_publisher import (
    ModelCredentialRegisteredEvent,
    register_inference_credential,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

_VALUE = "sk-or-v1-" + "q" * 40


def _request() -> ModelInferenceCredentialCreateRequest:
    return ModelInferenceCredentialCreateRequest(
        name="my-openrouter-key",
        provider="openrouter",
        key_value=SecretStr(_VALUE),
        model="openai/stub-chat-model",
    )


async def _publish() -> ModelCredentialRegisteredEvent:
    store = AsyncMock()
    bus = AsyncMock(spec=EventBusKafka)
    await register_inference_credential(
        _request(),
        tenant_id="tenant-42",
        secret_store=store,
        event_bus=bus,
    )
    payload = bus.publish_envelope.await_args.args[0].payload
    assert isinstance(payload, ModelCredentialRegisteredEvent)
    return payload


@pytest.mark.asyncio
async def test_hosted_save_event_carries_fingerprint_and_set_at() -> None:
    before = datetime.now(UTC)
    event = await _publish()
    assert event.fingerprint == hashlib.sha256(_VALUE.encode()).hexdigest()[:8]
    assert event.set_at is not None
    assert before - timedelta(seconds=1) <= event.set_at <= datetime.now(UTC)
    assert _VALUE not in event.model_dump_json()


@pytest.mark.asyncio
async def test_writer_stores_the_hosted_event_fingerprint_and_set_at(
    tmp_path: Path,
) -> None:
    event = await _publish()
    db = SqliteDatabaseAdapter(tmp_path / "store.sqlite")
    apply_credential_registered(event.model_dump(mode="json"), db)
    [row] = db.query(CREDENTIALS_TABLE, {"api_key_ref": event.api_key_ref})
    assert row["fingerprint"] == event.fingerprint
    assert row["set_at"] is not None
