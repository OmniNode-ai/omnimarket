# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which store the list comes from, and when a listed host is looked up beyond the window (OMN-28247)."""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import timedelta
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.models.overlay_documents.model_capture_expected_hosts_overlay import (
    ModelCaptureExpectedHostsOverlay,
)
from omnimarket.nodes.node_capture_silence_watch_effect.handlers import (
    handler_capture_silence_watch as handler_module,
)
from omnimarket.nodes.node_capture_silence_watch_effect.models import (
    ModelCaptureNamedObservation,
    ModelCaptureWatchTrigger,
)
from tests.nodes.node_capture_silence_watch_effect.join_runner import drive
from tests.nodes.node_capture_silence_watch_effect.support import (
    NOW,
    Database,
    Store,
    Tick,
    check_sends,
    hosts,
    tick,
    use_channel,
    use_lane_store,
    use_store,
)

pytestmark = pytest.mark.unit

SENTINEL = "SENTINEL-do-not-repeat"
TWENTY_HOURS = 20 * 3600
OLD = 72 * 3600


@pytest.fixture(autouse=True)
def _channel(monkeypatch: pytest.MonkeyPatch) -> None:
    use_channel(monkeypatch)


def _base() -> Database:
    return Database().hook(("tally-wren", 10)).ledger(("ledger-writer", 5))


class Counting(handler_module.PostgresCaptureWatchReader):
    """The real reader, recording the names of every look; ``fault`` makes the look raise."""

    def __init__(self, database: Database, *, fault: bool = False) -> None:
        super().__init__(dsn=database.dsn)
        self.fault = fault
        self.looks: list[tuple[str, ...]] = []

    def read_named(self, source: Any, *, names: tuple[str, ...]) -> Any:
        self.looks.append(names)
        if self.fault:
            raise ConnectionError("look broke off")
        return super().read_named(source, names=names)


def _code(run: Tick) -> int:
    return handler_module.capture_exit_code(run.evaluation)


def test_shared_store_timer_tick_declares_no_store(tmp_path: Path) -> None:
    database = _base().hook(("harbor-finch", 30))
    run = drive(
        tmp_path,
        "timer",
        database.dsn,
        hosts(("harbor-finch",)),
        store_mode="lane",
    )
    assert run["code"] == 0, run["stderr"][-600:]
    assert run["last_run"]["exit_code"] == 0, run["stderr"][-600:]


def test_shared_store_is_the_lane_snapshot_read_anew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = use_lane_store(monkeypatch, Store(hosts(("harbor-finch",))))
    run = tick(_base().hook(("harbor-finch", 30)))
    assert run.source.error is None
    assert _code(run) == 0
    assert reads == [True], "the lane store was not read with its own reader"


def test_expected_list_must_be_read_from_some_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_lane_store(monkeypatch, None)
    run = tick(_base())
    assert "no settings store is declared" in (run.source.error or "")
    assert _code(run) == 3


@pytest.mark.parametrize("where", ["build", "read"])
def test_expected_list_must_be_read_without_leaking_or_falling_through(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    reads = use_lane_store(monkeypatch, Store(hosts(("harbor-finch",))))

    class Broken(Store):
        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            raise RuntimeError(SENTINEL)

    def declared(*_args: Any, **_kwargs: Any) -> Store:
        if where == "build":
            raise RuntimeError(SENTINEL)
        return Broken()

    monkeypatch.setattr(declared_source, "resolve_declared_overlay_store", declared)
    run = tick(_base().hook(("quartz-heron", TWENTY_HOURS)))
    assert "did not answer" in (run.source.error or "")
    assert SENTINEL not in run.evaluation.model_dump_json()
    assert SENTINEL not in caplog.text
    assert SENTINEL not in json.dumps(run.sends)
    assert reads == [], "a broken declared store fell through to the lane store"
    assert _code(run) == 3
    assert [d.actor for d in run.alarms] == ["quartz-heron"]


def test_expected_list_must_be_read_from_the_declared_store_even_when_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads = use_lane_store(monkeypatch, Store(hosts(("harbor-finch",))))
    use_store(monkeypatch, Store(mode="unset"))
    run = tick(_base())
    assert "holds no record" in (run.source.error or "")
    assert reads == []
    assert _code(run) == 3


@pytest.mark.parametrize("look", [True, False, None])
def test_look_beyond_window_is_not_made_when_every_host_is_seen(
    monkeypatch: pytest.MonkeyPatch, look: bool | None
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch",), ("qh",)), look=look))
    database = _base().hook(("harbor-finch", 30), ("qh", 40))
    reader = Counting(database)
    run = tick(database, reader=reader)
    assert reader.looks == []
    assert run.source.error is None
    assert _code(run) == 0


def test_look_beyond_window_asks_only_the_unseen_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch", "hf.local"), ("qh", "q2"))))
    database = _base().hook(("harbor-finch", 30), ("qh", OLD))
    reader = Counting(database)
    tick(database, reader=reader)
    assert reader.looks == [("qh", "q2")]


def test_look_beyond_window_is_not_made_for_a_seen_alias(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch", "hf.local"))))
    database = _base().hook(("hf.local", 30), ("harbor-finch", OLD))
    reader = Counting(database)
    run = tick(database, reader=reader)
    assert reader.looks == []
    assert run.states()[0] == ("harbor-finch", "FRESH", 30.0, True)


@pytest.mark.parametrize(("swap", "step"), list(product((False, True), (1, -1))))
def test_look_beyond_window_is_not_made_for_two_seen_names(
    monkeypatch: pytest.MonkeyPatch, swap: bool, step: int
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch", "hf.local"))))
    ages = (50, 30) if swap else (30, 50)
    rows = (("harbor-finch", ages[0]), ("hf.local", ages[1]))
    database = _base().hook(*rows[::step])
    reader = Counting(database)
    run = tick(database, reader=reader)
    assert reader.looks == []
    assert [s for s in run.states() if s[3]] == [("harbor-finch", "FRESH", 30.0, True)]


@pytest.mark.parametrize("look", [False, None])
def test_look_beyond_window_switched_off_judges_no_unseen_host(
    monkeypatch: pytest.MonkeyPatch, look: bool | None
) -> None:
    listed = hosts(("harbor-finch", "hf.local"), ("qh",), ("zed",))
    use_store(monkeypatch, Store(listed, look=look))
    database = _base().hook(("qh", TWENTY_HOURS), ("zed", TWENTY_HOURS))
    reader = Counting(database)
    run = tick(database, reader=reader)
    assert reader.looks == []
    error = run.source.error or ""
    assert "switched off" in error
    assert "harbor-finch" in error
    assert "hf.local" in error
    assert str(run.source.state) == "UNKNOWN"
    assert "harbor-finch" not in [s[0] for s in run.states()]
    assert [d.actor for d in run.alarms] == ["qh", "zed"]
    assert not any("no event" in str(payload).lower() for _, payload in run.sends)
    assert _code(run) == 3
    check_sends(run.evaluation, run.sends)


def test_look_beyond_window_that_raises_never_says_no_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch",), ("qh",))))
    database = _base().hook(("qh", TWENTY_HOURS))
    reader = Counting(database, fault=True)
    run = tick(database, reader=reader)
    assert reader.looks == [("harbor-finch",)], "the fault did not run"
    assert "did not answer for ['harbor-finch']" in (run.source.error or "")
    assert not any("no event" in str(payload).lower() for _, payload in run.sends)
    assert [d.actor for d in run.alarms] == ["qh"]
    assert _code(run) == 3


def test_expected_host_is_never_forgotten_at_exactly_the_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch",))))
    database = _base().hook(("harbor-finch", 86400))
    reader = Counting(database)
    run = tick(database, reader=reader)
    assert reader.looks == [("harbor-finch",)]
    (alarm,) = run.alarms
    newest = int((NOW - timedelta(seconds=86400)).timestamp())
    assert alarm.idempotency_key == (
        f"capture-silence-watch|hook_events|harbor-finch|SILENT|{newest}"
    )
    assert "in the last 24" in run.text(alarm.idempotency_key)


@pytest.mark.parametrize(
    ("look", "fault", "code"),
    [(False, False, 3), (True, False, 2), (True, True, 3)],
    ids=["off", "look", "failed_look"],
)
def test_look_beyond_window_with_a_stale_source_sends_one_source_alarm(
    monkeypatch: pytest.MonkeyPatch, look: bool, fault: bool, code: int
) -> None:
    use_store(monkeypatch, Store(hosts(("harbor-finch",)), look=look))
    database = Database().hook(("tally-wren", 5000), ("harbor-finch", OLD))
    database.ledger(("ledger-writer", 5))
    reader = Counting(database, fault=fault)
    run = tick(database, reader=reader)
    assert len(reader.looks) == int(look)
    assert str(run.source.state) == "STALE"
    assert [d.actor for d in run.alarms] == [None]
    assert _code(run) == code


def test_look_beyond_window_reads_the_newest_row_of_each_name() -> None:
    database = _base().hook(("qh", OLD + 500), ("qh", OLD), ("qh", OLD + 900))
    database.hook(("lone", OLD * 2))
    database._execute(
        database.dsn,
        [("INSERT INTO omninode_internal.hook_base VALUES (NULL, %s)", ("qh",))],
    )
    handler = handler_module.HandlerCaptureSilenceWatch(event_publisher=lambda *_: None)
    source = next(s for s in handler._sources if s.expected_hosts_record)
    reader = handler_module.PostgresCaptureWatchReader(dsn=database.dsn)
    answer = reader.read_named(source, names=("qh", "lone", "absent"))
    reader.close()
    assert sorted(answer.answered) == ["absent", "lone", "qh"]
    assert sorted((r.actor, r.newest_at) for r in answer.rows) == [
        ("lone", NOW - timedelta(seconds=OLD * 2)),
        ("qh", NOW - timedelta(seconds=OLD)),
    ]


@pytest.mark.parametrize("value", ["true", "false", 1, 0, None])
def test_look_beyond_window_is_a_strict_switch(value: object) -> None:
    with pytest.raises(ValidationError):
        ModelCaptureExpectedHostsOverlay.model_validate(
            {"hosts": hosts(("a",)), "look_beyond_window": value}
        )


def test_look_beyond_window_is_off_in_a_record_without_it() -> None:
    record = ModelCaptureExpectedHostsOverlay.model_validate({"hosts": hosts(("a",))})
    assert record.look_beyond_window is False


class Partial(Counting):
    """The look answers every asked name but ``hf``, whose alias answers with a recent row."""

    def read_named(self, source: Any, *, names: tuple[str, ...]) -> Any:
        full = super().read_named(source, names=names)
        recent = full.rows[0].model_copy(
            update={"actor": "hf.local", "newest_at": NOW - timedelta(seconds=5)}
        )
        return ModelCaptureNamedObservation(
            answered=tuple(n for n in full.answered if n != "hf"),
            rows=(*full.rows, recent),
        )


def test_look_beyond_window_with_a_partial_answer_judges_only_whole_hosts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use_store(monkeypatch, Store(hosts(("hf", "hf.local"), ("qh",))))
    database = _base().hook(("qh", OLD))
    run = tick(database, reader=Partial(database))
    assert [s for s in run.states() if s[0] != "tally-wren"] == [
        ("qh", "SILENT", float(OLD), True)
    ]
    assert [d.actor for d in run.alarms] == ["qh"]
    assert run.hook[0].newest_at == NOW - timedelta(seconds=OLD)
    assert _code(run) == 3


def test_look_beyond_window_follows_the_record_of_each_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(hosts(("harbor-finch",)))
    use_lane_store(monkeypatch, store)
    database = _base()
    reader = Counting(database)
    tick(database, reader=reader)
    store.listed = hosts(("qh",))
    tick(database, reader=reader)
    store.look = False
    last = tick(database, reader=reader)
    assert reader.looks == [("harbor-finch",), ("qh",)]
    assert "switched off" in (last.source.error or "")


def test_expected_list_must_be_read_and_a_store_that_never_returns_holds_the_tick(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    class Hanging(Store):
        async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
            release.wait(30)
            return await super().read_current(overlay_id)

    use_store(monkeypatch, Hanging(hosts(("harbor-finch",))))
    sends: list[str] = []
    handler = handler_module.HandlerCaptureSilenceWatch(
        reader=Counting(_base().hook(("harbor-finch", 30))),
        event_publisher=lambda topic, _payload: sends.append(topic),
        clock=lambda: NOW.timestamp(),
    )

    async def run() -> bool:
        running = asyncio.create_task(handler.handle(ModelCaptureWatchTrigger()))
        done, _ = await asyncio.wait({running}, timeout=1)
        waited = not done and not sends
        release.set()
        await running
        return waited

    assert asyncio.run(run()), "the tick did not wait for the store"


def test_a_lost_terminal_event_is_not_seen_in_the_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A live proof has to read the evaluated event back: exit 0 alone does not show it was sent."""
    use_store(monkeypatch, Store(hosts(("harbor-finch",))))
    sends: list[str] = []

    def publish(topic: str, _payload: bytes) -> None:
        if "capture-silence-watch-evaluated" in topic:
            raise ConnectionError("lost")
        sends.append(topic)

    database = _base().hook(("harbor-finch", 30))
    handler = handler_module.HandlerCaptureSilenceWatch(
        reader=Counting(database),
        event_publisher=publish,
        clock=lambda: NOW.timestamp(),
    )
    evaluation = asyncio.run(handler.handle(ModelCaptureWatchTrigger()))
    assert handler_module.capture_exit_code(evaluation) == 0
    assert not any("evaluated" in topic for topic in sends)
