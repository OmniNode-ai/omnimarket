# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket's database checks run on a throwaway database, or are not run (OMN-21217)."""

from __future__ import annotations

import asyncio
import shlex
import sys
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from tests.nodes import scratch_identity_postgres as scratch
from tests.refuse_skips import NO_DATABASE_EXIT_CODE

pytestmark = pytest.mark.unit

TICKET = "OMN-21217"
REPO = Path(__file__).resolve().parents[3]
PYTEST = f"{shlex.quote(sys.executable)} -m pytest -q -p no:cacheprovider --no-cov"
CONTRACT = REPO / "src/omnimarket/nodes/node_dod_verify/contract.yaml"
CHECKS = {
    "ordered-list": "tests/test_omn16316_real_postgres_tenant_credentials_write_path.py::"
    "test_ordered_models_compare_and_swap_real_postgres "
    "tests/test_omn16316_real_postgres_tenant_credentials_write_path.py::"
    "test_sync_ordered_models_concurrent_replace_real_postgres",
    "state-replay": "tests/test_omn21217_credential_state_replay_postgres.py",
}


def _verify(tmp_path: Path, command: str, cwd: Path) -> ModelDodVerifyState:
    check = {"check_type": "test_passes", "check_value": command, "cwd": str(cwd)}
    item = {"id": "item-1", "description": "d", "checks": [check]}
    contract = tmp_path / f"{TICKET}.yaml"
    contract.write_text(yaml.safe_dump({"ticket_id": TICKET, "dod_evidence": [item]}))
    return HandlerDodVerify().handle(
        ModelDodVerifyStartCommand(
            correlation_id=uuid4(),
            ticket_id=TICKET,
            contract_path=str(contract),
            execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
        )
    )


def _item(state: ModelDodVerifyState) -> ModelEvidenceCheckResult:
    (result,) = [c for c in state.checks if c.evidence_id == "item-1"]
    return result


@pytest.mark.parametrize("name", list(CHECKS))
def test_the_database_check_runs_with_every_skip_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(REPO.parent))
    # The tree under test is this one, which has no upstream in a fresh checkout.
    monkeypatch.setenv("DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE", "1")
    state = _verify(tmp_path, f"{PYTEST} --refuse-skips {CHECKS[name]}", REPO)
    result = _item(state)
    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message


@pytest.mark.parametrize("name", list(CHECKS))
def test_the_database_check_with_no_database_exits_as_not_run(
    tmp_path: Path, name: str
) -> None:
    """The real test file, in a child run where no server is set and no binary is found."""
    code, output = _run_with_no_database(tmp_path, CHECKS[name])
    assert code == NO_DATABASE_EXIT_CODE, output
    assert "passed" not in output
    assert "skipped" in output


def test_another_test_in_the_same_run_still_runs_and_reports(tmp_path: Path) -> None:
    """One missing database must not end the run for the tests that need none."""
    other = f"{Path(__file__).relative_to(REPO)}::test_the_declared_code_is_the_one_the_checks_exit_with"
    code, output = _run_with_no_database(tmp_path, f"{CHECKS['state-replay']} {other}")
    assert code == NO_DATABASE_EXIT_CODE, output
    assert "1 passed" in output
    assert "skipped" in output


def _run_with_no_database(tmp_path: Path, tests: str) -> tuple[int | None, str]:
    driver = tmp_path / "none.py"
    driver.write_text(
        "import sys, pytest\n"
        "from tests.nodes import scratch_identity_postgres as s\n"
        "s._binary = lambda _name: None\n"
        "sys.exit(pytest.main(sys.argv[1:]))\n"
    )
    child = (
        f"env -u POSTGRES_PASSWORD -u INTEGRATION_POSTGRES_PASSWORD PYTHONPATH=.:src "
        f"{shlex.quote(sys.executable)} {shlex.quote(str(driver))} "
        f"-q -p no:cacheprovider --no-cov -n 0 --basetemp={tmp_path / 'child'} {tests}"
    )

    async def run() -> tuple[int | None, str]:
        process = await asyncio.create_subprocess_exec(
            *shlex.split(child),
            cwd=REPO,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        output, _ = await process.communicate()
        return process.returncode, output.decode()

    return asyncio.run(run())


def test_the_verifier_records_that_exit_as_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    state = _verify(tmp_path, f"exit {NO_DATABASE_EXIT_CODE}", tmp_path)
    result = _item(state)
    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert str(result.unverifiable_cause) == "database_not_available"
    assert "was not run" in (result.message or "")
    assert state.status is not EnumDodVerifyStatus.VERIFIED
    assert state.failed_count == 0


def test_another_exit_code_stays_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OMNI_HOME", str(tmp_path))
    result = _item(_verify(tmp_path, "exit 85", tmp_path))
    assert result.status is EnumEvidenceCheckStatus.FAILED, result.message


def test_the_declared_code_is_the_one_the_checks_exit_with() -> None:
    declared = contract_section(CONTRACT, "database_not_available", "exit_code")
    assert declared == NO_DATABASE_EXIT_CODE


def test_an_answering_server_is_used_and_a_silent_one_is_not() -> None:
    async def run() -> tuple[str, str, str]:
        first = await scratch.server_or_scratch_dsn(None)
        answering = first.rsplit("/", 1)[0] + "/template1"
        same = await scratch.server_or_scratch_dsn(answering)
        other = await scratch.server_or_scratch_dsn("postgresql://x@127.0.0.1:1/x")
        return first, same, other

    first, same, other = asyncio.run(run())
    assert same.endswith("/template1")
    assert other == first
    assert "?" not in first
