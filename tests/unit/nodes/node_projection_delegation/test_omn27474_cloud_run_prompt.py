# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC5: a cloud run's trace shows the prompt the run was given.

THE DEFECT (measured on cloud dev 2026-12-22T15:41Z, run
c9feea41-83ad-4344-8a87-fa2d247cbe0a): the hosted dashboard served prompt_text
null for every cloud run while response_text was present. The canonical
terminal never carries the prompt, and it must not (a local terminal is
forwarded to the cloud unscrubbed, so MD-42 forbids the cloud from receiving
local prompts). The prompt is only on the run's command,
``delegation-request.v1``, so the writer keeps it in memory, keyed by
(tenant, run), and attaches it when the same tenant's terminal row is built.

Failure modes, one test each (Q1-Q3, Q5-Q8), plus the contract routing (C1) and the
envelope-tenant seam (Q9). Capture is always on (operator decision 2026-12-23), so the former
setting test (Q4) is gone.
Review of omnimarket#8521 added Q11 (a slug on one side and the canonical UUID on the other
still match), Q12 (the hold is bounded by characters too), Q13 (a terminal whose write did not
apply keeps the hold for its redelivery) and Q14 (a resolver failure never fails the command).
Q15: a terminal that fails validation reaches the dead-letter topic without the held prompt.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
import yaml
from omnibase_core.models.delegation.wire.model_delegation_wire_request import (
    ModelDelegationRequest,
)

from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    DelegationProjectionWriter,
    HandlerCloudRunPrompt,
)
from omnimarket.projection.runner import MessageMeta
from tests.helpers.tenant_registry import (
    PROJECTION_TENANT_SLUG,
    PROJECTION_TENANT_UUID,
)

pytestmark = pytest.mark.unit

REQUEST_TOPIC = "onex.cmd.omnibase-infra.delegation-request.v1"
COMPLETED_TOPIC = "onex.evt.omnibase-infra.delegation-completed.v1"
TENANT_A = PROJECTION_TENANT_SLUG
TENANT_B = "other-tenant-omn27474"
TENANT_B_UUID = UUID("00000000-0000-4000-8000-000000027474")
PROMPT = "Summarise the quarterly report in three bullets."
CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_projection_delegation/contract.yaml"
)


@pytest.fixture(autouse=True)
def _clean_store() -> None:
    try:
        from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
            CLOUD_RUN_PROMPTS,
        )
    except ImportError:
        return
    CLOUD_RUN_PROMPTS.clear()


def _request(
    tenant: str | None, correlation_id: str, **extra: object
) -> dict[str, Any]:
    """The command exactly as the producer's model serialises it."""
    request = ModelDelegationRequest(
        prompt=PROMPT,
        task_type="document",
        correlation_id=UUID(correlation_id),
        emitted_at=datetime(2026, 12, 22, 15, 40, tzinfo=UTC),
        tenant_id=tenant,
    )
    return {**request.model_dump(mode="json", exclude_none=True), **extra}


def _terminal(tenant: str, correlation_id: str, **extra: object) -> dict[str, Any]:
    return {
        "tenant_id": tenant,
        "correlation_id": correlation_id,
        "task_type": "document",
        "model_used": "model-x",
        "content": "three bullets",
        "quality_passed": True,
        "quality_score": 0.98,
        "latency_ms": 1200,
        "prompt_tokens": 144,
        "completion_tokens": 593,
        "total_tokens": 737,
        "fallback_to_claude": False,
        "operational_outcome": "completed",
        "content_verdict": "usable",
        **extra,
    }


def _runner() -> tuple[HandlerCloudRunPrompt, AsyncMock]:
    runner = HandlerCloudRunPrompt()
    db = AsyncMock()
    db.execute = AsyncMock(return_value=[])

    async def fetchval(query: str, *params: object, **kwargs: object) -> UUID | None:
        if "tenant_uuid" in query and params:
            if str(params[0]) in {TENANT_A, str(PROJECTION_TENANT_UUID)}:
                return PROJECTION_TENANT_UUID
            if str(params[0]) in {TENANT_B, str(TENANT_B_UUID)}:
                return TENANT_B_UUID
        return None

    db.fetchval = AsyncMock(side_effect=fetchval)
    runner._db = cast("Any", db)
    return runner, db


def _deliver(
    runner: HandlerCloudRunPrompt, topic: str, payload: dict[str, Any]
) -> bool:
    meta = MessageMeta(
        partition=0, offset=1, fallback_id=str(payload.get("correlation_id"))
    )
    return asyncio.run(runner.project_event(topic, payload, meta))


def _inserts(db: AsyncMock) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for call in db.execute.await_args_list:
        sql = str(call.args[0])
        if not sql.strip().startswith("INSERT INTO delegation_events"):
            continue
        columns = [c.strip() for c in sql.split("(", 1)[1].split(")", 1)[0].split(",")]
        slots = [
            s.strip() for s in sql.split("VALUES (", 1)[1].split(")", 1)[0].split(",")
        ]
        bound = [c for c, s in zip(columns, slots, strict=True) if s.startswith("$")]
        rows.append(dict(zip(bound, call.args[1:], strict=True)))
    return rows


def _stored_prompt(db: AsyncMock) -> object:
    rows = _inserts(db)
    assert len(rows) == 1, f"expected one delegation_events insert, saw {len(rows)}"
    return rows[0].get("prompt_text")


def test_q1_request_then_terminal_stores_the_prompt() -> None:
    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid))
    assert _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid)) is True
    assert _stored_prompt(db) == PROMPT


def test_q2_a_request_alone_writes_no_row() -> None:
    runner, db = _runner()
    assert _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, str(uuid4()))) is False
    assert _inserts(db) == []
    assert db.execute.await_count == 0


def test_q3_prompt_of_one_tenant_never_reaches_another() -> None:
    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid))
    assert _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_B, cid)) is True
    assert _stored_prompt(db) is None
    # Tenant A's own terminal still finds its prompt: B's did not consume it.
    runner_a, db_a = _runner()
    assert _deliver(runner_a, COMPLETED_TOPIC, _terminal(TENANT_A, cid)) is True
    assert _stored_prompt(db_a) == PROMPT


def test_q5_a_terminal_with_its_own_prompt_keeps_it() -> None:
    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid))
    _deliver(
        runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid, prompt_text="local prompt")
    )
    assert _stored_prompt(db) == "local prompt"


def test_q6_terminal_first_then_request_changes_nothing() -> None:
    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid))
    writes_before = db.execute.await_count
    _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid))
    assert db.execute.await_count == writes_before
    assert _stored_prompt(db) is None


def test_q7_a_request_without_a_tenant_is_ignored() -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
        CLOUD_RUN_PROMPTS,
    )

    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(None, cid))
    assert len(CLOUD_RUN_PROMPTS) == 0
    _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid))
    assert _stored_prompt(db) is None


def test_q8_the_store_is_bounded_and_expiring() -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
        CloudRunPromptStore,
    )

    now = [1000.0]
    store = CloudRunPromptStore(max_entries=3, ttl_s=60.0, clock=lambda: now[0])
    for n in range(5):
        store.put("t", f"run-{n}", f"prompt-{n}")
    assert len(store) == 3
    assert store.get("t", "run-0") is None
    assert store.get("t", "run-1") is None
    assert store.get("t", "run-4") == "prompt-4"
    now[0] += 61.0
    assert store.get("t", "run-4") is None


def test_q9_the_envelope_tenant_is_read_when_the_payload_names_none() -> None:
    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(None, cid, _tenant_id=TENANT_A))
    _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid))
    assert _stored_prompt(db) == PROMPT


def test_c1_the_request_topic_is_routed_and_subscribed() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    routed = {
        h["topic"]: h
        for h in contract["handler_routing"]["handlers"]
        if h["topic"] == REQUEST_TOPIC
    }
    assert routed[REQUEST_TOPIC]["message_category"] == "command"
    assert routed[REQUEST_TOPIC]["handler"]["name"] == "DelegationProjectionWriter"
    assert REQUEST_TOPIC in contract["event_bus"]["subscribe_topics"]
    assert HandlerCloudRunPrompt()._topic_delegation_request == REQUEST_TOPIC
    # The deployed writer builds this runner, not the bare base writer.
    assert DelegationProjectionWriter.runner_type is HandlerCloudRunPrompt


def test_q10_the_sync_handler_holds_and_fills_the_same_way() -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.handler_projection_delegation import (
        TABLE,
        HandlerProjectionDelegation,
    )
    from omnimarket.projection.protocol_database import InmemoryDatabaseAdapter
    from tests.helpers.tenant_registry import seed_tenant_registry

    db = InmemoryDatabaseAdapter()
    seed_tenant_registry(db)
    handler = HandlerProjectionDelegation()
    cid = str(uuid4())
    request = {**_request(TENANT_A, cid), "_event_type": REQUEST_TOPIC, "_db": db}
    handler.handle(request)
    assert db.query(TABLE) == []
    terminal = {**_terminal(TENANT_A, cid), "_event_type": COMPLETED_TOPIC, "_db": db}
    handler.handle(terminal)
    rows = db.query(TABLE)
    assert len(rows) == 1
    assert rows[0]["prompt_text"] == PROMPT


@pytest.mark.parametrize(
    ("request_tenant", "terminal_tenant"),
    [
        (str(PROJECTION_TENANT_UUID), TENANT_A),
        (TENANT_A, str(PROJECTION_TENANT_UUID)),
    ],
)
def test_q11_a_slug_and_its_uuid_are_the_same_tenant(
    request_tenant: str, terminal_tenant: str
) -> None:
    runner, db = _runner()
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(request_tenant, cid))
    assert _deliver(runner, COMPLETED_TOPIC, _terminal(terminal_tenant, cid)) is True
    assert _stored_prompt(db) == PROMPT


def test_q12_the_hold_is_bounded_by_characters() -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
        CloudRunPromptStore,
    )

    store = CloudRunPromptStore(max_entries=100, ttl_s=60.0, max_chars=10)
    store.put("t", "run-1", "abcdef")
    store.put("t", "run-2", "ghijkl")
    assert store.get("t", "run-1") is None
    assert store.get("t", "run-2") == "ghijkl"
    store.put("t", "run-3", "x" * 11)
    assert store.get("t", "run-3") is None
    assert store.get("t", "run-2") == "ghijkl"


def test_q13_a_write_that_did_not_apply_keeps_the_hold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
        CLOUD_RUN_PROMPTS,
    )

    runner, _db = _runner()
    monkeypatch.setattr(
        runner, "_project_typed_event_async", AsyncMock(return_value=False)
    )
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid))
    assert _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid)) is False
    assert len(CLOUD_RUN_PROMPTS) == 1


def test_q14_a_resolver_failure_never_fails_the_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
        CLOUD_RUN_PROMPTS,
    )

    runner, db = _runner()
    monkeypatch.setattr(
        runner,
        "_resolve_write_tenant_uuid",
        AsyncMock(side_effect=RuntimeError("registry read failed")),
    )
    cid = str(uuid4())
    assert _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid)) is False
    assert len(CLOUD_RUN_PROMPTS) == 1
    assert db.execute.await_count == 0


def test_q15_a_malformed_terminal_goes_to_the_dlq_without_the_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
        CLOUD_RUN_PROMPTS,
    )
    from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
        DelegationProjectionRunner,
    )

    runner, _db = _runner()
    dlq = AsyncMock(return_value=False)
    monkeypatch.setattr(DelegationProjectionRunner, "_route_malformed_to_dlq", dlq)
    cid = str(uuid4())
    _deliver(runner, REQUEST_TOPIC, _request(TENANT_A, cid))
    assert (
        _deliver(runner, COMPLETED_TOPIC, _terminal(TENANT_A, cid, latency_ms="slow"))
        is False
    )
    assert dlq.await_count == 1
    assert PROMPT not in repr(dlq.await_args)
    assert len(CLOUD_RUN_PROMPTS) == 1
