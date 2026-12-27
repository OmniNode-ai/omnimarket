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
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelHealEntry,
    ModelHealMergeRow,
    ModelHealSettings,
    ModelHealState,
    ModelPrLandingHealRequest,
    ModelPrLandingHealResult,
)

pytestmark = pytest.mark.unit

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

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        self.calls.append((subject, head_ref, head, base))
        return self.answers.pop(0)

    def base_touches(
        self, subject: str, old_base: str, new_base: str, head: str
    ) -> bool | None:
        return self.touched


class Autobind:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def dispatch(self, subject: str) -> tuple[str, str]:
        self.calls.append(subject)
        return "dispatched", ""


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
    number: int, head: str = HEAD, outcome: str = "failed", detail: str = REFUSED
) -> ModelHealMergeRow:
    return ModelHealMergeRow(
        kind="merge",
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


def test_portheal_autobind_stops_at_the_redrives_per_head() -> None:
    autobind = Autobind()
    settings = ModelHealSettings(autobind_max_per_head=1)
    first = handle(autobind_request(), autobind=autobind)
    second_window = ModelPrLandingHealRequest(
        operation="autobind_redrive",
        targets={PR: HEAD},
        declines={PR: DECLINE.replace("13448", "13594")},
        window_states={13594: "MERGED"},
        read_budget=5,
        settings=settings,
        state=first.state,
    )
    assert handle(second_window, autobind=autobind).outcomes == ()
    assert autobind.calls == [PR]


def test_portheal_autobind_cap_defaults_to_the_contracts_three_per_head() -> None:
    autobind = Autobind()
    state = ModelHealState()
    outcomes = []
    for window in (1, 2, 3, 4):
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
    assert outcomes == [1, 1, 1, 0]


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
