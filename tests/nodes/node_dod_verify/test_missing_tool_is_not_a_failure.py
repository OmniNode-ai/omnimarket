# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A check whose declared external tool is absent is not run, not failed (OMN-28460)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.delegated_test_loop import lane_bus
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelEvidenceCheckResult,
)
from omnimarket.models.model_lab_work_unit import ModelLabWorkUnitReceipt
from omnimarket.models.model_local_done_gate_receipt import (
    ModelLocalDoneGateItemVerdict,
    ModelLocalDoneGateReceipt,
)
from omnimarket.models.model_local_done_gate_receipt_store import (
    FilesystemLocalDoneGateReceiptStore,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_lab_item import (
    ModelLabItemJob,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.services.contract_subject import (
    resolve_contract_subject,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.nodes.node_dod_verify.services.lab_host_reading import (
    BusLabHostReader,
)
from omnimarket.nodes.node_dod_verify.services.lab_item_cli import lab_item_main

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


# AC5: a missing-tool item is sent to a lab host; only that job's receipt counts.


def committed_contract(tmp_path: Path, *commands: str) -> Path:
    """The contract tracked in a GitHub-shaped checkout, so it has a revision."""
    repo = tmp_path / "repo"
    (repo / "contracts").mkdir(parents=True)
    written = write_contract(tmp_path, *commands)
    contract = repo / "contracts" / written.name
    contract.write_text(written.read_text())
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@example.invalid"),
        ("config", "user.name", "t"),
        ("remote", "add", "origin", "https://github.com/OmniNode-ai/omnimarket.git"),
        ("add", "-A"),
        ("commit", "-q", "-m", "c"),
    ):
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )
    return contract


class LabHost:
    """A lab host that answers each job; ``change`` alters the true answer."""

    def __init__(self, **change: object) -> None:
        self.jobs: list[ModelLabItemJob] = []
        self.change = change

    def dispatch(self, job: ModelLabItemJob) -> ModelLabWorkUnitReceipt:
        self.jobs.append(job)
        reading = {
            "ticket_id": job.ticket_id,
            "item_id": job.item_id,
            "contract_sha": job.commit_sha,
            "verdict": "VERIFIED",
        }
        fields: dict[str, object] = {
            "work_unit_id": job.work_unit_id,
            "target_host": "lab",
            "host": "lab",
            "repo": job.repo,
            "commit_sha": job.commit_sha,
            "lane": job.lane,
            "status": "completed",
            "exit_code": 0,
        }
        for key, value in self.change.items():
            (reading if key in reading else fields)[key] = value
        fields.setdefault("output_tail", json.dumps(reading))
        return ModelLabWorkUnitReceipt.model_validate(fields)


class NoLabHost:
    def dispatch(self, job: ModelLabItemJob) -> None:
        return None


def lab_read(
    contract: Path, host: object, **collector: object
) -> ModelEvidenceCheckResult:
    results = EvidenceCollector(lab_reader=host, **collector).collect(
        TICKET, str(contract)
    )
    (result,) = [r for r in results if r.evidence_id == ITEM]
    return result


def test_lab_host_reading_of_the_same_item_counts(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    contract = committed_contract(tmp_path, "docker ps")
    host = LabHost()

    result = lab_read(contract, host)

    assert result.status is EnumEvidenceCheckStatus.VERIFIED, result.message
    assert result.unverifiable_cause is None
    (job,) = host.jobs
    assert (job.ticket_id, job.item_id) == (TICKET, ITEM)
    assert job.repo == "OmniNode-ai/omnimarket"
    assert job.need_tools == ("docker",)
    assert job.commit_sha in job.argv
    assert "contracts/OMN-28460.yaml" in job.argv
    assert job.work_unit_id in (result.message or "")


def test_lab_host_reading_no_host_answering_stays_not_run(
    tools: Callable[[str, int], Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = committed_contract(tmp_path, "docker ps")
    assert_not_run(lab_read(contract, NoLabHost()), "docker")

    # The handler's own collector sends through the contract's bus reader.
    sent: list[str] = []
    monkeypatch.setattr(
        BusLabHostReader, "dispatch", lambda _self, job: sent.append(job.item_id)
    )
    state = HandlerDodVerify().handle(
        ModelDodVerifyStartCommand(
            correlation_id=uuid4(),
            ticket_id=TICKET,
            contract_path=str(contract),
            execution_audience=EnumDodVerifyExecutionAudience.HOSTED,
        )
    )
    assert state.status is not EnumDodVerifyStatus.VERIFIED
    assert sent == [ITEM]


def test_lab_host_reading_refuses_the_closers_own_receipt(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    contract = committed_contract(tmp_path, "docker ps")
    sha = resolve_contract_subject(contract).commit_sha
    assert sha is not None
    store = FilesystemLocalDoneGateReceiptStore(tmp_path / "receipts")
    store.append(
        ModelLocalDoneGateReceipt(
            ticket_id=TICKET,
            contract_sha=sha,
            items=(ModelLocalDoneGateItemVerdict(item_id=ITEM, verdict="VERIFIED"),),
            host="closer",
            run_id="closer-run",
        )
    )

    result = lab_read(contract, NoLabHost(), local_done_gate_receipts=store)

    assert_not_run(result, "docker")


@pytest.mark.parametrize(
    "change",
    [
        {"contract_sha": "0" * 40},
        {"commit_sha": "0" * 40},
        {"ticket_id": "OMN-1"},
        {"item_id": "item-9"},
        {"work_unit_id": "another-unit"},
        {"repo": "OmniNode-ai/other"},
        {"verdict": "FAILED"},
        {"verdict": "SKIPPED"},
        {"exit_code": 1},
        {"status": "timed_out"},
        {"output_tail": ""},
    ],
    ids=lambda change: "-".join(change),
)
def test_lab_host_reading_refuses_any_other_answer(
    tools: Callable[[str, int], Path], tmp_path: Path, change: dict[str, object]
) -> None:
    contract = committed_contract(tmp_path, "docker ps")
    host = LabHost(**change)

    result = lab_read(contract, host)

    assert len(host.jobs) == 1
    assert_not_run(result, "docker")


def test_lab_host_reading_never_re_reads_a_failed_check(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    contract = committed_contract(tmp_path, "frobnicate --x")
    host = LabHost()

    result = lab_read(contract, host)

    assert result.status is EnumEvidenceCheckStatus.FAILED
    assert host.jobs == []


def test_lab_host_reading_needs_a_contract_revision(
    tools: Callable[[str, int], Path], tmp_path: Path
) -> None:
    host = LabHost()

    result = lab_read(write_contract(tmp_path, "docker ps"), host)

    assert_not_run(result, "docker")
    assert host.jobs == []


@pytest.mark.parametrize(
    ("command", "verdict", "code"),
    [("true", "VERIFIED", 0), ("docker ps", "SKIPPED", 1)],
)
def test_lab_host_reading_job_answers_for_one_item(
    tools: Callable[[str, int], Path],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    verdict: str,
    code: int,
) -> None:
    contract = committed_contract(tmp_path, command, "frobnicate --x")
    sha = resolve_contract_subject(contract).commit_sha
    assert sha is not None
    monkeypatch.chdir(contract.parents[1])
    argv = ["--ticket-id", TICKET, "--item-id", ITEM, "--contract-sha", sha]
    argv += ["--contract-path", "contracts/OMN-28460.yaml"]

    assert lab_item_main(argv) == code

    reading = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert reading == {
        "ticket_id": TICKET,
        "item_id": ITEM,
        "contract_sha": sha,
        "verdict": verdict,
    }


def test_lab_host_reading_sender_reaches_the_declared_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bus sender itself, unpatched: only the broker connection is replaced."""
    declaration = tmp_path / "config" / "lab" / "ci_bus_lanes.yaml"
    declaration.parent.mkdir(parents=True)
    declaration.write_text(
        "lanes:\n  dev:\n    broker: broker.example:9092\n"
        "    security_protocol: PLAINTEXT\n"
    )
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.setenv("ONEX_WORKSPACE_CONFIG_ROOT", str(tmp_path))
    contract = tmp_path / "contract.yaml"
    contract.write_text(
        "lab_reading:\n  bus_lane: dev\n  timeout_seconds: 5\n"
        "  wait_slack_seconds: 1\n  collect_window_seconds: 0.1\n"
    )
    connected: list[str] = []

    @asynccontextmanager
    async def connect(**kwargs: object) -> AsyncIterator[EventBusInmemory]:
        connected.append(str(kwargs["bootstrap"]))
        bus = EventBusInmemory(environment="local", group="lab-reading")
        await bus.start()
        try:
            yield bus
        finally:
            await bus.close()

    monkeypatch.setattr(lane_bus, "open_kafka_bus", connect)
    job = ModelLabItemJob(
        work_unit_id="dod-0123456789",
        ticket_id=TICKET,
        item_id=ITEM,
        repo="OmniNode-ai/omnimarket",
        commit_sha="0" * 40,
        argv=("true",),
        need_tools=("docker",),
        lane="dod-verify-lab-reading",
    )

    # No host advertises on this bus, so the sender places nothing and says so.
    assert BusLabHostReader(contract).dispatch(job) is None
    assert connected == ["broker.example:9092"]


@pytest.mark.parametrize(
    ("edit_tracked_file", "verdict", "code"),
    [(False, "VERIFIED", 0), (True, "SKIPPED", 1)],
)
def test_lab_host_reading_job_runs_a_detached_checkout_at_the_revision(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    edit_tracked_file: bool,
    verdict: str,
    code: int,
) -> None:
    """A lab job's tree has no upstream branch; a modified one is still refused."""
    # An outer verifier run exports its own root here, which would win over the tmp one.
    monkeypatch.delenv("CONTRACT_REPO_DIR", raising=False)
    # The hosted evidence job sets this override, which lets a modified tree run.
    monkeypatch.delenv("DOD_VERIFY_ALLOW_STALE_PRODUCT_CLONE", raising=False)
    contract = committed_contract(tmp_path, "true")
    loaded = json.loads(contract.read_text())
    loaded["dod_evidence"][0]["checks"][0]["cwd"] = "."
    contract.write_text(json.dumps(loaded))
    repo = contract.parents[1]
    (repo / "tracked.txt").write_text("a\n")
    for args in (("add", "-A"), ("commit", "-q", "-m", "d"), ("checkout", "--detach")):
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )
    sha = resolve_contract_subject(contract).commit_sha
    assert sha is not None
    if edit_tracked_file:
        (repo / "tracked.txt").write_text("b\n")
    monkeypatch.chdir(repo)
    argv = ["--ticket-id", TICKET, "--item-id", ITEM, "--contract-sha", sha]
    argv += ["--contract-path", "contracts/OMN-28460.yaml"]

    assert lab_item_main(argv) == code

    reading = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert reading["verdict"] == verdict
