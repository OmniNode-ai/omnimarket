# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A scripted pool for ``onex lab-work run``, on a clock the test moves (OMN-28708).

The command runs through its real click entry with the real placement. What is
stood in: the bus is the in-memory infra bus, the hosts are a script of capacity
advertisements, the serving side is a scripted reply, and the settings store is a
document. No test here waits in real time: the event loop jumps to the next timer
or the next scripted advertisement, and ``time.monotonic``, ``time.time`` and the
``datetime.now`` of the loaded omnimarket modules read the same clock. An
advertisement is delivered to the caller before a timer due at the same instant
fires, so "a place offered exactly at the deadline" is one fixed order.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import json
import signal
import sys
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.lab_work import cli
from omnimarket.lab_work.bus import load_lab_work_topics
from omnimarket.models.model_lab_pool_place import ModelLabPoolPlaceRequest
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_pool_place import (
    HandlerLabPoolPlace,
)
from omnimarket.nodes.node_lab_work_unit_effect import (
    HandlerLabWorkUnitEffect,
    ModelLabWorkUnitRequest,
)

SETTING = "lab_unit_longest_wait_seconds"
SHA = "4c3985a451847571e2cebd06a6edf1940069946e"
GIB = 1024**3
START = 1000.0
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)
#: The default window: two cadences and two seconds.
FIRST_PLACEMENT = 22.0
#: A run past this many seconds of the test's clock never ends.
NEVER = 6000.0

#: The bus lane of the caller, and the word a service of that lane puts in its notices.
LANE = "bus-one"
FULL: dict[str, Any] = {"running_units": 1}
FREE: dict[str, Any] = {"running_units": 0}


class _VirtualDatetimeMeta(type):
    def __instancecheck__(cls, instance: object) -> bool:
        return isinstance(instance, datetime)


@dataclass
class Clock:
    """Seconds since the command started, and the scripted events still to come."""

    now: float = START
    _events: list[tuple[float, int, Callable[[], None]]] = field(default_factory=list)
    _order: itertools.count[int] = field(default_factory=itertools.count)

    @property
    def elapsed(self) -> float:
        return self.now - START

    def at(self, offset: float, action: Callable[[], None]) -> None:
        heapq.heappush(self._events, (START + offset, next(self._order), action))

    def next_event(self) -> float | None:
        return self._events[0][0] if self._events else None

    def fire_due(self) -> None:
        while self._events and self._events[0][0] <= self.now:
            heapq.heappop(self._events)[2]()

    def wall(self) -> datetime:
        return EPOCH + timedelta(seconds=self.elapsed)


class _VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self, clock: Clock) -> None:
        super().__init__()
        self._clock = clock
        real_select = self._selector.select  # type-free access to the loop's selector
        turns = itertools.count()

        def select(timeout: float | None = None) -> list[Any]:
            if next(turns) > 100_000:
                raise AssertionError("the command spins without letting time pass")
            events = real_select(0)
            if events or timeout == 0:
                return events
            due = [
                when
                for when in (
                    clock.next_event(),
                    self._scheduled[0].when() if self._scheduled else None,
                )
                if when is not None
            ]
            if not due:
                raise AssertionError("nothing can wake the command: it waits for ever")
            clock.now = max(clock.now, min(due))
            if clock.elapsed > NEVER:
                raise AssertionError("the command never ends")
            clock.fire_due()
            return real_select(0)

        self._selector.select = select

    def time(self) -> float:
        return self._clock.now


class _Message:
    def __init__(self, value: bytes) -> None:
        self.value = value


class _RecordingBus(EventBusInmemory):
    """The in-memory infra bus, noting each group-less read and each command sent."""

    def __init__(self) -> None:
        super().__init__(environment="local", group="lab-work-waiting-test")
        #: The bus lane the opened bus names; a caller waits only on notices of this lane.
        self.lane: str | None = LANE
        self.readers: dict[str, list[Callable[[Any], Awaitable[None]]]] = {}
        self.opened = 0
        self.closed = 0
        self.on_command: Callable[[dict[str, Any]], Awaitable[None]] | None = None

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Awaitable[None]]
    ) -> Any:
        unsubscribe = await super().subscribe_ungrouped(topic, on_message)
        self.readers.setdefault(topic, []).append(on_message)
        self.opened += 1

        async def close() -> None:
            self.readers[topic].remove(on_message)
            self.closed += 1
            await unsubscribe()

        return close

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> Any:
        receipt = await super().publish(topic, key, value, headers)
        if topic == load_lab_work_topics().command and self.on_command is not None:
            await self.on_command(json.loads(value))
        return receipt

    def deliver(self, topic: str, body: dict[str, Any]) -> None:
        """Hand ``body`` to every current reader of ``topic``, before any timer due now."""
        message = _Message(json.dumps(body).encode("utf-8"))
        loop = asyncio.get_running_loop()
        for reader in list(self.readers.get(topic, [])):
            asyncio.eager_task_factory(loop, reader(message))


class _SettingsStore:
    """The settings store: one document whatever the record's id, or none, or a failure."""

    def __init__(self) -> None:
        self.document: object = {SETTING: 600}
        self.reads: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.reads.append(overlay_id)
        if isinstance(self.document, Exception):
            raise self.document
        return None if self.document is None else {"document": self.document}


@dataclass
class Sent:
    at: float
    host: str
    argv: list[str]
    unit: str


@dataclass
class Outcome:
    result: Result
    ended_at: float

    @property
    def code(self) -> int:
        return self.result.exit_code


class Pool:
    """The scripted hosts, the settings store and what the command did."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.monkeypatch = monkeypatch
        self.clock = Clock()
        self.settings = _SettingsStore()
        self.sent: list[Sent] = []
        self.judged: list[dict[str, datetime]] = []
        #: The lane whose word each scripted notice carries; None adds no word.
        self.notice_lane: str | None = LANE
        self.down: tuple[str, ...] = ()
        #: What the serving host answers a command with: fields of the receipt, or
        #: "failure", "silent", "unreadable".
        self.answer: dict[str, Any] | str = {"status": "completed", "exit_code": 3}
        self.answer_after = 0.0
        #: Seconds the n-th asking of placement takes (1 is the first), on the test's clock.
        self.ask_takes: dict[int, float] = {}
        #: Other scripted events: (seconds, action).
        self.actions: list[tuple[float, Callable[[], None]]] = []
        #: The bus of the last run.
        self.bus: _RecordingBus | None = None
        table = tmp_path / "lab_run_hosts.yaml"
        table.write_text(
            "hosts:\n"
            + "".join(
                f"  - name: {name}\n    target: {name}\n"
                for name in ("worker-a", "worker-b", "worker-c")
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("ONEX_LAB_RUN_HOSTS", str(table))
        for name in ("ONEX_LAB_AVOID_HOSTS", "ONEX_LAB_WORK_WEIGHT"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(
            declared_source,
            "resolve_declared_overlay_store",
            lambda *_a, **_k: self.settings,
        )
        monkeypatch.setattr(
            HandlerLabPoolPlace, "_down_node_hosts", lambda _self: self.down
        )
        self._spy_placement()
        self._script: list[tuple[float, str, dict[str, Any], float | None]] = []

    def _spy_placement(self) -> None:
        real = HandlerLabPoolPlace.handle
        depth = threading.local()

        def handle(
            handler: HandlerLabPoolPlace, request: ModelLabPoolPlaceRequest
        ) -> Any:
            level = getattr(depth, "level", 0)
            if level == 0:
                newest: dict[str, datetime] = {}
                for ad in request.advertisements:
                    held = newest.get(ad.host_name)
                    if held is None or ad.advertised_at > held:
                        newest[ad.host_name] = ad.advertised_at
                self.judged.append(newest)
                if len(self.judged) > 1000:
                    raise AssertionError("placement is asked without end")
            depth.level = level + 1
            try:
                return real(handler, request)
            finally:
                depth.level = level
                if level == 0:
                    self.clock.now += self.ask_takes.get(len(self.judged), 0.0)

        self.monkeypatch.setattr(HandlerLabPoolPlace, "handle", handle)

    # -- the script ---------------------------------------------------------
    def says(
        self,
        at: float,
        host: str,
        stamped: float | None = None,
        **fields: Any,
    ) -> None:
        """``host`` advertises at ``at``; ``stamped`` is its ``advertised_at``."""
        self._script.append((at, host, fields, stamped))

    def every(
        self,
        host: str,
        fields: dict[str, Any],
        start: float = 1.0,
        stop: float = 400.0,
        step: float = 10.0,
    ) -> None:
        at = start
        while at <= stop:
            self.says(at, host, **fields)
            at += step

    def opening(self, host: str, fields: dict[str, Any]) -> None:
        """The three advertisements of the first window."""
        self.every(host, fields, stop=21.0)

    def _advertisement(
        self, at: float, host: str, fields: dict[str, Any], stamped: float | None
    ) -> dict[str, Any]:
        stamp = EPOCH + timedelta(seconds=at if stamped is None else stamped)
        body = {
            "host_name": host,
            "cores": 32,
            "load1": 0.0,
            "mem_available_bytes": 32 * GIB,
            "tools": ["git", "uv"],
            "max_units": 1,
            "advertised_at": stamp.isoformat(),
            "cadence_seconds": 10,
            **fields,
        }
        if self.notice_lane is not None:
            body["tools"] = [*body["tools"], f"bus-lane:{self.notice_lane}"]
        return body

    # -- the run ------------------------------------------------------------
    def run(
        self,
        *options: str,
        wait: int | None = 100,
        words: Sequence[str] = ("uv", "run", "pytest"),
        interrupt_at: float | None = None,
    ) -> Outcome:
        """``onex lab-work run`` with ``options``; ``wait`` is ``--wait-seconds``."""
        self.clock = clock = Clock()
        self.sent, self.judged = [], []
        bus = self.bus = _RecordingBus()
        bus.on_command = self._serve(bus, clock)
        capacity = load_lab_work_topics().capacity
        for at, host, fields, stamped in self._script:
            body = self._advertisement(at, host, fields, stamped)
            clock.at(at, lambda body=body: bus.deliver(capacity, body))
        for at, action in self.actions:
            clock.at(at, action)
        if interrupt_at is not None:
            clock.at(interrupt_at, lambda: signal.raise_signal(signal.SIGINT))

        @asynccontextmanager
        async def open_scripted(**_: object) -> AsyncIterator[EventBusInmemory]:
            await bus.start()
            try:
                yield bus
            finally:
                await bus.close()

        args = [
            "run",
            "--bus",
            "inmemory",
            "--repo",
            "OmniNode-ai/omnimarket",
            "--sha",
            SHA,
            "--lane",
            "waiting-test",
            *([] if wait is None else ["--wait-seconds", str(wait)]),
            *options,
            "--",
            *words,
        ]
        with self.monkeypatch.context() as patched:
            patched.setattr(cli, "open_lab_run_bus", open_scripted)
            self._move_the_clock(patched, clock)
            result = CliRunner().invoke(cli.lab_work_group, args)
        return Outcome(result, round(clock.elapsed, 3))

    def _move_the_clock(self, patched: pytest.MonkeyPatch, clock: Clock) -> None:
        for name in ("monotonic", "time", "perf_counter"):
            patched.setattr(time, name, lambda: clock.now)
        patched.setattr(
            time, "sleep", lambda s: setattr(clock, "now", clock.now + max(s, 0))
        )

        class VirtualDatetime(datetime, metaclass=_VirtualDatetimeMeta):
            @classmethod
            def now(cls, tz: Any = None) -> datetime:  # the clock of the test
                return clock.wall() if tz is None else clock.wall().astimezone(tz)

        for name, module in list(sys.modules.items()):
            if name.startswith("omnimarket.") and (
                getattr(module, "datetime", None) is datetime
            ):
                patched.setattr(module, "datetime", VirtualDatetime)

        real_run = asyncio.run

        def run(main: Any, **kwargs: Any) -> Any:
            if threading.current_thread() is not threading.main_thread():
                return real_run(main, **kwargs)
            with asyncio.Runner(loop_factory=lambda: _VirtualLoop(clock)) as runner:
                return runner.run(main)

        patched.setattr(asyncio, "run", run)

    def _serve(
        self, bus: _RecordingBus, clock: Clock
    ) -> Callable[[dict[str, Any]], Awaitable[None]]:
        topics = load_lab_work_topics()

        async def on_command(envelope: dict[str, Any]) -> None:
            request = ModelLabWorkUnitRequest.model_validate(envelope["payload"])
            self.sent.append(
                Sent(
                    round(clock.elapsed, 3),
                    request.target_host,
                    list(request.argv),
                    request.work_unit_id,
                )
            )
            if len(self.sent) > 1:
                return  # the count fails the test; no second answer
            answer = self.answer
            if answer == "silent":
                return
            topic = topics.success
            payload: dict[str, Any]
            if answer == "failure":
                topic, payload = topics.failure, {"error_message": "handler raised"}
            elif answer == "unreadable":
                payload = {"not": "a receipt"}
            elif answer == "allowlist":
                refused = HandlerLabWorkUnitEffect(
                    request.target_host, _NeverRuns()
                ).refusal(request)
                assert refused is not None, "the real allowlist runs this command"
                payload = refused.model_dump(mode="json")
            else:
                assert isinstance(answer, dict)
                payload = {
                    "work_unit_id": request.work_unit_id,
                    "target_host": request.target_host,
                    "host": request.target_host,
                    "repo": request.repo,
                    "commit_sha": request.commit_sha,
                    "output_tail": "stand-in ran",
                    **answer,
                }
            body = {
                "envelope_id": str(uuid.uuid4()),
                "parent_envelope_id": envelope["envelope_id"],
                "payload": payload,
            }
            clock.at(
                clock.elapsed + self.answer_after, lambda: bus.deliver(topic, body)
            )

        return on_command

    # -- what every waiting run must satisfy --------------------------------
    def assert_judged_only_on_news(self) -> None:
        """Placement is asked again only after some host sent a newer advertisement."""
        for before, after in itertools.pairwise(self.judged):
            assert any(
                host not in before or stamp > before[host]
                for host, stamp in after.items()
            ), f"placement was asked again with nothing newer: {before} then {after}"


class _NeverRuns:
    def run(self, *_a: object, **_k: object) -> Any:
        raise AssertionError("a refused unit runs nothing")
