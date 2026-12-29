# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The work ledger query node's rows window is a declared setting of the overlay setter (OMN-26609).

The query node reads its longest window from the settings store's record before any file. With no settable row no
set could create that record, so the maximum stayed the contract's.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerWindowBoundRefusal,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_inmemory import (
    InMemoryWorkLedgerQueryReader,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    CORRELATION,
    NOW,
)

pytestmark = pytest.mark.unit

QUERY_NODE = "node_work_ledger_query_effect"


def req(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": QUERY_NODE,
            "key": "rows_window",
            "value": value,
            "actor": ACTOR,
        }
    )


class _Store:
    """A settings store holding the one record the set published."""

    def __init__(self, record: dict[str, Any]) -> None:
        self._record = record

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return self._record if overlay_id == QUERY_NODE else None


async def test_the_stored_maximum_is_the_one_the_query_node_refuses_over(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [r for r in contract()["settable_settings"] if r["overlay_id"] == QUERY_NODE]
    assert [(r["key"], r["whole_document"]) for r in rows] == [("rows_window", True)]
    handler, bus, _ = build(live={})

    result = await handler.handle(
        req({"default_rows_window_days": 3, "max_rows_window_days": 7})
    )

    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    monkeypatch.setattr(
        declared_source,
        "resolve_declared_overlay_store",
        lambda *_, **__: _Store(record),
    )
    query = HandlerWorkLedgerQuery(
        reader=InMemoryWorkLedgerQueryReader(now=lambda: NOW), now=lambda: NOW
    )
    answer = query.handle(
        ModelWorkLedgerQueryRequest(
            correlation_id=CORRELATION,
            query=EnumWorkLedgerQueryKind.ROWS,
            since=NOW - timedelta(days=8),
        )
    )
    assert isinstance(answer.refusal, ModelWorkLedgerWindowBoundRefusal)
    assert answer.refusal.max_window_days == 7


async def test_a_document_without_its_required_key_writes_nothing() -> None:
    handler, bus, _ = build(live={})

    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req({"max_rows_window_days": 7}))

    assert bus.published == []
