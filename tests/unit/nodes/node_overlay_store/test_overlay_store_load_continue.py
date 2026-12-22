# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One refused overlay never starves the ids after it, and a stale id alarms by name with an owner.

The tick loads the ids its overlay lists in order. A refusal on the second of three ids used to end the run:
the third was never published and nothing named the second. These tests run the tick through its real loader
(only the bus is a fake) over a three-id overlay home whose second id has no pins line.
"""

from __future__ import annotations

import asyncio
import faulthandler
import json
import os
import subprocess
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.overlay_documents.model_registry_documents import (
    ModelVocabularyOverlay,
)
from omnimarket.nodes.node_overlay_store_load_effect import (
    runtime_overlay_store_load as load_module,
)
from omnimarket.nodes.node_overlay_store_load_effect import (
    runtime_overlay_store_load_tick as tick,
)
from omnimarket.nodes.node_overlay_store_load_effect.handlers import (
    HandlerOverlayStoreLoad,
    OverlayHomeSource,
)
from tests.unit.nodes.node_overlay_store.support import LOADED_TOPIC, FakeBus

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 23, 21, 0, tzinfo=UTC)
IDS = ["first_one", "second_one", "third_one"]
MODEL = "omnimarket.models.node_overlays.model_lane_time_box_overlay:ModelLaneTimeBoxOverlay"
OVERLAY = f"""\
bus: inmemory
loaded_by: node_overlay_store_load_effect
clone_relpath: overlays
clone_branch: main
overlay_ids: [{", ".join(IDS)}]
"""


def git(path: Path, *argv: str) -> str:
    return subprocess.run(
        [
            "git",
            "-C",
            str(path),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *argv,
        ],
        env=scrub_git_location_env(os.environ),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _tick_deadline_does_not_outlive_its_test() -> Iterator[None]:
    yield
    faulthandler.cancel_dump_traceback_later()


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A registry root whose ``overlays`` clone sits at origin/main and lists three ids; the second has no pins line."""
    root = tmp_path / "omni"
    clone = root / "overlays"
    own = clone / "overlays" / "node_overlay_store_load_effect"
    own.mkdir(parents=True)
    (own / "overlay.yaml").write_text(OVERLAY, encoding="utf-8")
    for overlay_id in IDS:
        folder = clone / "overlays" / overlay_id
        folder.mkdir(parents=True)
        (folder / "overlay.yaml").write_text(
            yaml.safe_dump({"schema_version": 1, "default_timeout_min": 90}),
            encoding="utf-8",
        )
    pins = "".join(f"{i} 0000 {MODEL}\n" for i in IDS if i != "second_one")
    (clone / ".omnimarket-node-pins").write_text(pins, encoding="utf-8")
    git(clone, "init", "-q", "-b", "main")
    git(clone, "add", "-A")
    git(clone, "commit", "-q", "-m", "x")
    git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(clone / "overlays"))
    return root


@pytest.fixture
def bus(monkeypatch: pytest.MonkeyPatch) -> FakeBus:
    """The real loader runs; only the bus it opens is a fake, and the clock is the test's."""
    fake = FakeBus()

    @asynccontextmanager
    async def opened(**_: Any) -> AsyncIterator[FakeBus]:
        yield fake

    monkeypatch.setattr(load_module, "open_lane_bus", opened)
    monkeypatch.setattr(tick, "_utc_now", lambda: NOW)
    return fake


def seed(state: Path, home: Path, asserted_at: dict[str, datetime]) -> None:
    """A state dir whose ids were last asserted at the given times, all from the clone's current head."""
    head = git(home / "overlays", "rev-parse", "HEAD")
    state.mkdir(parents=True, exist_ok=True)
    (state / "last-load.json").write_text(
        json.dumps(
            {
                i: {
                    "source_ref": f"{i}@{head}",
                    "asserted_at": at.isoformat(),
                    "digest": "d" * 64,
                }
                for i, at in asserted_at.items()
            }
        ),
        encoding="utf-8",
    )


def published_ids(bus: FakeBus) -> list[str]:
    return [
        (key or b"").decode()
        for topic, key, _ in bus.published
        if topic == LOADED_TOPIC
    ]


def alarms(bus: FakeBus) -> list[dict[str, Any]]:
    return [
        json.loads(value)
        for topic, _, value in bus.published
        if topic != LOADED_TOPIC and "assertion-stale" in topic
    ]


def run_tick(home: Path, state: Path) -> int:
    return tick.main(["--omni-home", str(home), "--state-dir", str(state)])


def test_a_refusal_on_the_second_id_does_not_stop_the_third(
    home: Path, bus: FakeBus, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    code = run_tick(home, state)
    assert published_ids(bus) == ["first_one", "third_one"]
    assert code == tick.EXIT_REFUSED
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert sorted(record["refused_ids"]) == ["second_one"]
    assert "second_one" in record["refused"]
    assert [row["overlay_id"] for row in record["loaded"]] == [
        "first_one",
        "third_one",
    ]


def test_the_alarm_names_the_second_id_only_and_an_owner(
    home: Path, bus: FakeBus, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(hours=3) for i in IDS})
    run_tick(home, state)
    raised = alarms(bus)
    assert [a["overlay_id"] for a in raised] == ["second_one"]
    assert raised[0]["owner"]
    assert raised[0]["age_s"] > 7200
    # the ids that loaded this run carry a fresh assertion in the state dir, the refused one keeps its old time
    held = json.loads((state / "last-load.json").read_text(encoding="utf-8"))
    assert held["first_one"]["asserted_at"] == NOW.isoformat()
    assert held["third_one"]["asserted_at"] == NOW.isoformat()
    assert held["second_one"]["asserted_at"] == (NOW - timedelta(hours=3)).isoformat()


def test_a_refusal_inside_the_two_hours_publishes_the_rest_without_an_alarm(
    home: Path, bus: FakeBus, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(minutes=70) for i in IDS})
    run_tick(home, state)
    assert published_ids(bus) == ["first_one", "third_one"]
    assert alarms(bus) == []


def test_an_unchanged_clone_asserts_each_overdue_id_again_within_the_hour(
    home: Path, bus: FakeBus, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    seed(
        state,
        home,
        {
            "first_one": NOW - timedelta(minutes=61),
            "second_one": NOW - timedelta(minutes=10),
            "third_one": NOW - timedelta(minutes=10),
        },
    )
    run_tick(home, state)
    # only the id past the hour is asserted again; the ones asserted ten minutes ago are not republished
    assert published_ids(bus) == ["first_one"]
    held = json.loads((state / "last-load.json").read_text(encoding="utf-8"))
    assert held["first_one"]["asserted_at"] == NOW.isoformat()
    assert held["third_one"]["asserted_at"] == (NOW - timedelta(minutes=10)).isoformat()


def test_a_run_the_overlay_refuses_ends_the_tick_and_records_why(
    home: Path,
    bus: FakeBus,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    async def refused(*_: Any) -> Any:
        raise ValueError("the overlay home is unreadable")

    monkeypatch.setattr(tick, "_run", refused)
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(minutes=70) for i in IDS})
    assert run_tick(home, state) == tick.EXIT_REFUSED
    assert "ValueError: the overlay home is unreadable" in capfd.readouterr().err
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert record["refused"] == "the overlay home is unreadable"
    assert bus.published == []


def test_an_alarm_the_bus_cannot_carry_is_still_named_on_stderr(
    home: Path,
    bus: FakeBus,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    async def down(*_: Any) -> None:
        raise ConnectionError("broker unreachable")

    monkeypatch.setattr(tick, "_alarm", down)
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(hours=3) for i in IDS})
    assert run_tick(home, state) == tick.EXIT_REFUSED
    err = capfd.readouterr().err
    assert "ALARM" in err
    assert '"overlay_id":"second_one"' in err
    assert "alarm bus: ConnectionError: broker unreachable" in err
    assert alarms(bus) == []


def test_an_unreadable_assertion_time_counts_as_no_assertion(
    home: Path, bus: FakeBus, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(minutes=10) for i in IDS})
    held = json.loads((state / "last-load.json").read_text(encoding="utf-8"))
    held["second_one"]["asserted_at"] = "not a time"
    (state / "last-load.json").write_text(json.dumps(held), encoding="utf-8")
    run_tick(home, state)
    raised = alarms(bus)
    assert [a["overlay_id"] for a in raised] == ["second_one"]
    assert raised[0]["newest_assertion_at"] is None
    assert raised[0]["age_s"] is None


def test_an_overlay_listing_no_ids_refuses_the_tick(
    home: Path,
    bus: FakeBus,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    own = home / "overlays" / "overlays" / "node_overlay_store_load_effect"
    (own / "overlay.yaml").write_text(
        OVERLAY.replace(f"overlay_ids: [{', '.join(IDS)}]\n", ""), encoding="utf-8"
    )
    assert run_tick(home, tmp_path / "state") == tick.EXIT_REFUSED
    assert "names no clone_relpath, clone_branch and overlay_ids" in (
        capfd.readouterr().err
    )
    assert bus.published == []


def test_the_command_line_loader_names_each_refused_id_and_exits_nonzero(
    home: Path, bus: FakeBus, capsys: pytest.CaptureFixture[str]
) -> None:
    code = load_module.main(
        [
            "--clone",
            str(home / "overlays"),
            "--id",
            "first_one",
            "--id",
            "second_one",
            "--id",
            "third_one",
        ]
    )
    out = capsys.readouterr()
    assert code == 65
    assert published_ids(bus) == ["first_one", "third_one"]
    assert "refused second_one" in out.err
    assert out.out.count("first_one") >= 1


def test_a_source_that_cannot_be_read_is_a_refusal_of_that_id_alone(
    tmp_path: Path,
) -> None:
    class Unreadable:
        def read(self, overlay_id: str) -> Any:
            raise OSError("disk gone")

        def model_of(self, overlay_id: str) -> Any:
            raise AssertionError("never reached")

    loader = HandlerOverlayStoreLoad(
        source=Unreadable(),
        bus=FakeBus(),
        topic=LOADED_TOPIC,
        loaded_by="test",
    )
    batch = asyncio.run(loader.handle_many(["only_one"]))
    assert batch.results == ()
    assert [r.overlay_id for r in batch.refused] == ["only_one"]
    assert "OSError" in batch.refused[0].reason


def test_the_command_line_loader_without_its_overlay_exits_nonzero(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "no-overlays"))
    code = load_module.main(["--clone", str(tmp_path), "--id", "first_one"])
    assert code == 65
    assert "NodeOverlayNotFoundError" in capfd.readouterr().err


def alarmed_ids(bus: FakeBus) -> list[str]:
    return sorted(a["overlay_id"] for a in alarms(bus))


def test_a_clone_that_is_not_at_origin_still_alarms_every_id_older_than_two_hours(
    home: Path,
    bus: FakeBus,
    tmp_path: Path,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """A tick that loads nothing because the clone is behind or dirty must still name each id nobody asserted for two hours."""
    pins = next(home.glob("*/.omnimarket-node-pins"))
    pins.write_text(pins.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(hours=3) for i in IDS})
    assert run_tick(home, state) == tick.EXIT_STALE_CLONE
    assert published_ids(bus) == []
    assert alarmed_ids(bus) == sorted(IDS)
    err = capfd.readouterr().err
    assert all(f'"overlay_id":"{i}"' in err for i in IDS)
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert sorted(a["overlay_id"] for a in record["alarms"]) == sorted(IDS)


def test_a_clone_that_is_not_at_origin_raises_no_alarm_inside_the_two_hours(
    home: Path, bus: FakeBus, tmp_path: Path
) -> None:
    pins = next(home.glob("*/.omnimarket-node-pins"))
    pins.write_text(pins.read_text(encoding="utf-8") + "# edited\n", encoding="utf-8")
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(minutes=70) for i in IDS})
    assert run_tick(home, state) == tick.EXIT_STALE_CLONE
    assert alarms(bus) == []


def test_a_broker_that_does_not_answer_the_load_still_alarms_the_stale_ids_by_name(
    home: Path,
    bus: FakeBus,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    async def down(*_: Any) -> Any:
        raise ConnectionError("broker unreachable")

    monkeypatch.setattr(tick, "_run", down)
    state = tmp_path / "state"
    seed(
        state,
        home,
        {
            "first_one": NOW - timedelta(minutes=70),
            "second_one": NOW - timedelta(hours=3),
            "third_one": NOW - timedelta(minutes=70),
        },
    )
    assert run_tick(home, state) == tick.EXIT_BUS
    assert alarmed_ids(bus) == ["second_one"]
    assert '"overlay_id":"second_one"' in capfd.readouterr().err
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert [a["overlay_id"] for a in record["alarms"]] == ["second_one"]


def test_a_run_the_overlay_refuses_still_alarms_the_stale_ids_by_name(
    home: Path,
    bus: FakeBus,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refused(*_: Any) -> Any:
        raise ValueError("the overlay home is unreadable")

    monkeypatch.setattr(tick, "_run", refused)
    state = tmp_path / "state"
    seed(state, home, {i: NOW - timedelta(hours=3) for i in IDS})
    assert run_tick(home, state) == tick.EXIT_REFUSED
    assert alarmed_ids(bus) == sorted(IDS)


# OMN-26636, measured 2026-12-22 on the lab: the last of 24 documents held a YAML date, which JSON cannot hold. The run
# published 23 of them, failed on the 24th as if the bus had failed and recorded none, so every tick of five minutes
# published the 23 again: 322 to 391 loads an hour in place of 46, and a setting written behind them waited up to 2 h 47 min.


@pytest.fixture
def whole_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The three-id home with a pins line for its second id too, so no id is refused by itself."""
    clone = clone_of(home)
    (clone / ".omnimarket-node-pins").write_text(
        "".join(f"{i} 0000 {MODEL}\n" for i in IDS), encoding="utf-8"
    )
    git(clone, "commit", "-q", "-am", "pins")
    git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(tick, "bring_clone_to_origin", lambda *_: None)
    monkeypatch.setattr(tick, "_utc_now", lambda: NOW)
    return home


def clone_of(home: Path) -> Path:
    return next(home.glob("*/.omnimarket-node-pins")).parent


class FailingBus(FakeBus):
    """A bus that refuses the load of one overlay, as a broker that goes away part way through a run does."""

    refuse: bytes | None = None

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> Any:
        if key is not None and key == self.refuse:
            raise ConnectionError("the broker went away")
        return await super().publish(topic, key, value)


@pytest.fixture
def failing_bus(monkeypatch: pytest.MonkeyPatch) -> FailingBus:
    fake = FailingBus()

    @asynccontextmanager
    async def opened(**_: Any) -> AsyncIterator[FakeBus]:
        yield fake

    monkeypatch.setattr(load_module, "open_lane_bus", opened)
    return fake


def test_a_run_the_bus_cuts_part_way_sends_only_the_rest_at_the_next_tick(
    whole_home: Path, failing_bus: FailingBus, tmp_path: Path
) -> None:
    state = tmp_path / "state"
    failing_bus.refuse = b"third_one"
    assert run_tick(whole_home, state) == tick.EXIT_BUS
    assert published_ids(failing_bus) == ["first_one", "second_one"]
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert [row["overlay_id"] for row in record["loaded"]] == [
        "first_one",
        "second_one",
    ]
    assert "ConnectionError" in record["refused"]
    failing_bus.refuse = None
    failing_bus.published.clear()
    assert run_tick(whole_home, state) == 0
    assert published_ids(failing_bus) == ["third_one"]


def test_an_overlay_the_loader_cannot_turn_into_a_record_is_refused_alone(
    whole_home: Path,
    failing_bus: FailingBus,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure of one document that nobody foresaw is that overlay's refusal, never the bus's failure."""
    real = OverlayHomeSource.read

    def read(self: OverlayHomeSource, overlay_id: str) -> Any:
        document, ref = real(self, overlay_id)
        if overlay_id == "second_one":
            held: Any = document
            held["schema_version"] = {1, 2}
            monkeypatch.setattr(
                "omnimarket.nodes.node_overlay_store_load_effect.handlers."
                "handler_overlay_store_load.HandlerOverlayStoreLoad._validate",
                staticmethod(lambda *_: None),
            )
        return document, ref

    monkeypatch.setattr(OverlayHomeSource, "read", read)
    state = tmp_path / "state"
    assert run_tick(whole_home, state) == tick.EXIT_REFUSED
    assert published_ids(failing_bus) == ["first_one", "third_one"]
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert sorted(record["refused_ids"]) == ["second_one"]
    assert "TypeError" in record["refused_ids"]["second_one"]
    # Nothing is sent again by the next tick but the refused one, which is refused again.
    failing_bus.published.clear()
    assert run_tick(whole_home, state) == tick.EXIT_REFUSED
    assert published_ids(failing_bus) == []


def test_a_yaml_date_reaches_the_store_as_its_text(whole_home: Path) -> None:
    clone = clone_of(whole_home)
    next(clone.glob("*/first_one/overlay.yaml")).write_text(
        "retire_on: 2027-01-31\n"
        "rows:\n  - {name: a, since: 2026-12-21T21:49:04+00:00}\n",
        encoding="utf-8",
    )
    document, _ = OverlayHomeSource(clone).read("first_one")
    assert document == {
        "retire_on": "2027-01-31",
        "rows": [{"name": "a", "since": "2026-12-21T21:49:04+00:00"}],
    }
    json.dumps(document)


def test_a_vocabulary_with_a_stamp_is_loaded_and_its_stored_form_satisfies_its_model(
    whole_home: Path, failing_bus: FailingBus, tmp_path: Path
) -> None:
    """The document that stopped the lab's loader: a register whose stamp YAML reads as a time."""
    vocabulary = "omnimarket.models.overlay_documents.model_registry_documents:ModelVocabularyOverlay"
    clone = clone_of(whole_home)
    next(clone.glob("*/third_one/overlay.yaml")).write_text(
        "schema_version: 1\ndeclared_at: 2026-11-22T00:55:00Z\nnames: [a, b]\n",
        encoding="utf-8",
    )
    pins = clone / ".omnimarket-node-pins"
    pins.write_text(
        pins.read_text(encoding="utf-8").replace(
            f"third_one 0000 {MODEL}", f"third_one 0000 {vocabulary}"
        ),
        encoding="utf-8",
    )
    git(clone, "commit", "-q", "-am", "vocabulary")
    git(clone, "update-ref", "refs/remotes/origin/main", "HEAD")
    assert run_tick(whole_home, tmp_path / "state") == 0
    assert published_ids(failing_bus) == IDS
    stored = json.loads(failing_bus.published[-1][2])["document"]
    assert stored["declared_at"] == "2026-11-22T00:55:00+00:00"
    ModelVocabularyOverlay.model_validate(stored)
    with pytest.raises(ValueError, match="neither a list of strings nor a stamp"):
        ModelVocabularyOverlay.model_validate({**stored, "declared_at": "soon"})
