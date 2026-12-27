# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read an item whose tool the runtime lacks on a lab host (OMN-28460).

The verifier sends the item as a lab work unit (``node_lab_work_unit_effect``,
the unit ``onex lab-work run`` sends) and reads the receipt that answers its own
command. No stored receipt is consulted, so nothing another process wrote can
count. A reading counts only when the unit, the repository, the contract
revision, the ticket and the item all match what was sent and the job read the
item VERIFIED. The lane, the wait and the job's command are declared in this
node's ``contract.yaml``.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.process_environment import process_environment
from omnimarket.lab_work.bus import LabWorkCaller
from omnimarket.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
    EnumEvidenceUnverifiableCause,
    ModelEvidenceCheckResult,
)
from omnimarket.models.model_lab_work_unit import (
    EnumLabWorkUnitStatus,
    ModelLabWorkUnitReceipt,
    ModelLabWorkUnitRequest,
)
from omnimarket.nodes.contract_topics import contract_section
from omnimarket.nodes.node_dod_verify.models.model_dod_contract_subject import (
    ModelDodContractSubject,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_lab_item import (
    ModelLabItemJob,
    ModelLabItemReading,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import clamp_to_budget

__all__ = [
    "BusLabHostReader",
    "ProtocolLabHostReader",
    "read_on_lab_host",
]

# The collector's own message for this cause names the tool it looked up.
_MISSING_TOOL = re.compile(r"^TOOL_NOT_AVAILABLE: '([^']+)'")


class ProtocolLabHostReader(Protocol):
    """Runs one job on a lab host; None when no host answered."""

    def dispatch(self, job: ModelLabItemJob) -> ModelLabWorkUnitReceipt | None: ...


class BusLabHostReader:
    """Places the job on a pool host over the lab bus and waits for its receipt."""

    def __init__(self, contract_path: Path) -> None:
        self._contract_path = contract_path

    def _setting(self, key: str) -> str:
        return str(contract_section(self._contract_path, "lab_reading", key))

    def dispatch(self, job: ModelLabItemJob) -> ModelLabWorkUnitReceipt | None:
        # A thread of its own: the caller may already be inside an event loop.
        with ThreadPoolExecutor() as pool:
            return pool.submit(asyncio.run, self._dispatch(job)).result()

    async def _dispatch(self, job: ModelLabItemJob) -> ModelLabWorkUnitReceipt | None:
        timeout_s = int(clamp_to_budget(float(self._setting("timeout_seconds"))))
        # The lane declaration is under the workspace root the host declares
        # ($OMNIBASE_PATH, else $ONEX_WORKSPACE_CONFIG_ROOT); with neither the
        # resolver refuses and the item stays not run.
        async with open_lane_bus(
            bus="kafka",
            lane=self._setting("bus_lane"),
            kafka_bootstrap=None,
            root=workspace_root(process_environment()),
        ) as bus:
            caller = LabWorkCaller(
                bus, wait_slack_seconds=int(self._setting("wait_slack_seconds"))
            )
            await caller.start()
            try:
                await caller.collect(float(self._setting("collect_window_seconds")))
                placement = caller.place(
                    need_tools=job.need_tools, repo=job.repo, kind="test"
                )
                if not placement.placed:
                    return None
                return await caller.dispatch(
                    ModelLabWorkUnitRequest(
                        work_unit_id=job.work_unit_id,
                        target_host=placement.host_name,
                        repo=job.repo,
                        commit_sha=job.commit_sha,
                        argv=list(job.argv),
                        kind="test",
                        timeout_seconds=max(1, timeout_s),
                        lane=job.lane,
                        need_tools=list(job.need_tools),
                    )
                )
            finally:
                await caller.stop()


def _refusal(job: ModelLabItemJob, receipt: ModelLabWorkUnitReceipt) -> str | None:
    """Why ``receipt`` does not count for ``job``; None when it does."""
    if (receipt.work_unit_id, receipt.repo, receipt.commit_sha) != (
        job.work_unit_id,
        job.repo,
        job.commit_sha,
    ):
        return "the receipt is of another unit, repository or revision"
    if receipt.status is not EnumLabWorkUnitStatus.COMPLETED:
        return f"the job ended {receipt.status.value}"
    lines = receipt.output_tail.strip().splitlines()
    try:
        reading = ModelLabItemReading.model_validate_json(lines[-1] if lines else "")
    except ValidationError:
        return "the job answered no reading"
    if (reading.ticket_id, reading.item_id, reading.contract_sha) != (
        job.ticket_id,
        job.item_id,
        job.commit_sha,
    ):
        return "the reading is of another ticket, item or contract revision"
    if receipt.exit_code != 0 or reading.verdict != "VERIFIED":
        return f"the job read the item {reading.verdict}, exit {receipt.exit_code}"
    return None


def read_on_lab_host(
    result: ModelEvidenceCheckResult,
    *,
    reader: ProtocolLabHostReader,
    contract_path: Path,
    ticket_id: str,
    subject: ModelDodContractSubject | None,
) -> ModelEvidenceCheckResult:
    """``result``, verified when a lab host read the same item verified.

    Only an item not run for a missing tool is sent. Every other result, a
    failed one above all, comes back unchanged.
    """
    missing = _MISSING_TOOL.match(result.message or "")
    if (
        result.status is not EnumEvidenceCheckStatus.SKIPPED
        or result.unverifiable_cause
        is not EnumEvidenceUnverifiableCause.TOOL_NOT_AVAILABLE
        or missing is None
        or subject is None
        or subject.repository is None
        or subject.commit_sha is None
        or subject.repo_path is None
    ):
        return result

    job_argv = contract_section(contract_path, "lab_reading", "job_argv")
    if not isinstance(job_argv, list):
        raise ValueError(f"{contract_path}: lab_reading.job_argv is no word list")
    job = ModelLabItemJob(
        work_unit_id=f"dod-{uuid.uuid4().hex[:20]}",
        ticket_id=ticket_id,
        item_id=result.evidence_id,
        repo=subject.repository,
        commit_sha=subject.commit_sha,
        argv=(
            *(str(word) for word in job_argv),
            "--ticket-id",
            ticket_id,
            "--item-id",
            result.evidence_id,
            "--contract-path",
            subject.repo_path,
            "--contract-sha",
            subject.commit_sha,
        ),
        need_tools=(missing.group(1),),
        lane=str(contract_section(contract_path, "lab_reading", "lane")),
    )
    try:
        receipt = reader.dispatch(job)
    except Exception as error:
        # The class only: a bus client's message can carry the request it failed on.
        why = f"the lab job could not be sent ({type(error).__name__})"
    else:
        refused = "no lab host answered" if receipt is None else _refusal(job, receipt)
        if refused is None:
            return result.model_copy(
                update={
                    "status": EnumEvidenceCheckStatus.VERIFIED,
                    "unverifiable_cause": None,
                    "message": (
                        f"VERIFIED [lab host reading] -- lab job {job.work_unit_id} "
                        f"read this item verified at contract {job.commit_sha}."
                    ),
                }
            )
        why = refused
    return result.model_copy(
        update={"message": f"{result.message} No lab host reading counts: {why}."}
    )
