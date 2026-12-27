# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A live run of the closer writes only for a ticket that the stored approval names (OMN-28496).

The expected answers come from the ticket's requirements. Only things that exist without the change are imported, so
without it the cases fail on the writes themselves.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest
from omnimarket.nodes.node_sprint_closer_effect import runtime_sprint_closer
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LiveSprintCloserSources,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    ModelSprintCloserPlan,
    ModelTicketOutcome,
)
from omnimarket.nodes.node_sprint_closer_effect.runtime_sprint_closer import (
    build_plan,
    load_config,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    OWNER,
    AllowingCloseout,
    Dod,
    Linear,
    linear_client,
    one_criterion,
    passing,
)
from tests.nodes.node_sprint_closer_effect.test_exclusions_from_host_copy_omn28320 import (
    _host_root,
    _write_keep_list,
    _write_record,
)

pytestmark = pytest.mark.unit

RECORD = "sprint_closer_live_approval"
TICKET = "OMN-123"
BOTH_WRITES = ["transition", "comment"]


class Store:
    """The settings store as the closer reads it. ``document`` None is no record; ``answers`` False is no answer."""

    def __init__(self, document: object = None) -> None:
        self.document = document
        self.answers = True
        self.reads: list[str] = []

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        self.reads.append(overlay_id)
        if not self.answers:
            raise ConnectionError("no answer")
        if self.document is None:
            return None
        return {"document": self.document}

    def withdraw(self) -> None:
        self.document = None


def approving(*tickets: str) -> Store:
    return Store({"approved_ticket_ids": list(tickets)})


def declare(monkeypatch: pytest.MonkeyPatch, store: Store | None) -> None:
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_a, **_k: store,
    )


class JudgedThen(AllowingCloseout):
    """The closeout decision, with something that happens while the ticket is being judged."""

    def __init__(self, meanwhile: Callable[[], None]) -> None:
        self.meanwhile = meanwhile

    def ask(self, **facts: object) -> Any:
        self.meanwhile()
        return super().ask(**facts)


def run(
    tracker: Linear,
    state_dir: Path,
    *,
    ticket_id: str = TICKET,
    dry_run: bool = False,
    closeout: AllowingCloseout | None = None,
) -> ModelTicketOutcome:
    sources = LiveSprintCloserSources(
        linear=linear_client(tracker, state_dir),
        dod=cast(Any, Dod(passing())),
        closeout=closeout or AllowingCloseout(),
    )
    plan = ModelSprintCloserPlan(
        project_id="p",
        owner_assignees=(OWNER,),
        actor="test (none)",
        dry_run=dry_run,
        trigger="test",
    )
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER)
        return sources.run_ticket(plan, ticket_id)


def assert_untouched(tracker: Linear, outcome: ModelTicketOutcome, why: str) -> None:
    assert tracker.writes == []
    assert tracker.comments == []
    assert tracker.state == "In Review"
    assert outcome.state_set is None
    assert not outcome.commented
    assert getattr(outcome, "write_refusal", None) == why


def test_live_write_needs_named_approval_and_writes_for_the_named_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, approving("OMN-9", TICKET))
    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path)
    assert tracker.writes == BOTH_WRITES
    assert outcome.state_set == "Done"
    assert outcome.commented
    assert getattr(outcome, "write_refusal", "absent") is None


@pytest.mark.parametrize(
    ("store", "ticket_id", "why"),
    [
        (Store(), TICKET, "no_approval"),
        (approving(), TICKET, "approval_empty"),
        (approving("OMN-2"), TICKET, "approval_names_another_ticket"),
        (approving("OMN-1234"), "OMN-123", "approval_only_contains_the_number"),
        (approving("OMN-123"), "OMN-1234", "approval_names_another_ticket"),
        (approving("OMN-1234"), "OMN-12345", "approval_names_another_ticket"),
        (approving("123"), TICKET, "approval_only_contains_the_number"),
        (approving("omn-123"), TICKET, "approval_only_contains_the_number"),
        (
            approving("close OMN-123 please"),
            TICKET,
            "approval_only_contains_the_number",
        ),
    ],
    ids=[
        "no-record",
        "empty-list",
        "another-ticket",
        "longer-number",
        "shorter-number",
        "five-digits-beside-four",
        "bare-number",
        "other-letter-case",
        "inside-text",
    ],
)
def test_live_write_needs_named_approval(
    store: Store,
    ticket_id: str,
    why: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declare(monkeypatch, store)
    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path, ticket_id=ticket_id)
    assert_untouched(tracker, outcome, why)


def test_live_write_needs_named_approval_for_a_comment_on_a_held_ticket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, approving("OMN-2"))
    tracker = Linear(one_criterion(), assignee="Someone Else")
    outcome = run(tracker, tmp_path)
    assert_untouched(tracker, outcome, "approval_names_another_ticket")


def test_live_write_needs_named_approval_and_a_held_ticket_named_gets_its_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, approving(TICKET))
    tracker = Linear(one_criterion(), assignee="Someone Else")
    run(tracker, tmp_path)
    assert tracker.writes == ["comment"]


@pytest.mark.parametrize(
    ("document", "answers", "declared"),
    [
        ({"approved_ticket_ids": [TICKET]}, False, True),
        ({"approved_ticket_ids": TICKET}, True, True),
        ({"tickets": [TICKET]}, True, True),
        ({"approved_ticket_ids": [TICKET]}, True, False),
    ],
    ids=["store-silent", "text-for-a-list", "wrong-key", "no-store-declared"],
)
def test_unread_approval_refuses(
    document: dict[str, object],
    answers: bool,
    declared: bool,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = Store(document)
    store.answers = answers
    declare(monkeypatch, store if declared else None)
    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path)
    assert_untouched(tracker, outcome, "approval_unread")
    assert RECORD in str(getattr(outcome, "write_refusal_detail", ""))


def test_approval_is_read_at_the_write_and_one_withdrawn_while_judging_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = approving(TICKET)
    declare(monkeypatch, store)
    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path, closeout=JudgedThen(store.withdraw))
    assert_untouched(tracker, outcome, "no_approval")
    assert store.reads == [RECORD]


def test_approval_is_read_at_the_write_and_a_refused_done_keeps_the_stored_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = approving(TICKET)
    declare(monkeypatch, store)
    stored: dict[str, object] = {TICKET: "the earlier verdict"}

    class Stored(JudgedThen):
        def record(self, ticket_id: str, verdict: object) -> Any:
            previous = stored[ticket_id]
            stored[ticket_id] = verdict
            return previous

    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path, closeout=Stored(store.withdraw))
    assert_untouched(tracker, outcome, "no_approval")
    # No Done was sent, so no new verdict may stand behind one.
    assert stored == {TICKET: "the earlier verdict"}


def test_approval_is_read_at_the_write_and_again_before_the_comment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = approving(TICKET)
    declare(monkeypatch, store)

    class WithdrawnAfterDone(Linear):
        async def update_issue(self, issue_id: str, updates: dict[str, str]) -> Any:
            store.withdraw()
            return await super().update_issue(issue_id, updates)

    tracker = WithdrawnAfterDone(one_criterion())
    outcome = run(tracker, tmp_path)
    assert tracker.writes == ["transition"]
    assert tracker.comments == []
    assert outcome.state_set == "Done"
    assert not outcome.commented
    assert getattr(outcome, "write_refusal", None) == "no_approval"


def test_approval_is_read_at_the_write_of_a_resend_after_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = approving(TICKET)
    declare(monkeypatch, store)
    sent: list[str] = []

    def silent(request: ModelTicketWriteRequest) -> ModelScmTerminal:
        from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
            TicketBusCallError,
        )

        sent.append(request.operation.value)
        store.withdraw()
        raise TicketBusCallError("no terminal") from TimeoutError()

    # The first send may have landed, so the answer stays "unknown outcome", not "nothing was written".
    with pytest.raises(RuntimeError, match="unknown outcome"):
        BusTicketCall(call=silent)(
            {
                "operation": "transition",
                "ticket_id": TICKET,
                "state": "Done",
                "idempotency_key": "k",
            }
        )
    assert sent == ["transition"]


@pytest.mark.parametrize("store", [Store(), approving(TICKET)], ids=["none", "named"])
def test_approval_is_read_at_the_write_so_a_dry_run_reads_none_and_writes_nothing(
    store: Store, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    declare(monkeypatch, store)
    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path, dry_run=True)
    assert tracker.writes == []
    assert outcome.dry_run
    assert getattr(outcome, "write_refusal", None) is None
    assert store.reads == []


def _approval_on_disk(home: Path, *, ahead: timedelta = timedelta()) -> None:
    """The host's own fresh copy names the ticket and the keep list allows reading it."""
    now = datetime.now(UTC)
    root = _host_root(home)
    _write_keep_list(
        root,
        kept={RECORD: {"stale_after_s": 3600, "on_stale": "read"}},
        loaded_at=now,
        written_at=now,
    )
    _write_record(
        root,
        RECORD,
        {"approved_ticket_ids": [TICKET]},
        loaded_at=now + ahead,
        written_at=now,
    )


@pytest.mark.parametrize(
    ("store", "ahead", "why"),
    [
        (None, timedelta(), "approval_unread"),
        (Store(), timedelta(), "no_approval"),
        (approving(), timedelta(minutes=5), "approval_empty"),
        (approving("OMN-2"), timedelta(minutes=5), "approval_names_another_ticket"),
    ],
    ids=["no-store", "store-without-record", "store-emptied", "store-names-another"],
)
def test_host_copy_is_no_approval(
    store: Store | None,
    ahead: timedelta,
    why: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _approval_on_disk(tmp_path, ahead=ahead)
    declare(monkeypatch, store)
    tracker = Linear(one_criterion())
    outcome = run(tracker, tmp_path)
    assert_untouched(tracker, outcome, why)


def test_host_copy_is_no_approval_when_the_store_gives_no_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _approval_on_disk(tmp_path)
    store = approving(TICKET)
    store.answers = False
    declare(monkeypatch, store)
    tracker = Linear(one_criterion())
    assert_untouched(tracker, run(tracker, tmp_path), "approval_unread")


AN_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


@pytest.mark.parametrize(
    ("owners", "dry_run", "why"),
    [
        ("", False, "empty in a live run"),
        (" , ,", False, "empty in a live run"),
        (AN_ID, False, "id-shaped"),
        (AN_ID, True, "id-shaped"),
        (AN_ID.upper(), True, "id-shaped"),
        (AN_ID.replace("-", ""), True, "id-shaped"),
        (f"{OWNER}, {AN_ID}", True, "id-shaped"),
    ],
    ids=[
        "empty-live",
        "blank-live",
        "id-live",
        "id-dry",
        "id-capitals",
        "id-without-dashes",
        "id-beside-a-name",
    ],
)
def test_owner_list_that_matches_nobody_is_refused(
    owners: str, dry_run: bool, why: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = load_config()
    monkeypatch.setenv(str(config["owner_assignees_env"]), owners)
    with pytest.raises(ValidationError, match=why) as refused:
        build_plan(
            config, dry_run=dry_run, trigger="manual", actor="test", tickets=None
        )
    assert "owner_assignees" in str(refused.value)
    # Neither the names nor the rest of the input may reach a log.
    assert OWNER not in str(refused.value)
    assert "input_value" not in str(refused.value)


@pytest.mark.parametrize(
    ("owners", "dry_run", "read"),
    [("", True, ()), (OWNER, False, (OWNER,)), (OWNER, True, (OWNER,))],
    ids=["empty-dry", "name-live", "name-dry"],
)
def test_owner_list_that_matches_nobody_is_the_only_one_refused(
    owners: str, dry_run: bool, read: tuple[str, ...], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = load_config()
    monkeypatch.setenv(str(config["owner_assignees_env"]), owners)
    plan = build_plan(
        config, dry_run=dry_run, trigger="manual", actor="test", tickets=None
    )
    assert plan.owner_assignees == read


def test_owner_list_that_matches_nobody_is_refused_from_a_stored_schedule() -> None:
    """A schedule keeps its plan as text, so the refusal has to hold where that text is read back."""
    stored = ModelSprintCloserPlan(
        project_id="p", owner_assignees=(OWNER,), actor="test", dry_run=False
    ).model_dump_json()
    with pytest.raises(ValidationError, match="id-shaped"):
        ModelSprintCloserPlan.model_validate_json(stored.replace(OWNER, AN_ID))
    with pytest.raises(ValidationError, match="empty in a live run"):
        ModelSprintCloserPlan.model_validate_json(stored.replace(f'"{OWNER}"', ""))
    # Stored text is not trimmed the way a freshly read list is.
    with pytest.raises(ValidationError, match="id-shaped"):
        ModelSprintCloserPlan.model_validate_json(stored.replace(OWNER, f" {AN_ID} "))
    with pytest.raises(ValidationError, match="empty in a live run"):
        ModelSprintCloserPlan.model_validate_json(stored.replace(OWNER, " "))


class _Unlisting:
    """The closer's sources as a command-line run reaches them: it notes the listing and offers no ticket."""

    def __init__(self, reached: list[str]) -> None:
        self.reached = reached

    def list_ticket_ids(self, plan: ModelSprintCloserPlan) -> list[str]:
        self.reached.append("list")
        return []

    def publish_readings_owed(self, owed: object) -> None:
        return None


COMMANDS = {
    "run-once": (["run-once"], ["list"]),
    "schedule": (["schedule"], ["schedule"]),
    "seen-running": (["seen-running", "--change", "omnimarket#1"], ["signal"]),
}


@pytest.mark.parametrize("verb", list(COMMANDS))
@pytest.mark.parametrize(
    ("owners", "live", "why"),
    [
        (AN_ID, True, "id-shaped"),
        (AN_ID, False, "id-shaped"),
        ("", True, "empty in a live run"),
        ("", False, None),
        (OWNER, True, None),
        (OWNER, False, None),
    ],
    ids=["id-live", "id-dry", "empty-live", "empty-dry", "name-live", "name-dry"],
)
def test_owner_list_that_matches_nobody_is_refused_from_the_command_line(
    verb: str,
    owners: str,
    live: bool,
    why: str | None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A refused command reaches no list, no schedule and no signal; an accepted one reaches its own."""
    reached: list[str] = []

    async def schedule(*args: object, **kwargs: object) -> str:
        reached.append("schedule")
        return "created"

    async def signal(*args: object, **kwargs: object) -> str:
        reached.append("signal")
        return "started"

    monkeypatch.setattr(
        runtime_sprint_closer, "live_sources", lambda _root: _Unlisting(reached)
    )
    monkeypatch.setattr(runtime_sprint_closer, "create_schedule", schedule)
    monkeypatch.setattr(runtime_sprint_closer, "start_seen_running", signal)
    monkeypatch.setenv(str(load_config()["owner_assignees_env"]), owners)
    command, accepted = COMMANDS[verb]
    argv = [*command, "--omni-home", str(tmp_path), *(["--live"] if live else [])]
    if why is None:
        assert runtime_sprint_closer.main(argv) == 0
        assert reached == accepted
    else:
        with pytest.raises(ValidationError, match=why):
            runtime_sprint_closer.main(argv)
        assert reached == []
