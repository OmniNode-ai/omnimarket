# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The scenario trial replayed on the committed runner (OMN-28227).

58 recorded cases over two effect, two reducer and two orchestrator nodes run from
their declared scenario to the node's real answer, healthy and with each of 18 planted
faults. A case red on correct code and a fault no case turns red are listed here by
name; a change to either list is a finding, not a number to raise.

This pins the measured results. It does not assert the ticket's integration bar of 55
passing cases, which is not met: 53 pass.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import omnimarket
from tests.chains.scenarios.recorded_trial.faults import PLANTED_FAULTS
from tests.chains.scenarios.recorded_trial.run_node import RESULT_PREFIX

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[3]
_FAULTS = ("M1", "M2", "M3")
_CASES = 58

_UNNAMED_REFUSAL = "contract promise unclear: a refusal names no failed condition"

# Red on correct code, and why. No expected value is changed to make one pass.
_RED_ON_CORRECT_CODE: dict[tuple[str, str], str] = {
    ("node_contract_seams_reducer", "r2_no_contract_is_refused"): _UNNAMED_REFUSAL,
    ("node_contract_seams_reducer", "r4_seam_mismatch_is_refused"): _UNNAMED_REFUSAL,
    (
        "node_delegation_check_transition_effect",
        "e10_transition_older_than_max_age_is_history",
    ): "scenario too strict: the scan publishes a flap reading whose outcome is OK",
    (
        "node_pr_landing_github_effect",
        "h11_ledger_hold_withholds_the_arm",
    ): "not on this branch: the handler has no ledger hold gate",
    (
        "node_pr_landing_reducer",
        "p16_gate_withheld_returns_to_checks",
    ): "not on this branch: there is no gate_withheld observation",
}

# Planted faults no case turns red.
_MISSED_FAULTS: tuple[tuple[str, str], ...] = (
    ("node_contract_seams_reducer", "M2"),
    ("node_goal_verification_orchestrator", "M1"),
    ("node_pr_landing_orchestrator", "M2"),
)


def _run(node: str, variant: str, directory: Path) -> dict[str, str | None]:
    directory.mkdir(parents=True, exist_ok=True)
    source = Path(omnimarket.__file__).resolve().parents[1]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join((str(source), str(_REPO)))}
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.chains.scenarios.recorded_trial.run_node",
            node,
            variant,
            str(directory),
        ],
        capture_output=True,
        text=True,
        timeout=300,
        cwd=_REPO,
        env=env,
        check=False,
    )
    lines = [
        line for line in completed.stdout.splitlines() if line.startswith(RESULT_PREFIX)
    ]
    failure = (
        f"{node} {variant} exit {completed.returncode}: {completed.stderr[-2000:]}"
    )
    assert completed.returncode == 0, failure
    assert lines, failure
    verdicts: dict[str, str | None] = json.loads(lines[-1][len(RESULT_PREFIX) :])
    return verdicts


@pytest.mark.timeout(900)
def test_the_trial_replay_matches_its_listed_results(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jobs = [(n, v) for n in sorted(PLANTED_FAULTS) for v in ("healthy", *_FAULTS)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(
            zip(
                jobs,
                pool.map(lambda j: _run(*j, tmp_path / f"{j[0]}-{j[1]}"), jobs),
                strict=True,
            )
        )

    healthy = {
        (node, case): why
        for node in PLANTED_FAULTS
        for case, why in results[node, "healthy"].items()
    }
    red = {key: why for key, why in healthy.items() if why is not None}
    caught: dict[tuple[str, str], list[str]] = {}
    for node in PLANTED_FAULTS:
        for fault in _FAULTS:
            caught[node, fault] = [
                case
                for case, why in results[node, fault].items()
                if why is not None and healthy[node, case] is None
            ]
    missed = [key for key, cases in caught.items() if not cases]

    with capsys.disabled():
        print(f"\ntrial replay: {len(healthy) - len(red)} of {len(healthy)} pass")
        for (node, case), why in sorted(red.items()):
            print(f"  red on correct code: {node} {case}: {why[:110]}")
        print(f"planted faults caught: {len(caught) - len(missed)} of {len(caught)}")
        for (node, fault), cases in sorted(caught.items()):
            print(f"  {node} {fault}: {', '.join(cases) if cases else 'MISSED'}")

    assert len(healthy) == _CASES
    assert set(red) == set(_RED_ON_CORRECT_CODE)
    assert set(missed) == set(_MISSED_FAULTS)
