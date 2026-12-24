# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC5: real-Postgres proof that a cloud run's row keeps the prompt from its command.

The unit tests (tests/unit/nodes/node_projection_delegation/test_omn27474_cloud_run_prompt.py)
drive ``project_event`` against a mocked database. This drives the same REAL runner write
path against the live migrated ``delegation_events`` schema, using the OMN-15909 harness
(``_provisioned_runner``), and reads the row back:

  R1 the request writes no row; the same tenant's terminal row carries the request's prompt;
  R2 another tenant's terminal for the same run id gets no prompt (the hold is per tenant);
  R4 (OMN-20481) a prompt and response over 4000 characters are stored whole, with a
     planted credential replaced.

SKIPS (never ERRORs) without ``INTEGRATION_POSTGRES_*``, like the harness it reuses.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire.model_delegation_wire_request import (
    ModelDelegationRequest,
)

from omnimarket.nodes.node_projection_delegation.handlers.cloud_run_prompt_store import (
    CLOUD_RUN_PROMPTS,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_runtime_writer import (
    HandlerCloudRunPrompt,
)
from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _provisioned_runner,
    _real_delegation_completed_payload,
)

_TENANT = "beta-business-proof"
_OTHER_TENANT = "beta-gateway-canary-79afa7263852"
_PROMPT = "Summarise the quarterly report in three bullets."


def _request(correlation_id: str, tenant: str) -> dict[str, object]:
    request = ModelDelegationRequest(
        prompt=_PROMPT,
        task_type="document",
        correlation_id=UUID(correlation_id),
        emitted_at=datetime(2026, 12, 22, 15, 40, tzinfo=UTC),
        tenant_id=tenant,
    )
    return request.model_dump(mode="json", exclude_none=True)


@pytest.mark.integration
class TestCloudRunPromptRealPostgres:
    async def test_r1_the_terminal_row_keeps_the_request_prompt(self) -> None:
        CLOUD_RUN_PROMPTS.clear()
        async with _provisioned_runner() as (base, admin_conn, _schema):
            runner = HandlerCloudRunPrompt()
            runner._db = base._db
            cid = str(uuid4())
            meta = MessageMeta(partition=0, offset=0, fallback_id=cid)
            written = await runner.project_event(
                runner._topic_delegation_request, _request(cid, _TENANT), meta
            )
            assert written is False
            assert (
                await admin_conn.fetchval(
                    "SELECT count(*) FROM delegation_events WHERE correlation_id = $1",
                    cid,
                )
                == 0
            )
            ok = await runner.project_event(
                runner._topic_delegation_completed,
                _real_delegation_completed_payload(
                    correlation_id=cid, tenant_id=_TENANT
                ),
                MessageMeta(partition=0, offset=1, fallback_id=cid),
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT prompt_text FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            assert row is not None
            assert row["prompt_text"] == _PROMPT

    async def test_r2_another_tenant_never_gets_the_prompt(self) -> None:
        CLOUD_RUN_PROMPTS.clear()
        async with _provisioned_runner() as (base, admin_conn, _schema):
            runner = HandlerCloudRunPrompt()
            runner._db = base._db
            cid = str(uuid4())
            await runner.project_event(
                runner._topic_delegation_request,
                _request(cid, _TENANT),
                MessageMeta(partition=0, offset=0, fallback_id=cid),
            )
            ok = await runner.project_event(
                runner._topic_delegation_completed,
                _real_delegation_completed_payload(
                    correlation_id=cid, tenant_id=_OTHER_TENANT
                ),
                MessageMeta(partition=0, offset=1, fallback_id=cid),
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT prompt_text FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            assert row is not None
            assert row["prompt_text"] is None

    async def test_r3_a_terminal_with_its_own_prompt_keeps_it(self) -> None:
        CLOUD_RUN_PROMPTS.clear()
        async with _provisioned_runner() as (base, admin_conn, _schema):
            runner = HandlerCloudRunPrompt()
            runner._db = base._db
            cid = str(uuid4())
            await runner.project_event(
                runner._topic_delegation_request,
                _request(cid, _TENANT),
                MessageMeta(partition=0, offset=0, fallback_id=cid),
            )
            terminal = _real_delegation_completed_payload(
                correlation_id=cid, tenant_id=_TENANT
            )
            terminal["prompt_text"] = "The prompt this terminal carried itself."
            ok = await runner.project_event(
                runner._topic_delegation_completed,
                terminal,
                MessageMeta(partition=0, offset=1, fallback_id=cid),
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT prompt_text FROM delegation_events WHERE correlation_id = $1",
                cid,
            )
            assert row is not None
            assert row["prompt_text"] == "The prompt this terminal carried itself."

    async def test_r4_a_long_text_is_stored_whole_and_redacted(self) -> None:
        CLOUD_RUN_PROMPTS.clear()
        password = "hunter2" + "Zq8vKpX3mN"
        filler = "a plain line of request text\n" * 200
        sent = f"{filler}postgresql://svc:{password}@db.internal/app\n{filler}"
        expected = sent.replace(
            f"postgresql://svc:{password}@", "[REDACTED:url_authority_credentials]"
        )
        async with _provisioned_runner() as (base, admin_conn, _schema):
            runner = HandlerCloudRunPrompt()
            runner._db = base._db
            cid = str(uuid4())
            terminal = _real_delegation_completed_payload(
                correlation_id=cid, tenant_id=_TENANT
            )
            terminal["prompt_text"] = sent
            terminal["content"] = sent
            ok = await runner.project_event(
                runner._topic_delegation_completed,
                terminal,
                MessageMeta(partition=0, offset=0, fallback_id=cid),
            )
            assert ok is True
            row = await admin_conn.fetchrow(
                "SELECT prompt_text, response_text FROM delegation_events "
                "WHERE correlation_id = $1",
                cid,
            )
            assert row is not None
            assert row["prompt_text"] == expected
            assert row["response_text"] == expected
            assert password not in row["prompt_text"] + row["response_text"]
