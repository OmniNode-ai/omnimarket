# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23381 AC5: the deployed writer stores who answered and who asked.

Real Postgres twin of
``tests/unit/nodes/node_projection_delegation/test_omn23381_row_names_who_answered.py``:
terminals go through the REAL ``DelegationProjectionRunner.project_event()``
against this node's full migration set. The harness SKIPS without
``INTEGRATION_POSTGRES_PASSWORD`` and a reachable server.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _provisioned_runner,
)
from tests.test_omn18928_terminal_outcome_projection_real_postgres import (
    _quota_terminal,
    _wire,
)

_LANE = "q-gpnamed23381-1935b"
_SELECT = "SELECT host, caller_lane FROM delegation_events WHERE correlation_id = $1"


@pytest.mark.integration
class TestTheRowNamesWhoAnswered:
    async def test_a_canonical_terminal_keeps_its_caller_lane(self) -> None:
        terminal = _quota_terminal()
        payload = _wire(terminal)
        payload["caller_lane"] = _LANE
        cid = str(terminal.correlation_id)

        async with _provisioned_runner() as (runner, admin_conn, _schema):
            assert await runner.project_event(
                runner._topic_delegation_failed,
                payload,
                MessageMeta(partition=0, offset=0, fallback_id=cid),
            )
            row = await admin_conn.fetchrow(_SELECT, cid)
            assert row is not None
            assert row["caller_lane"] == _LANE

    async def test_a_refused_harness_login_reads_no_model_reached(self) -> None:
        cid = str(uuid4())
        payload: dict[str, object] = {
            "correlation_id": cid,
            "task_type": "research",
            "tenant_id": _wire(_quota_terminal())["tenant_id"],
            "status": "failed",
            "caller_lane": _LANE,
            "attempts": [
                {
                    "tier": "cheap_cloud",
                    "backend_id": "harness-claude-glm-flash",
                    "model_id": "model-flash",
                    "quality_gate_passed": False,
                    "failure_class": "not_logged_in",
                }
            ],
        }

        async with _provisioned_runner() as (runner, admin_conn, _schema):
            assert await runner.project_event(
                runner._topic_delegate_skill_failed,
                payload,
                MessageMeta(partition=0, offset=0, fallback_id=cid),
            )
            row = await admin_conn.fetchrow(_SELECT, cid)
            assert row is not None
            assert row["host"] == "no model reached (not_logged_in)"
            assert row["caller_lane"] == _LANE
