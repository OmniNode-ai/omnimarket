# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The disk full stall alarm (OMN-28174, AC7): the readback judges it and the lab alarm delivery posts it once."""

from __future__ import annotations

import json
import urllib.parse
from collections.abc import Mapping
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.handler_observability_install import (
    HandlerObservabilityInstall,
)
from omnimarket.nodes.node_host_observability_install_effect.handlers.io_stall import (
    OVERLAY_ID,
    load_stall_settings,
    no_delivery,
    parse_range_matrix,
)
from omnimarket.nodes.node_host_observability_install_effect.models.model_observability import (
    ModelObservabilityInstallRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.inmemory_adapters import (
    InMemoryAlarmChannel,
    InMemoryAlarmLedger,
    InMemoryDeliveryState,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver import (
    HandlerLabAlarmDeliver,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.overlay import (
    ModelDeliveryOverlay,
)
from tests.nodes.node_host_observability_install_effect.test_observability_install import (
    _document,
    _table,
    _write_overlay,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
SAMPLE = REPO / "tests/fixtures/host_io_stall/range_matrix_sample.json"
DELIVERY_EXAMPLE = (
    REPO / "src/omnimarket/nodes/node_lab_alarm_deliver_effect/overlay.example.yaml"
)
NOW = datetime(2026, 12, 25, 1, 0, 0, tzinfo=UTC)
STEP = 15


class _Store:
    def __init__(self, document: Mapping[str, object] | None) -> None:
        self.document = document

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        assert overlay_id == OVERLAY_ID
        return None if self.document is None else {"document": dict(self.document)}


class _DownStore:
    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        raise ConnectionError("no answer")


def _matrix(
    stall: Mapping[str, list[float]], *, end: float = NOW.timestamp() - 5
) -> str:
    """A range answer whose counter grows by ``fraction`` of each scrape interval."""
    result = []
    for host, fractions in stall.items():
        total, values = 1000.0, []
        start = end - STEP * len(fractions)
        values.append([start, str(total)])
        for index, fraction in enumerate(fractions, start=1):
            total += fraction * STEP
            values.append([start + STEP * index, str(total)])
        result.append({"metric": {"host": host}, "values": values})
    return json.dumps(
        {"status": "success", "data": {"resultType": "matrix", "result": result}}
    )


class _Lab:
    """The handler over a fake metrics server, and the real delivery over recorders."""

    def __init__(self, tmp_path: Path, store: Any) -> None:
        self.channel = InMemoryAlarmChannel()
        overlay = ModelDeliveryOverlay.model_validate(
            yaml.safe_load(DELIVERY_EXAMPLE.read_text(encoding="utf-8"))
            | {"placement_outage": None, "owner_routes": {}, "post_policy": None}
        )
        self.delivery = HandlerLabAlarmDeliver(
            overlay=overlay,
            channel=self.channel,
            ledger=InMemoryAlarmLedger(),
            state=InMemoryDeliveryState(),
            clock=lambda: NOW,
        )
        self.stall: dict[str, list[float]] = {}
        self.queries: list[str] = []
        self.overlay_file = _write_overlay(tmp_path, _document(tmp_path))
        self.handler = HandlerObservabilityInstall(
            hosts=lambda _file: _table(["host-a", "host-b"]),
            get=self._get,
            environ={},
            clock=lambda: NOW,
            publisher=self,
            stall_settings=partial(load_stall_settings, store=store),
            deliver=self.delivery.handle,
        )

    def publish(self, topic: str, key: str, payload: bytes) -> None:
        pass

    def _get(self, url: str) -> str:
        query = urllib.parse.unquote_plus(url)
        if "node_pressure_io_stalled" in query:
            self.queries.append(query)
            return _matrix(self.stall)
        return json.dumps({"status": "success", "data": {"result": []}})

    def tick(self) -> Any:
        return self.handler.handle(
            ModelObservabilityInstallRequest(
                host_name="host-a",
                mode="readback",
                overlay_file=self.overlay_file,
                publish=True,
            )
        )

    @property
    def posts(self) -> list[str]:
        return [text for _category, text in self.channel.posts]


SETTINGS = {"limit_percent": 30, "hold_seconds": 120}
HIGH, LOW = [0.6] * 20, [0.01] * 20


def test_io_stall_alarm_parser_reads_a_recorded_answer_of_the_metrics_server() -> None:
    series = parse_range_matrix(SAMPLE.read_text(encoding="utf-8"))
    assert sorted(series) == ["host-a", "host-b", "host-c"]
    assert series["host-a"][0] == (1798162776.002, 1240.875609)
    assert len(series["host-c"]) == 6


def test_io_stall_alarm_is_posted_once_per_episode_with_one_recovery(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    lab.stall = {"host-a": LOW, "host-b": HIGH}
    for _ in range(3):
        lab.tick()
    assert len(lab.posts) == 1
    assert "host-b" in lab.posts[0]
    assert "60%" in lab.posts[0]
    assert "[120s]" not in lab.queries[0]  # the window covers the hold and more
    lab.stall = {"host-a": LOW, "host-b": LOW}
    for _ in range(3):
        lab.tick()
    assert len(lab.posts) == 2
    assert lab.posts[1].startswith("Recovered:")
    assert "host-b" in lab.posts[1]


def test_io_stall_alarm_needs_the_whole_hold_time_above_the_limit(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    lab.stall = {"host-a": [0.0] * 14 + [0.6] * 6, "host-b": [0.6] * 4}
    lab.tick()
    assert lab.posts == []  # 90 s above, and a host whose samples cover 60 s only


def test_io_stall_alarm_does_not_recover_on_a_short_dip_or_an_unread_host(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    lab.stall = {"host-b": HIGH}
    lab.tick()
    lab.stall = {"host-b": [0.6] * 19 + [0.0]}
    lab.tick()
    lab.stall = {}
    result = lab.tick()
    assert not any(post.startswith("Recovered:") for post in lab.posts)
    assert "IO STALL host-b unread" in result.stdout


def test_io_stall_alarm_host_with_no_stall_series_raises_its_own_alarm(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    lab.stall = {"host-a": LOW}
    for _ in range(3):
        lab.tick()
    assert len(lab.posts) == 1
    assert "host-b" in lab.posts[0]
    assert "no stall reading" in lab.posts[0]
    lab.stall = {"host-a": LOW, "host-b": LOW}
    lab.tick()
    assert len(lab.posts) == 2
    assert lab.posts[1].startswith("Recovered:")


@pytest.mark.parametrize(("age", "posted"), [(90, 0), (150, 1)])
def test_io_stall_alarm_unread_waits_for_the_hold_time(
    tmp_path: Path, age: int, posted: int
) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    fresh = json.loads(_matrix({"host-a": LOW}))
    old = json.loads(_matrix({"host-b": LOW}, end=NOW.timestamp() - age))
    fresh["data"]["result"] += old["data"]["result"]
    lab.handler.get = lambda url: (
        json.dumps(fresh)
        if "node_pressure_io_stalled" in urllib.parse.unquote_plus(url)
        else lab._get(url)
    )
    lab.tick()
    assert len(lab.posts) == posted


@pytest.mark.parametrize(
    "store",
    [_Store(None), _Store({"limit_percent": 30}), _Store({}), _DownStore()],
    ids=["no-record", "no-hold", "empty", "store-down"],
)
def test_io_stall_alarm_missing_setting_raises_its_own_alarm(
    tmp_path: Path, store: Any
) -> None:
    lab = _Lab(tmp_path, store)
    lab.stall = {"host-a": LOW, "host-b": HIGH}
    for _ in range(3):
        result = lab.tick()
    assert len(lab.posts) == 1
    assert "setting" in lab.posts[0]
    assert "IO STALL not judged" in result.stdout
    lab.handler.stall_settings = partial(
        load_stall_settings,
        store=_Store({"limit_percent": 99, "hold_seconds": 120}),
    )
    lab.tick()
    assert len(lab.posts) == 2
    assert lab.posts[1].startswith("Recovered:")


def test_io_stall_alarm_delivery_that_cannot_be_made_fails_the_run(
    tmp_path: Path,
) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    lab.stall = {"host-b": HIGH}

    def refuse(_request: ModelLabAlarmDeliveryRequest) -> ModelLabAlarmDeliveryResult:
        raise OSError("no delivery overlay")

    lab.handler.deliver = refuse
    result = lab.tick()
    assert result.exit_code == 3
    assert "IO STALL delivery failed" in result.stderr


def test_io_stall_alarm_settings_can_be_set_and_hold_no_number() -> None:
    contract = yaml.safe_load(
        (
            REPO / "src/omnimarket/nodes/node_overlay_setting_set_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    rows = [r for r in contract["settable_settings"] if r["overlay_id"] == OVERLAY_ID]
    assert [r["key"] for r in rows] == ["limit_percent", "hold_seconds"]
    assert all(r["first_document"] == {} for r in rows)


def test_io_stall_alarm_without_a_wired_delivery_fails_the_run(tmp_path: Path) -> None:
    lab = _Lab(tmp_path, _Store(SETTINGS))
    lab.handler.deliver = no_delivery
    result = lab.tick()
    assert result.exit_code == 3
