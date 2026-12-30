# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The grant is a part of the one stored document of the landing window (OMN-28609, AC6).

The document is written by the settings command into an empty store, the
orchestrator and the writing part both read it from that store, and the source
host is a recording stand-in.
"""

from __future__ import annotations

import ast
import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import JsonValue

import omnimarket.nodes.node_pr_landing_github_effect as effect_node
import omnimarket.nodes.node_pr_landing_orchestrator as orchestrator_node
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.handlers.pr_landing_window_rules import read_window_document
from omnimarket.models.pr_landing_github.enum_pr_landing_github_failure_reason import (
    EnumPrLandingGithubFailureReason,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
    ModelPrLandingWindowStoredSetting,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_github_effect.protocols import (
    LandingIdentityRefusedError,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubFailedIngress,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build
from tests.unit.nodes.node_pr_landing_orchestrator.test_pr_landing_window_dispatch_omn_28609 import (
    COMMIT,
    HEAD,
    KEY,
    NODE,
    PR,
    REPO,
    ROW_KEY,
    TICKET,
    Crash,
    World,
    next_pass,
    reasons,
    reconcile,
    to_the_arm,
    writes_of,
)

pytestmark = pytest.mark.unit

RECORD_1 = f"landing_window|dispatch|{REPO}|1"
KEPT_1 = f"{ROW_KEY}|1"


@pytest.fixture
def _ordinary_merge_lane() -> None:
    """These run the contract as shipped, ``windowed``."""


def grant(**over: object) -> dict[str, JsonValue]:
    fields: dict[str, Any] = {
        "window_number": 1,
        "repository": REPO,
        "pr_number": PR,
        "pr_node_id": NODE,
        "head_sha": HEAD,
        "base_ref": "dev",
        "ticket": TICKET,
        "method": "SQUASH",
        "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        "issuer": "person",
        "reason": "one merge",
    }
    fields.update(over)
    return fields


class Lab(World):
    """The world whose two halves read the record the settings command wrote."""

    def __init__(self) -> None:
        super().__init__(setting=None)
        self.settings, _, self.loop = build({})
        self.store_down = False
        self.issued = grant()

    async def set_document(self, value: dict[str, JsonValue]) -> None:
        await self.settings.handle(
            ModelOverlaySettingSetRequest(
                overlay_id="landing_window",
                key="document",
                value=value,
                actor=ACTOR,
            )
        )

    async def issue(self, held: dict[str, JsonValue] | None = None) -> None:
        if held is not None:
            self.issued = held
        await self.set_document(
            {"active": True, "store_connect_timeout_seconds": 5, "grant": self.issued}
        )

    async def clear(self) -> None:
        await self.set_document(
            {"active": True, "store_connect_timeout_seconds": 5, "grant": None}
        )

    def read_setting(self) -> ModelPrLandingWindowStoredSetting | None:
        if self.store_down:
            raise OSError("the settings store does not answer")
        return read_window_document(ModelPrLandingWindowSetting, store=self.loop.store)

    async def command(self) -> ModelPrLandingGithubRequest:
        (command,) = writes_of(await to_the_arm(self))
        return command

    def row_now(self, key: str = ROW_KEY) -> ModelPrLandingWindowRow | None:
        payload = self.store.load(key).payload
        return (
            None
            if payload is None
            else ModelPrLandingWindowRow.model_validate_json(payload)
        )

    def put_row(self, number: int, state: str, **over: object) -> None:
        fields: dict[str, object] = {
            "window_number": number,
            "state": state,
            "repository": REPO,
            "pr_node_id": NODE,
        }
        fields.update(over)
        self.store.put(
            ROW_KEY, ModelPrLandingWindowRow.model_validate(fields).model_dump_json()
        )


async def issued() -> Lab:
    lab = Lab()
    await lab.issue()
    return lab


# --- from an empty store and one set document ----------------------------------


async def test_grant_from_the_stored_window_document_sends_exactly_one_squash() -> None:
    lab = await issued()
    assert lab.store.rows == {}
    command = await lab.command()
    read = lab.read_setting()
    assert read is not None
    assert (command.window_number, command.grant_revision) == (1, read.revision)
    done = await lab.deliver(await lab.run_effect(command))
    assert len(lab.merges) == 1
    assert len(lab.writes) == 1
    member = lab.row().window
    assert member is not None
    assert (member.outcome, member.merge_commit_sha) == ("merged", COMMIT)
    assert [type(e).__name__ for e in done].count("ModelPrLandingMerged") == 1
    # A second dispatch of the same command, and later passes, send nothing.
    again = await lab.run_effect(command)
    assert isinstance(again, ModelPrLandingGithubFailedIngress)
    await lab.deliver(again)
    await next_pass(lab)
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_is_absent_or_malformed() -> None:
    """No record is ordinary running; a record that does not validate is refused."""
    lab = Lab()
    (command,) = writes_of(await to_the_arm(lab))
    assert command.window_number is None
    lab = Lab()
    await lab.issue()
    record = dict(await lab.loop.store.read_current("landing_window") or {})
    record["document"] = {"active": True, "store_connect_timeout_seconds": 5, "x": 1}
    lab.loop.store._records["landing_window"] = record
    emitted = await to_the_arm(lab)
    assert writes_of(emitted) == []
    assert reasons(emitted) == ["window_not_granted: setting_unreadable"]


async def test_grant_from_the_stored_window_document_store_down_sends_nothing() -> None:
    lab = await issued()
    command = await lab.command()
    lab.store_down = True
    await lab.run_effect(command)
    assert lab.writes == []
    assert RECORD_1 not in lab.store.rows
    lab.store_down = False
    await lab.run_effect(command)
    assert len(lab.merges) == 1


@pytest.mark.parametrize(
    "change", ["cleared", "restored", "written_twice", "changed_head", "expired"]
)
async def test_grant_from_the_stored_window_document_changed_before_the_send(
    change: str,
) -> None:
    """Cleared, restored word for word, rewritten, changed or expired: nothing sent."""
    lab = await issued()
    command = await lab.command()
    if change == "cleared":
        await lab.clear()
    elif change == "restored":
        await lab.clear()
        await lab.issue()
    elif change == "written_twice":
        await lab.issue()
    elif change == "changed_head":
        await lab.issue(grant(head_sha="d" * 40))
    else:
        await lab.issue(grant(expires_at=datetime.now(UTC).isoformat()))
    reply = await lab.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert reply.detail == ("no_grant" if change == "cleared" else "grant_changed")
    assert lab.writes == []
    assert RECORD_1 not in lab.store.rows


async def test_grant_from_the_stored_window_document_restored_serves_a_new_command() -> (
    None
):
    """Nothing was claimed, so the new issue's own dispatch merges once."""
    lab = await issued()
    old = await lab.command()
    await lab.clear()
    await lab.issue()
    await lab.deliver(await lab.run_effect(old))
    emitted = await next_pass(lab)
    (new,) = writes_of(emitted)
    assert old.grant_revision is not None
    assert new.grant_revision == old.grant_revision + 2
    await lab.deliver(await lab.run_effect(new))
    assert len(lab.merges) == 1
    late = await lab.run_effect(old)
    assert isinstance(late, ModelPrLandingGithubFailedIngress)
    assert len(lab.merges) == 1


@pytest.mark.parametrize(
    ("what", "value"),
    [("window_number", 2), ("grant_revision", 9)],
)
async def test_grant_from_the_stored_window_document_needs_the_exact_pending_dispatch(
    what: str, value: int
) -> None:
    """Same change and correlation, another number or revision: it is not pending."""
    lab = await issued()
    command = await lab.command()
    row = lab.row()
    assert row.window is not None
    payload, version = lab.state[KEY]
    stored = json.loads(payload)
    stored["window"][what] = value
    lab.state[KEY] = (json.dumps(stored), version)
    reply = await lab.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert lab.writes == []


async def test_grant_from_the_stored_window_document_moved_base_tip_sends_nothing() -> (
    None
):
    lab = await issued()
    command = await lab.command()
    lab.tip = "e" * 40
    reply = await lab.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert reply.detail == "mismatch_base_sha"
    assert lab.writes == []


async def test_grant_from_the_stored_window_document_goal_withheld_sends_nothing() -> (
    None
):
    """All else passes; only the fresh goal judgment does not admit."""
    lab = await issued()
    command = await lab.command()
    payload, version = lab.state[KEY]
    stored = json.loads(payload)
    stored["goal"]["verdict"] = "held"
    lab.state[KEY] = (json.dumps(stored), version + 1)
    reply = await lab.run_effect(command)
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert reply.detail.startswith("goal_"), reply.detail
    assert lab.writes == []


# --- a refusal before anything is owned ----------------------------------------


class _RefusedIdentity:
    identity = "writer"

    async def transport_for(self, repository: str) -> Any:
        raise LandingIdentityRefusedError(
            EnumPrLandingGithubFailureReason.LANDING_IDENTITY_NOT_APP,
            "the writer identity is refused",
        )


@pytest.mark.parametrize("fault", ["setting_gone", "store_error", "identity"])
async def test_grant_from_the_stored_window_document_early_refusal_leaves_the_grant_usable(
    fault: str,
) -> None:
    """The writing part refuses before it owns anything: no record, and it works later."""
    lab = await issued()
    command = await lab.command()
    real_load = lab.store.load
    if fault == "setting_gone":
        lab.effect_setting_error = True
    elif fault == "store_error":

        def down(key: str) -> Any:
            raise OSError("the window store does not answer")

        lab.store.load = down
    else:
        real_effect = lab.effect

        def refusing() -> Any:
            handler = real_effect()
            handler._mutation_source = _RefusedIdentity()
            return handler

        lab.__dict__["effect"] = refusing
    reply = await lab.run_effect(command)
    assert lab.writes == []
    lab.store.load = real_load
    lab.effect_setting_error = False
    lab.__dict__.pop("effect", None)
    assert RECORD_1 not in lab.store.rows
    assert lab.row_now() is not None
    # The same command works once the fault is gone, before the answer is read.
    good = await lab.run_effect(command)
    await lab.deliver(good)
    assert len(lab.merges) == 1
    await lab.deliver(reply)
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_early_refusal_is_issued_again() -> (
    None
):
    """The answer of an early refusal is read first: the next pass issues the number."""
    lab = await issued()
    command = await lab.command()
    lab.effect_setting_error = True
    await lab.deliver(await lab.run_effect(command))
    lab.effect_setting_error = False
    assert RECORD_1 not in lab.store.rows
    (again,) = writes_of(await next_pass(lab))
    assert again.window_number == 1
    await lab.deliver(await lab.run_effect(again))
    assert len(lab.merges) == 1


# --- the row is made from the grant --------------------------------------------


@pytest.mark.parametrize("state", ["closed", "unsent", "reconciled"])
async def test_grant_from_the_stored_window_document_replaces_an_ended_row(
    state: str,
) -> None:
    lab = Lab()
    lab.put_row(1, state, dispatch_id="earlier")
    old = lab.row_now()
    await lab.issue(grant(window_number=2))
    command = await lab.command()
    assert command.window_number == 2
    assert lab.row_now(KEPT_1) == old
    await lab.run_effect(command)
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_retires_an_unused_open_row() -> (
    None
):
    lab = Lab()
    lab.put_row(1, "open", pr_node_id="PR_8")
    await lab.issue(grant(window_number=2))
    command = await lab.command()
    kept = lab.row_now(KEPT_1)
    assert kept is not None
    assert (kept.state.value, kept.pr_node_id) == ("closed", "PR_8")
    await lab.run_effect(command)
    assert len(lab.merges) == 1


@pytest.mark.parametrize("state", ["consumed", "may_be_sent", "uncertain"])
async def test_grant_from_the_stored_window_document_never_replaces_an_unsettled_row(
    state: str,
) -> None:
    lab = Lab()
    lab.put_row(1, state, dispatch_id="earlier")
    before = lab.store.load(ROW_KEY)
    await lab.issue(grant(window_number=2))
    emitted = await to_the_arm(lab)
    # The only request beside the refusal asks to observe the earlier window.
    assert [r.operation.value for r in writes_of(emitted)] == ["settle_window"]
    assert reasons(emitted) == [
        "window_not_granted: earlier_window_not_settled "
        f"state={state} pr=unknown head=unknown"
    ]
    assert lab.store.load(ROW_KEY) == before
    assert lab.row_now(KEPT_1) is None


@pytest.mark.parametrize("number", [1, 2, 5])
async def test_grant_from_the_stored_window_document_number_skipped_repeated_lower(
    number: int,
) -> None:
    lab = Lab()
    lab.put_row(3, "reconciled", dispatch_id="earlier")
    before = lab.store.load(ROW_KEY)
    await lab.issue(grant(window_number=number))
    emitted = await to_the_arm(lab)
    assert writes_of(emitted) == []
    assert reasons(emitted) == ["window_not_granted: number_not_next"]
    assert lab.store.load(ROW_KEY) == before


async def test_grant_from_the_stored_window_document_broken_row_is_not_empty() -> None:
    lab = await issued()
    lab.store.put(ROW_KEY, "{}")
    emitted = await to_the_arm(lab)
    assert reasons(emitted) == ["window_not_granted: row_unreadable"]
    assert lab.store.load(ROW_KEY).payload == "{}"


async def test_grant_from_the_stored_window_document_copy_failure_opens_nothing() -> (
    None
):
    lab = Lab()
    lab.put_row(1, "unsent", dispatch_id="earlier")
    lab.store.put(KEPT_1, '{"other": "row"}')
    before = lab.store.load(ROW_KEY)
    await lab.issue(grant(window_number=2))
    emitted = await to_the_arm(lab)
    assert reasons(emitted) == ["window_not_granted: archive_differs"]
    assert lab.store.load(ROW_KEY) == before


async def test_grant_from_the_stored_window_document_retry_meets_the_same_copy() -> (
    None
):
    """The copy was kept, the opening failed; the stored bytes come back reordered."""
    lab = Lab()
    lab.put_row(1, "unsent", dispatch_id="earlier")
    old = lab.row_now()
    assert old is not None
    reordered = json.dumps(dict(reversed(list(old.model_dump(mode="json").items()))))
    assert reordered != old.model_dump_json()
    lab.store.put(KEPT_1, reordered)
    await lab.issue(grant(window_number=2))
    command = await lab.command()
    await lab.run_effect(command)
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_opening_lost_after_the_copy() -> (
    None
):
    lab = Lab()
    lab.put_row(1, "unsent", dispatch_id="earlier")
    await lab.issue(grant(window_number=2))
    real = lab.store.compare_and_set

    def lose(key: str, expected: int, new: int, payload: str) -> bool:
        if key == ROW_KEY:
            raise OSError("the opening failed")
        return real(key, expected, new, payload)

    lab.store.compare_and_set = lose
    emitted = await to_the_arm(lab)
    assert reasons(emitted) == ["window_not_granted: store_unreadable"]
    lab.store.compare_and_set = real
    (command,) = writes_of(await next_pass(lab))
    assert command.window_number == 2
    await lab.run_effect(command)
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_consumed_before_retirement() -> (
    None
):
    """The old row is claimed between the look at it and its end: the claim wins."""
    lab = Lab()
    lab.put_row(1, "open")
    await lab.issue(grant(window_number=2))
    real = lab.store.load
    taken: list[str] = []

    def load(key: str) -> Any:
        read = real(key)
        if key == ROW_KEY and not taken:
            taken.append(key)
            lab.put_row(1, "consumed", dispatch_id="earlier")
        return read

    lab.store.load = load
    emitted = await to_the_arm(lab)
    lab.store.load = real
    assert writes_of(emitted) == []
    assert reasons(emitted) == ["window_not_granted: earlier_window_not_settled"]
    row = lab.row_now()
    assert row is not None
    assert (row.window_number, row.state.value) == (1, "consumed")


async def test_grant_from_the_stored_window_document_two_landers_open_one_row() -> None:
    """The other lander opens the same row first; this one takes it as its own."""
    lab = await issued()
    real = lab.store.compare_and_set

    def second_lander(key: str, expected: int, new: int, payload: str) -> bool:
        lab.store.compare_and_set = real
        assert real(key, expected, new, payload)
        return real(key, expected, new, payload)

    lab.store.compare_and_set = second_lander
    command = await lab.command()
    assert lab.store.load(ROW_KEY).version == 1
    await lab.run_effect(command)
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_next_number_while_one_is_current() -> (
    None
):
    """A command for N+1 delivered while N is current takes nothing; N+1 later merges."""
    lab = await issued()
    first = await lab.command()
    early = ModelPrLandingGithubRequest.model_validate(
        {**first.model_dump(exclude_unset=True), "window_number": 2}
    )
    await lab.run_effect(early)
    assert lab.writes == []
    assert f"landing_window|dispatch|{REPO}|2" not in lab.store.rows
    await lab.issue(grant(window_number=2))
    await lab.deliver(await lab.run_effect(first))
    (command,) = writes_of(await next_pass(lab))
    assert command.window_number == 2
    await lab.deliver(await lab.run_effect(command))
    assert len(lab.merges) == 1


# --- once only, recovery and credit --------------------------------------------


async def test_grant_from_the_stored_window_document_recovery_spends_the_number() -> (
    None
):
    """Recovery claims record and row together; a new head then needs the next number."""
    lab = await issued()
    command = await lab.command()
    lab.recover_stale()
    await lab.deliver(reconcile())
    row = lab.row_now()
    assert row is not None
    assert (row.state.value, row.dispatch_id) == ("unsent", command.dispatch_id)
    assert json.loads(lab.store.load(RECORD_1).payload or "")["outcome"] == "refused"
    await lab.issue(grant(head_sha="d" * 40))
    late = await lab.run_effect(command)
    assert isinstance(late, ModelPrLandingGithubFailedIngress)
    assert late.detail == "not_mine"
    assert lab.writes == []


async def test_grant_from_the_stored_window_document_retired_before_recovery() -> None:
    """Retirement won, the process died before the copy: the closed row is enough."""
    lab = await issued()
    await lab.command()
    lab.put_row(1, "closed")
    before = lab.store.load(ROW_KEY)
    lab.recover_stale()
    await lab.deliver(reconcile())
    member = lab.row().window
    assert member is not None
    assert member.outcome == "unsent"
    assert lab.store.load(ROW_KEY) == before
    assert RECORD_1 not in lab.store.rows
    assert lab.row_now(KEPT_1) is None


async def test_grant_from_the_stored_window_document_retirement_wins_the_recovery() -> (
    None
):
    """Recovery's claim loses to retirement: kept row and record are left alone."""
    lab = await issued()
    await lab.command()
    real = lab.store.claim_open

    def retired_first(*args: Any) -> str:
        lab.store.claim_open = real
        lab.put_row(1, "closed")
        closed = lab.store.load(ROW_KEY).payload
        assert closed is not None
        lab.store.put(KEPT_1, closed)
        lab.put_row(2, "open")
        return real(*args)

    lab.store.claim_open = retired_first
    lab.recover_stale()
    await lab.deliver(reconcile())
    kept = lab.store.load(KEPT_1)
    assert RECORD_1 not in lab.store.rows
    row = lab.row_now()
    assert row is not None
    assert (row.window_number, row.state.value) == (2, "open")
    assert lab.store.load(KEPT_1) == kept
    member = lab.row().window
    assert member is not None
    assert member.outcome == "unsent"


async def test_grant_from_the_stored_window_document_recovery_between_read_and_close() -> (
    None
):
    """Recovery writes its refusal between the opener's read and its closing write."""
    lab = await issued()
    command = await lab.command()
    await lab.issue(grant(window_number=2))
    other = Lab()
    other.store, other.loop, other.settings = lab.store, lab.loop, lab.settings
    real = lab.store.compare_and_set

    def recovery_first(key: str, expected: int, new: int, payload: str) -> bool:
        lab.store.compare_and_set = real
        row = lab.row_now()
        assert row is not None
        taken = row.model_copy(
            update={"state": "unsent", "dispatch_id": command.dispatch_id}
        ).model_dump_json()
        assert (
            lab.store.claim_open(
                RECORD_1, '{"outcome": "refused"}', ROW_KEY, expected, taken
            )
            == "won"
        )
        return real(key, expected, new, payload)

    lab.store.compare_and_set = recovery_first
    emitted = await to_the_arm(other)
    assert writes_of(emitted) == []
    row = lab.row_now()
    assert row is not None
    assert (row.window_number, row.state.value) == (1, "unsent")
    assert lab.row_now(KEPT_1) is None


async def test_grant_from_the_stored_window_document_late_settlement_reads_the_copy() -> (
    None
):
    """The next number holds the row: the earlier one is read from its copy."""
    lab = await issued()
    command = await lab.command()
    reply = await lab.run_effect(command)
    ended = lab.store.load(ROW_KEY).payload
    assert ended is not None
    lab.store.put(KEPT_1, ended)
    lab.put_row(2, "open")
    kept, row = lab.store.load(KEPT_1), lab.store.load(ROW_KEY)
    await lab.deliver(reply)
    member = lab.row().window
    assert member is not None
    assert (member.outcome, member.merge_commit_sha) == ("merged", COMMIT)
    assert (lab.store.load(KEPT_1), lab.store.load(ROW_KEY)) == (kept, row)


@pytest.mark.parametrize("where", ["record", "row"])
async def test_grant_from_the_stored_window_document_no_credit_for_another_dispatch(
    where: str,
) -> None:
    """A merge another dispatch of the number made is never this one's."""
    lab = await issued()
    command = await lab.command()
    reply = await lab.run_effect(command)
    if where == "record":
        record = json.loads(lab.store.load(RECORD_1).payload or "")
        record["dispatch_id"] = "another"
        lab.store.put(RECORD_1, json.dumps(record))
    else:
        row = lab.row_now()
        assert row is not None
        lab.store.put(
            ROW_KEY,
            row.model_copy(update={"dispatch_id": "another"}).model_dump_json(),
        )
    done = await lab.deliver(reply)
    assert "ModelPrLandingMerged" not in [type(e).__name__ for e in done]
    member = lab.row().window
    assert member is not None
    assert member.outcome != "merged"
    assert member.merge_commit_sha is None


@pytest.mark.parametrize("ending", ["unsent", "merged"])
async def test_grant_from_the_stored_window_document_ending_not_written_is_recovered(
    ending: str,
) -> None:
    """The row stays consumed or may-be-sent; recovery ends it and frees the flight."""
    lab = await issued()
    command = await lab.command()
    real = lab.store.compare_and_set

    def fail(key: str, expected: int, new: int, payload: str) -> bool:
        if '"state":"may_be_sent"' not in payload:
            raise OSError("the ending cannot be written")
        return real(key, expected, new, payload)

    lab.store.compare_and_set = fail
    if ending == "unsent":
        lab.tip = "e" * 40
    reply = await lab.run_effect(command)
    lab.store.compare_and_set = real
    # An ending that was not written is never reported as done.
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    row = lab.row_now()
    assert row is not None
    assert row.state.value == ("consumed" if ending == "unsent" else "may_be_sent")
    await lab.deliver(reply)
    lab.recover_stale()
    await lab.deliver(reconcile())
    row = lab.row_now()
    assert row is not None
    # A cleared flight proves nothing about a sender: consumed stays consumed.
    assert row.state.value == ("consumed" if ending == "unsent" else "uncertain")
    member = lab.row().window
    assert member is not None
    assert member.outcome == "uncertain"
    assert len(lab.merges) == (0 if ending == "unsent" else 1)


async def test_grant_from_the_stored_window_document_recovery_take_that_raises() -> (
    None
):
    lab = await issued()
    command = await lab.command()
    # Die at the send: a marked row is the one a recovery still writes.
    lab.answer = "crash"
    with pytest.raises(Crash):
        await lab.run_effect(command)
    real = lab.store.compare_and_set

    def fail(*_: Any) -> bool:
        raise OSError("the take fails")

    lab.store.compare_and_set = fail
    lab.recover_stale()
    await lab.deliver(reconcile())
    member = lab.row().window
    assert member is not None
    assert member.outcome is None
    lab.store.compare_and_set = real
    lab.recover_stale()
    await lab.deliver(reconcile())
    member = lab.row().window
    assert member is not None
    assert member.outcome == "uncertain"
    row = lab.row_now()
    assert row is not None
    assert row.state.value == "uncertain"
    assert len(lab.merges) == 1


async def test_grant_from_the_stored_window_document_lost_claim_sends_nothing() -> None:
    """Another holder takes the row between this one's read and its claim."""
    lab = await issued()
    command = await lab.command()
    real = lab.store.claim_open

    def late(*args: Any) -> Any:
        lab.put_row(1, "consumed", dispatch_id="other", execution_id="other")
        return real(*args)

    lab.store.claim_open = late
    reply = await lab.run_effect(command)
    lab.store.claim_open = real
    assert isinstance(reply, ModelPrLandingGithubFailedIngress)
    assert lab.writes == []
    assert RECORD_1 not in lab.store.rows
    row = lab.row_now()
    assert row is not None
    assert (row.state.value, row.dispatch_id) == ("consumed", "other")


# --- what the lander cannot do, and how it reads -------------------------------


def test_grant_from_the_stored_window_document_neither_half_can_write_it() -> None:
    """No module of either node imports the setter or calls a write of the store."""
    for node in (effect_node, orchestrator_node):
        assert node.__file__ is not None
        for path in Path(node.__file__).parent.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for found in ast.walk(tree):
                if isinstance(found, ast.ImportFrom):
                    assert "overlay_setting_set" not in (found.module or ""), path
                if isinstance(found, ast.Attribute):
                    assert found.attr not in {"apply_write", "write_version"}, path


def test_grant_from_the_stored_window_document_read_builds_a_new_store_each_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Document and revision come from one read of a store built for that call."""
    built: list[int] = []
    reads: list[int] = []
    document = {"active": True, "store_connect_timeout_seconds": 5, "grant": grant()}

    def declared(*_: Any, **__: Any) -> object:
        built.append(1)
        return object()

    def record(*_: Any) -> dict[str, object]:
        reads.append(1)
        return {"document": document, "revision": len(reads)}

    monkeypatch.setattr(customer_path_settings, "declared_store_from_inputs", declared)
    monkeypatch.setattr(customer_path_settings, "read_store_record", record)
    first = read_window_document(ModelPrLandingWindowSetting)
    second = read_window_document(ModelPrLandingWindowSetting)
    assert first is not None
    assert second is not None
    assert (first.revision, second.revision) == (1, 2)
    assert (len(built), len(reads)) == (2, 2)


async def test_grant_from_the_stored_window_document_read_from_a_thread() -> None:
    lab = await issued()
    read = await asyncio.to_thread(lab.read_setting)
    assert read is not None
    assert read.grant is not None
    assert (read.revision, read.grant.head_sha) == (1, HEAD)


def test_grant_from_the_stored_window_document_unanswered_store_is_not_absent() -> None:
    """A store that raises on the read is never read as "no document"."""

    class Down:
        def __getattr__(self, _name: str) -> Any:
            raise OSError("the settings store does not answer")

    with pytest.raises(NodeOverlayStoreUnansweredError):
        read_window_document(ModelPrLandingWindowSetting, store=Down())
