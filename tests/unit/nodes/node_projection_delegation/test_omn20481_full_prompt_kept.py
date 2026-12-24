# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20481: a stored delegation keeps the whole prompt and response, redacted.

A prompt and response longer than 4000 characters reach ``delegation_events``
whole, and a credential-shaped string in either is replaced before the row is
written. Both writers are covered: the sync handler and the runtime runner the
deployed lane uses. The credentials below are made up and assembled at run time,
so no scanner reads this file as a leak.
"""

from __future__ import annotations

import asyncio
import hashlib
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from omnibase_core.models.delegation.wire.model_delegation_result import (
    ModelDelegationResult,
)

from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillResponse,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
    HandlerProjectionDelegation,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)
from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_SLUG,
    PROJECTION_TENANT_UUID,
    seed_tenant_registry,
)

pytestmark = pytest.mark.unit

COMPLETED_TOPIC = "onex.evt.omnibase-infra.delegation-completed.v1"
_PASSWORD = "hunter2" + "Zq8vKpX3mN"
_API_KEY = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
_URL = f"postgresql://svc:{_PASSWORD}@db.internal:5432/app"
_FILLER = "a plain line of request text that carries no credential\n"
_HEAD = _FILLER * 120
_TAIL = "  " + _FILLER * 120 + "\n"
_PROMPT = f"{_HEAD}connect with {_URL}\n{_TAIL}"
_RESPONSE = f"{_HEAD}the key is {_API_KEY}\n{_TAIL}"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _expected() -> tuple[str, str]:
    """The sent text with only the planted credential spans replaced."""
    return (
        # The contract replaces the URL authority up to and including "@".
        _PROMPT.replace(
            f"postgresql://svc:{_PASSWORD}@", "[REDACTED:url_authority_credentials]"
        ),
        _RESPONSE.replace(_API_KEY, "[REDACTED:provider_secret_key]"),
    )


def _assert_kept_whole_and_redacted(prompt: object, response: object) -> None:
    assert len(_PROMPT) > 4000
    assert len(_RESPONSE) > 4000
    for stored in (str(prompt), str(response)):
        assert _PASSWORD not in stored
        assert _API_KEY not in stored
    expected_prompt, expected_response = _expected()
    assert len(str(prompt)) == len(expected_prompt)
    assert _sha(str(prompt)) == _sha(expected_prompt)
    assert len(str(response)) == len(expected_response)
    assert _sha(str(response)) == _sha(expected_response)


def _canonical_terminal(correlation_id: str) -> dict[str, Any]:
    """The completed terminal as the producer's model serialises it."""
    result = ModelDelegationResult(
        correlation_id=UUID(correlation_id),
        task_type="document",
        model_used="model-x",
        endpoint_url="http://model.invalid/v1",
        content=_RESPONSE,
        quality_passed=True,
        quality_score=1.0,
        latency_ms=1200,
        prompt_tokens=1,
        completion_tokens=1,
        total_tokens=2,
        fallback_to_claude=False,
        tenant_id=str(PROJECTION_TENANT_UUID),
    )
    return {**result.model_dump(mode="json"), "prompt_text": _PROMPT}


def _delegate_skill_terminal(correlation_id: str) -> dict[str, Any]:
    wire = ModelDelegateSkillResponse(
        status="completed",
        correlation_id=correlation_id,
        task_type="document",
        model_name="model-x",
        provider="local",
        response=_RESPONSE,
        prompt_text=_PROMPT,
        quality_gate_passed=True,
    ).model_dump(mode="json", exclude_none=True)
    return {**wire, "tenant_id": PROJECTION_TENANT_SLUG}


@pytest.mark.parametrize("shape", ["delegate_skill", "canonical"])
def test_sync_writer_stores_the_whole_text_with_credentials_redacted(
    shape: str,
) -> None:
    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    correlation_id = "6f1c1f0e-8f7a-4f0b-9d55-3a1f6a6f2c10"
    if shape == "delegate_skill":
        event_type = "delegate-skill-completed"
        terminal = _delegate_skill_terminal(correlation_id)
    else:
        event_type = COMPLETED_TOPIC
        terminal = _canonical_terminal(correlation_id)

    HandlerProjectionDelegation().handle(
        {**terminal, "_db": db, "_event_type": event_type}
    )

    row = db.query("delegation_events")[0]
    _assert_kept_whole_and_redacted(row["prompt_text"], row["response_text"])


def test_runtime_writer_stores_the_whole_text_with_credentials_redacted() -> None:
    runner = HandlerCloudRunPrompt()
    db = AsyncMock()
    db.execute = AsyncMock(return_value=[])

    async def fetchval(query: str, *params: object, **kwargs: object) -> UUID | None:
        return PROJECTION_TENANT_UUID if "tenant_uuid" in query else None

    db.fetchval = AsyncMock(side_effect=fetchval)
    runner._db = cast("Any", db)
    correlation_id = "6f1c1f0e-8f7a-4f0b-9d55-3a1f6a6f2c11"
    payload = _canonical_terminal(correlation_id)

    asyncio.run(
        runner.project_event(
            COMPLETED_TOPIC,
            payload,
            MessageMeta(partition=0, offset=1, fallback_id=correlation_id),
        )
    )

    rows: list[dict[str, Any]] = []
    for call in db.execute.await_args_list:
        sql = str(call.args[0]).strip()
        if not sql.startswith("INSERT INTO delegation_events"):
            continue
        columns = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
        slots = [
            s.strip() for s in sql.split("VALUES (", 1)[1].split(")", 1)[0].split(",")
        ]
        bound = [c for c, s in zip(columns, slots, strict=True) if s.startswith("$")]
        rows.append(dict(zip(bound, call.args[1:], strict=True)))
    assert len(rows) == 1
    _assert_kept_whole_and_redacted(rows[0]["prompt_text"], rows[0]["response_text"])
