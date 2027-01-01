# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cost panel travels as a bus projection with its own time (OMN-23391): the producer publishes it, the publisher serves
it only from the projection, and a projection that is absent or older than its limit is served as unread."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.floor_projection import (
    ModelFloorProjectionBundle,
    ModelFloorProjectionEntry,
    ModelFloorProjectionEnvelope,
)
from omnimarket.nodes.node_factory_floor_publish_effect.handlers.handler_factory_floor_publish import (
    HandlerFactoryFloorPublish,
)
from omnimarket.nodes.node_floor_cost_throughput_effect.handlers.handler_floor_cost_throughput_effect import (
    HandlerFloorCostThroughputEffect,
)
from omnimarket.nodes.node_floor_cost_throughput_effect.models.model_floor_cost_throughput_effect import (
    ModelFloorCostThroughputRequest,
)

from .test_factory_floor_publish import LocalSsh, _request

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
    home: Path, document: dict[str, Any] | None
) -> tuple[Any, list[ModelFloorProjectionEnvelope]]:
    data = home / DATA
    data.mkdir(parents=True)
    (data / "floor-simple.json").write_text(
        json.dumps({"generated_at": "2026-11-20T14:00:00Z", "numbers": []})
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
