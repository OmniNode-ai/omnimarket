# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23108 AC4: nothing subscribes to an unpublished command topic; an hourly unit starts the reading; the row shows both shares."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from functools import partial
from importlib.resources import files
from typing import Any

import httpx
import pytest
import yaml

from omnimarket.handlers.node_overlay_reader import PR_STATE_READ_NODE
from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_delegation_completion_rate_effect import (
    runtime_delegation_rate,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.overlay import (
    COMPUTE_NODE_NAME,
    NODE_NAME,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.projection.envelope import DATA_SOURCE_EXPERIMENT
from tests.nodes.node_delegation_completion_rate_compute.completion_rate_support import (
    above_bound_hour,
    contract,
    event,
    overlay_data,
)
from tests.nodes.node_delegation_completion_rate_effect.rate_run_support import (
    effect_overlay,
)
from tests.nodes.node_delegation_completion_rate_effect.test_day_unfinished_without_reason import (
    run,
)
from tests.nodes.node_delegation_completion_rate_effect.test_projection_source_omn18925 import (
    exposure,
    row,
)

pytestmark = pytest.mark.unit

UNIT = "delegation-completion-rate-hourly-systemd"


def test_both_shares_are_on_the_row() -> None:
    rows = (
        *above_bound_hour(),
        event(60, ok=False, source=DATA_SOURCE_EXPERIMENT),
        event(120, ok=True, source=DATA_SOURCE_EXPERIMENT),
        event(60, ok=False, source=DATA_SOURCE_EXPERIMENT, shadow=True),
    )
    result = run(rows)
    assert result.unfinished_share == 0.0
    assert " unfinished_share=0.0000 " in result.row
    assert " unfinished_share_with_synthetic=0.0072 " in result.row


def test_no_command_subscription_and_no_owed_caller() -> None:
    declared = contract()
    assert declared["event_bus"]["subscribe_topics"] == []
    assert "input_subscriptions" not in declared
    assert "caller_owed" not in declared


def _unit() -> dict[str, Any]:
    text = (
        files("omnimarket.nodes.node_host_installer_registry_units")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)["units"][UNIT]
    return loaded


def test_the_hourly_unit_runs_the_effect_node() -> None:
    unit = _unit()
    assert unit["schedule"]["start_interval"] == 3600
    assert unit["module"] == "omnimarket.nodes.node_delegation_completion_rate_effect"


def test_the_unit_command_line_reads_and_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bool] = []

    def fake(write: bool) -> int:
        seen.append(write)
        return 0

    monkeypatch.setattr(runtime_delegation_rate, "_run", fake)
    argv = ["--omni-home", "h", "--state-dir", "s"]
    assert runtime_delegation_rate.main(argv) == 0
    assert seen == [True]


def test_the_hourly_run_reads_its_settings_and_address_from_the_lane_store(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A host unit declares no store, so every setting of the run comes from the lane's store (OMN-28167)."""
    store = InMemoryOverlayStore()
    projection = {"tenant": "tenant-1", "timeout_seconds": 5, "max_pages": 2}
    documents = {
        NODE_NAME: {**effect_overlay().model_dump(), "projection": projection},
        COMPUTE_NODE_NAME: overlay_data(),
        PR_STATE_READ_NODE: {"projection_api_url": "http://lane-store.example"},
    }
    for overlay_id, document in documents.items():
        record = {
            "overlay_id": overlay_id,
            "document": document,
            "loaded_at": datetime.now(UTC).isoformat(),
        }
        asyncio.run(store.write_version(record))
    # No declared store, as on a host unit: this also sets aside the suite's stand-in for one.
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_, **__: None
    )
    monkeypatch.setattr(
        declared_source,
        "resolve_lane_overlay_store",
        lambda *_, **__: declared_source.LaneStore(store, "fake lane store"),
    )

    at = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    rows = [row(n, minutes_ago=0, created_at=at, written_at=at) for n in (1, 2, 3)]
    served = exposure(rows)

    def at_the_stored_address(request: httpx.Request) -> httpx.Response:
        if request.url.host != "lane-store.example":
            return httpx.Response(404)
        return served(request)

    monkeypatch.setattr(
        runtime_delegation_rate,
        "ProjectionApiEventSource",
        partial(
            runtime_delegation_rate.ProjectionApiEventSource,
            transport=httpx.MockTransport(at_the_stored_address),
        ),
    )
    ledger = InMemoryLedger()
    monkeypatch.setattr(runtime_delegation_rate, "build_appender", lambda *_: ledger)

    assert runtime_delegation_rate.main(["--omni-home", "h", "--state-dir", "s"]) == 0
    assert " rows=3 " in capsys.readouterr().out
    assert len(ledger.lines) == 1
