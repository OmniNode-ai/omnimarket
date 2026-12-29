# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The window, merge-conflict and autobind heals (port unit portheal, OMN-27685) replay the controller's cases.

The controller's recorded window of ticks performed none of these three actions, so each row below is built from the
heal memory and merge-refusal cases of the controller's tests and from the controller functions they exercise: the
kind, the outcome and the backoff text are the ones those functions write. Merge refusals come from tick 3106, where
two sibling merges left a third pull request conflicting on its ticket contract.
"""

from __future__ import annotations

from typing import cast

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    AUTOBIND_PORT,
    HEAL_PORT,
    ContractGitPort,
    ContractMergePort,
    ContractUnionHealPort,
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelAutobindDispatch,
    ModelHealEntry,
    ModelHealMergeRow,
    ModelHealRepoState,
    ModelHealState,
    ModelPrLandingHealRequest,
    ModelPrLandingHealResult,
)
from tests.helpers.operating_limits import LimitsStore

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("operating_limits_store")]

RECORD = "pr_landing_heal_limits"

HEAD = "a" * 40
MOVED = "b" * 40
BASE = "c" * 40
ADVANCED = "d" * 40
WINDOW = "onex_change_control#12224"
PR = "omnimarket#837"
REFUSED = "GraphQL: Pull Request has merge conflicts (mergePullRequest)"
DECLINE = (
    "reason=skip:WINDOW_IN_FLIGHT the batch window companion: OCC#13448 is in flight"
)


class Port:
    """A heal port answering from a script; ``touched`` answers whether the base advance changed a window file."""

    def __init__(self, *answers: tuple[str, str], touched: bool | None = None) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str, str, str]] = []
        self.touched = touched
        self.touch_calls: list[tuple[str, str, str, str]] = []

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        self.calls.append((subject, head_ref, head, base))
        return self.answers.pop(0)

    def base_touches(
        self, subject: str, old_base: str, new_base: str, head: str
    ) -> bool | None:
        self.touch_calls.append((subject, old_base, new_base, head))
        return self.touched


class Autobind:
    """A dispatch port answering from a script; ``dispatched`` once the script is used up."""

    def __init__(self, *answers: tuple[str, str]) -> None:
        self.answers = list(answers)
        self.calls: list[str] = []

    def dispatch(self, subject: str) -> tuple[str, str]:
        self.calls.append(subject)
        return self.answers.pop(0) if self.answers else ("dispatched", "")


class Container:
    def __init__(
        self, port: Port | None = None, autobind: Autobind | None = None
    ) -> None:
        self.services = {HEAL_PORT: port, AUTOBIND_PORT: autobind}

    def get_service(self, protocol: type) -> object:
        service = self.services[protocol]
        if service is None:
            raise LookupError("not registered")
        return service


def handle(
    request: ModelPrLandingHealRequest,
    port: Port | None = None,
    autobind: Autobind | None = None,
) -> ModelPrLandingHealResult:
    handler = HandlerPrLandingHeal(cast(ModelONEXContainer, Container(port, autobind)))
    return handler.handle(request)


def window_request(
    tick: int,
    state: ModelHealState | None = None,
    *,
    head: str = HEAD,
    base_head: str = BASE,
    holds: dict[str, str] | None = None,
) -> ModelPrLandingHealRequest:
    return ModelPrLandingHealRequest(
        operation="window_heal",
        tick=tick,
        targets={WINDOW: head},
        head_refs={WINDOW: "auto/window-branch"},
        bases={WINDOW: "dev"},
        base_head=base_head,
        holds=holds or {},
        state=state or ModelHealState(),
    )


def refused_window(fails: int = 3, tick: int = 100, base: str = BASE) -> ModelHealState:
    return ModelHealState(
        window_memo={
            WINDOW: ModelHealEntry(head=HEAD, base=base, fails=fails, tick=tick)
        }
    )


def rows(result: ModelPrLandingHealResult) -> list[tuple[str, str, str]]:
    return [(o.kind, o.subject, o.outcome) for o in result.outcomes]


def test_portheal_window_is_healed_on_the_base_it_is_given() -> None:
    port = Port(("healed", "pushed"))
    result = handle(window_request(1), port)
    assert rows(result) == [("window_heal", WINDOW, "healed")]
    assert port.calls == [(WINDOW, "auto/window-branch", HEAD, "dev")]
    assert result.state.window_memo == {}
    assert result.contract_healed == {}


def test_portheal_window_a_lane_owns_is_left_to_it() -> None:
    port = Port()
    result = handle(window_request(1, holds={WINDOW: "a lane owns it"}), port)
    assert rows(result) == [("window_heal", WINDOW, "held")]
    assert port.calls == []


def test_portheal_refused_window_is_tried_once_then_again_after_its_backoff() -> None:
    port = Port(("refused", "not append-only"), ("refused", "not append-only"))
    first = handle(window_request(10), port)
    assert first.outcomes[0].detail.endswith("[backoff 3 ticks]")
    assert handle(window_request(11, first.state), port).outcomes == ()
    second = handle(window_request(13, first.state), port)
    assert second.outcomes[0].detail.endswith("[backoff 6 ticks]")
    assert second.state.window_memo[WINDOW].fails == 2
    assert second.state.memo == {}  # the window memory is not the contract heal's
    assert len(port.calls) == 2


def test_portheal_errored_window_backs_off_like_a_refusal() -> None:
    port = Port(("error", "git commit exited 1"))
    result = handle(window_request(10), port)
    entry = result.state.window_memo[WINDOW]
    assert (entry.head, entry.fails, entry.outcome) == (HEAD, 1, "error")


def test_portheal_refusal_is_retried_when_the_base_moves_on_the_windows_files() -> None:
    port = Port(("healed", "pushed"), touched=True)
    result = handle(window_request(101, refused_window(), base_head=ADVANCED), port)
    assert rows(result) == [("window_heal", WINDOW, "healed")]


@pytest.mark.parametrize(
    ("touched", "base_head"),
    [(False, ADVANCED), (None, ADVANCED), (True, ""), (True, BASE)],
)
def test_portheal_refusal_is_kept_otherwise(
    touched: bool | None, base_head: str
) -> None:
    port = Port(touched=touched)
    request = window_request(101, refused_window(), base_head=base_head)
    result = handle(request, port)
    assert result.outcomes == ()
    assert result.state.window_memo == request.state.window_memo


def test_portheal_refusal_recorded_without_a_base_is_tried_once_more() -> None:
    port = Port(("refused", "no"))
    result = handle(window_request(101, refused_window(base="")), port)
    assert rows(result) == [("window_heal", WINDOW, "refused")]
    assert result.state.window_memo[WINDOW].fails == 1


def merge_request(
    *merge_rows: ModelHealMergeRow,
    targets: dict[str, str] | None = None,
    leased: tuple[str, ...] = (),
    elapsed_s: float = 0.0,
    state: ModelHealState | None = None,
) -> ModelPrLandingHealRequest:
    targets = targets or {PR: HEAD}
    return ModelPrLandingHealRequest(
        operation="merge_conflict_heal",
        tick=3106,
        targets=targets,
        head_refs=dict.fromkeys(targets, "branch"),
        bases=dict.fromkeys(targets, "main"),
        leased=leased,
        merge_rows=merge_rows,
        elapsed_s=elapsed_s,
        tick_budget_s=1500.0,
        state=state or ModelHealState(),
    )


def merge_row(
    number: int,
    head: str = HEAD,
    outcome: str = "failed",
    detail: str = REFUSED,
    kind: str = "merge",
) -> ModelHealMergeRow:
    return ModelHealMergeRow(
        kind=kind,
        subject=f"OmniNode-ai/omnimarket#{number}",
        head_sha=head,
        outcome=outcome,
        detail=detail,
    )


def test_portheal_merge_refused_for_conflicts_is_healed_in_the_same_tick() -> None:
    port = Port(("healed", "pushed"))
    targets = {f"omnimarket#{n}": HEAD for n in (837, 838, 839, 840, 842)}
    untouched = ModelHealEntry(head=MOVED, base="unread", tick=3100)
    state = ModelHealState(memo={"omnimarket#1": untouched})
    request = merge_request(
        merge_row(837),
        merge_row(838, outcome="merged", detail=""),
        merge_row(839, detail="GraphQL: Pull Request is not mergeable"),
        merge_row(840),
        merge_row(842, head=MOVED),
        targets=targets,
        leased=("omnimarket#840",),
        state=state,
    )
    result = handle(request, port)
    assert rows(result) == [
        ("contract_heal", "omnimarket#837", "healed"),
        ("contract_heal", "omnimarket#840", "held"),
    ]
    assert [o.merge_refused for o in result.outcomes] == [True, True]
    assert port.calls == [(PR, "branch", HEAD, "main")]
    assert result.state.memo == {"omnimarket#1": untouched}  # this heal prunes nothing


def test_portheal_refused_heal_after_a_merge_refusal_backs_off_for_the_next_tick() -> (
    None
):
    port = Port(("refused", "conflict outside contracts/*.yaml: src/a.py"))
    first = handle(merge_request(merge_row(837)), port)
    assert rows(first) == [("contract_heal", PR, "refused")]
    next_tick = ModelPrLandingHealRequest(
        operation="contract_heal",
        tick=3107,
        targets={PR: HEAD},
        state=first.state,
    )
    assert handle(next_tick, port).outcomes == ()
    assert len(port.calls) == 1


def test_portheal_merge_refusal_past_the_tick_budget_waits() -> None:
    port = Port()
    result = handle(merge_request(merge_row(837), elapsed_s=1400.0), port)
    assert rows(result) == [("contract_heal", PR, "deferred")]
    assert result.outcomes[0].merge_refused
    assert port.calls == []


@pytest.mark.parametrize(
    "row",
    [merge_row(837, outcome="merged"), merge_row(837, kind="arm")],
    ids=["outcome-not-failed", "kind-not-merge"],
)
def test_portheal_only_a_failed_merge_row_is_healed(row: ModelHealMergeRow) -> None:
    port = Port()
    result = handle(merge_request(row), port)
    assert result.outcomes == ()
    assert port.calls == []


def test_portheal_merge_heal_keeps_the_heals_running_elsewhere() -> None:
    running = ModelHealRepoState(running={"omnibase_infra#5": HEAD})
    state = ModelHealState(repos={"omnibase_infra": running})
    result = handle(
        merge_request(merge_row(837), state=state), Port(("healed", "pushed"))
    )
    assert rows(result) == [("contract_heal", PR, "healed")]
    assert result.state.repos == {"omnibase_infra": running}


def autobind_request(
    state: ModelHealState | None = None,
    *,
    window: str = "MERGED",
    budget: int = 5,
    declines: dict[str, str] | None = None,
    head: str = HEAD,
) -> ModelPrLandingHealRequest:
    return ModelPrLandingHealRequest(
        operation="autobind_redrive",
        targets={PR: head},
        declines={PR: DECLINE} if declines is None else declines,
        window_states={13448: window},
        read_budget=budget,
        now="2026-10-02T12:00:00Z",
        state=state or ModelHealState(),
    )


@pytest.mark.parametrize("closed_as", ["MERGED", "CLOSED"])
def test_portheal_autobind_redrives_once_its_window_merged_or_closed(
    closed_as: str,
) -> None:
    autobind = Autobind()
    first = handle(autobind_request(window=closed_as), autobind=autobind)
    assert rows(first) == [("autobind_redrive", PR, "dispatched")]
    assert first.outcomes[0].window_state == closed_as
    again = handle(
        autobind_request(first.state, window=closed_as, declines={}),
        autobind=autobind,
    )
    assert again.outcomes == ()
    assert autobind.calls == [PR]


@pytest.mark.parametrize("window", ["OPEN", "UNKNOWN"])
def test_portheal_autobind_waits_while_its_window_is_not_over(window: str) -> None:
    autobind = Autobind()
    waiting = handle(autobind_request(window=window), autobind=autobind)
    assert waiting.outcomes == ()
    later = handle(autobind_request(waiting.state, declines={}), autobind=autobind)
    assert rows(later) == [("autobind_redrive", PR, "dispatched")]


def test_portheal_autobind_over_the_quota_is_skipped_and_tried_later() -> None:
    autobind = Autobind()
    skipped = handle(autobind_request(budget=0), autobind=autobind)
    assert rows(skipped) == [("autobind_redrive", PR, "skipped")]
    later = handle(autobind_request(skipped.state), autobind=autobind)
    assert rows(later) == [("autobind_redrive", PR, "dispatched")]


def window_redrives(autobind: Autobind, windows: tuple[int, ...]) -> list[int]:
    """One head declined by each window in turn: the re-drives each pass asked for."""
    state = ModelHealState()
    outcomes = []
    for window in windows:
        result = handle(
            ModelPrLandingHealRequest(
                operation="autobind_redrive",
                targets={PR: HEAD},
                declines={PR: DECLINE.replace("13448", str(window))},
                window_states={window: "MERGED"},
                read_budget=5,
                state=state,
            ),
            autobind=autobind,
        )
        state = result.state
        outcomes.append(len(result.outcomes))
    return outcomes


@pytest.mark.parametrize(("cap", "asked"), [(1, [1, 0, 0, 0]), (3, [1, 1, 1, 0])])
def test_portheal_autobind_cap_is_the_stored_redrives_per_head(
    operating_limits_store: LimitsStore, cap: int, asked: list[int]
) -> None:
    operating_limits_store.records[RECORD] = {"autobind_max_per_head": cap}
    assert window_redrives(Autobind(), (1, 2, 3, 4)) == asked


@pytest.mark.parametrize(
    "stored", [None, {}, {"autobind_max_per_head": 0}, ConnectionError("down")]
)
def test_portheal_autobind_with_its_limit_unread_dispatches_nothing(
    operating_limits_store: LimitsStore, stored: object
) -> None:
    operating_limits_store.records[RECORD] = stored
    autobind = Autobind()
    request = autobind_request()
    result = handle(request, autobind=autobind)
    assert autobind.calls == []
    assert result.outcomes == ()
    assert result.state == request.state
    assert result.terminal_failure_cause is not None
    assert "LIMITS_UNREAD" in result.terminal_failure_cause
    assert "autobind_max_per_head" in result.terminal_failure_cause


def test_portheal_autobind_with_nothing_due_reads_no_limit(
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records[RECORD] = None
    result = handle(autobind_request(window="OPEN"), autobind=Autobind())
    assert result.terminal_failure_cause is None


@pytest.mark.parametrize(
    ("request_model", "reading"),
    [
        (merge_request(merge_row(837)), "elapsed_s"),
        (autobind_request(), "read_budget"),
    ],
)
def test_portheal_a_tick_reading_left_out_is_refused(
    request_model: ModelPrLandingHealRequest, reading: str
) -> None:
    left_out = ModelPrLandingHealRequest.model_validate(
        request_model.model_dump(exclude={reading})
    )
    with pytest.raises(ValueError, match=reading):
        handle(left_out, Port(), Autobind())


def test_portheal_autobind_ignores_a_decline_for_another_reason() -> None:
    result = handle(
        autobind_request(declines={PR: "reason=skip:PR_DRAFT"}), autobind=Autobind()
    )
    assert result.outcomes == ()


def test_portheal_autobind_without_a_dispatch_port_fails_and_keeps_its_memory() -> None:
    request = autobind_request()
    result = handle(request)
    assert result.outcomes == ()
    assert result.state == request.state
    assert result.terminal_failure_cause is not None
    assert "autobind port unresolved" in result.terminal_failure_cause


def test_portheal_autobind_dispatches_no_more_than_the_read_budget() -> None:
    other = "omnimarket#838"
    autobind = Autobind()
    result = handle(
        ModelPrLandingHealRequest(
            operation="autobind_redrive",
            targets={PR: HEAD, other: HEAD},
            declines={PR: DECLINE, other: DECLINE},
            window_states={13448: "MERGED"},
            read_budget=1,
        ),
        autobind=autobind,
    )
    assert rows(result) == [
        ("autobind_redrive", PR, "dispatched"),
        ("autobind_redrive", other, "skipped"),
    ]
    assert autobind.calls == [PR]


def test_portheal_autobind_retries_a_failed_dispatch_for_the_same_window() -> None:
    autobind = Autobind(("failed", "the producer refused"))
    first = handle(autobind_request(), autobind=autobind)
    assert rows(first) == [("autobind_redrive", PR, "failed")]
    second = handle(autobind_request(first.state, declines={}), autobind=autobind)
    assert rows(second) == [("autobind_redrive", PR, "dispatched")]
    assert autobind.calls == [PR, PR]


def test_portheal_contract_heal_drops_memory_of_prs_it_no_longer_targets() -> None:
    state = ModelHealState(
        memo={"omnimarket#1": ModelHealEntry(head=HEAD)},
        repos={
            "omnibase_infra": ModelHealRepoState(running={"omnibase_infra#5": HEAD})
        },
    )
    request = ModelPrLandingHealRequest(
        operation="contract_heal", targets={PR: HEAD}, state=state
    )
    result = handle(request, Port(("healed", "pushed")))
    assert result.state.memo == {}
    assert result.state.repos == {}


def test_portheal_contract_heal_tries_a_moved_head_at_once() -> None:
    state = ModelHealState(memo={PR: ModelHealEntry(head=HEAD, tick=100)})
    request = ModelPrLandingHealRequest(
        operation="contract_heal", tick=101, targets={PR: MOVED}, state=state
    )
    assert rows(handle(request, Port(("healed", "pushed")))) == [
        ("contract_heal", PR, "healed")
    ]


def test_portheal_held_targets_need_no_heal_port() -> None:
    holds = {PR: "a lane owns it", WINDOW: "a lane owns it"}
    contract = handle(
        ModelPrLandingHealRequest(
            operation="contract_heal", targets={PR: HEAD}, holds=holds
        )
    )
    assert rows(contract) == [("contract_heal", PR, "held")]
    window = handle(window_request(1, holds=holds))
    assert rows(window) == [("window_heal", WINDOW, "held")]


@pytest.mark.parametrize(
    "request_",
    [
        merge_request(
            merge_row(837),
            state=ModelHealState(memo={"omnimarket#1": ModelHealEntry(head=HEAD)}),
        ),
        window_request(101, refused_window(), head=MOVED),
    ],
    ids=["merge_conflict_heal", "window_heal"],
)
def test_portheal_heal_without_a_port_fails_and_keeps_its_memory(
    request_: ModelPrLandingHealRequest,
) -> None:
    result = handle(request_)
    assert result.outcomes == ()
    assert result.state == request_.state
    assert result.terminal_failure_cause is not None
    assert "heal port unresolved" in result.terminal_failure_cause


def test_portheal_merge_heal_needs_the_tick_budget() -> None:
    request = ModelPrLandingHealRequest(
        operation="merge_conflict_heal", targets={PR: HEAD}
    )
    with pytest.raises(ValueError, match="tick_budget_s"):
        handle(request)


def test_portheal_merge_row_without_a_head_is_not_healed() -> None:
    result = handle(merge_request(merge_row(837, head=""), targets={PR: ""}), Port())
    assert result.outcomes == ()


def test_portheal_merge_heal_that_just_fits_the_tick_budget_runs() -> None:
    result = handle(
        merge_request(merge_row(837), elapsed_s=1260.0), Port(("healed", "pushed"))
    )
    assert rows(result) == [("contract_heal", PR, "healed")]


def test_portheal_merge_heal_leaves_the_request_state_as_it_was() -> None:
    request = merge_request(merge_row(837))
    handle(request, Port(("refused", "no")))
    assert request.state == ModelHealState()


def test_portheal_window_memory_lasts_while_the_window_is_open() -> None:
    def request(open_subjects: tuple[str, ...]) -> ModelPrLandingHealRequest:
        return ModelPrLandingHealRequest(
            operation="window_heal",
            targets={},
            open_subjects=open_subjects,
            state=refused_window(),
        )

    assert handle(request((WINDOW,))).state.window_memo == refused_window().window_memo
    assert handle(request(())).state.window_memo == {}


def test_portheal_refused_window_records_its_base_and_a_moved_head_is_tried() -> None:
    first = handle(window_request(10), Port(("refused", "no")))
    assert first.state.window_memo[WINDOW].base == BASE
    moved = handle(
        window_request(11, first.state, head=MOVED), Port(("healed", "pushed"))
    )
    assert rows(moved) == [("window_heal", WINDOW, "healed")]


def test_portheal_window_asks_what_the_base_advance_touched() -> None:
    port = Port(touched=False)
    handle(window_request(101, refused_window(), base_head=ADVANCED), port)
    assert port.touch_calls == [(WINDOW, BASE, ADVANCED, HEAD)]


def test_portheal_window_port_that_cannot_read_the_base_waits_for_the_backoff() -> None:
    class HealOnly:
        def heal(
            self, subject: str, head_ref: str, head: str, base: str
        ) -> tuple[str, str]:
            return "healed", "pushed"

    request = window_request(101, refused_window(), base_head=ADVANCED)
    assert handle(request, cast(Port, HealOnly())).outcomes == ()


def test_portheal_window_head_that_moved_under_the_heal_is_forgotten() -> None:
    result = handle(window_request(200, refused_window()), Port(("head-moved", "")))
    assert result.state.window_memo == {}


def test_portheal_union_port_over_a_git_that_cannot_read_the_base_says_none() -> None:
    port = ContractUnionHealPort(
        cast(ContractGitPort, object()), cast(ContractMergePort, object())
    )
    assert port.base_touches(PR, BASE, ADVANCED, HEAD) is None


def test_portheal_autobind_records_the_window_and_time_of_a_redrive() -> None:
    request = autobind_request()
    result = handle(request, autobind=Autobind())
    assert result.outcomes[0].window == "OCC#13448"
    assert result.state.autobind_dispatched[f"{PR}@{HEAD}"] == (
        ModelAutobindDispatch(
            window=13448, at="2026-10-02T12:00:00Z", outcome="dispatched"
        ),
    )
    assert request.state == ModelHealState()


def test_portheal_autobind_keeps_memory_only_of_live_pull_requests() -> None:
    gone, kept = f"omnimarket#1@{HEAD}", f"omnimarket#2@{HEAD}"
    tried = (ModelAutobindDispatch(window=1, outcome="dispatched"),)
    result = handle(
        ModelPrLandingHealRequest(
            operation="autobind_redrive",
            targets={PR: HEAD},
            open_subjects=("omnimarket#2",),
            read_budget=5,
            state=ModelHealState(
                autobind_seen={gone: 1, kept: 1},
                autobind_dispatched={gone: tried, kept: tried},
            ),
        )
    )
    assert result.state.autobind_seen == {kept: 1}
    assert result.state.autobind_dispatched == {kept: tried}


@pytest.mark.parametrize(
    "declines",
    [
        {"omnimarket#9": DECLINE},
        {PR: "reason=skip:PR_DRAFT batch window companion: OCC#13448"},
    ],
    ids=["not-a-target", "another-reason-naming-a-window"],
)
def test_portheal_autobind_records_no_window_for_that_decline(
    declines: dict[str, str],
) -> None:
    result = handle(autobind_request(declines=declines), autobind=Autobind())
    assert result.terminal_failure_cause is None
    assert result.outcomes == ()
    assert result.state.autobind_seen == {}


def test_portheal_autobind_newer_decline_for_another_reason_clears_the_window() -> None:
    waiting = handle(autobind_request(window="OPEN"), autobind=Autobind())
    result = handle(
        autobind_request(waiting.state, declines={PR: "reason=skip:PR_DRAFT"}),
        autobind=Autobind(),
    )
    assert result.outcomes == ()
    assert result.state.autobind_seen == {}


def test_portheal_autobind_dispatch_that_raises_is_an_error_row() -> None:
    class Broken(Autobind):
        def dispatch(self, subject: str) -> tuple[str, str]:
            raise RuntimeError("producer unreachable")

    result = handle(autobind_request(), autobind=Broken())
    assert rows(result) == [("autobind_redrive", PR, "error")]
    assert result.outcomes[0].detail == "RuntimeError: producer unreachable"


def test_portheal_autobind_resolves_its_port_once_a_pass() -> None:
    resolved: list[type] = []

    class Counting(Container):
        def get_service(self, protocol: type) -> object:
            resolved.append(protocol)
            return super().get_service(protocol)

    other = "omnimarket#838"
    request = ModelPrLandingHealRequest(
        operation="autobind_redrive",
        targets={PR: HEAD, other: HEAD},
        declines={PR: DECLINE, other: DECLINE},
        window_states={13448: "MERGED"},
        read_budget=2,
    )
    handler = HandlerPrLandingHeal(
        cast(ModelONEXContainer, Counting(autobind=Autobind()))
    )
    assert len(handler.handle(request).outcomes) == 2
    assert resolved == [AUTOBIND_PORT]
