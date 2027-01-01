# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scripted pool whose opened bus names its bus lane (OMN-28708).

:class:`OwnBusPool` is the pool of ``waiting_pool`` with three additions: the bus the command opens carries the
read-only field ``lane`` that the test gives it, the start token of each sent command is kept, and ``hosts`` runs on
the same script. A notice says which service sent it with the tool word ``bus-lane:<lane>``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work import cli
from omnimarket.lab_work.bus import load_lab_work_topics
from omnimarket.models.model_lab_place_admission import (
    EnumLabPlaceKept,
    ModelNodeLabPlaceAdmissionRequest,
)
from omnimarket.nodes.node_lab_placement_compute.handlers import (
    HandlerNodeLabPlaceAdmission,
)
from tests.unit.lab_work import waiting_pool
from tests.unit.lab_work.waiting_pool import Clock, Outcome, Pool

OWN = "bus-one"
OTHER = "bus-two"
HOSTS = ("host-a", "host-b", "host-c", "host-d", "host-e")


def notice(
    *lanes: str,
    full: bool = False,
    token: str | None = None,
    lane_words_first: bool = False,
) -> dict[str, Any]:
    """The fields of one notice: one ``bus-lane:`` word per entry of ``lanes``."""
    marks = [f"bus-lane:{lane}" for lane in lanes]
    words = ["git", "uv", *([] if token is None else [f"start-now:{token}"])]
    return {
        "running_units": 1 if full else 0,
        "tools": marks + words if lane_words_first else words + marks,
    }


class LaneBus(waiting_pool._RecordingBus):
    """The recording in-memory bus, naming the lane the test gave it."""

    def __init__(self, lane: str | None) -> None:
        super().__init__()
        self.lane = lane


class OwnBusPool(Pool):
    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lane: str | None = OWN
    ) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.lane = lane
        self.notice_lane = None  # each notice states its own lane words
        #: The start token of each sent command, in order.
        self.tokens: list[str | None] = []
        #: When set, the serving side answers a token that is not this one the way the real gate does.
        self.service_token: str | None = None
        (tmp_path / "lab_run_hosts.yaml").write_text(
            "hosts:\n" + "".join(f"  - name: {n}\n    target: {n}\n" for n in HOSTS),
            encoding="utf-8",
        )

    def _serve(self, bus: Any, clock: Clock) -> Any:
        scripted = super()._serve(bus, clock)

        async def on_command(envelope: dict[str, Any]) -> None:
            token = envelope["payload"].get("start_now")
            self.tokens.append(token)
            if self.service_token is not None and token is not None:
                verdict = (
                    HandlerNodeLabPlaceAdmission()
                    .handle(
                        ModelNodeLabPlaceAdmissionRequest(
                            asks_start_now=True,
                            kept=EnumLabPlaceKept.NONE,
                            token_is_this_process=token == self.service_token,
                            places_taken=0,
                            max_units=1,
                            published=True,
                            published_max_units=1,
                            published_refusal="",
                        )
                    )
                    .verdict
                )
                if verdict.value == "refuse_unknown":
                    self.answer = {
                        "status": "refused",
                        "refusal": "unknown_before_restart",
                    }
            await scripted(envelope)

        return on_command

    def run(
        self,
        *options: str,
        wait: int | None = None,
        words: Sequence[str] = ("uv", "run", "pytest"),
        interrupt_at: float | None = None,
    ) -> Outcome:
        self.tokens = []
        with self.monkeypatch.context() as patched:
            patched.setattr(waiting_pool, "_RecordingBus", lambda: LaneBus(self.lane))
            return super().run(
                *options, wait=wait, words=words, interrupt_at=interrupt_at
            )

    def hosts(self) -> list[dict[str, Any]]:
        """``onex lab-work hosts --json`` over the script."""
        clock = self.clock = Clock()
        bus = LaneBus(self.lane)
        capacity = load_lab_work_topics().capacity
        for at, host, fields, stamped in self._script:
            body = self._advertisement(at, host, fields, stamped)
            clock.at(at, lambda body=body: bus.deliver(capacity, body))

        @asynccontextmanager
        async def open_scripted(**_: object) -> AsyncIterator[EventBusInmemory]:
            await bus.start()
            try:
                yield bus
            finally:
                await bus.close()

        with self.monkeypatch.context() as patched:
            patched.setattr(cli, "open_lab_run_bus", open_scripted)
            self._move_the_clock(patched, clock)
            result = CliRunner().invoke(
                cli.lab_work_group, ["hosts", "--bus", "inmemory", "--json"]
            )
        assert result.exit_code == 0, result.output
        listed = json.loads(result.stdout)
        assert isinstance(listed, list)
        return listed
