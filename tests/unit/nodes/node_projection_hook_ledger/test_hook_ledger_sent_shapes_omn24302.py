# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The hook ledger writer makes a row from each record shape the hook cloud senders post.

The fixture is one journal record recorded from omniclaude's own capture and journal code
(``hook_claude_capture.build_event_payload`` then ``hook_emit_journal.append``) on a synthetic
hook call. The direct sender posts that record; the via-lab forwarder posts the hook event
the lab emit node enriched, so that shape is derived here with the node's own enrichment.
"""

from __future__ import annotations

import base64
import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope

from omnimarket.nodes.node_event_emit_effect.enrichment import inject_metadata
from omnimarket.nodes.node_hook_cloud_send_effect.handlers.handler_hook_cloud_send import (
    wire_record,
)
from omnimarket.nodes.node_projection_hook_ledger.handlers.handler_hook_ledger_projection import (
    HandlerHookLedgerProjection,
)
from omnimarket.nodes.node_projection_hook_ledger.models.model_hook_ledger_event import (
    HookLedgerProjectionError,
    derive_event_sha,
)
from omnimarket.projection.envelope import unwrap_envelope
from omnimarket.projection.runner import MessageMeta

pytestmark = pytest.mark.unit

CANONICAL = "onex.evt.omniclaude.tool-executed.v1"
WIRE = f"tenant-acme.{CANONICAL}"
FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "hook_ledger"
    / "journal_record_post_tool_use.json"
)


class _Db:
    def __init__(self) -> None:
        self.writes: list[tuple[Any, ...]] = []

    async def execute(
        self, sql: str, *args: Any, tenant: str | None = None
    ) -> list[dict[str, Any]]:
        self.writes.append(args)
        return []


def _journal() -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads(FIXTURE.read_text())
    return loaded


def _via_lab(journal: dict[str, Any]) -> dict[str, Any]:
    return inject_metadata(
        copy.deepcopy(journal["payload"]), journal["correlation_id"], env={}
    )


def _through_the_door(record: dict[str, Any]) -> dict[str, Any]:
    wire = wire_record(
        CANONICAL,
        _journal()["payload"]["event_id"],
        json.dumps(record, sort_keys=True).encode(),
    )
    data = unwrap_envelope(base64.b64decode(wire["value"]))
    assert data is not None
    return data


async def _project(data: dict[str, Any]) -> list[tuple[Any, ...]]:
    runner = HandlerHookLedgerProjection.__new__(HandlerHookLedgerProjection)
    runner._load_contract()
    db = _Db()
    vars(runner)["_db"] = db
    meta = MessageMeta(partition=0, offset=0, fallback_id="", topic=WIRE)
    assert await runner.project_event(WIRE, data, meta) is True
    return db.writes


@pytest.mark.parametrize("shape", ["direct", "via-lab"])
async def test_each_sent_shape_writes_one_row(shape: str) -> None:
    journal = _journal()
    hook_event = journal["payload"]
    record = journal if shape == "direct" else _via_lab(journal)
    expected = hook_event if shape == "direct" else record

    writes = await _project(_through_the_door(record))

    assert len(writes) == 1
    (
        tenant_id,
        event_sha,
        event_type,
        occurred_at,
        payload,
        event_id,
        envelope_id,
        correlation_id,
        run_id,
        source,
        _batch_sha,
    ) = writes[0]
    assert tenant_id == "acme"
    assert event_type == CANONICAL
    assert occurred_at == datetime.fromisoformat(hook_event["emitted_at"])
    assert json.loads(payload) == expected
    assert event_sha == event_id == derive_event_sha(CANONICAL, expected)
    assert envelope_id == hook_event["event_id"]
    assert run_id == hook_event["session_id"]
    assert correlation_id == journal["correlation_id"]
    assert source == "gateway-relay"


def _refused(case: str) -> dict[str, Any]:
    journal = _journal()
    via_lab = _via_lab(journal)
    if case == "via-lab-without-emitted-at":
        del via_lab["emitted_at"]
    elif case == "direct-without-emitted-at":
        del journal["payload"]["emitted_at"]
        return journal
    elif case == "event-id-not-a-uuid":
        via_lab["event_id"] = "not-a-uuid"
    elif case == "journal-of-another-event-type":
        journal["event_type"] = "tool.executed"
        return journal
    elif case == "foreign-tenant-claim":
        via_lab["tenant_id"] = "someone-else"
    return via_lab


@pytest.mark.parametrize(
    "case",
    [
        "via-lab-without-emitted-at",
        "direct-without-emitted-at",
        "event-id-not-a-uuid",
        "journal-of-another-event-type",
        "foreign-tenant-claim",
    ],
)
async def test_an_incomplete_sent_record_is_still_refused(case: str) -> None:
    with pytest.raises(HookLedgerProjectionError):
        await _project(_through_the_door(_refused(case)))


async def test_a_gateway_envelope_without_its_content_tag_is_still_refused() -> None:
    body = {"emitted_at": _journal()["payload"]["emitted_at"], "tool_name": "Bash"}
    wire = ModelEventEnvelope[dict[str, Any]](payload=body).model_dump_json()
    data = unwrap_envelope(wire.encode())
    assert data is not None

    with pytest.raises(HookLedgerProjectionError):
        await _project(data)
