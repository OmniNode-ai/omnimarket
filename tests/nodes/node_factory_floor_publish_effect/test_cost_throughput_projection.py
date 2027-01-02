# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cost panel travels as a bus projection with its own time (OMN-23391): the producer publishes it, the publisher serves
it only from the projection, and a projection that is absent or older than its limit is served as unread."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.handlers.runtime_invocation_checks import topic_values
from omnimarket.models.floor_projection import (
    ModelFloorProjectionBundle,
    ModelFloorProjectionEntry,
    ModelFloorProjectionEnvelope,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
    PublishRefusedError,
)
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_factory_floor_publish import (
    ModelFactoryFloorPublishRequest,
)
from omnimarket.nodes.node_floor_cost_throughput_effect.handlers.handler_floor_cost_throughput_effect import (
    HandlerFloorCostThroughputEffect,
)
from omnimarket.nodes.node_floor_cost_throughput_effect.models.model_floor_cost_throughput_effect import (
    ModelFloorCostThroughputRequest,
)

from .test_factory_floor_publish import LocalSsh, _request
from .test_tracker_served_on_refusal import (
    PREVIOUS_STATUS,
    FloorStepRefusing,
    _home,
    _overlay,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.snapshot.projection.cost-throughput.v1"
DATA = ".claude_scratch/factory-floor"
BUNDLE = ".onex_state/floor-projection/projection-reads.json"


def _contract(node: str) -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{node}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


class _Store:
    def __init__(self, document: dict[str, Any] | None) -> None:
        self._document = document

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return None if self._document is None else {"document": self._document}


def _produce(
    home: Path,
    document: dict[str, Any] | None,
    *,
    floor_generated_at: str = "2026-11-20T14:00:00Z",
) -> tuple[Any, list[ModelFloorProjectionEnvelope]]:
    data = home / DATA
    data.mkdir(parents=True)
    (data / "floor-simple.json").write_text(
        json.dumps({"generated_at": floor_generated_at, "numbers": []})
    )
    (data / "delegation-history.json").write_text(
        json.dumps({"generated_at": "2026-11-20T14:30:00Z"})
    )
    published: list[ModelFloorProjectionEnvelope] = []

    async def publish(envelope: ModelFloorProjectionEnvelope) -> bool:
        published.append(envelope)
        return True

    handler = HandlerFloorCostThroughputEffect(
        environ={}, store_of=lambda env: (_Store(document), env), publish=publish
    )
    return handler.handle(ModelFloorCostThroughputRequest(home=str(home))), published


def test_the_producer_publishes_the_panel_with_the_time_of_its_oldest_source(
    tmp_path: Path,
) -> None:
    result, published = _produce(
        tmp_path, {"bus": "inmemory", "projection_id": "cost_throughput"}
    )
    assert result.ok
    assert result.published
    (envelope,) = published
    assert envelope.projection_id == "cost_throughput"
    assert envelope.as_of == datetime(2026, 11, 20, 14, 0, tzinfo=UTC)
    assert envelope.payload["schema_id"] == "omnimarket.floor_cost_throughput.v1"


def test_with_no_stored_bus_record_nothing_is_published(tmp_path: Path) -> None:
    result, published = _produce(tmp_path, None)
    assert result.ok
    assert not result.published
    assert published == []
    assert "no bus record" in result.detail


def test_the_contracts_declare_the_topic_on_both_sides() -> None:
    producer = _contract("node_floor_cost_throughput_effect")
    assert producer["event_bus"]["publish_topics"] == [TOPIC]
    assert producer["runtime"]["topic"] == TOPIC
    reader = _contract("node_floor_projection_read_effect")
    assert TOPIC in reader["snapshot_reads"]
    granted = {
        g["operation"]
        for block in reader["broker_acl_grants"]
        for g in block["grants"]
        if g["name"] == TOPIC
    }
    assert granted == {"READ", "DESCRIBE"}
    publish = _contract("node_factory_floor_publish_effect")["runtime"]
    assert publish["projection_bundle_relpath"] == reader["runtime"]["output_relpath"]
    assert "cost_throughput_data_relpath" not in publish


def _served(tmp_path: Path, age_s: int | None) -> dict[str, Any]:
    """Publish once with a panel file on disk and, unless ``age_s`` is None, a projection that old in the reader's bundle."""
    request = _request(tmp_path)
    home = Path(request.home or "")
    (home / DATA).mkdir(parents=True, exist_ok=True)
    (home / DATA / "cost-throughput.json").write_text(
        json.dumps({"from": "the local file"})
    )
    if age_s is not None:
        now = datetime.now(UTC)
        entry = ModelFloorProjectionEntry(
            projection_id="cost_throughput",
            status="read",
            max_age_s=1800,
            read_at=now,
            as_of=now - timedelta(seconds=age_s),
            producer="test",
            payload={"from": "the projection"},
        )
        (home / BUNDLE).parent.mkdir(parents=True, exist_ok=True)
        (home / BUNDLE).write_text(
            ModelFloorProjectionBundle(
                read_at=now, entries={"cost_throughput": entry}
            ).model_dump_json()
        )
    HandlerFactoryFloorPublish(LocalSsh()).handle(request, environ={})
    return dict(json.loads((tmp_path / "site/cost-throughput.json").read_text()))


def test_a_fresh_projection_is_served_with_its_time_and_limit(tmp_path: Path) -> None:
    served = _served(tmp_path, 60)
    assert served["from"] == "the projection"
    assert served["projection"]["max_age_s"] == 1800
    assert datetime.fromisoformat(served["projection"]["as_of"]).tzinfo


def test_a_projection_older_than_its_limit_is_served_unread_without_figures(
    tmp_path: Path,
) -> None:
    served = _served(tmp_path, 7200)
    assert "over its 1800s bound" in served["unread"]
    assert "from" not in served


def test_with_no_projection_the_local_file_is_not_served(tmp_path: Path) -> None:
    served = _served(tmp_path, None)
    assert served["unread"]
    assert "from" not in served


def test_the_page_says_unread_and_ages_the_projection_itself() -> None:
    page = (
        resources.files("omnimarket.nodes.node_factory_floor_publish_effect")
        .joinpath("page/simple.html")
        .read_text(encoding="utf-8")
    )
    assert "throw new Error(costUnread(panel))" in page
    assert "p.max_age_s * 1000" in page


def test_a_publish_that_raises_is_a_failed_step(tmp_path: Path) -> None:
    data = tmp_path / DATA
    data.mkdir(parents=True)
    (data / "floor-simple.json").write_text(
        json.dumps({"generated_at": "2026-11-20T14:00:00Z", "numbers": []})
    )
    (data / "delegation-history.json").write_text(
        json.dumps({"generated_at": "2026-11-20T14:30:00Z"})
    )

    async def publish(envelope: ModelFloorProjectionEnvelope) -> bool:
        raise RuntimeError("bus down")

    handler = HandlerFloorCostThroughputEffect(
        environ={},
        store_of=lambda env: (
            _Store({"bus": "inmemory", "projection_id": "cost_throughput"}),
            env,
        ),
        publish=publish,
    )
    result = handler.handle(ModelFloorCostThroughputRequest(home=str(tmp_path)))
    assert result.ok is False
    assert result.published is False
    assert "not published: RuntimeError" in result.detail


def test_a_source_whose_read_time_cannot_be_aged_publishes_nothing(
    tmp_path: Path,
) -> None:
    result, published = _produce(
        tmp_path,
        {"bus": "inmemory", "projection_id": "cost_throughput"},
        floor_generated_at="2026-11-20T14:00:00",
    )
    assert published == []
    assert result.ok is False
    assert result.published is False
    assert "cannot be aged" in result.detail


def _cost_unread(panels: list[dict[str, Any]]) -> list[str]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    page = (
        resources.files("omnimarket.nodes.node_factory_floor_publish_effect")
        .joinpath("page/simple.html")
        .read_text(encoding="utf-8")
    )
    start = page.index("function costUnread(panel){")
    end = page.index("function validCostPanel")
    script = page[start:end]
    for panel in panels:
        script += f"console.log(JSON.stringify(costUnread({json.dumps(panel)})));\n"
    done = subprocess.run(
        [node, "-e", script], capture_output=True, check=False, timeout=60
    )
    assert done.returncode == 0, done.stderr.decode()
    return [json.loads(line) for line in done.stdout.decode().strip().splitlines()]


def test_cost_unread_reports_stale_and_fresh_panels() -> None:
    now = datetime.now(UTC)
    stale = {
        "projection": {
            "as_of": (now - timedelta(seconds=7200)).isoformat(),
            "max_age_s": 1800,
        }
    }
    fresh = {"projection": {"as_of": now.isoformat(), "max_age_s": 1800}}
    assert _cost_unread([stale, fresh]) == ["cost panel is stale", ""]


def test_cost_unread_reports_missing_projection_and_unread_reason() -> None:
    assert _cost_unread([{}, {"unread": "x"}]) == [
        "cost panel has no projection",
        "x",
    ]


def test_topic_values_keeps_only_named_topics() -> None:
    assert topic_values([{"name": "onex.a"}, "onex.b", {"other": 1}, 3]) == [
        "onex.a",
        "onex.b",
    ]


def test_a_refused_publish_cycle_still_copies_the_cost_panel(tmp_path: Path) -> None:
    home = _home(tmp_path, previous=PREVIOUS_STATUS)
    now = datetime.now(UTC)
    entry = ModelFloorProjectionEntry(
        projection_id="cost_throughput",
        status="read",
        max_age_s=1800,
        read_at=now,
        as_of=now - timedelta(seconds=60),
        producer="test",
        payload={"from": "the projection"},
    )
    (home / BUNDLE).parent.mkdir(parents=True, exist_ok=True)
    (home / BUNDLE).write_text(
        ModelFloorProjectionBundle(
            read_at=now, entries={"cost_throughput": entry}
        ).model_dump_json()
    )
    request = ModelFactoryFloorPublishRequest(
        home=str(home), overlay=_overlay(tmp_path)
    )
    with pytest.raises(PublishRefusedError):
        HandlerFactoryFloorPublish(FloorStepRefusing(refuse=True)).handle(
            request, environ={}
        )
    served = dict(json.loads((tmp_path / "site/cost-throughput.json").read_text()))
    assert served["from"] == "the projection"


def test_the_producer_contract_grants_write_and_describe_on_the_topic() -> None:
    producer = _contract("node_floor_cost_throughput_effect")
    granted = {
        g["operation"]
        for block in producer["broker_acl_grants"]
        for g in block["grants"]
        if g["name"] == TOPIC
    }
    assert granted == {"WRITE", "DESCRIBE"}


def test_the_overlay_setting_is_whole_document_for_the_producer() -> None:
    entries = [
        entry
        for entry in _contract("node_overlay_setting_set_effect")["settable_settings"]
        if entry["overlay_id"] == "node_floor_cost_throughput_effect"
    ]
    assert len(entries) == 1
    assert entries[0]["document_model"] == (
        "omnimarket.models.floor_projection:ModelFloorProjectionPublishOverlay"
    )
    assert entries[0]["whole_document"] is True


def test_the_inventory_names_the_cost_panel_and_bundle_inputs() -> None:
    text = (
        resources.files("omnimarket.nodes.node_factory_floor_publish_effect")
        .joinpath("inventory/floor_inputs.yaml")
        .read_text(encoding="utf-8")
    )
    rows = dict(yaml.safe_load(text))["inputs"]
    by_where = {row["where"]: row for row in rows}
    assert by_where[f"{DATA}/cost-throughput.json"]["read_by"] == [
        "node_floor_cost_throughput_effect"
    ]
    bundle_row = by_where[BUNDLE]
    assert "node_factory_floor_publish_effect" in bundle_row["read_by"]
    assert "publish" in bundle_row["steps"]
