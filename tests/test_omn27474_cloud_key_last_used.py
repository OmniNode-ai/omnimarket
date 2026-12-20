# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 r6 G7: a cloud run moves its customer key's "last used" time.

On dev (2026-12-19) every cloud run on a customer's own key published its
terminal to the canonical delegation topics, naming the key only on its
attempts (``escalation_history[].secret_ref``). The credentials writer read
only the delegate-skill topics and only ``secret_ref`` / ``attempts``, so the
Keys page never showed a cloud run's use.

Failure modes, each with a test below:
K1 contract: the canonical completed and failed topics are subscribed and routed.
K2 completed: a canonical completed terminal moves its key once, at its time,
   scoped to its tenant.
K3 failed: a canonical failed terminal does the same.
K4 escalated: every distinct customer key the attempts used moves, never twice.
K5 house key: an attempt ref that is not a minted tenant key moves nothing.
K6 no time: a terminal with no time moves nothing.
K7 no key: a run on a house route (no attempt ref) moves nothing.
K8 both families: the delegate-skill terminal of the same run still moves the
   key, through the same forward-only UPDATE.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import yaml

from omnimarket.events.topics import (
    DELEGATION_COMPLETED_TOPIC_V1,
    DELEGATION_FAILED_TOPIC_V1,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_projection import (
    HandlerTenantCredentialsProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[1]
_NODE_DIR = _REPO_ROOT / "src/omnimarket/nodes/node_projection_tenant_credentials"
SKILL_COMPLETED = "onex.evt.omnimarket.delegate-skill-completed.v1"
TENANT = "4d3f1b14-e68a-4f29-9d6a-1480a59e5515"
REF = f"cred_{TENANT}_openrouter_" + "b" * 32
REF_2 = f"cred_{TENANT}_deepseek_" + "c" * 32
HOUSE_REF = "openrouter_api_key"
T1 = "2026-12-19T01:34:50.624085+00:00"


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> HandlerTenantCredentialsProjectionRunner:
    db = AsyncMock()
    db.execute = AsyncMock(return_value=[])
    r = HandlerTenantCredentialsProjectionRunner()
    r._db = db
    monkeypatch.setattr(r, "publish_snapshot_delta", AsyncMock(return_value=True))
    return r


def _writes(runner):
    return [
        call
        for call in runner._db.execute.await_args_list
        if "tenant_inference_credentials" in str(call.args[0])
    ]


def _meta(topic):
    return MessageMeta(partition=0, offset=7, fallback_id="fb", topic=topic)


def _attempt(ref, model="vendor/model-a"):
    # The attempt row as the dev terminal carries it; only the fields the
    # writer could read are kept.
    return {"model_used": model, "tier_name": "tenant_overlay", "secret_ref": ref}


def _canonical(*refs, **overrides):
    """The payload of a canonical delegation terminal as read on dev."""
    data = {
        "correlation_id": "1a11d808-3637-478e-b95e-7b7aca627be6",
        "credential_source": "customer_key",
        "cost_tier_name": "tenant_overlay",
        "tenant_id": TENANT,
        "escalation_history": [_attempt(ref) for ref in refs],
        "_envelope_timestamp": T1,
    }
    data.update(overrides)
    return data


def test_k1_canonical_terminals_subscribed_and_routed():
    contract = yaml.safe_load((_NODE_DIR / "contract.yaml").read_text())
    subscribe = set(contract["event_bus"]["subscribe_topics"])
    routed = {e["topic"] for e in contract["handler_routing"]["handlers"]}
    for topic in (DELEGATION_COMPLETED_TOPIC_V1, DELEGATION_FAILED_TOPIC_V1):
        assert topic in subscribe, topic
        assert topic in routed, topic


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "topic", [DELEGATION_COMPLETED_TOPIC_V1, DELEGATION_FAILED_TOPIC_V1]
)
async def test_k2_k3_canonical_terminal_moves_its_key_once(runner, topic):
    await runner.project_event(topic, _canonical(REF), _meta(topic))
    writes = _writes(runner)
    assert len(writes) == 1
    sql = str(writes[0].args[0])
    assert sql.strip().startswith("UPDATE tenant_inference_credentials")
    assert "last_used_at IS NULL OR last_used_at <" in sql
    assert writes[0].args[1:4] == (REF, datetime.fromisoformat(T1), TENANT)


@pytest.mark.asyncio
async def test_k4_every_distinct_customer_key_moves_once(runner):
    data = _canonical(REF, REF_2, REF)
    await runner.project_event(
        DELEGATION_COMPLETED_TOPIC_V1, data, _meta(DELEGATION_COMPLETED_TOPIC_V1)
    )
    assert [w.args[1] for w in _writes(runner)] == [REF, REF_2]


@pytest.mark.asyncio
async def test_k5_house_ref_moves_nothing(runner):
    data = _canonical(HOUSE_REF)
    await runner.project_event(
        DELEGATION_COMPLETED_TOPIC_V1, data, _meta(DELEGATION_COMPLETED_TOPIC_V1)
    )
    assert _writes(runner) == []
    # control: the same terminal with a customer key does write
    await runner.project_event(
        DELEGATION_COMPLETED_TOPIC_V1,
        _canonical(REF),
        _meta(DELEGATION_COMPLETED_TOPIC_V1),
    )
    assert len(_writes(runner)) == 1


@pytest.mark.asyncio
async def test_k6_untimed_terminal_moves_nothing(runner):
    data = _canonical(REF)
    del data["_envelope_timestamp"]
    await runner.project_event(
        DELEGATION_COMPLETED_TOPIC_V1, data, _meta(DELEGATION_COMPLETED_TOPIC_V1)
    )
    assert _writes(runner) == []


@pytest.mark.asyncio
async def test_k7_house_route_run_moves_nothing(runner):
    data = _canonical(credential_source="house_key", cost_tier_name="cheap_cloud")
    data["escalation_history"] = [
        {"model_used": "house-model-b", "tier_name": "cheap_cloud"}
    ]
    await runner.project_event(
        DELEGATION_COMPLETED_TOPIC_V1, data, _meta(DELEGATION_COMPLETED_TOPIC_V1)
    )
    assert _writes(runner) == []


@pytest.mark.asyncio
async def test_k8_delegate_skill_terminal_still_moves_the_key(runner):
    data = {
        "correlation_id": "1a11d808-3637-478e-b95e-7b7aca627be6",
        "secret_ref": REF,
        "tenant_id": TENANT,
        "_envelope_timestamp": T1,
    }
    await runner.project_event(SKILL_COMPLETED, data, _meta(SKILL_COMPLETED))
    writes = _writes(runner)
    assert len(writes) == 1
    assert writes[0].args[1] == REF
