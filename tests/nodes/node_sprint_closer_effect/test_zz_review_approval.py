"""Reviewer's own cases (scratch); expected answers written from the ticket before reading the author's tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    LiveSprintCloserSources,
    TicketBusCallError,
)
from omnimarket.nodes.node_sprint_closer_effect.models import ModelSprintCloserPlan
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    OWNER,
    AllowingCloseout,
    Dod,
    Linear,
    linear_client,
    one_criterion,
    passing,
)

LINE = "uv run pytest tests/test_one.py -q fails at the merge base and passes on the change"
A = "OMN-1234"


class Store:
    def __init__(self, document: object = None, *, raises: bool = False) -> None:
        self.document, self.raises, self.reads = document, raises, 0

    async def read_current(self, overlay_id: str) -> Any:
        self.reads += 1
        assert overlay_id == "sprint_closer_live_approval"
        if self.raises:
            raise OSError("store down")
        if self.document is None:
            return None
        return {"document": self.document}


def names(*ids: str) -> dict[str, object]:
    return {"approved_ticket_ids": list(ids)}


def run(
    tmp: Path,
    store: Store,
    ticket: str = A,
    *,
    dry: bool = False,
    during_judgment: Any = None,
    before_send: Any = None,
) -> tuple[Any, list[str], list[str]]:
    mp = pytest.MonkeyPatch()
    mp.setattr(customer_path_settings, "declared_store_from_inputs", lambda *_: store)
    mp.setenv("ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES", OWNER)
    tracker = Linear(one_criterion(LINE))
    state_dir = tmp / ticket
    state_dir.mkdir(exist_ok=True)
    node = linear_client(tracker, state_dir)
    sends: list[str] = []
    real = cast(Any, node.run).call

    def call(request: Any) -> Any:
        op = request.operation.value
        if op not in ("read", "list_open"):
            sends.append(op)
        if before_send is not None:
            before_send(op, sends)
        return real(request)

    cast(Any, node.run).call = call

    class Judge(Dod):
        def run(self, ticket_id: str, deadline: float | None = None) -> Any:
            if during_judgment is not None:
                during_judgment()
            return super().run(ticket_id, deadline)

    sources = LiveSprintCloserSources(
        linear=node, dod=cast(Any, Judge(passing())), closeout=AllowingCloseout()
    )
    plan = ModelSprintCloserPlan.model_validate(
        {
            "project_id": "p",
            "owner_assignees": (OWNER,),
            "actor": "test (none)",
            "dry_run": dry,
            "trigger": "test",
        }
    )
    try:
        outcome = sources.run_ticket(plan, ticket)
    finally:
        mp.undo()
    return outcome, tracker.writes, sends


def refusal(outcome: Any) -> str | None:
    value = outcome.write_refusal
    return None if value is None else value.value


def test_c01_exact(tmp_path: Path) -> None:
    out, writes, sends = run(tmp_path, Store(names(A)))
    assert writes == ["transition", "comment"] and sends == ["transition", "comment"]
    assert refusal(out) is None and out.state_set == "Done"


@pytest.mark.parametrize(
    ("store", "ticket", "why"),
    [
        (Store(None), A, "no_approval"),
        (Store(names()), A, "approval_empty"),
        (Store(names("OMN-5678")), A, "approval_names_another_ticket"),
        (Store(names("OMN-12345")), A, "approval_only_contains_the_number"),
        (Store(names(A)), "OMN-12345", "approval_names_another_ticket"),
        (Store(names(f"please close {A} today")), A, "approval_only_contains_the_number"),
        (Store(names("omn-1234")), A, "approval_only_contains_the_number"),
        (Store(raises=True), A, "approval_unread"),
        (Store(5), A, "approval_unread"),
        (Store({"approved_ticket_ids": A}), A, "approval_unread"),
        (Store({"approved_ticket_ids": [1234]}), A, "approval_unread"),
        (Store({"approved_ticket_ids": None}), A, "approval_unread"),
        (Store({}), A, "approval_unread"),
        (Store({"approved_ticket_ids": [A], "extra": 1}), A, "approval_unread"),
    ],
    ids=[
        "c02-none", "c03-empty", "c04-other", "c05a-longer", "c05b-shorter", "c06-sentence",
        "c07-case", "c08-unreadable", "c09-int-doc", "c09-string", "c09-int-entry",
        "c09-null", "c09-empty-doc", "c09-extra",
    ],
)
def test_c_refused(tmp_path: Path, store: Store, ticket: str, why: str) -> None:
    out, writes, sends = run(tmp_path, store, ticket)
    assert writes == [] and sends == []
    assert refusal(out) == why, out.write_refusal_detail
    assert out.state_set is None and not out.commented
    if why == "approval_unread":
        assert "sprint_closer_live_approval" in (out.write_refusal_detail or "")


def test_c08b_no_store_declared(tmp_path: Path) -> None:
    mp = pytest.MonkeyPatch()
    mp.setattr(customer_path_settings, "declared_store_from_inputs", lambda *_: None)
    from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_live_approval import (
        read_live_write_approval,
    )

    reading = read_live_write_approval()
    mp.undo()
    assert reading.unread_reason


def test_c10_withdrawn_during_judgment(tmp_path: Path) -> None:
    store = Store(names(A))
    out, writes, _ = run(
        tmp_path, store, during_judgment=lambda: setattr(store, "document", None)
    )
    assert writes == [] and refusal(out) == "no_approval"


def test_c11_withdrawn_between_done_and_comment(tmp_path: Path) -> None:
    store = Store(names(A))

    def before(op: str, sends: list[str]) -> None:
        if op == "transition":
            store.document = None

    out, writes, sends = run(tmp_path, store, before_send=before)
    assert writes == ["transition"] and sends == ["transition"]
    assert out.state_set == "Done" and refusal(out) == "no_approval"


@pytest.mark.parametrize("withdrawn", [True, False])
def test_c12_resend(tmp_path: Path, withdrawn: bool) -> None:
    store = Store(names(A))

    def before(op: str, sends: list[str]) -> None:
        if op == "transition" and sends.count("transition") == 1:
            if withdrawn:
                store.document = None
            raise TicketBusCallError("silent") from TimeoutError()

    try:
        _, _, sends = run(tmp_path, store, before_send=before)
    except RuntimeError:
        sends = None  # type_is_checked_below
    if withdrawn:
        assert sends is None
    else:
        assert sends is not None and sends.count("transition") == 2


@pytest.mark.parametrize("document", [None, names(A)], ids=["c13-none", "c14-with"])
def test_c13_dry(tmp_path: Path, document: object) -> None:
    store = Store(document)
    out, writes, sends = run(tmp_path, store, dry=True)
    assert writes == [] and sends == [] and refusal(out) is None and store.reads == 0
