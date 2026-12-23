# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded trial on the committed runner (OMN-28227 AC5).

58 recorded cases over two effect, two reducer and two orchestrator nodes run from
their declared scenario to the node's real answer, healthy and with each of 18 planted
faults. A case red on correct code and a fault no case turns red are listed here by
name; a change to either list is a finding, not a number to raise.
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
_LEAST_PASSING = 55
_LEAST_CAUGHT = 15

# Red on correct code. No expected value is changed to make one pass.
_RED_ON_CORRECT_CODE: dict[tuple[str, str], str] = {}

# Planted faults no case turns red.
_MISSED_FAULTS: dict[tuple[str, str], str] = {}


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
def test_the_recorded_trial_passes_on_correct_code_and_catches_planted_faults(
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
        print(f"\nrecorded trial: {len(healthy) - len(red)} of {len(healthy)} pass")
        for (node, case), why in sorted(red.items()):
            print(f"  red on correct code: {node} {case}: {why[:110]}")
        print(f"planted faults caught: {len(caught) - len(missed)} of {len(caught)}")
        for (node, fault), cases in sorted(caught.items()):
            print(f"  {node} {fault}: {', '.join(cases) if cases else 'MISSED'}")

    assert len(healthy) == _CASES
    assert set(red) == set(_RED_ON_CORRECT_CODE)
    assert len(healthy) - len(red) >= _LEAST_PASSING
    assert set(missed) == set(_MISSED_FAULTS)
    assert len(caught) - len(missed) >= _LEAST_CAUGHT
