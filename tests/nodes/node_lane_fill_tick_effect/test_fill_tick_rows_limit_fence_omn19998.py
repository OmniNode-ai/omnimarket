# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fill pass writes its refusal rows together after the placements, takes its parallel limit from the settings store
and never sends a line beside a running lane of the same ticket (OMN-19998).

2026-12-24: 11 refusal rows written one at a time took 254 s and that pass placed nothing; 20 placements at once held the
pod at its memory limit six times; two lines of one ticket both held claims.
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any

import pytest
from omnibase_core.types import JsonType

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.lane_settlement import ModelLaneSettlement, ModelOpenClaim
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.store import (
    InMemoryFloorStateStore,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.runtime_lane_queue_fill import (
    SETTINGS_KEY,
    ModelLaneRows,
    load_queue_config,
)
from omnimarket.nodes.node_lane_fill_tick_effect.protocols.protocol_lane_fill_tick import (
    Placer,
)
from omnimarket.nodes.node_lane_fill_tick_effect.runtime_fill_tick import (
    LAST_RUN_FILE,
    main,
)
from tests.helpers.operating_limits import FILL_POD_LIMITS, QUEUE_ROOM_LIMITS

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 20, 23, 30, tzinfo=UTC)
FIT = "\\nticket-criteria: OMN-{n}\\n> AC1: c -- falsifier: f\\nproves: AC1"


def _line(lane: str, ticket: int) -> str:
    return f"{lane}\tOMN-{ticket}\tomnimarket\tlab\t-\tfix {lane}{FIT.format(n=ticket)}\tsonnet\n"


def _limits(
    document: Mapping[str, JsonType] | None,
    *,
    room: Mapping[str, object] | None = QUEUE_ROOM_LIMITS,
) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    for overlay, record in (
        ("lane_queue_room_limits", room),
        ("lane_queue_limits", document),
        ("fill_pod_limits", FILL_POD_LIMITS),
    ):
        if record is None:
            continue
        asyncio.run(
            store.write_version(
                {
                    "overlay_id": overlay,
                    "loaded_at": T0.isoformat(),
                    "document": dict(record),
                }
            )
        )
    return store


class _Pass:
    def __init__(self, tmp_path: Path, queue_text: str) -> None:
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.plans = tmp_path / "plans"
        self.plans.mkdir()
        self.store = InMemoryFloorStateStore()
        self.queue = HandlerFloorFillWorkQueue(
            store=self.store, now=lambda: T0, lease_ttl_seconds=600
        )
        self.queue.enqueue_documents(lane_queue.read_lines(queue_text))
        self.queue.put_document(
            SETTINGS_KEY,
            lane_queue.ModelLaneQueueSettings(
                max_running_lanes=40,
                runner="/opt/runner.py",
                place_flags=("--flag",),
                secret_folder="/folder",
                secret_names=(),
            ).model_dump_json(),
        )
        self.appends = tmp_path / "appends.jsonl"
        command = tmp_path / "append.py"
        command.write_text(
            "import json, sys\n"
            f"open({str(self.appends)!r}, 'a').write(json.dumps(sys.stdin.read()) + '\\n')\n"
            'print(\'{"status": "accepted", "message": "ok"}\')\n',
            encoding="utf-8",
        )
        self.environ = {
            "ONEX_LEDGER_BUS_APPEND_COMMAND": f"{sys.executable} {command}",
            "ONEX_HOST_NAME": "a-host",
        }
        self.sent: list[str] = []
        self.appends_seen_at_send: list[int] = []
        self.refuse: set[str] = set()
        self.running: tuple[ModelOpenClaim, ...] = ()
        self._lock = Lock()
        self._in_flight = 0
        self.peak = 0

    def appended(self) -> list[str]:
        if not self.appends.exists():
            return []
        return [json.loads(line) for line in self.appends.read_text().splitlines()]

    def _read_lanes(self, since: datetime, until: datetime, /) -> ModelLaneRows:
        names = frozenset(claim.lane for claim in self.running)
        return ModelLaneRows(claimed=names, running=names, open_claims=self.running)

    def _settle_lanes(self, lanes: ModelLaneRows, /) -> ModelLaneSettlement:
        return ModelLaneSettlement(live=len(lanes.running), running=lanes.running)

    def _make_placer(self, settings: lane_queue.ModelLaneQueueSettings, /) -> Placer:
        def place(line: lane_queue.ModelLaneQueueLine) -> tuple[int, str]:
            with self._lock:
                self._in_flight += 1
                self.peak = max(self.peak, self._in_flight)
                self.sent.append(line.lane)
                self.appends_seen_at_send.append(len(self.appended()))
            try:
                if line.lane in self.refuse:
                    return 2, f"REFUSED SITE-UNDECLARED the line for {line.lane}"
                return 0, f"PLACED lane={line.lane}"
            finally:
                with self._lock:
                    self._in_flight -= 1

        return place

    def run(self, limits: InMemoryOverlayStore) -> int:
        return main(
            [
                "--state-dir",
                str(self.state),
                "--plans-today-dir",
                str(self.plans),
                "--min-lanes",
                "30",
                "--max-lanes",
                "40",
            ],
            store=self.store,
            environ=self.environ,
            read_lanes=self._read_lanes,
            settle_lanes=self._settle_lanes,
            make_placer=self._make_placer,
            now=lambda: T0,
            limits_store=limits,
        )

    def kept(self) -> dict[str, Any]:
        return dict(json.loads((self.state / LAST_RUN_FILE).read_text())["result"])


def test_refusal_rows_are_one_append_after_the_placements(tmp_path: Path) -> None:
    lab = _Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in (1, 2, 3, 4)))
    lab.refuse = {"q-1", "q-2", "q-3"}
    assert lab.run(_limits({"max_parallel": 1})) == 0
    assert lab.sent == ["q-1", "q-2", "q-3", "q-4"]
    assert lab.appends_seen_at_send == [0, 0, 0, 0]
    (batch,) = lab.appended()
    rows = batch.splitlines()
    assert [row.split(" | ")[2] for row in rows] == ["lane=q-1", "lane=q-2", "lane=q-3"]
    assert all(" | state=queue-refused | " in row for row in rows)
    assert len({row.rsplit(" | ", 1)[1] for row in rows}) == 1


@pytest.mark.parametrize(("limit", "placed"), [(1, 2), (3, 6), (4, 8)])
def test_the_parallel_limit_is_the_settings_stores(
    tmp_path: Path, limit: int, placed: int
) -> None:
    """The stored limit sizes the pass's waves (two in this budget) and bounds the placements in flight. A pass may pass
    its room by the lines already in flight, so the count sent is bounded, not exact."""
    lab = _Pass(tmp_path, "".join(_line(f"q-{n}", n) for n in range(1, 9)))
    assert lab.run(_limits({"max_parallel": limit})) == 0
    assert placed <= len(lab.sent) <= min(8, placed + limit - 1)
    assert lab.peak <= limit


@pytest.mark.parametrize(
    ("document", "named"),
    [
        (None, "NodeOverlayNotFoundError"),
        ({"max_parallel": 0}, "NodeOverlayError"),
        ({}, "NodeOverlayError"),
    ],
)
def test_an_unread_limit_is_a_named_refusal_and_leases_nothing(
    tmp_path: Path, document: Mapping[str, JsonType] | None, named: str
) -> None:
    lab = _Pass(tmp_path, _line("q-1", 1))
    assert lab.run(_limits(document)) == 69
    detail = lab.kept()["refusal"]["detail"]
    assert detail.startswith(f"{named}:")
    assert "lane_queue_limits" in detail
    assert lab.sent == []
    assert lab.queue.row("q-1") is None


def test_an_unanswered_store_is_a_named_refusal(tmp_path: Path) -> None:
    class _Down(InMemoryOverlayStore):
        async def read_current(self, overlay_id: str) -> Any:
            raise ConnectionRefusedError

    lab = _Pass(tmp_path, _line("q-1", 1))
    assert lab.run(_Down()) == 69
    # The pod's runner budget is the first read, so its refusal carries the reason: the store did not answer.
    detail = lab.kept()["refusal"]["detail"]
    assert detail.startswith("LimitsUnreadError: LIMITS_UNREAD: record=fill_pod_limits")
    assert "the settings store did not answer" in detail
    assert "NodeOverlayStoreUnansweredError" in detail
    assert lab.sent == []
    assert lab.queue.row("q-1") is None


def test_the_contract_holds_no_value_for_the_parallel_limit(tmp_path: Path) -> None:
    config = load_queue_config(str(tmp_path))
    assert "max_parallel" not in config["bounds"]
    assert config["limits_overlay"] == "lane_queue_limits"


def test_no_line_is_sent_beside_a_running_lane_of_its_ticket(tmp_path: Path) -> None:
    lab = _Pass(tmp_path, _line("q-second", 1) + _line("q-other", 2))
    lab.running = (
        ModelOpenClaim(
            lane="q-first",
            at=T0 - timedelta(minutes=30),
            host="h",
            run="r",
            ticket="OMN-1",
        ),
    )
    assert lab.run(_limits({"max_parallel": 4})) == 0
    assert lab.sent == ["q-other"]
    held = lab.queue.row("q-second") or {}
    assert (held["state"], held["attempts"]) == ("released", 0)
    assert held["reason"] == (
        "not taken: another lane or line holds its ticket: held by q-first"
    )
