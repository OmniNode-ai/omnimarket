# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract heal (port unit cheal) replays the landing controller's recorded contract_heal rows.

The decision log (decisions.jsonl) of controller ticks 16464 to 16763 is not readable on the host that built this test,
so each row below is built from the controller code (the landing controller script, ``_heal_targets`` and the contract
heal node's ``repo_gate``) for the kind and outcome it names, one per recorded tick: refused 16465 and 16471, held 16470
and 16578, running 16589 and 16622, suspended 16593 and 16594, error 16627 and 16652. The expected kind, outcome and
backoff text are the ones those controller functions write.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import cast

import pytest
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.scm.scm_contract_merge_driver import ContractMergeDriver
from omnimarket.models.model_contract_heal_conflict import ConflictedFile
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    ContractUnionHealPort,
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelHealRepoState,
    ModelHealSettings,
    ModelHealState,
    ModelPrLandingHealRequest,
)
from tests.nodes.node_ticket_contract_merge_compute.test_golden_chain_ticket_contract_merge import (
    HEAD as BASE_TEXT,
)
from tests.nodes.node_ticket_contract_merge_compute.test_golden_chain_ticket_contract_merge import (
    side,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
MOVED = "b" * 40


class Passes:
    """Successive passes of one workflow: each request carries the state the last result returned."""

    def __init__(self, state: ModelHealState | None = None) -> None:
        self.state = state or ModelHealState()


class Container:
    """A container that resolves the one heal port."""

    def __init__(self, port: ScriptedPort) -> None:
        self.port = port

    def get_service(self, protocol: type) -> ScriptedPort:
        return self.port


class ScriptedPort:
    """A heal port that answers from a script and records the heals it was asked for."""

    def __init__(self, *answers: tuple[str, str] | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, str, str, str]] = []

    def heal(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> tuple[str, str]:
        self.calls.append((subject, head_ref, head, base))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def request(
    tick: int,
    *,
    subject: str = "omnimarket#7001",
    head: str = HEAD,
    holds: dict[str, str] | None = None,
    leased: tuple[str, ...] = (),
    settings: ModelHealSettings | None = None,
) -> ModelPrLandingHealRequest:
    return ModelPrLandingHealRequest(
        operation="contract_heal",
        tick=tick,
        targets={subject: head},
        head_refs={subject: "omn-1-branch"},
        bases={subject: "dev"},
        holds=holds or {},
        leased=leased,
        settings=settings or ModelHealSettings(),
    )


def run(store: Passes, port: ScriptedPort, req: ModelPrLandingHealRequest):
    clock = iter(float(i) for i in range(1000))
    handler = HandlerPrLandingHeal(cast(ModelONEXContainer, Container(port)))
    handler.clock = lambda: next(clock)
    result = handler.handle(req.model_copy(update={"state": store.state}))
    store.state = result.state
    return result


def test_cheal_refused_ticks_16465_and_16471_back_off_then_double() -> None:
    store, port = (
        Passes(),
        ScriptedPort(
            ("refused", "conflict outside contracts/*.yaml: src/x.py"),
            ("refused", "conflict outside contracts/*.yaml: src/x.py"),
        ),
    )
    first = run(store, port, request(16465)).outcomes[0]
    assert (first.kind, first.outcome) == ("contract_heal", "refused")
    assert first.detail.endswith("[backoff 3 ticks]")
    assert store.state.memo["omnimarket#7001"].fails == 1
    second = run(store, port, request(16471)).outcomes[0]  # 6 ticks on: due again
    assert (second.kind, second.outcome) == ("contract_heal", "refused")
    assert second.detail.endswith("[backoff 6 ticks]")
    assert store.state.memo["omnimarket#7001"].fails == 2
    assert len(port.calls) == 2


def test_cheal_refused_head_inside_its_backoff_is_not_tried_again() -> None:
    store, port = Passes(), ScriptedPort(("refused", "no"))
    run(store, port, request(16465))
    assert run(store, port, request(16466)).outcomes == ()
    assert len(port.calls) == 1


def test_cheal_held_ticks_16470_and_16578_never_call_the_port() -> None:
    store, port = Passes(), ScriptedPort()
    held = run(store, port, request(16470, holds={"omnimarket#7001": "lane owns it"}))
    assert [(o.kind, o.outcome, o.detail) for o in held.outcomes] == [
        ("contract_heal", "held", "lane owns it")
    ]
    leased = run(store, port, request(16578, leased=("omnimarket#7001",)))
    assert [(o.outcome, o.detail) for o in leased.outcomes] == [
        ("held", "a landing worker holds its lease")
    ]
    assert port.calls == []
    assert store.state.memo == {}  # a held head is no failure


def test_cheal_running_ticks_16589_and_16622_hold_the_pr_pending() -> None:
    store = Passes()
    port = ScriptedPort(
        ("running", "a detached heal runs"), ("running", "a detached heal runs")
    )
    first = run(store, port, request(16589))
    assert [(o.kind, o.outcome) for o in first.outcomes] == [
        ("contract_heal", "running")
    ]
    assert first.contract_healed == {"omnimarket#7001": HEAD}
    assert store.state.repos["omnimarket"].running == {"omnimarket#7001": HEAD}
    second = run(store, port, request(16622))
    assert second.outcomes[0].outcome == "running"
    assert second.contract_healed == {"omnimarket#7001": HEAD}


def test_cheal_suspended_ticks_16593_and_16594_go_to_the_conflict_worker() -> None:
    store = Passes(
        ModelHealState(
            repos={
                "omnimarket": ModelHealRepoState(
                    fails=2, tick=16592, detail="the commit's hooks ran past 2400s"
                )
            }
        )
    )
    port = ScriptedPort()
    for tick in (16593, 16594):
        result = run(store, port, request(tick))
        (row,) = result.outcomes
        assert (row.kind, row.outcome) == ("contract_heal", "suspended")
        assert "2 heals in a row failed in omnimarket" in row.detail
        assert "a probe heal in" in row.detail
        assert result.contract_healed == {}
    assert port.calls == []


def test_cheal_error_ticks_16627_and_16652_back_off_and_trip_the_repository() -> None:
    store = Passes()
    port = ScriptedPort(
        RuntimeError("git commit exited 1"), TimeoutError("git past its timeout")
    )
    first = run(store, port, request(16627)).outcomes[0]
    assert (first.kind, first.outcome) == ("contract_heal", "error")
    assert first.detail.startswith("RuntimeError: git commit exited 1")
    assert first.detail.endswith("[backoff 3 ticks]")
    second = run(store, port, request(16652)).outcomes[0]
    assert second.outcome == "error"
    assert second.detail.startswith("TimeoutError:")
    assert store.state.repos["omnimarket"].fails == 2  # the repository's trip count


def test_cheal_healed_clears_the_backoff_and_the_repository() -> None:
    store = Passes()
    port = ScriptedPort(("error", "x"), ("healed", "pushed"))
    run(store, port, request(16627))
    assert "omnimarket#7001" in store.state.memo
    result = run(store, port, request(16631))
    assert result.outcomes[0].outcome == "healed"
    assert result.contract_healed == {"omnimarket#7001": HEAD}
    assert store.state.memo == {}
    assert store.state.repos == {}


def test_cheal_budget_spent_defers_the_heals_behind_the_first() -> None:
    store = Passes()
    port = ScriptedPort(("healed", "pushed"))
    req = ModelPrLandingHealRequest(
        operation="contract_heal",
        tick=16700,
        targets={"omnimarket#1": HEAD, "omnimarket#2": MOVED},
        head_refs={"omnimarket#1": "r1", "omnimarket#2": "r2"},
        bases={"omnimarket#1": "dev", "omnimarket#2": "dev"},
        settings=ModelHealSettings(budget_s=0.5),
    )
    result = run(store, port, req)
    assert [(o.subject, o.outcome) for o in result.outcomes] == [
        ("omnimarket#1", "healed"),
        ("omnimarket#2", "deferred"),
    ]
    assert "heal budget 0s spent" in result.outcomes[1].detail


class FakeGit:
    def __init__(self, files: Sequence[ConflictedFile]) -> None:
        self.files = list(files)
        self.pushed: dict[str, str] = {}

    def conflicts(
        self, subject: str, head_ref: str, head: str, base: str
    ) -> Sequence[ConflictedFile]:
        return self.files

    def push_merge(
        self,
        subject: str,
        head_ref: str,
        head: str,
        base: str,
        merged: Mapping[str, str],
    ) -> tuple[str, str]:
        self.pushed = dict(merged)
        return "healed", f"pushed {len(merged)} contract(s)"


def test_cheal_union_heals_a_pr_whose_only_conflict_is_a_ticket_contract() -> None:
    git = FakeGit(
        [
            ConflictedFile(
                "contracts/OMN-1.yaml",
                BASE_TEXT,
                side(("pr", "AC2")),
                side(("dev", "AC3")),
            )
        ]
    )
    outcome, _ = ContractUnionHealPort(git, ContractMergeDriver(timeout_s=60.0)).heal(
        "omnimarket#1", "r", HEAD, "dev"
    )
    assert outcome == "healed"
    merged = git.pushed["contracts/OMN-1.yaml"]
    assert "dod-pr" in merged
    assert "dod-dev" in merged


def test_cheal_union_refuses_a_conflict_outside_the_contracts() -> None:
    git = FakeGit([ConflictedFile("src/x.py", "", "a", "b")])
    outcome, detail = ContractUnionHealPort(
        git, ContractMergeDriver(timeout_s=60.0)
    ).heal("omnimarket#1", "r", HEAD, "dev")
    assert (outcome, detail) == (
        "refused",
        "conflict outside contracts/*.yaml: src/x.py",
    )
    assert git.pushed == {}


def test_cheal_union_refuses_a_divergent_contract_and_pushes_nothing() -> None:
    git = FakeGit(
        [
            ConflictedFile(
                "contracts/OMN-1.yaml",
                BASE_TEXT,
                side(("pr", "AC2")),
                side(("pr", "AC3")),
            )
        ]
    )
    outcome, detail = ContractUnionHealPort(
        git, ContractMergeDriver(timeout_s=60.0)
    ).heal("omnimarket#1", "r", HEAD, "dev")
    assert outcome == "refused"
    assert detail.startswith("contracts/OMN-1.yaml:")
    assert git.pushed == {}
