# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded trial through the committed scenario runner (OMN-28227 AC5).

58 recorded situations of six nodes run from the declared scenario to each node's
real answer, then again with each of 18 planted faults. A fault counts as caught
only when a case that passes without it fails on an assertion with it. A case that
cannot run stays in the count.

One node, the landing reducer, declares no event bus, so its two topics here are
made up; every other node runs on the topics of its own contract.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.chain_scenarios.assertions import assert_scenario
from omnimarket.handlers.chain_scenarios.errors import ChainScenarioAssertionError
from tests.chains.scenarios.recorded_trial.faults import FAULTS
from tests.chains.scenarios.recorded_trial.loader import (
    recorded_document,
    recorded_node,
)
from tests.chains.scenarios.recorded_trial.replay import RESULT_PREFIX
from tests.chains.scenarios.recorded_trial.sets import REDUCER

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]

_EFFECT = "node_delegation_check_transition_effect"
_SEAMS = "node_contract_seams_reducer"
_GOAL = "node_goal_verification_orchestrator"
_LANDING = "node_pr_landing_orchestrator"

_CASE_COUNTS = {
    _EFFECT: 7,
    _SEAMS: 11,
    _GOAL: 7,
    REDUCER: 18,
    "node_pr_landing_github_effect": 12,
    _LANDING: 3,
}

# Cases that fail on unfaulted code. Their expected values are the trial's, not the
# node's answers.
_FAILING = {
    # States no alarm; the scan publishes an all-clear flap alarm request.
    (_EFFECT, "e10_transition_older_than_max_age_is_history"),
    # State the guard that held the forward step; the node reports no failed guard.
    (_SEAMS, "r2_no_contract_is_refused"),
    (_SEAMS, "r4_seam_mismatch_is_refused"),
}

# Planted faults no passing case turns red.
_MISSED = {
    # A wrong attempt count in the decision: no case states a decision field.
    (_GOAL, "M1"),
    # Failed guards dropped: the two cases that state one already fail.
    (_SEAMS, "M2"),
    # The arm gate never decides: no case reaches it with one input.
    (_LANDING, "M2"),
}


def _replay(run: tuple[str, str | None]) -> dict[str, str | None]:
    node_name, fault = run
    command = [sys.executable, "-m", "tests.chains.scenarios.recorded_trial.replay"]
    command += [node_name, *([fault] if fault else [])]
    done = subprocess.run(
        command, cwd=_ROOT, capture_output=True, text=True, check=False
    )
    for line in done.stdout.splitlines():
        if line.startswith(RESULT_PREFIX):
            verdicts: dict[str, str | None] = json.loads(line[len(RESULT_PREFIX) :])
            return verdicts
    raise AssertionError(f"{node_name} {fault}: no result\n{done.stderr[-4000:]}")


def test_recorded_trial_passes_the_cases_and_catches_the_faults() -> None:
    runs: list[tuple[str, str | None]] = [(node_name, None) for node_name in FAULTS]
    runs += [(name, fault) for name, (_, faults) in FAULTS.items() for fault in faults]
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        results = dict(zip(runs, pool.map(_replay, runs), strict=True))

    baseline = {name: results[(name, None)] for name in FAULTS}
    assert {name: len(found) for name, found in baseline.items()} == _CASE_COUNTS
    failing = {
        (name, case): why
        for name, found in baseline.items()
        for case, why in found.items()
        if why is not None
    }
    caught, missed = set(), set()
    for name, fault in runs[len(FAULTS) :]:
        assert fault is not None
        turned = [
            case
            for case, why in results[(name, fault)].items()
            if why is not None
            and not why.startswith("CANNOT_RUN")
            and baseline[name][case] is None
        ]
        (caught if turned else missed).add((name, fault))

    assert set(failing) == _FAILING, failing
    assert missed == _MISSED
    assert sum(_CASE_COUNTS.values()) - len(failing) >= 55
    assert len(caught) >= 15
    assert len(caught) + len(missed) == 18


async def test_recorded_trial_a_wrong_expected_value_turns_its_case_red(
    tmp_path: Path,
) -> None:
    subject = recorded_node(_SEAMS, tmp_path)
    (chosen,) = [c for c in subject.scenario.cases if c.case_name == "r3_scaffolded"]
    run = await subject.run(chosen)
    assert_scenario(run, chosen, subject.scenario)
    (expected,) = chosen.expected_events
    wrong = expected.model_copy(update={"fields": {**expected.fields, "moved": 1}})
    with pytest.raises(ChainScenarioAssertionError):
        assert_scenario(
            run,
            chosen.model_copy(update={"expected_events": (wrong,)}),
            subject.scenario,
        )


@pytest.mark.parametrize("node_name", sorted(_CASE_COUNTS))
def test_recorded_trial_only_the_landing_reducer_has_made_up_topics(
    node_name: str,
) -> None:
    own = yaml.safe_load(
        (_ROOT / "src/omnimarket/nodes" / node_name / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )
    declared = set((own.get("event_bus") or {}).get("subscribe_topics") or ())
    cases = recorded_document(node_name)["chain_scenarios"]["cases"]
    used = {case["input"]["topic"] for case in cases}
    assert (used <= declared) is (node_name != REDUCER)
