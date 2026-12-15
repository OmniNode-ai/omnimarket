# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27601 AC1 to AC3: the pull door reads the caller's own commands from the bus, from a cursor.

First drafted by a local model through `onex delegate` (run fecce7e5-ee9b-4709-9ec3-960c92676f1f), then corrected.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from omnibase_core.models.contracts.model_ingest_contract import compute_event_id

from tests.nodes.node_gateway_batch_ingest_effect.fakes import T1, T2, mint
from tests.nodes.node_gateway_batch_pull_effect.fakes import (
    OTHER_TOPIC,
    SETTINGS,
    TOPIC,
    Bus,
    attached_bus,
    door,
    pull,
)


async def _with_commands(count: int, to: str = "edge-1") -> Bus:
    bus = await attached_bus()
    for number in range(count):
        await bus.send(T1, f"c{number}".encode(), to=to)
    return bus


# --- AC1: the next records after the cursor -------------------------------------------------------------------------


async def test_gateway_command_pull_from_cursor_pages_in_order_and_ends_with_204() -> (
    None
):
    app = await door(await _with_commands(5))
    first = await pull(app, max_records=2)
    second = await pull(app, max_records=2, cursor=first.cursor)
    third = await pull(app, max_records=2, cursor=second.cursor)
    assert [first.status, second.status, third.status] == [200, 200, 200]
    assert first.values + second.values + third.values == [
        b"c0",
        b"c1",
        b"c2",
        b"c3",
        b"c4",
    ]
    done = await pull(app, max_records=2, cursor=third.cursor)
    assert (done.status, done.raw) == (204, b"")


async def test_gateway_command_pull_from_cursor_repeats_a_page_that_was_not_confirmed() -> (
    None
):
    app = await door(await _with_commands(4))
    first = await pull(app, max_records=2)
    once = await pull(app, max_records=2, cursor=first.cursor)
    again = await pull(app, max_records=2, cursor=first.cursor)
    assert once.values == [b"c2", b"c3"]
    assert again.raw == once.raw


async def test_gateway_command_pull_from_cursor_returns_a_record_that_lands_during_the_wait() -> (
    None
):
    bus = await _with_commands(1)
    app = await door(bus)
    caught_up = (await pull(app)).cursor
    waiting = asyncio.create_task(pull(app, cursor=caught_up, wait=5))
    await asyncio.sleep(0.05)
    assert not waiting.done()
    await bus.send(T1, b"late", to="edge-1")
    answer = await asyncio.wait_for(waiting, 2)
    assert (answer.status, answer.values) == (200, [b"late"])


async def test_gateway_command_pull_from_cursor_carries_the_shared_ingest_record() -> (
    None
):
    bus = await attached_bus()
    await bus.send(T1, b"\x00raw", to="edge-1", topic=OTHER_TOPIC, key=b"k")
    [record] = (await pull(await door(bus))).body["records"]
    assert set(record) == {"event_id", "topic", "key", "headers", "value"}
    assert record["topic"] == OTHER_TOPIC
    assert record["headers"]["destination"] == "edge-1"
    assert record["event_id"] == compute_event_id(
        OTHER_TOPIC,
        b"k",
        b"\x00raw",
        {name: text.encode() for name, text in record["headers"].items()},
    )


async def test_gateway_command_pull_from_cursor_reads_every_declared_topic() -> None:
    bus = await attached_bus()
    await bus.send(T1, b"one", to="edge-1", topic=TOPIC)
    await bus.send(T1, b"two", to="edge-1", topic=OTHER_TOPIC)
    app = await door(bus)
    first = await pull(app, max_records=1)
    second = await pull(app, max_records=1, cursor=first.cursor)
    assert sorted(first.values + second.values) == [b"one", b"two"]
    assert (await pull(app, cursor=second.cursor)).status == 204


async def test_gateway_command_pull_from_cursor_bounds_a_page_by_bytes_and_still_moves() -> (
    None
):
    bus = await attached_bus()
    for value in (b"x" * 900, b"y" * 900):
        await bus.send(T1, value, to="edge-1")
    app = await door(bus, max_response_bytes=100)
    first = await pull(app)
    second = await pull(app, cursor=first.cursor)
    assert first.values == [b"x" * 900]
    assert second.values == [b"y" * 900]


# --- AC2: a restart changes nothing ----------------------------------------------------------------------------------


async def test_gateway_command_pull_survives_restart_the_same_cursor_gives_the_same_records() -> (
    None
):
    bus = await _with_commands(4)
    before = await door(bus)
    cursor = (await pull(before, max_records=1)).cursor
    expected = await pull(before, cursor=cursor)
    del before
    after = await door(bus)
    answer = await pull(after, cursor=cursor)
    assert answer.values == [b"c1", b"c2", b"c3"]
    assert answer.raw == expected.raw


async def test_gateway_command_pull_survives_restart_and_delivers_what_was_sent_while_down() -> (
    None
):
    bus = await _with_commands(1)
    cursor = (await pull(await door(bus))).cursor
    await bus.send(T1, b"while-down", to="edge-1")
    assert (await pull(await door(bus), cursor=cursor)).values == [b"while-down"]


# --- AC3: nobody else's records --------------------------------------------------------------------------------------


async def test_gateway_command_pull_isolation_returns_only_this_tenant_and_this_machine() -> (
    None
):
    bus = await attached_bus()
    await bus.session(T2, "edge-1")  # another tenant's machine with the same name
    await bus.send(T2, b"other-tenant", to="edge-1")
    await bus.send(T1, b"other-machine", to="edge-2")
    await bus.send(T1, b"unaddressed", to=None)
    await bus.send(T1, b"longer-name", to="edge-10")
    await bus.send(T1, b"mine", to="edge-1")
    app = await door(bus)
    assert (await pull(app)).values == [b"mine"]
    assert (await pull(app, "edge-2")).values == [b"other-machine"]
    assert (await pull(app, tenant_id=T2)).values == [b"other-tenant"]


async def test_gateway_command_pull_isolation_refuses_a_machine_of_another_tenant_as_an_unknown_one() -> (
    None
):
    bus = await attached_bus()
    await bus.send(T2, b"theirs", to="edge-b")
    app = await door(bus)
    foreign = await pull(app, "edge-b")
    unknown = await pull(app, "edge-nobody")
    assert (foreign.status, foreign.body) == (403, {"error": "runtime-not-in-tenant"})
    assert (unknown.status, unknown.raw) == (foreign.status, foreign.raw)


@pytest.mark.parametrize("ended", ["DETACHED", "REVOKED", "EXPIRED", "QUARANTINED"])
async def test_gateway_command_pull_isolation_refuses_a_machine_whose_session_ended(
    ended: str,
) -> None:
    bus = await _with_commands(1)
    app = await door(bus)
    assert (await pull(app)).status == 200
    await bus.session(T1, "edge-1", ended)
    assert (await pull(app)).status == 403
    await bus.session(T1, "edge-1", "ATTACHED")
    assert (await pull(app)).status == 200


async def test_gateway_command_pull_isolation_refuses_a_machine_not_seen_in_the_window() -> (
    None
):
    bus = await Bus().start()
    long_ago = datetime.now(UTC) - timedelta(seconds=SETTINGS.attached_window_s + 5)
    await bus.session(T1, "edge-1", at=long_ago)
    assert (await pull(await door(bus))).status == 403


async def test_gateway_command_pull_isolation_refuses_a_cursor_of_another_tenant_or_machine() -> (
    None
):
    bus = await _with_commands(2)
    await bus.send(T1, b"two", to="edge-2")
    await bus.send(T2, b"b", to="edge-b")
    app = await door(bus)
    theirs = (await pull(app, "edge-b", tenant_id=T2)).cursor
    sibling = (await pull(app, "edge-2")).cursor
    for cursor in (theirs, sibling, "not-a-cursor", "e30", "é", ""):
        answer = await pull(app, cursor=cursor)
        assert (answer.status, answer.body) == (422, {"error": "cursor-invalid"})


async def test_gateway_command_pull_isolation_ignores_a_topic_a_cursor_names_by_itself() -> (
    None
):
    """A cursor is the caller's text: naming another tenant's topic in it reads nothing more."""
    from omnimarket.nodes.node_gateway_batch_pull_effect.cursor import (
        ModelPullCursor,
        encode_cursor,
    )

    bus = await attached_bus()
    await bus.send(T2, b"theirs", to="edge-1")
    forged = encode_cursor(
        ModelPullCursor(
            tenant_id=T1,
            runtime_id="edge-1",
            next_offsets={f"tenant-b.{TOPIC}": {0: 0}, SETTINGS.session_topic: {0: 0}},
        )
    )
    assert (await pull(await door(bus), cursor=forged)).status == 204


async def test_gateway_command_pull_isolation_moves_past_other_machines_records() -> (
    None
):
    """More of another machine's records than one scan reads must not hide this machine's, nor be read again forever."""
    bus = await _with_commands(7, to="edge-2")
    app = await door(bus, scan_records=3)
    cursor = None
    for _ in range(3):
        answer = await pull(app, cursor=cursor)
        assert (answer.status, answer.body["records"]) == (200, [])
        assert answer.cursor != cursor
        cursor = answer.cursor
    assert (await pull(app, cursor=cursor)).status == 204
    await bus.send(T1, b"mine", to="edge-1")
    assert (await pull(app, cursor=cursor)).values == [b"mine"]
    # With a wait, one call reads past all of them.
    assert (await pull(app, wait=2)).values == [b"mine"]


async def test_gateway_command_pull_isolation_binds_the_tenant_as_the_ingest_door_does() -> (
    None
):
    app = await door(await _with_commands(1))
    stolen_slug = await pull(app, bearer=mint(tenant_id=T2, slug="a"))
    assert (stolen_slug.status, stolen_slug.body) == (
        403,
        {"error": "tenant-binding-mismatch"},
    )
    unsigned = await pull(app, bearer="x.y.z")
    assert (unsigned.status, unsigned.body) == (401, {"error": "token-malformed"})
    absent = await pull(app, bearer="")
    assert (absent.status, absent.body) == (401, {"error": "authorization-missing"})
    assert json.loads(absent.raw) == {"error": "authorization-missing"}
