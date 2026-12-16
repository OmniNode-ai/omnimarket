# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""`onex settings get` reads the snapshot topic to its end, and a set can refuse a value read from an older revision (OMN-24028).

Measured on the dev store 2026-12-15: four consecutive `get goal_scope_ticket_rule ticket_roots` reads answered revisions
38, 45, 56 and 52 (11,498 to 12,912 records delivered in the fixed 30 s window), while the store held revision 56. A fresh
consumer group replays the snapshot topic from the earliest offset and the overlay's newest record comes last, so a window
that ends part way answers with whichever older revision it reached. A lane that set a value computed from such a read
dropped 82 roots, because the set rebuilds its write on the newest record and cannot know the caller's value is old.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import TracebackType
from typing import Any

import pytest
from click.testing import CliRunner

from omnimarket.handlers import node_overlay_reader
from omnimarket.handlers.overlay_store import bus_opener
from omnimarket.handlers.overlay_store.store_bus_snapshot import BusSnapshotOverlayStore
from omnimarket.handlers.settings import settings_cli
from omnimarket.handlers.settings.settings_cli import settings_group
from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
from omnimarket.nodes.node_overlay_setting_set_effect import runtime_overlay_setting_set
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingBaseRevisionStaleError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    KEY_OWNER,
    LOADED_TOPIC,
    OVERLAY_ID,
    Loopback,
)

pytestmark = pytest.mark.unit

RULE = "goal_scope_ticket_rule"
FIXED_WINDOW_S = 0.05
NEWEST_AFTER_S = 0.3
OLDER_ROOTS = [f"OMN-{n}" for n in range(1, 226)]
NEWEST_ROOTS = [f"OMN-{n}" for n in range(1, 317)]


class _Message:
    def __init__(self, value: bytes) -> None:
        self.value = value


def _record(revision: int, roots: list[str], loaded_at: datetime) -> bytes:
    return json.dumps(
        {
            "overlay_id": RULE,
            "digest": f"d{revision}",
            "revision": revision,
            "loaded_at": loaded_at.isoformat(),
            "source_ref": f"{RULE}@store",
            "document": {"ticket_roots": roots},
        }
    ).encode()


class _ReplayBus:
    """A snapshot replay: an older revision at once, the newest only after the fixed window has ended."""

    async def __aenter__(self) -> _ReplayBus:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Any],
        group_id: str,
        **_extra: Any,
    ) -> Callable[[], Any]:
        now = datetime.now(UTC)
        await on_message(_Message(_record(53, OLDER_ROOTS, now - timedelta(days=3))))

        async def later() -> None:
            await asyncio.sleep(NEWEST_AFTER_S)
            await on_message(_Message(_record(56, NEWEST_ROOTS, now)))

        task = asyncio.ensure_future(later())

        async def stop() -> None:
            task.cancel()

        return stop


async def _no_release(_bus: Any, _group_id: str) -> None:
    return None


def _get(
    monkeypatch: pytest.MonkeyPatch,
    *args: str,
    idle_stop_s: float,
    tail_max_age_s: float = 7200.0,
) -> str:
    monkeypatch.setattr(
        node_overlay_reader,
        "load_structured_overlay",
        lambda *_a, **_kw: ModelOverlayStoreLoadOverlay(
            bus="kafka", bus_lane="dev", loaded_by="t"
        ),
    )
    monkeypatch.setattr(bus_opener, "open_lane_bus", lambda **_kw: _ReplayBus())
    monkeypatch.setattr(bus_opener, "workspace_root", lambda _env: None)
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.group_release.release_consumer_group",
        _no_release,
    )
    contract = runtime_overlay_setting_set._contract()
    contract["config"].update(
        read_window_s=FIXED_WINDOW_S,
        read_idle_stop_s=idle_stop_s,
        read_max_window_s=5.0,
        read_tail_max_age_s=tail_max_age_s,
    )
    monkeypatch.setattr(runtime_overlay_setting_set, "_contract", lambda: contract)
    settings_cli._LOOP = None
    result = CliRunner().invoke(
        settings_group, ["get", RULE, "ticket_roots", *args], obj={}
    )
    assert result.exit_code == 0, result.output
    return result.output


def test_get_reads_the_replay_to_its_end_and_answers_the_newest_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = _get(monkeypatch, idle_stop_s=0.5)
    assert json.loads(out) == NEWEST_ROOTS


def test_get_with_revision_names_the_revision_it_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = _get(monkeypatch, "--with-revision", idle_stop_s=0.5)
    assert json.loads(out) == {"revision": 56, "value": NEWEST_ROOTS}


def test_get_positive_control_a_fixed_window_answers_the_older_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The same replay read with the old fixed window (no idle stop) ends before the newest record: the defect as measured.
    out = _get(monkeypatch, "--with-revision", idle_stop_s=0.0)
    assert json.loads(out) == {"revision": 53, "value": OLDER_ROOTS}


def test_a_pause_part_way_through_the_replay_is_not_taken_as_its_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The broker goes quiet for longer than the idle stop after the three-day-old record: the read listens on, because
    # the newest record it holds is older than the tail bound, and reaches the newest revision.
    out = _get(monkeypatch, "--with-revision", idle_stop_s=0.1)
    assert json.loads(out) == {"revision": 56, "value": NEWEST_ROOTS}


def test_a_pause_positive_control_without_the_tail_bound_ends_on_the_older_revision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The same pause with no tail bound is taken as the end of the log: revision 33 of 56 as measured, here 53.
    out = _get(monkeypatch, "--with-revision", idle_stop_s=0.1, tail_max_age_s=0.0)
    assert json.loads(out) == {"revision": 53, "value": OLDER_ROOTS}


def test_get_reads_with_the_contracts_idle_stop_and_bound() -> None:
    config = runtime_overlay_setting_set._contract()["config"]
    assert float(config["read_tail_max_age_s"]) > 0
    assert float(config["read_idle_stop_s"]) > 0
    assert float(config["read_max_window_s"]) >= float(config["read_window_s"])


def test_set_hands_the_expected_revision_to_the_setter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[list[str]] = []

    def fake_main(argv: list[str]) -> int:
        seen.append(argv)
        return 0

    monkeypatch.setattr(settings_cli, "_set_main", fake_main)
    monkeypatch.setattr(settings_cli, "write_back_overlay_file", lambda *_a, **_k: None)
    result = CliRunner().invoke(
        settings_group,
        [
            "set",
            RULE,
            "ticket_roots",
            '["OMN-1"]',
            "--actor",
            "a",
            "--expect-revision",
            "56",
        ],
    )
    assert result.exit_code == 0, result.output
    assert seen[0][-2:] == ["--expect-revision", "56"]


def _request(
    expected: int | None, value: str = "owner-b"
) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest(
        overlay_id=OVERLAY_ID,
        key=KEY_OWNER,
        value=value,
        actor="a",
        expected_revision=expected,
    )


@pytest.mark.asyncio
async def test_a_set_on_the_revision_it_names_commits() -> None:
    loop = Loopback()
    await loop.seed()
    held = loop.snapshot()["revision"]
    result = await loop.handler().handle(_request(held))
    assert result.revision == held + 1


@pytest.mark.asyncio
async def test_a_set_read_from_an_older_revision_is_refused_and_publishes_nothing() -> (
    None
):
    loop = Loopback()
    await loop.seed()
    held = loop.snapshot()["revision"]
    with pytest.raises(SettingBaseRevisionStaleError):
        await loop.handler().handle(_request(held - 1))
    assert [t for t, _k, _v in loop.sequence if t == LOADED_TOPIC] == []


@pytest.mark.asyncio
async def test_two_sets_read_from_one_revision_the_second_is_refused_not_rebuilt() -> (
    None
):
    # Both read revision N; the first commits N+1. Without an expected revision the second would be built again on N+1
    # and its value (computed from N) would undo the first; with one it is refused and the first value stands.
    loop = Loopback(gate_first_reads=2)
    await loop.seed()
    held = loop.snapshot()["revision"]
    results = await asyncio.gather(
        loop.handler(write_ids=["w-1"]).handle(_request(held, "owner-b")),
        loop.handler(write_ids=["w-2"]).handle(_request(held, "owner-c")),
        return_exceptions=True,
    )
    refused = [r for r in results if isinstance(r, SettingBaseRevisionStaleError)]
    assert len(refused) == 1
    assert loop.refreshes == 0
    final = await loop.store.read_current(OVERLAY_ID)
    assert final is not None
    assert final["revision"] == held + 1
    assert len(loop.store.audit_write_ids) == 1


class _OldOnlyBus(_ReplayBus):
    """A topic whose every record is older than the tail bound: the read must still end, at the bound."""

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Any],
        group_id: str,
        **_extra: Any,
    ) -> Callable[[], Any]:
        old = datetime.now(UTC) - timedelta(days=3)
        await on_message(_Message(_record(53, OLDER_ROOTS, old)))

        async def stop() -> None:
            return None

        return stop


@pytest.mark.asyncio
async def test_a_topic_with_no_recent_record_is_read_to_the_bound_and_answers() -> None:
    store = BusSnapshotOverlayStore(
        open_bus=_OldOnlyBus,
        topic="t",
        group_prefix="g",
        window_s=0.05,
        idle_stop_s=0.05,
        max_window_s=0.4,
        tail_max_age_s=60.0,
        group_deleter=_no_release,
    )
    started = asyncio.get_running_loop().time()
    record = await store.read_current(RULE)
    elapsed = asyncio.get_running_loop().time() - started
    assert record is not None
    assert record["revision"] == 53
    assert 0.35 <= elapsed < 2.0


class _NaiveTimeBus(_ReplayBus):
    """A record whose loaded_at carries no offset (a review of this change asked what the tail age does with one)."""

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[Any], Any],
        group_id: str,
        **_extra: Any,
    ) -> Callable[[], Any]:
        naive = datetime.now(UTC).replace(tzinfo=None)
        await on_message(_Message(_record(56, NEWEST_ROOTS, naive)))

        async def stop() -> None:
            return None

        return stop


@pytest.mark.asyncio
async def test_a_record_time_with_no_offset_is_read_as_utc_for_the_tail_age() -> None:
    store = BusSnapshotOverlayStore(
        open_bus=_NaiveTimeBus,
        topic="t",
        group_prefix="g",
        window_s=0.05,
        idle_stop_s=0.05,
        max_window_s=2.0,
        tail_max_age_s=60.0,
        group_deleter=_no_release,
    )
    started = asyncio.get_running_loop().time()
    record = await store.read_current(RULE)
    assert record is not None
    assert record["revision"] == 56
    # The recent record ends the read at the quiet spell, not at the bound.
    assert asyncio.get_running_loop().time() - started < 1.0
