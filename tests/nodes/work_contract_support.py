"""Lab-runner boundary used by offline controls; no model or broker is called."""

import os
import subprocess
import sys
from pathlib import Path

from omnimarket.handlers.work_contracts.bindings import finish_check, prepare_check
from omnimarket.handlers.work_contracts.loader import load_corpus
from omnimarket.nodes.node_model_work_contract_compute.handlers.checks import (
    evaluate_schema,
)

ROOT = Path(__file__).parents[2]
CORPUS = ROOT / "src/omnimarket/configs/work_contracts"


def control_environment():
    """Child environment of a control: the checkout under test, not the host's dispatch venv.

    The omnimarket drift guard compares the interpreter's install with the canonical clone on a lab
    host and refuses a checkout venv, so a control that runs `onex node` (a frozen test's CLI binding)
    failed on every host with a clone while passing elsewhere. The checkout is the subject here, so that
    comparison is not; the frozen test, its pin and the evaluator are unchanged.
    """
    env = {
        k: v for k, v in os.environ.items() if k not in {"PYTHONPATH", "PYTEST_ADDOPTS"}
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(ROOT / "src")
    env["ONEX_ALLOW_OMNIMARKET_DRIFT"] = "1"
    return env


def run_control(contract, answer):
    if contract.acceptance.kind == "schema":
        return evaluate_schema(contract.acceptance.spec, answer.read_text())
    argv = prepare_check(contract, ROOT, answer)
    # The current project's locked interpreter is the lab binding, not a model-selected executable.
    argv = (sys.executable, *argv[1:])
    env = control_environment()
    try:
        result = subprocess.run(
            argv,
            cwd=ROOT,
            env=env,
            capture_output=True,
            timeout=contract.budgets.max_wall_s,
        )
    except subprocess.TimeoutExpired:
        return finish_check(contract, ROOT, exit_code=1, timed_out=True).passed
    if result.returncode not in (0, 1):
        raise AssertionError(
            f"{contract.contract_id}: evaluator failure {result.returncode}: {result.stderr.decode()[-2000:]} {result.stdout.decode()[-1000:]}"
        )
    return finish_check(contract, ROOT, exit_code=result.returncode).passed


# The corpus, cut for the three test files that share it (OMN-19684). A dod_evidence control
# runs pytest in a child process and those contracts were most of one file's run time, so
# they are dealt alternately to two files. The rest is every other contract.
CONTRACTS = load_corpus(CORPUS, input_root=ROOT)
DOD_CONTRACTS = [c for c in CONTRACTS if c.acceptance.kind == "dod_evidence"]
OTHER_CONTRACTS = [c for c in CONTRACTS if c.acceptance.kind != "dod_evidence"]


def check_negative_control_and_determinism(contract):
    assert {c.acceptance.kind for c in CONTRACTS} == {
        "command",
        "schema",
        "dod_evidence",
        "seeded_bug",
    }
    assert contract.controls is not None
    for control, expected in [
        (contract.controls.positive, True),
        (contract.controls.negative, False),
    ]:
        first = run_control(contract, ROOT / control.path)
        second = run_control(contract, ROOT / control.path)
        assert first == second == expected, contract.contract_id


def check_controls_and_evaluator_immutability(contract):
    assert contract.controls
    assert run_control(contract, ROOT / contract.controls.positive.path), (
        contract.contract_id
    )
    assert not run_control(contract, ROOT / contract.controls.negative.path), (
        contract.contract_id
    )
