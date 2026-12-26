# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_pr_landing_reread_effect: a tick in, one reread command per due row out (OMN-28437)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_pr_landing_reread_effect.handlers.handler_pr_landing_reread import (
    HandlerPrLandingReread,
)
from omnimarket.nodes.node_pr_landing_reread_effect.handlers.pr_landing_reading_rows import (
    read_reading_rows,
)

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).parents[1]
    / "src/omnimarket/nodes/node_pr_landing_reread_effect/contract.yaml"
)
_RECONCILE_TOPIC = "onex.cmd.omnimarket.pr-landing-reconcile-requested.v1"
_WINDOW = datetime(2026, 12, 26, 8, 0, tzinfo=UTC)


async def test_a_tick_that_opens_an_interval_asks_for_each_due_row() -> None:
    async def rows() -> list[dict[str, object]]:
        payload = {
            "repository": "OmniNode-ai/omnimarket",
            "pr_number": 7,
            "landing_key": "OmniNode-ai/omnimarket#7",
            "landing": {"state": "PARKED"},
        }
        return [{"in_flight": False, "payload_json": json.dumps(payload)}]

    now = _WINDOW + timedelta(milliseconds=200)
    node = HandlerPrLandingReread(
        rows=rows,
        reading_interval=lambda: timedelta(minutes=2),
        clock=lambda: now,
    )
    output = await node.handle_async(
        ModelRuntimeTick(
            now=now,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=now,
            correlation_id=uuid4(),
            scheduler_id="test",
            tick_interval_ms=1000,
        )
    )
    (command,) = output.events
    assert command.landing_key == "OmniNode-ai/omnimarket#7"
    assert command.requested_at == _WINDOW
    assert command.tick_id.startswith("OmniNode-ai/omnimarket#7@")
    published = yaml.safe_load(_NODE.read_text())["event_bus"]["publish_topics"]
    assert published == [_RECONCILE_TOPIC]


async def test_the_row_reader_refuses_an_unresolved_database_secret_ref(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ref = yaml.safe_load(_NODE.read_text())["row_source"]["database_url_secret_ref"]
    assert ref.startswith("env:")
    monkeypatch.delenv(ref.removeprefix("env:"), raising=False)
    with pytest.raises(RuntimeError, match=ref):
        await read_reading_rows()
