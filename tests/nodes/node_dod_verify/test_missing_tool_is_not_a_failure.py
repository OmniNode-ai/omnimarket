# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check whose declared external tool is absent is not run, not failed (OMN-28460)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-28460"
ITEM = "item-1"


@pytest.fixture
def tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[[str, int], Path]:
    """A search path holding only a shell; ``add`` puts a fake tool on it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "sh", "git", "true", "echo"):
        target = shutil.which(name)
        if target is not None:
            (bin_dir / name).symlink_to(target)
    monkeypatch.setenv("PATH", str(bin_dir))

    def add(name: str, code: int) -> Path:
        script = bin_dir / name
        script.write_text(f"#!/bin/sh\nexit {code}\n")
        script.chmod(0o755)
        return script

    return add


def write_contract(tmp_path: Path, *commands: str) -> Path:
    """One command check per item, as a ticket contract file."""
    items = [
        {
            "id": f"item-{number}",
            "description": "d",
            "checks": [{"check_type": "command", "check_value": command}],
        }
        for number, command in enumerate(commands, start=1)
    ]
    contract = tmp_path / f"{TICKET}.yaml"
    contract.write_text(json.dumps({"ticket_id": TICKET, "dod_evidence": items}))
    return contract


def one(tmp_path: Path, command: str) -> ModelEvidenceCheckResult:
    contract = write_contract(tmp_path, command)
    results = EvidenceCollector().collect(TICKET, str(contract))
    (result,) = [r for r in results if r.evidence_id == ITEM]
    return result


def assert_not_run(result: ModelEvidenceCheckResult, tool: str) -> None:
    assert result.status is EnumEvidenceCheckStatus.SKIPPED, result.message
    assert str(result.unverifiable_cause) == "tool_not_available"
    assert f"'{tool}'" in (result.message or "")


def test_missing_tool_is_named(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    assert_not_run(one(tmp_path, "docker ps"), "docker")
    assert_not_run(one(tmp_path, "DOCKER_HOST=x docker ps"), "docker")


def test_missing_tool_is_named_and_blocks_done(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    contract = write_contract(tmp_path, "true", "docker ps")
    state = HandlerDodVerify().handle(
        ModelDodVerifyStartCommand(
            correlation_id=uuid4(),
            ticket_id=TICKET,
            contract_path=str(contract),
            execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
        )
    )
    assert state.status is not EnumDodVerifyStatus.VERIFIED
    (missing,) = [c for c in state.checks if c.evidence_id == "item-2"]
    assert_not_run(missing, "docker")
    assert state.failed_count == 0
    assert state.verified_count < state.total_checks


def test_later_command_is_looked_up(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    assert_not_run(one(tmp_path, "true && docker ps"), "docker")
    # Nothing to read in the output: the decision looks the tool up itself.
    assert_not_run(one(tmp_path, "true && docker ps >/dev/null 2>&1"), "docker")
    # Output that says a tool is missing decides nothing.
    for command in (
        "echo 'docker: command not found'; exit 127",
        "echo 'bash: docker: command not found' >&2; exit 127",
        "echo 'true && docker ps'; exit 127",
    ):
        assert one(tmp_path, command).status is EnumEvidenceCheckStatus.FAILED, command


@pytest.mark.parametrize(
    ("cmd", "docker_exit"),
    [
        ("Recorded: verified by hand", None),
        ("docker ps", 1),
        ("docker ps", 127),
        ("frobnicate --x", None),
        ("true && frobnicate --x", None),
        ("docker evidence was 'recorded", None),
        ("true && docker ps; exit 1", None),
    ],
)
def test_real_failures_stay_failed(
    tools: Callable[[str, int], Path],
    tmp_path: Path,
    cmd: str,
    docker_exit: int | None,
) -> None:
    if docker_exit is not None:
        tools("docker", docker_exit)

    result = one(tmp_path, cmd)

    assert result.status is EnumEvidenceCheckStatus.FAILED
    assert result.unverifiable_cause is None


def test_present_tool_runs_as_today(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    tools("docker", 0)

    result = one(tmp_path, "docker ps")

    assert result.status is EnumEvidenceCheckStatus.VERIFIED


def test_real_failures_stay_failed_beside_a_missing_tool(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    contract = write_contract(
        tmp_path, "docker ps", "frobnicate --x", "Recorded: verified by hand"
    )
    results = {
        r.evidence_id: r
        for r in EvidenceCollector().collect(TICKET, str(contract))
        if r.evidence_id.startswith("item-")
    }
    assert_not_run(results["item-1"], "docker")
    for item_id in ("item-2", "item-3"):
        assert results[item_id].status is EnumEvidenceCheckStatus.FAILED, item_id
        assert results[item_id].unverifiable_cause is None
