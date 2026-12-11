# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-25856 — node_dod_verify searches the registry's repositories, not the
clones a runtime image happens to carry.

The dev closer's Done gate ran in a container whose ``$OMNI_HOME`` held four
clones. A ticket whose work merged only in a repository outside them read
CONTRACT_MISSING, which is the answer for a ticket with no contract, not for a
repository nobody could see. Here the repository is in the watcher's registry
list (its ``repos`` table) and has no clone under ``$OMNI_HOME``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumEvidenceCheckStatus,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from tests.unit.nodes.node_dod_verify.omn_20886_repo_world import World

pytestmark = pytest.mark.unit

_AUDIENCE = EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE
_REMOTE = "omnielsewhere"
_REMOTE_FULL = f"OmniNode-ai/{_REMOTE}"


def contract(ticket_id: str, item_id: str, binds: list[str]) -> str:
    """A contract whose one check needs no clone of the repository that holds it."""
    return yaml.safe_dump(
        {
            "schema_version": "1.0.0",
            "ticket_id": ticket_id,
            "dod_evidence": [
                {
                    "id": item_id,
                    "description": "the bound behaviour",
                    "source": "manual",
                    "checks": [
                        {"check_type": "file_exists", "check_value": "registry-marker"}
                    ],
                    "binds_ac": binds,
                }
            ],
        },
        sort_keys=False,
    )


@pytest.fixture
def world(tmp_path: Path) -> World:
    w = World(tmp_path)
    # In the registry list, not cloned under OMNI_HOME.
    w.state["repos"][_REMOTE] = {"default_branch": "main"}
    return w


def _record_merge(world: World, number: int, title: str) -> dict[str, str]:
    row = {
        "repo": _REMOTE,
        "number": number,
        "title": title,
        "head_ref": f"branch-{number}",
        "head_sha": "a" * 40,
        "merge_sha": "b" * 40,
        "merged_at": "2026-10-01T05:00:00Z",
        "base": "main",
    }
    world.state["merges"][f"{_REMOTE}#{number}"] = row
    world.github_prs[f"{_REMOTE}#{number}"] = dict(row)
    return row


def test_registry_repository_without_a_clone_is_unresolved_not_contract_missing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = "OMN-90801"
    world.merge("omnimarket", 11, "feat(OMN-90899): another ticket", {"a.py": "a\n"})
    world.install(monkeypatch)

    results = EvidenceCollector().collect(ticket, execution_audience=_AUDIENCE)

    assert len(results) == 1
    assert results[0].status is EnumEvidenceCheckStatus.FAILED
    message = results[0].message or ""
    assert message.startswith("REPO_CONTRACT_UNRESOLVED:")
    assert _REMOTE_FULL in message
    assert "install a read-only clone" in message
    assert "CONTRACT_MISSING" not in message


def test_contract_read_through_the_github_path_runs_its_checks(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = "OMN-90802"
    row = _record_merge(world, 51, f"feat({ticket}): work outside the image")
    world.repo_files[(_REMOTE_FULL, row["merge_sha"], f"contracts/{ticket}.yaml")] = (
        contract(ticket, "dod-remote", ["AC1"])
    )
    (world.registry / "registry-marker").write_text("x\n")
    world.install(monkeypatch)

    collector = EvidenceCollector()
    results = collector.collect(ticket, execution_audience=_AUDIENCE)

    assert [r.evidence_id for r in results] == ["dod-remote"]
    assert results[0].status is EnumEvidenceCheckStatus.VERIFIED, results[0].message
    assert collector.contract_subject is not None
    assert collector.contract_subject.repository == _REMOTE_FULL
    assert collector.contract_subject.commit_sha == row["merge_sha"]


def test_contract_only_on_the_default_branch_is_read_without_a_clone(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = "OMN-90803"
    _record_merge(world, 52, f"fix({ticket}): work before the contract")
    world.repo_files[(_REMOTE_FULL, "main", f"contracts/{ticket}.yaml")] = contract(
        ticket, "dod-head", ["AC1"]
    )
    (world.registry / "registry-marker").write_text("x\n")
    world.install(monkeypatch)

    results = EvidenceCollector().collect(ticket, execution_audience=_AUDIENCE)

    assert [r.evidence_id for r in results] == ["dod-head"]
    assert results[0].status is EnumEvidenceCheckStatus.VERIFIED


def test_merged_pr_with_no_contract_anywhere_is_still_contract_missing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = "OMN-90804"
    _record_merge(world, 53, f"fix({ticket}): no contract")
    world.install(monkeypatch)

    results = EvidenceCollector().collect(ticket, execution_audience=_AUDIENCE)

    assert (results[0].message or "").startswith("CONTRACT_MISSING:")
