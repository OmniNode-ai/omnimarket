# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A host says at once that its place is taken, and only that answer is asked again (OMN-28708).

The host half drives a real ``LabWorkHost`` with commands put on the in-memory bus. The caller half runs the real
``onex lab-work run`` on the scripted pool of :mod:`tests.unit.lab_work.waiting_pool`, with one answer per send.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.lab_work.bus import LabWorkHost, load_lab_work_topics
from omnimarket.nodes.node_lab_work_unit_effect.models import (
    EnumLabWorkUnitStatus,
    ModelHostCapacityAdvertisement,
    ModelHostCapacityProbeRequest,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from tests.unit.lab_work.waiting_pool import FREE, FULL, SHA, Pool, Sent

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

TOPICS = load_lab_work_topics()


# -- the host half ---------------------------------------------------------------
class _Bus(EventBusInmemory):
    def __init__(self) -> None:
        super().__init__(environment="local", group="lab-work-place-taken-test")
        self.sent: list[tuple[str, dict[str, Any]]] = []
        self.fail: set[str] = set()
        self.block: dict[str, asyncio.Event] = {}

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> Any:
        if topic in self.fail:
            raise TimeoutError("planted publish failure")
        if topic in self.block:
            await self.block[topic].wait()
        self.sent.append((topic, json.loads(value)))
        return await super().publish(topic, key, value, headers)

    def receipts(self) -> list[dict[str, Any]]:
        return [e["payload"] for t, e in self.sent if t == TOPICS.success]

    def refusals(self) -> list[str]:
        return [r["refusal"] for r in self.receipts() if r.get("refusal")]


class _Host:
    """One pool host with a work handler the test releases unit by unit."""

    def __init__(self, bus: _Bus, name: str = "worker-a", max_units: int = 1) -> None:
        self.bus = bus
        self.host_name = name
        self.ran: list[str] = []
        self.release = asyncio.Event()
        self.slots = max_units
        self.probe_words: list[str] = []
        self.refusal = ""
        advertise = type("A", (), {"handle": staticmethod(self._advertise)})()
        self.host = LabWorkHost(
            bus,
            self,
            advertise,
            max_units=max_units,
            max_command_age_seconds=900,
        )

    async def handle(self, request: ModelLabWorkUnitRequest) -> Any:
        self.ran.append(request.work_unit_id)
        await self.release.wait()
        return ModelLabWorkUnitReceipt(
            work_unit_id=request.work_unit_id,
            target_host=request.target_host,
            host=self.host_name,
            repo=request.repo,
            commit_sha=request.commit_sha,
            status=EnumLabWorkUnitStatus.COMPLETED,
            exit_code=0,
        )

    def _advertise(
        self, request: ModelHostCapacityProbeRequest
    ) -> ModelHostCapacityAdvertisement:
        return ModelHostCapacityAdvertisement(
            host_name=request.host_name,
            cores=8,
            load1=0.0,
            mem_available_bytes=1024**3,
            tools=["git", *self.probe_words],
            running_units=request.running_units,
            max_units=self.slots,
            capacity_refusal=self.refusal,
            advertised_at=datetime.now(UTC),
            cadence_seconds=request.cadence_seconds,
        )

    async def start(self, publish: bool = True) -> None:
        await self.host.start(advertise=False)
        if publish:
            await self.host.advertise_once()

    @property
    def token(self) -> str:
        ads = [e["payload"] for t, e in self.bus.sent if t == TOPICS.capacity]
        words = [w for w in ads[-1]["tools"] if w.startswith("start-now:")]
        assert words, "the published advertisement holds no token word"
        return str(words[0].split(":", 1)[1])


def _command(
    unit: str,
    token: str | None,
    *,
    host: str = "worker-a",
    command_id: str | None = None,
    age: float = 0.0,
) -> bytes:
    payload = {
        "work_unit_id": unit,
        "target_host": host,
        "repo": "OmniNode-ai/omnimarket",
        "commit_sha": SHA,
        "argv": ["uv", "run", "pytest"],
        "lane": "t",
    }
    if token is not None:
        payload["start_now"] = token
    return json.dumps(
        {
            "envelope_id": command_id or str(uuid.uuid5(uuid.NAMESPACE_OID, unit)),
            "correlation_id": str(uuid.uuid4()),
            "envelope_timestamp": (
                datetime.now(UTC) - timedelta(seconds=age)
            ).isoformat(),
            "payload": payload,
        }
    ).encode()


async def _send(bus: _Bus, message: bytes) -> None:
    await bus.publish(TOPICS.command, b"k", message)


async def _settle(seconds: float = 0.05) -> None:
    await asyncio.sleep(seconds)


def _on_host(
    body: Callable[[_Bus], Awaitable[None]],
) -> None:
    async def main() -> None:
        bus = _Bus()
        await bus.start()
        try:
            await asyncio.wait_for(body(bus), 30)
        finally:
            await bus.close()

    asyncio.run(main())


async def _running(bus: _Bus, host: _Host) -> str:
    """One start_now unit running on the host."""
    await _send(bus, _command("unit-first-1", host.token))
    await _settle()
    assert host.ran == ["unit-first-1"]
    return "unit-first-1"


async def _done(host: _Host) -> None:
    host.release.set()
    await host.host.drain()
    await host.host.stop()


def test_lab_unit_waits_for_a_place_and_the_host_refuses_at_once_when_taken() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        await _running(bus, host)
        await _send(bus, _command("unit-second-2", host.token))
        assert bus.refusals() == ["place_taken"], "refused at arrival"
        await _done(host)
        assert host.ran == ["unit-first-1"], "a refused unit is not queued"

    _on_host(body)


def test_lab_unit_waits_for_a_place_counted_before_any_await() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        await asyncio.gather(
            _send(bus, _command("unit-aaaa-1", host.token)),
            _send(bus, _command("unit-bbbb-2", host.token)),
        )
        assert bus.refusals() == ["place_taken"], "one free place, one unit admitted"
        await _done(host)
        assert len(host.ran) == 1

    _on_host(body)


@pytest.mark.parametrize("first", ["ordinary", "start_now"])
def test_lab_unit_waits_for_a_place_beside_ordinary_units(first: str) -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        if first == "ordinary":
            await _send(bus, _command("unit-plain-1", None))
            await _send(bus, _command("unit-waits-2", host.token))
            assert bus.refusals() == ["place_taken"], "a queued ordinary unit counts"
            await _done(host)
            assert host.ran == ["unit-plain-1"]
        else:
            await _send(bus, _command("unit-waits-1", host.token))
            await _send(bus, _command("unit-plain-2", None))
            assert bus.refusals() == [], "an ordinary unit is never refused"
            await _done(host)
            assert host.ran == ["unit-waits-1", "unit-plain-2"]

    _on_host(body)


def test_lab_unit_wait_changes_nothing_else_for_a_command_delivered_twice() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        first = _command("unit-first-1", host.token)
        second = _command("unit-second-2", host.token)
        await _send(bus, first)
        await _send(bus, second)
        await _send(bus, first)
        await _send(bus, second)
        assert bus.refusals() == ["place_taken"] * 2, "the same refusal again"
        await _done(host)
        assert host.ran == ["unit-first-1"], "a passed command is run once"
        await host.host.start(advertise=False)
        await _send(bus, second)
        assert bus.refusals() == ["place_taken"] * 3, "refused stays refused"
        await host.host.stop()

    _on_host(body)


@pytest.mark.parametrize("ran_before", [True, False])
def test_lab_unit_wait_changes_nothing_else_after_a_restart(ran_before: bool) -> None:
    async def body(bus: _Bus) -> None:
        old = _Host(bus)
        await old.start()
        old_token = old.token
        original = _command("unit-first-1", old_token)
        if ran_before:
            await _send(bus, original)
            await _settle()
        await old.host.stop()
        new = _Host(bus)
        await new.start()
        assert new.token != old_token, "a token per process"
        await _send(bus, original)
        assert bus.refusals() == ["unknown_before_restart"], "never place_taken"
        await _done(new)
        assert new.ran == [], "not run beside a retry"

    _on_host(body)


def test_lab_unit_waits_for_a_place_until_the_receipt_is_published() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        await _running(bus, host)
        bus.block[TOPICS.success] = asyncio.Event()
        host.release.set()
        await _settle()
        refusal = asyncio.create_task(_send(bus, _command("unit-next-2", host.token)))
        await _settle()
        bus.block[TOPICS.success].set()
        await refusal
        await _settle()
        assert bus.refusals() == ["place_taken"], "still counted while publishing"
        await _done(host)

    _on_host(body)


def test_lab_unit_waits_for_a_place_left_by_an_ordinary_unit_dropped_for_age() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        await _send(bus, _command("unit-stale-1", None, age=1000.0))
        await host.host.drain()
        await _send(bus, _command("unit-next-2", host.token))
        await _settle()
        assert bus.refusals() == [], "the dropped unit left its place"
        assert host.ran == ["unit-next-2"]
        await _done(host)

    _on_host(body)


def test_lab_unit_waits_for_a_place_and_an_aged_start_now_unit_is_answered() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        await host.start()
        aged = _command("unit-aged-1", host.token, age=1000.0)
        await _send(bus, aged)
        await host.host.drain()
        assert host.ran == [], "an aged unit is not run"
        assert bus.refusals() == ["place_taken"], "answered, not silently dropped"
        await _send(bus, aged)
        await _settle()
        assert bus.refusals() == ["place_taken"] * 2, "the refusal again, no run"
        await _send(bus, _command("unit-next-2", host.token))
        await _settle()
        assert host.ran == ["unit-next-2"], "the place is free again"
        await _done(host)

    _on_host(body)


@pytest.mark.parametrize(
    ("after", "refused"),
    [("one slot", True), ("capacity refusal", True), ("two slots", False)],
)
def test_lab_unit_waits_for_a_place_under_the_newest_published_advertisement(
    after: str, refused: bool
) -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus, max_units=2)
        await host.start()
        if after == "one slot":
            host.slots = 1
        if after == "capacity refusal":
            host.refusal = "swapping"
        await host.host.advertise_once()
        await _send(bus, _command("unit-aaaa-1", host.token))
        await _send(bus, _command("unit-bbbb-2", host.token))
        assert bool(bus.refusals()) is refused
        await _done(host)

    _on_host(body)


def test_lab_unit_waits_for_a_place_and_an_unpublished_advertisement_counts_not() -> (
    None
):
    async def body(bus: _Bus) -> None:
        host = _Host(bus, max_units=2)
        bus.fail.add(TOPICS.capacity)
        await host.start()
        await _send(bus, _command("unit-none-0", host.host._bus._gate.token))
        assert bus.refusals() == ["place_taken"], "none published yet means full"
        bus.fail.clear()
        host.slots = 1
        await host.host.advertise_once()
        bus.fail.add(TOPICS.capacity)
        host.slots = 2
        await host.host.advertise_once()
        await _send(bus, _command("unit-aaaa-1", host.token))
        await _send(bus, _command("unit-bbbb-2", host.token))
        assert bus.refusals() == ["place_taken"] * 2, "the last published one counts"
        await _done(host)

    _on_host(body)


def test_lab_unit_wait_changes_nothing_else_on_a_host_the_command_is_not_for() -> None:
    async def body(bus: _Bus) -> None:
        wrong = _Host(bus, "worker-b")
        await wrong.start()
        right = _Host(bus, "worker-a")
        await right.start()
        await _send(bus, _command("unit-first-1", right.token, host="worker-a"))
        await _settle()
        assert bus.refusals() == [], "only the target answers"
        assert right.ran == ["unit-first-1"]
        assert wrong.ran == []
        await _done(right)
        await wrong.host.stop()

    _on_host(body)


def test_lab_unit_waits_for_a_place_told_by_exactly_one_token_word() -> None:
    async def body(bus: _Bus) -> None:
        host = _Host(bus)
        host.probe_words = ["start-now:planted"]
        await host.start()
        ads = [e["payload"] for t, e in bus.sent if t == TOPICS.capacity]
        words = [w for w in ads[-1]["tools"] if w.startswith("start-now:")]
        assert len(words) == 1, f"exactly one token word: {words}"
        assert uuid.UUID(words[0].split(":", 1)[1]).version == 4
        await host.host.stop()

    _on_host(body)


class _OffsetBus(_Bus):
    def __init__(self) -> None:
        super().__init__()
        self.offsets: dict[str, str] = {}

    async def subscribe(  # type-free: the offset is what is recorded
        self,
        topic: str,
        node_identity: Any = None,
        on_message: Any = None,
        *,
        group_id: str | None = None,
        auto_offset_reset: str | None = None,
        **kwargs: Any,
    ) -> Any:
        self.offsets[topic] = str(auto_offset_reset)
        return await super().subscribe(
            topic, node_identity, on_message, group_id=group_id, **kwargs
        )


def test_lab_unit_wait_changes_nothing_else_about_where_the_host_starts_reading() -> (
    None
):
    async def main() -> None:
        bus = _OffsetBus()
        await bus.start()
        host = _Host(bus)
        await host.start()
        await host.host.stop()
        await bus.close()
        assert bus.offsets[TOPICS.command] == "earliest", bus.offsets
        assert set(bus.offsets.values()) == {"earliest"}, bus.offsets

    asyncio.run(main())


def test_lab_unit_wait_changes_nothing_else_in_what_old_readers_are_sent() -> None:
    plain = ModelLabWorkUnitReceipt(
        work_unit_id="unit-plain-1",
        target_host="worker-a",
        host="worker-a",
        repo="o/r",
        commit_sha=SHA,
        status=EnumLabWorkUnitStatus.COMPLETED,
        exit_code=0,
    )
    assert "refusal" not in plain.model_dump(mode="json"), "off the wire when unset"
    request = ModelLabWorkUnitRequest.model_validate(
        json.loads(_command("unit-plain-1", None))["payload"]
    )
    assert "start_now" not in request.model_dump(mode="json"), "off the wire"
    with pytest.raises(ValueError, match="refusal word"):
        ModelLabWorkUnitReceipt.model_validate(
            {**plain.model_dump(mode="json"), "refusal": "place_taken"}
        )


# -- the caller half -------------------------------------------------------------
TOKEN = "start-now:token-one"
ABLE: dict[str, Any] = {"tools": ["git", "uv", TOKEN]}
TAKEN: dict[str, Any] = {"status": "refused", "refusal": "place_taken"}
RAN: dict[str, Any] = {"status": "completed", "exit_code": 0}


class Scripted(Pool):
    """The scripted pool with one answer per send, in order; a send past the list gets none."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.answers: list[Any] = []
        self.tokens: list[str | None] = []
        self.commands: list[str] = []
        self.ceiling_takes = 0.0

    def _serve(self, bus: Any, clock: Any) -> Any:
        async def on_command(envelope: dict[str, Any]) -> None:
            request = ModelLabWorkUnitRequest.model_validate(envelope["payload"])
            number = len(self.sent)
            self.sent.append(
                Sent(
                    round(clock.elapsed, 3),
                    request.target_host,
                    list(request.argv),
                    request.work_unit_id,
                )
            )
            self.tokens.append(request.start_now)
            self.commands.append(envelope["envelope_id"])
            if number >= len(self.answers) or self.answers[number] == "silent":
                return
            answer = dict(self.answers[number])
            topic = (
                TOPICS.failure if answer.pop("on_failure", False) else TOPICS.success
            )
            parent = (
                self.commands[0]
                if answer.pop("of_first_send", False)
                else envelope["envelope_id"]
            )
            body = {
                "envelope_id": str(uuid.uuid4()),
                "parent_envelope_id": parent,
                "payload": {
                    "work_unit_id": request.work_unit_id,
                    "target_host": request.target_host,
                    "host": request.target_host,
                    "repo": request.repo,
                    "commit_sha": request.commit_sha,
                    **answer,
                },
            }
            clock.at(
                clock.elapsed + self.answer_after, lambda: bus.deliver(topic, body)
            )

        return on_command

    async def read_slowly(self, overlay_id: str) -> Any:
        self.clock.now += self.ceiling_takes
        return await self.settings_read(overlay_id)


@pytest.fixture
def pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scripted:
    scripted = Scripted(monkeypatch, tmp_path)
    scripted.settings_read = scripted.settings.read_current
    scripted.settings.read_current = scripted.read_slowly
    return scripted


def _able(
    pool: Scripted, host: str = "worker-a", stop: float = 400.0, **more: Any
) -> None:
    pool.every(host, {**ABLE, **FREE, **more}, stop=stop)


def test_lab_unit_waits_for_a_place_and_asks_again_after_place_taken(
    pool: Scripted,
) -> None:
    _able(pool)
    pool.answers = [TAKEN, RAN]
    done = pool.run()
    assert done.code == 0, done.result.stderr
    assert len(pool.sent) == 2
    assert pool.tokens == ["token-one"] * 2
    assert len({s.unit for s in pool.sent}) == 2, "a new unit id each try"
    assert len(set(pool.commands)) == 2, "a new command id each try"


@pytest.mark.parametrize(
    "answer",
    [
        {"status": "refused"},
        {"status": "infra_error"},
        "silent",
        {"status": "refused", "refusal": "unknown_before_restart"},
        {**TAKEN, "on_failure": True},
        {**TAKEN, "work_unit_id": "lw-someoneelse0000"},
        {**TAKEN, "host": "worker-b"},
        {**TAKEN, "target_host": "worker-b"},
        {**TAKEN, "exit_code": 1},
    ],
    ids=[
        "refused without the word",
        "infra error",
        "silence",
        "unknown before restart",
        "place taken on the failure topic",
        "another unit",
        "another host",
        "another target",
        "beside an exit code",
    ],
)
def test_lab_unit_wait_changes_nothing_else_after_any_other_answer(
    pool: Scripted, answer: Any
) -> None:
    _able(pool)
    pool.answers = [answer, RAN]
    done = pool.run("--timeout", "30")
    assert len(pool.sent) == 1, f"nothing is sent again: {pool.sent}"
    assert done.code == 70, done.result.stderr


def test_lab_unit_wait_changes_nothing_else_for_a_host_without_the_word(
    pool: Scripted,
) -> None:
    pool.every("worker-a", FREE)
    pool.answers = [TAKEN, RAN]
    done = pool.run()
    assert pool.tokens == [None], "the field is not sent to a host without the word"
    assert len(pool.sent) == 1, "and such an answer is not asked again"
    assert done.code == 70


@pytest.mark.parametrize("wait", [None, 0, -5])
def test_lab_unit_wait_changes_nothing_else_for_a_caller_that_does_not_wait(
    pool: Scripted, wait: int | None
) -> None:
    _able(pool)
    pool.answers = [RAN]
    done = pool.run(wait=wait)
    assert pool.tokens == [None], "no start_now without asking to wait"
    assert done.code == 0


def test_lab_unit_wait_changes_nothing_else_for_a_late_answer_of_an_earlier_try(
    pool: Scripted,
) -> None:
    _able(pool)
    pool.answers = [TAKEN, {**RAN, "of_first_send": True}]
    done = pool.run("--timeout", "30")
    assert len(pool.sent) == 2
    assert done.code == 70, "an answer to try one does not answer try two"


def test_lab_unit_waits_for_a_place_under_the_first_deadline(pool: Scripted) -> None:
    pool.settings.document = {"lab_unit_longest_wait_seconds": 100}
    _able(pool)
    pool.answers = [TAKEN] * 60
    done = pool.run(wait=100)
    first = pool.sent[0].at
    assert done.code == 75, done.result.stderr
    assert done.ended_at == pytest.approx(first + 100, abs=10.5), "one deadline"
    assert len(pool.sent) > 2


def test_lab_unit_waits_for_a_place_with_a_slow_ceiling_read(pool: Scripted) -> None:
    pool.ceiling_takes = 60.0
    for host in ("worker-a",):
        pool.every(host, {**ABLE, **FULL})
    done = pool.run(wait=100)
    assert done.code == 75
    assert done.ended_at == pytest.approx(22.0 + 100.0, abs=0.5), (
        "the read uses up waiting time"
    )


def test_lab_unit_waits_for_a_place_advertised_while_the_unit_was_on_its_way(
    pool: Scripted,
) -> None:
    pool.every("worker-a", {**ABLE, **FREE}, stop=21.0)
    pool.says(25.0, "worker-a", **{**ABLE, **FREE})
    pool.answers = [TAKEN, RAN]
    pool.answer_after = 5.0
    done = pool.run(wait=100)
    assert len(pool.sent) == 2, "the advertisement heard during the send is judged"
    assert done.code == 0


@pytest.mark.parametrize("order", [("old", "new"), ("new", "old")])
def test_lab_unit_wait_changes_nothing_else_for_equal_advertisement_times(
    pool: Scripted, order: tuple[str, str]
) -> None:
    for at in (1.0, 11.0, 21.0):
        for name in order:
            pool.says(at, "worker-a", tools=["git", "uv", f"start-now:{name}"], **FREE)
    pool.answers = [{"status": "refused", "refusal": "unknown_before_restart"}, RAN]
    done = pool.run("--timeout", "30")
    assert pool.tokens == [order[0]], "placement and token from one advertisement"
    assert len(pool.sent) == 1
    assert done.code == 70


def test_lab_unit_waits_for_a_place_on_another_host_when_one_goes_stale(
    pool: Scripted,
) -> None:
    pool.every("worker-a", {**ABLE, **FULL}, stop=21.0)
    pool.every("worker-b", {**ABLE, **FULL}, stop=60.0)
    pool.says(65.0, "worker-b", **{**ABLE, **FREE})
    pool.answers = [RAN]
    done = pool.run(wait=300)
    assert [s.host for s in pool.sent] == ["worker-b"]
    assert done.code == 0
