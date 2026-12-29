# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28293: an untested accepted code answer is stored as undetermined on Postgres.

Real-Postgres twin of the replay test, using the live migration set (0074 drops
NOT NULL on ``quality_gate_passed``) and
``DelegationProjectionRunner.project_event()``. The database is the
INTEGRATION_POSTGRES_* one CI configures. A missing or unreachable server is an
error, never a skip.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import asyncpg
import pytest

from omnimarket.projection.runner import MessageMeta
from tests.test_omn15909_real_postgres_projection_write_path_gate import (
    _base_dsn,
    _provisioned_runner,
)
from tests.test_omn18928_terminal_outcome_projection_real_postgres import _TENANT

_SELECT = (
    "SELECT quality_gate_passed, actual_score, content_verdict, terminal_ok "
    "FROM delegation_events WHERE correlation_id = $1"
)


async def require_postgres() -> None:
    """Fail, not skip, when the INTEGRATION_POSTGRES_* database cannot be reached."""
    try:
        conn = await asyncpg.connect(_base_dsn(), timeout=10)
    except (OSError, TimeoutError, asyncpg.PostgresError) as exc:
        pytest.fail(
            "the OMN-28293 Postgres twin needs the INTEGRATION_POSTGRES_* "
            f"database and cannot reach it: {type(exc).__name__}: {exc}",
            pytrace=False,
        )
    await conn.close()


@pytest.fixture(autouse=True)
async def _twin_never_skips() -> None:
    await require_postgres()


def _skill_terminal(cid: str, *, tested: bool) -> dict[str, Any]:
    """A completed refactor terminal as the delegate-skill node states it."""
    return {
        "correlation_id": cid,
        "tenant_id": _TENANT,
        "status": "completed",
        "task_type": "refactor",
        "model_name": "producer-model",
        "provider": "local",
        "quality_gate_passed": True,
        "quality_score": 1.0,
        "required_quality_bar": 0.85,
        "score_vs_required_bar": "at_or_above_bar",
        "rule_evaluations": [
            {
                "rule": "named_tests_passed",
                "enforcement": "blocking" if tested else "scored",
                "passed": tested,
                "detail": None
                if tested
                else "UNTESTED: passes_existing_tests: the request named no tests",
            }
        ],
    }


@pytest.mark.integration
@pytest.mark.parametrize("tested", [False, True])
async def test_skill_terminal_row_reads_by_whether_a_test_ran(tested: bool) -> None:
    cid = str(uuid4())
    async with _provisioned_runner(_base_dsn()) as (runner, admin_conn, _schema):
        # A passed row with no rules lands first; the gated terminal follows.
        earlier = {**_skill_terminal(cid, tested=tested), "rule_evaluations": []}
        for offset, payload in enumerate(
            (earlier, _skill_terminal(cid, tested=tested), earlier)
        ):
            assert await runner.project_event(
                runner._topic_delegate_skill_completed,
                payload,
                MessageMeta(partition=0, offset=offset, fallback_id=cid),
            )
        row = await admin_conn.fetchrow(_SELECT, cid)
    assert row is not None
    assert row["terminal_ok"] is True
    if tested:
        assert row["quality_gate_passed"] is True
        assert row["content_verdict"] != "undetermined"
    else:
        assert row["quality_gate_passed"] is None
        assert row["actual_score"] is None
        assert row["content_verdict"] == "undetermined"


@pytest.mark.integration
async def test_first_write_of_an_untested_terminal_is_undetermined() -> None:
    cid = str(uuid4())
    async with _provisioned_runner(_base_dsn()) as (runner, admin_conn, _schema):
        assert await runner.project_event(
            runner._topic_delegate_skill_completed,
            _skill_terminal(cid, tested=False),
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
    assert row is not None
    assert row["quality_gate_passed"] is None
    assert row["actual_score"] is None
    assert row["content_verdict"] == "undetermined"


@pytest.mark.integration
async def test_the_reply_that_states_no_pass_flag_is_stored_undetermined() -> None:
    cid = str(uuid4())
    reply = _skill_terminal(cid, tested=False)
    reply.update(quality_gate_passed=None, quality_score=None)
    del reply["required_quality_bar"], reply["score_vs_required_bar"]
    async with _provisioned_runner(_base_dsn()) as (runner, admin_conn, _schema):
        assert await runner.project_event(
            runner._topic_delegate_skill_completed,
            reply,
            MessageMeta(partition=0, offset=0, fallback_id=cid),
        )
        row = await admin_conn.fetchrow(_SELECT, cid)
    assert row is not None
    assert row["terminal_ok"] is True
    assert row["quality_gate_passed"] is None
    assert row["actual_score"] is None
    assert row["content_verdict"] == "undetermined"
