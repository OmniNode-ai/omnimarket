# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's live approval is written by the settings command, by revision (OMN-28562).

The expected answers are written by hand from the ticket's criterion. The store is the in-memory store behind the
loopback projection, and the reader and claim are the closer's own.
"""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    HandlerOverlaySettingSet,
    OverlaySettingSetRefusedError,
    SettingBaseDigestMismatchError,
    SettingBaseRevisionStaleError,
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_claim import (
    CloseClaimRefusedError,
    claim_close,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_strict_approval import (
    StrictApprovalReader,
    decide_strict_approval,
)
from tests.unit.nodes.node_projection_overlay_store.support import (
    SET_TOPIC,
    SNAPSHOT_TOPIC,
    Loopback,
)

pytestmark = pytest.mark.unit

RECORD = "sprint_closer_live_approval"
TICKET = "OMN-123"
OTHER = "OMN-456"
ACTOR = "person-a"
UNTIL = "2099-01-01T00:00:00Z"
CLAIMED_AT = "2026-01-01T00:00:00+00:00"


def approved() -> dict[str, Any]:
    return {"state": "approved", "valid_until": UNTIL}


def held(state: str, **more: Any) -> dict[str, Any]:
    """An entry carrying a whole claim, as the closer stores it."""
    return {
        "state": state,
        "valid_until": UNTIL,
        "grant_revision": 1,
        "run_id": "run-a",
        "claim_write_id": "write-a",
        "claimed_at": CLAIMED_AT,
        "limits_revision": 1,
        **more,
    }


def document(entries: dict[str, Any], *tickets: str) -> dict[str, Any]:
    return {"approved_ticket_ids": list(tickets or entries), "entries": entries}


def wired(**more: Any) -> tuple[HandlerOverlaySettingSet, Loopback]:
    loop = Loopback()
    return loop.handler(clock=lambda: datetime.now(UTC), **more), loop


def request(value: Any = None, **more: Any) -> ModelOverlaySettingSetRequest:
    values: dict[str, Any] = {
        "overlay_id": RECORD,
        "key": "document",
        "actor": ACTOR,
        **more,
    }
    if not values.get("remove"):
        values["value"] = value
    return ModelOverlaySettingSetRequest.model_validate(values)


async def stored(loop: Loopback) -> Any:
    return copy.deepcopy(await loop.store.read_current(RECORD))


async def seeded(entries: dict[str, Any]) -> tuple[HandlerOverlaySettingSet, Loopback]:
    """A record holding ``entries`` at revision 1, put there below the command (claims are the closer's writes)."""
    handler, loop = wired()
    await handler.handle(
        request(document({name: approved() for name in entries}), expected_revision=0)
    )
    record = await stored(loop)
    record["document"] = document(copy.deepcopy(entries))
    loop.store._records[RECORD] = record
    loop.seed_snapshot(record)
    loop.sequence.clear()
    loop.reads = 0
    return handler, loop


def published(loop: Loopback) -> list[Any]:
    return [value for topic, _key, value in loop.sequence if topic == SET_TOPIC]


async def assert_refused(
    loop: Loopback,
    handler: HandlerOverlaySettingSet,
    change: ModelOverlaySettingSetRequest,
    error: type[Exception] = SettingValueInvalidError,
) -> str:
    before = await stored(loop)
    with pytest.raises(error) as refusal:
        await handler.handle(change)
    assert published(loop) == []
    assert await stored(loop) == before
    return str(refusal.value)


async def test_approval_entry_is_written_by_revision_from_no_record() -> None:
    handler, loop = wired()
    first = await handler.handle(
        request(document({TICKET: approved()}), expected_revision=0)
    )
    assert first.revision == 1
    record = await stored(loop)
    # The list and its entry appear in the same revision.
    assert record["document"] == document({TICKET: approved()})
    second = await handler.handle(
        request(
            document({TICKET: approved(), OTHER: approved()}),
            expected_revision=first.revision,
        )
    )
    assert second.revision == 2
    assert set((await stored(loop))["document"]["entries"]) == {TICKET, OTHER}


@pytest.mark.parametrize(
    "change",
    [
        {"value": document({TICKET: approved()})},
        {"value": document({TICKET: approved()}), "expected_digest": "a" * 8},
        {"remove": True},
        {"remove": True, "expected_digest": "a" * 8},
    ],
    ids=["set", "set-digest-only", "remove", "remove-digest-only"],
)
async def test_approval_entry_is_written_by_revision_only_never_without_one(
    change: dict[str, Any],
) -> None:
    handler, loop = wired()
    with pytest.raises(OverlaySettingSetRefusedError) as refusal:
        await handler.handle(request(**change))
    assert loop.reads == 0
    assert published(loop) == []
    assert f"onex settings get {RECORD} document --with-revision" in str(refusal.value)


@pytest.mark.parametrize("key", ["approved_ticket_ids", "entries"])
@pytest.mark.parametrize("remove", [False, True])
async def test_approval_entry_is_written_by_revision_never_one_key_alone(
    key: str, remove: bool
) -> None:
    handler, loop = await seeded({TICKET: held("sending")})
    change = request([TICKET], key=key, remove=remove)
    await assert_refused(loop, handler, change, SettingNotDeclaredError)
    assert loop.reads == 0


async def test_approval_entry_is_written_by_revision_an_old_one_is_refused() -> None:
    handler, loop = await seeded({TICKET: approved()})
    await assert_refused(
        loop,
        handler,
        request(document({TICKET: approved(), OTHER: approved()}), expected_revision=0),
        SettingBaseRevisionStaleError,
    )


async def test_approval_entry_is_written_by_revision_and_digest_still_guards() -> None:
    handler, loop = await seeded({TICKET: approved()})
    await assert_refused(
        loop,
        handler,
        request(
            document({TICKET: approved()}),
            expected_revision=1,
            expected_digest="0" * 8,
        ),
        SettingBaseDigestMismatchError,
    )


async def test_approval_entry_is_written_by_revision_after_a_claim_landed() -> None:
    handler, loop = wired()
    await handler.handle(request(document({TICKET: approved()}), expected_revision=0))
    await claim_close(
        loop.store,
        ticket_id=TICKET,
        run_id="run-a",
        write_id=str(uuid4()),
        now=datetime.now(UTC),
        limits_revision=1,
    )
    claimed = await stored(loop)
    loop.sequence.clear()
    loop.reads = 0
    # The person's read is older than the claim: the store refuses the write and it is not built again.
    with pytest.raises(SettingBaseRevisionStaleError):
        await handler.handle(
            request(document({TICKET: approved()}), expected_revision=1)
        )
    assert loop.reads == 1
    assert await stored(loop) == claimed


@pytest.mark.parametrize("state", ["claimed", "sending"])
@pytest.mark.parametrize(
    "proposal",
    [
        "omitted",
        "no-entries-key",
        "empty-entries",
        "approved",
        "run",
        "number-form",
        "time-form",
        "used",
    ],
)
async def test_approval_entry_is_written_by_revision_and_a_claim_in_use_stands(
    state: str, proposal: str
) -> None:
    handler, loop = await seeded({TICKET: held(state)})
    changed = {
        "approved": approved(),
        "run": held(state, run_id="run-b"),
        "number-form": held(state, grant_revision=1.0),
        "time-form": held(state, claimed_at="2026-01-01T00:00:00Z"),
        "used": held("used"),
    }
    if proposal == "omitted":
        value = document({OTHER: approved()})
    elif proposal == "no-entries-key":
        value = {"approved_ticket_ids": [TICKET]}
    elif proposal == "empty-entries":
        value = {"approved_ticket_ids": [TICKET], "entries": {}}
    else:
        value = document({TICKET: changed[proposal]})
    message = await assert_refused(loop, handler, request(value, expected_revision=1))
    assert TICKET in message
    assert state in message


@pytest.mark.parametrize("state", ["claimed", "sending", "used"])
async def test_approval_entry_is_written_by_revision_and_no_claim_is_made_up(
    state: str,
) -> None:
    handler, loop = wired()
    with pytest.raises(SettingValueInvalidError) as refusal:
        await handler.handle(
            request(document({TICKET: held(state)}), expected_revision=0)
        )
    assert TICKET in str(refusal.value)
    assert state in str(refusal.value)
    assert published(loop) == []
    assert await loop.store.read_current(RECORD) is None


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (approved(), held("claimed")),
        (approved(), held("used")),
        (held("used"), held("used", run_id="run-b")),
        (held("used"), held("sending")),
    ],
    ids=["approved-claimed", "approved-used", "used-used", "used-sending"],
)
async def test_approval_entry_is_written_by_revision_in_state_approved_only(
    before: dict[str, Any], after: dict[str, Any]
) -> None:
    handler, loop = await seeded({TICKET: before})
    await assert_refused(
        loop, handler, request(document({TICKET: after}), expected_revision=1)
    )


@pytest.mark.parametrize("sent", ["not_sent", "answered"])
async def test_approval_entry_is_written_by_revision_over_an_ended_used_one(
    sent: str,
) -> None:
    handler, loop = await seeded({TICKET: held("used", request=sent)})
    result = await handler.handle(
        request(document({TICKET: approved()}), expected_revision=1)
    )
    assert result.revision == 2
    assert (await stored(loop))["document"]["entries"][TICKET] == approved()


@pytest.mark.parametrize("sent", ["not_sent", "answered"])
async def test_approval_entry_is_written_by_revision_and_an_ended_one_is_removed(
    sent: str,
) -> None:
    handler, loop = await seeded({TICKET: held("used", request=sent)})
    await handler.handle(request(document({OTHER: approved()}), expected_revision=1))
    assert set((await stored(loop))["document"]["entries"]) == {OTHER}


@pytest.mark.parametrize("sent", [None, "maybe_sent"])
@pytest.mark.parametrize("proposal", ["replaced", "removed"])
async def test_approval_entry_is_written_by_revision_never_over_one_that_may_have_sent(
    sent: str | None, proposal: str
) -> None:
    more = {} if sent is None else {"request": sent}
    handler, loop = await seeded({TICKET: held("used", **more)})
    value = document(
        {TICKET: approved()} if proposal == "replaced" else {OTHER: approved()}
    )
    message = await assert_refused(loop, handler, request(value, expected_revision=1))
    assert TICKET in message
    assert "used" in message


@pytest.mark.parametrize("state", ["claimed", "sending", "used"])
async def test_approval_entry_is_written_by_revision_beside_one_kept_as_stored(
    state: str,
) -> None:
    kept = held(state)
    handler, loop = await seeded({TICKET: kept})
    value = document({TICKET: kept, OTHER: approved()})
    await handler.handle(request(value, expected_revision=1))
    written = (await stored(loop))["document"]["entries"]
    assert written[TICKET] == kept
    assert type(written[TICKET]["grant_revision"]) is int
    assert written[TICKET]["claimed_at"] == CLAIMED_AT
    assert written[OTHER] == approved()


@pytest.mark.parametrize(
    "entry",
    [
        {"state": "approved", "valid_until": UNTIL, "run_id": "run-a"},
        {"state": "approved", "valid_until": "2099-01-01T00:00:00"},
    ],
    ids=["half-a-claim", "time-without-zone"],
)
async def test_approval_entry_is_written_by_revision_only_when_well_formed(
    entry: dict[str, Any],
) -> None:
    handler, loop = wired()
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(document({TICKET: entry}), expected_revision=0))
    assert published(loop) == []


async def test_approval_entry_is_written_by_revision_however_old_the_record() -> None:
    handler, loop = wired()
    await handler.handle(request(document({TICKET: approved()}), expected_revision=0))
    later = loop.handler(
        clock=lambda: datetime.now(UTC) + timedelta(days=30), write_ids=["later"]
    )
    result = await later.handle(
        request(document({TICKET: approved()}), expected_revision=1)
    )
    assert result.revision == 2


async def test_approval_entry_is_written_by_revision_once_across_a_lost_reply() -> None:
    loop = Loopback(drop_replies=1)
    handler = loop.handler(clock=lambda: datetime.now(UTC), reply_timeout_s=0.2)
    result = await handler.handle(
        request(document({TICKET: approved()}), expected_revision=0)
    )
    assert result.revision == 1
    assert len(loop.delivered) == 2
    assert len({write["write_id"] for write in loop.delivered}) == 1
    assert (await stored(loop))["revision"] == 1


async def test_approval_entry_is_written_by_revision_and_claimed_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, loop = wired()
    await handler.handle(request(document({TICKET: approved()}), expected_revision=0))
    # The settings topic as the projection published it, through the closer's own decision.
    from_topic = decide_strict_approval(loop.topics[SNAPSHOT_TOPIC], SNAPSHOT_TOPIC)
    assert from_topic.approved_ticket_ids == (TICKET,)
    assert from_topic.revision == 1
    assert from_topic.entries[TICKET].state.value == "approved"
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_a, **_k: loop.store,
    )
    reading = StrictApprovalReader()()
    assert reading.unread_reason is None
    assert reading.revision == 1
    claim_values: dict[str, Any] = {
        "ticket_id": TICKET,
        "limits_revision": 1,
        "now": datetime.now(UTC),
    }
    claim = await claim_close(
        loop.store, run_id="run-a", write_id=str(uuid4()), **claim_values
    )
    assert claim.grant_revision == 1
    with pytest.raises(CloseClaimRefusedError):
        await claim_close(
            loop.store, run_id="run-b", write_id=str(uuid4()), **claim_values
        )
    assert (await stored(loop))["document"]["entries"][TICKET]["run_id"] == "run-a"
