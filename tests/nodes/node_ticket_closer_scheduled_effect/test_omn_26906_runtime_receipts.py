# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer passes the dev build's lab-pass receipts into each proof request (OMN-26906)."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Collection
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.runtime_proof_close_rules import (
    GitRevisionContainment,
    evaluate_proof_close,
)
from omnimarket.models.model_merged_running_count import (
    ModelMrcEvidence,
    ModelMrcEvidenceRead,
)
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumProofAction,
    ModelProofCloseRequest,
)
from omnimarket.models.ticket_closer import (
    ModelCloserVerifyReading,
    ModelCloserWriteReceipt,
    ModelTicketCloserResult,
    ModelTicketCloserScheduleOverlay,
)
from omnimarket.models.ticket_closer.model_ticket_closer import ModelCloserCandidate
from omnimarket.nodes.node_dod_closeout_sweep_compute.handlers.closer_contract_index import (
    InMemoryContractIndex,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ContractCandidateSource,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.handler_ticket_closer_scheduled import (
    HandlerTicketCloserScheduled,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.lab_pass_receipts import (
    LabPassRuntimeReceipts,
    build_runtime_receipts,
)
from tests.nodes.node_dod_closeout_sweep_compute.clear_guard_facts import (
    CLEAR_GUARD_FACTS,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
BODY = "- [ ] AC1: it works -- falsifier: a test\n"


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return out.stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> tuple[Path, str, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a").write_text("1")
    _git(repo, "add", "a")
    _git(repo, "commit", "-q", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    (repo / "a").write_text("2")
    _git(repo, "commit", "-q", "-am", "merge OMN-1")
    merge = _git(repo, "rev-parse", "HEAD")
    return repo, base, merge


class Evidence:
    def __init__(self, read: ModelMrcEvidenceRead) -> None:
        self._read = read

    def read(self) -> ModelMrcEvidenceRead:
        return self._read


def _evidence(sha: str) -> ModelMrcEvidence:
    return ModelMrcEvidence(
        repo="omnimarket",
        kind="deployed",
        source="dev lab-pass receipt",
        merge_sha=sha,
        observed_at=NOW,
    )


class Merges:
    def __init__(self, clone_path: str, sha: str) -> None:
        self._found = (clone_path, sha)

    def merge_many(self, ticket_ids: Collection[str]) -> dict[str, tuple[str, str]]:
        return dict.fromkeys(ticket_ids, self._found)


class Tickets:
    def read(self, ticket_id: str) -> tuple[str, str] | None:
        return ("In Review", BODY)


class NoOpenPrs:
    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str] | None:
        return frozenset()


def _source(
    clone_path: Path, sha: str, receipts: LabPassRuntimeReceipts | None
) -> ContractCandidateSource:
    return ContractCandidateSource(
        contracts=InMemoryContractIndex(frozenset({"OMN-1"})),
        merges=Merges(str(clone_path), sha),
        tickets=Tickets(),
        open_prs=NoOpenPrs(),
        eligible_states=frozenset({"in review"}),
        scan_limit=10,
        receipts=receipts,
    )


def _request(source: ContractCandidateSource) -> ModelProofCloseRequest:
    found = source.candidates(NOW, 10)
    assert found is not None
    assert len(found) == 1
    proof = found[0].runtime_proof
    assert proof is not None
    return proof


def test_ac1_request_carries_the_receipt_of_the_running_build(
    clone: tuple[Path, str, str],
) -> None:
    repo, _, merge = clone
    receipts = LabPassRuntimeReceipts(
        Evidence(ModelMrcEvidenceRead(evidence=(_evidence(merge),)))
    )
    proof = _request(_source(repo, merge, receipts))
    assert [r.revision for r in proof.receipts] == [merge]


def test_failing_control_no_reader_means_no_receipts(
    clone: tuple[Path, str, str],
) -> None:
    repo, _, merge = clone
    assert _request(_source(repo, merge, None)).receipts == ()


def test_unreadable_projection_gives_no_receipts_and_holds(
    clone: tuple[Path, str, str],
) -> None:
    repo, _, merge = clone
    receipts = LabPassRuntimeReceipts(
        Evidence(ModelMrcEvidenceRead(unread_cause="projection down"))
    )
    proof = _request(_source(repo, merge, receipts))
    assert proof.receipts == ()
    assert (
        evaluate_proof_close(proof).action
        is EnumProofAction.HELD_MERGED_NOT_PROVEN_RUNNING
    )


def test_ac2_receipt_containing_the_merge_closes(clone: tuple[Path, str, str]) -> None:
    repo, _, merge = clone
    receipts = LabPassRuntimeReceipts(
        Evidence(ModelMrcEvidenceRead(evidence=(_evidence(merge),)))
    )
    proof = _request(_source(repo, merge, receipts))
    decision = evaluate_proof_close(proof, GitRevisionContainment(repo))
    assert decision.allowed is True
    assert decision.action is EnumProofAction.CLOSE


def test_ac2_receipt_lacking_the_merge_holds(clone: tuple[Path, str, str]) -> None:
    repo, base, merge = clone
    receipts = LabPassRuntimeReceipts(
        Evidence(ModelMrcEvidenceRead(evidence=(_evidence(base),)))
    )
    proof = _request(_source(repo, merge, receipts))
    decision = evaluate_proof_close(proof, GitRevisionContainment(repo))
    assert decision.allowed is False
    assert decision.action is EnumProofAction.HELD_MERGED_NOT_PROVEN_RUNNING


def test_bound_reader_without_overlay_is_unread() -> None:
    reader = build_runtime_receipts({})
    assert reader.read() is None
    assert reader.unread_cause != ""


OVERLAY = next((Path(__file__).parent / "fixtures").rglob("overlay.yaml"))


class _Verifier:
    def __init__(self, head: str) -> None:
        self._head = head

    def verify(
        self, ticket_id: str, execution_audience: str
    ) -> ModelCloserVerifyReading:
        return ModelCloserVerifyReading.model_validate(
            {
                "ticket_id": ticket_id,
                "ran": True,
                "total_checks": 1,
                "verified_count": 1,
                "behavior_proving_count": 1,
                "bound_criteria": ("AC1",),
                "head_revision": self._head,
                "exercises_running_system": False,
            }
        )


class _Writer:
    def __init__(self) -> None:
        self.closed: list[str] = []

    def mark_done(
        self, ticket_id: str, *, state: str, lane: str, evidence: str
    ) -> ModelCloserWriteReceipt:
        self.closed.append(ticket_id)
        return ModelCloserWriteReceipt(ok=True)


class _GuardsRead:
    """The real source, plus the guard facts no source reads yet (OMN-28270)."""

    def __init__(self, source: ContractCandidateSource) -> None:
        self.source = source

    def candidates(self, now: datetime, limit: int) -> list[ModelCloserCandidate]:
        found = self.source.candidates(now, limit)
        assert found is not None
        return [c.model_copy(update={"guard_facts": CLEAR_GUARD_FACTS}) for c in found]


async def _closer_run(
    source: ContractCandidateSource, head: str
) -> tuple[ModelTicketCloserResult, _Writer]:
    writer = _Writer()
    overlay = ModelTicketCloserScheduleOverlay.model_validate(
        yaml.safe_load(OVERLAY.read_text(encoding="utf-8"))
    )
    run = HandlerTicketCloserScheduled(
        schedule=overlay,
        source=_GuardsRead(source),
        verifier=_Verifier(head),
        writer=writer,
    )
    tick = ModelRuntimeTick(
        now=NOW,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=NOW,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )
    result = await run.handle(tick)
    assert result is not None
    return result, writer


async def test_ac3_proxy_closer_run_with_the_running_receipt_flips_a_ticket(
    clone: tuple[Path, str, str],
) -> None:
    """Hosted proxy for AC3: the dev reading itself is the local item; this runs one closer run
    through the real candidate source on a git clone and reads flipped of 1."""
    repo, _, merge = clone
    receipts = LabPassRuntimeReceipts(
        Evidence(ModelMrcEvidenceRead(evidence=(_evidence(merge),)))
    )
    result, writer = await _closer_run(_source(repo, merge, receipts), merge)
    assert result.flipped == 1
    assert writer.closed == ["OMN-1"]


async def test_ac3_proxy_failing_control_without_receipts_flips_nothing(
    clone: tuple[Path, str, str],
) -> None:
    repo, _, merge = clone
    result, writer = await _closer_run(_source(repo, merge, None), merge)
    assert result.flipped == 0
    assert writer.closed == []
