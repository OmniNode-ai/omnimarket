# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Replay of the lab runtime run of the lander over omnimarket#8952 (OMN-20866).

The pull request merged green on 2026-12-25 with a lab proof recorded for its
head before the merge; only the rows recorded before it are replayed. One successful optional check run
is left out because the public-repository check refuses its name. The fixture holds its recorded check runs, its required
contexts and the times of its recorded ``LAB PROOF PASS`` rows. The real
handler, reducer, classifier, arm gate, contract config and projection reader
run; only the database connection is a stand-in.

Inputs given here by hand, because none was recorded: the goal judgment, the
HOLD row of the held case and the newer head of the stale-proof case. The
arm action is enforce and the GitHub write mode dry_run, as in the run; one case
binds writes to enforce, with no network, to reach ARMED.

An incomplete input stops the replay and names what is missing; it is never
reported as a held or a refused pull request.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_pr_arm_gate_compute.handlers.handler_arm_gate import (
    HandlerPrArmGate,
)
from omnimarket.nodes.node_pr_landing_github_effect.models import (
    EnumPrLandingGithubMode,
    EnumPrLandingGithubOperation,
    ModelGithubCheckRunFact,
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.handlers import (
    HandlerPrLandingOrchestrator,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models import EnumPrLandingState
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.contract_config import (
    load_contract_config,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.gate_facts_reader import (
    ProjectionGateFactsReader,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.row_store import (
    InMemoryPrLandingRowStore,
)
from omnimarket.nodes.node_pr_landing_reducer.handlers.handler_pr_landing_reducer import (
    HandlerPrLandingReducer,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import (
    T0,
    admit_goal,
    answer,
    only_request,
    requests_in,
)
from tests.unit.nodes.node_pr_landing_orchestrator.test_pr_landing_gate_facts_omn_20866 import (
    _head_checks_answer,
    _observed,
    _pr_state,
    _transitions,
)

pytestmark = pytest.mark.unit

CANARY = "OmniNode-ai/omnimarket"
_FIXTURE = (
    Path(__file__).resolve().parents[1]
    / "fixtures/pr_landing/lab_runtime_replay/omnimarket_8952.json"
)
_INPUTS = (
    "head_sha",
    "required_contexts",
    "check_runs",
    "lab_proof_rows_recorded_at",
)
_HOLD_ID = "2026-12-26T00:00:00Z-replay-hold"
_NEWER_HEAD = "a" * 40


def _load_inputs(path: Path = _FIXTURE) -> dict[str, Any]:
    """The recorded inputs, complete, or an error that names what is missing."""
    data: dict[str, Any] = json.loads(path.read_text("utf-8"))
    missing = [name for name in _INPUTS if not data.get(name)]
    if missing:
        msg = f"not judged, missing input: {', '.join(missing)}"
        raise ValueError(msg)
    return data


class _Projection:
    """The three reads the projection reader makes, over the recorded rows."""

    def __init__(self, data: dict[str, Any], *, proof: bool, hold: bool) -> None:
        self._data, self._proof, self._hold = data, proof, hold

    async def fetch(self, query: str, *args: object) -> list[dict[str, Any]]:
        if "lab_proof_receipts" in query:
            return []
        if "row_type = 'RELEASE'" in query:
            if not self._proof:
                return []
            head = self._data["head_sha"][:10]
            merged = datetime.fromisoformat(self._data["merged_at"])
            return [
                {
                    "row_id": at,
                    # as far before the replay's clock as it was before the merge
                    "row_ts": T0 - (merged - datetime.fromisoformat(at)),
                    "raw_row": f"{at} | RELEASE | result=PASS | LAB PROOF PASS: "
                    f"omnimarket#{self._data['pr_number']} head {head} on a lab host",
                }
                for at in self._data["lab_proof_rows_recorded_at"]
                if at < self._data["merged_at"]
            ]
        row = {
            "newest": T0,
            "entity_key": None,
            "repo": None,
            "pr": None,
            "scope_surface": None,
            "until_at": None,
            "raw_row": None,
        }
        if self._hold:
            row.update(entity_key=f"hold:{_HOLD_ID}", pr="omnimarket#8952")
        return [row]

    async def close(self) -> None:
        return None


async def _replay(
    monkeypatch: pytest.MonkeyPatch,
    *,
    proof: bool = True,
    hold: bool = False,
    goal: bool = True,
    head: str | None = None,
    writes: EnumPrLandingGithubMode = EnumPrLandingGithubMode.DRY_RUN,
) -> tuple[HandlerPrLandingOrchestrator, list[Any]]:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", writes.value)
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")
    monkeypatch.setenv("OMNINODE_INTERNAL_DB_URL", "postgresql://replay")
    data = _load_inputs()
    config = load_contract_config()
    assert config.gate_facts is not None

    async def connect(_dsn: str) -> _Projection:
        return _Projection(data, proof=proof, hold=hold)

    handler = HandlerPrLandingOrchestrator(
        reducer=HandlerPrLandingReducer(),
        arm_gate=HandlerPrArmGate(),
        gate_facts=ProjectionGateFactsReader(config.gate_facts, connect=connect),
        store=InMemoryPrLandingRowStore(),
    )
    presented = head or data["head_sha"]
    pr = data["pr_number"]
    recorded = {
        "required_contexts": data["required_contexts"],
        "check_runs_body": {
            "check_runs": [
                {
                    "id": run_id,
                    "name": name,
                    "status": status,
                    "conclusion": conclusion,
                    "head_sha": presented,
                    "app": {"slug": "github-actions"},
                }
                for name, status, conclusion, run_id in data["check_runs"]
            ]
        },
    }
    assert ModelGithubCheckRunFact.from_check_runs_body(recorded["check_runs_body"])
    read = only_request(await handler.handle(_observed(pr, presented)))
    if goal:
        await admit_goal(handler, CANARY, pr, presented, at=T0 + timedelta(seconds=1))
    head_read = only_request(
        await handler.handle(answer(read, pr_state=_pr_state(pr, presented)))
    )
    emitted = await handler.handle(_head_checks_answer(head_read, recorded))
    return handler, emitted


async def test_enforce_recorded_green_pr_builds_the_dry_run_arm_at_its_head(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, emitted = await _replay(monkeypatch)
    assert [t.to_state for t in _transitions(emitted)] == [EnumPrLandingState.READY]
    arm: ModelPrLandingGithubRequest = only_request(emitted)
    assert arm.operation is EnumPrLandingGithubOperation.ARM_AUTO_MERGE
    assert arm.mode is EnumPrLandingGithubMode.DRY_RUN
    assert arm.head_sha == _load_inputs()["head_sha"]
    # A dry-run answer is not a write, so the row does not move to ARMED.
    assert _transitions(await handler.handle(answer(arm))) == []


async def test_enforce_recorded_green_pr_reaches_ready_then_armed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    handler, emitted = await _replay(
        monkeypatch, writes=EnumPrLandingGithubMode.ENFORCE
    )
    assert [t.to_state for t in _transitions(emitted)] == [EnumPrLandingState.READY]
    arm = only_request(emitted)
    assert arm.head_sha == _load_inputs()["head_sha"]
    armed = await handler.handle(answer(arm))
    assert [t.to_state for t in _transitions(armed)] == [EnumPrLandingState.ARMED]


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"hold": True}, f"ledger_hold_in_force: {_HOLD_ID}"),
        ({"proof": False}, "lab_pass_missing: no PASS lab proof for head c1176e2926dc"),
        (
            {"head": _NEWER_HEAD},
            "lab_pass_missing: no PASS lab proof for head aaaaaaaaaaaa",
        ),
        ({"goal": False}, "goal_unknown: no goal judgment of this pull request"),
    ],
    ids=["hold", "no-lab-proof", "proof-of-an-older-head", "no-goal-judgment"],
)
async def test_enforce_one_missing_fact_stops_the_arm_and_is_named(
    monkeypatch: pytest.MonkeyPatch, changed: dict[str, Any], reason: str
) -> None:
    _, emitted = await _replay(monkeypatch, **changed)
    assert requests_in(emitted) == []
    assert [t.withheld_reason for t in _transitions(emitted)] == [reason]


@pytest.mark.parametrize("name", _INPUTS)
def test_enforce_an_incomplete_input_is_not_judged_and_is_named(
    tmp_path: Path, name: str
) -> None:
    broken = tmp_path / "inputs.json"
    broken.write_text(json.dumps({**_load_inputs(), name: []}), encoding="utf-8")
    with pytest.raises(ValueError, match=f"not judged, missing input: {name}"):
        _load_inputs(broken)
