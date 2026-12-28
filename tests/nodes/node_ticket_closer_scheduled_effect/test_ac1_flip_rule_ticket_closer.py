# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC1 of the scheduled ticket closer: what it examines and when it flips (OMN-24138).

This is the merged-fix control for the AC1 binding, so it uses only the surface the
node had when it first merged: it also runs against that commit, and against its
parent, where it must fail. Keep it to that surface.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.dod_closeout_sweep import (
    EnumCloseoutAction,
    ModelDodCloseoutDecisionResult,
)
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    ModelProofCloseRequest,
)
from omnimarket.models.ticket_closer import (
    EnumCloserAction,
    ModelCloserCandidate,
    ModelCloserVerifyReading,
    ModelCloserWriteReceipt,
    ModelTicketCloserScheduleOverlay,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers import (
    handler_ticket_closer_scheduled as closer_module,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.contract_candidate_source import (
    ContractCandidateSource,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 13, 12, 0, tzinfo=UTC)


def _git(repo: Path, *args: str) -> str:
    identity = ("-c", "user.email=c@example.invalid", "-c", "user.name=c")
    done = subprocess.run(
        ["git", *identity, "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
        env=scrub_git_location_env(os.environ),
    )
    return done.stdout.strip()


@pytest.fixture
def product(tmp_path: Path) -> tuple[Path, str, str, str]:
    """A repository with a commit before the change, the change, and a later one."""
    _git(tmp_path, "init", "-q", "-b", "dev")
    shas: list[str] = []
    for name in ("root", "change", "later"):
        (tmp_path / f"{name}.txt").write_text(name, encoding="utf-8")
        _git(tmp_path, "add", ".")
        _git(tmp_path, "commit", "-q", "-m", name)
        shas.append(_git(tmp_path, "rev-parse", "HEAD"))
    return tmp_path, shas[0], shas[1], shas[2]


class _Source:
    def __init__(self, found: list[ModelCloserCandidate]) -> None:
        self._found = found

    def candidates(self, *args: Any, **kwargs: Any) -> list[ModelCloserCandidate]:
        return self._found


class _Verifier:
    def __init__(self, reading: ModelCloserVerifyReading) -> None:
        self._reading = reading

    def verify(self, *args: Any, **kwargs: Any) -> ModelCloserVerifyReading:
        return self._reading


class _Writer:
    def __init__(self) -> None:
        self.written: list[str] = []

    def mark_done(self, ticket_id: str, **kwargs: Any) -> ModelCloserWriteReceipt:
        self.written.append(ticket_id)
        return ModelCloserWriteReceipt(ok=True)


def _tick_once(
    product: tuple[Path, str, str, str],
    *,
    with_proof: bool = True,
    all_prs_merged: bool = True,
    **reading_over: object,
) -> tuple[Any, _Writer]:
    path, root, change, later = product
    proof = ModelProofCloseRequest(
        ticket_id="OMN-1",
        change_merged=True,
        change_sha=change,
        repo_path=str(path),
    )
    candidate_fields: dict[str, object] = {
        "ticket_id": "OMN-1",
        "criteria": ("AC1", "AC2"),
        "all_prs_merged": all_prs_merged,
        "runtime_proof": proof if with_proof else None,
    }
    # Later refusals (OMN-28270) hold on any fact not read. Give facts that hold
    # nothing where the model has them; the first merged node has no such field.
    if "guard_facts" in ModelCloserCandidate.model_fields:
        candidate_fields["guard_facts"] = {
            "excluded_ticket_ids": (),
            "children": (),
            "description": "",
            "attachment_urls": (),
            "pull_requests": (),
            "state_history": (),
            "closer_actor_id": "closer",
        }
    candidate = ModelCloserCandidate.model_validate(candidate_fields)
    fields: dict[str, object] = {
        "ticket_id": "OMN-1",
        "ran": True,
        "total_checks": 2,
        "verified_count": 2,
        "behavior_proving_count": 1,
        "bound_criteria": ("AC1", "AC2"),
        "head_revision": later,
        "exercises_running_system": True,
        **reading_over,
    }
    if fields["head_revision"] == "ROOT":
        fields["head_revision"] = root
    writer = _Writer()
    handler = closer_module.HandlerTicketCloserScheduled(
        schedule=ModelTicketCloserScheduleOverlay.model_validate(
            {
                "run_interval_seconds": 60,
                "max_candidates_per_run": 3,
                "lane": "ticket-closer-fixture",
                "execution_audience": "hosted",
                "done_state": "Done",
                "reading_source": "unread",
            }
        ),
        source=_Source([candidate]),
        verifier=_Verifier(ModelCloserVerifyReading.model_validate(fields)),
        writer=writer,
    )
    result: Any = handler.handle(
        ModelRuntimeTick(
            now=NOW,
            tick_id=uuid4(),
            sequence_number=1,
            scheduled_at=NOW,
            correlation_id=uuid4(),
            scheduler_id="runtime-fixture",
            tick_interval_ms=1000,
        )
    )
    if inspect.iscoroutine(result):
        result = asyncio.run(result)
    return result, writer


def test_a_proven_ticket_is_moved_to_done(
    product: tuple[Path, str, str, str],
) -> None:
    result, writer = _tick_once(product)
    assert result.outcomes[0].action is EnumCloserAction.FLIPPED_DONE
    assert writer.written == ["OMN-1"]


@pytest.mark.parametrize(
    "missing",
    [
        {"bound_criteria": ("AC1",)},
        {"with_proof": False},
        {"head_revision": "ROOT"},
        {"all_prs_merged": False},
        {"behavior_proving_count": 0},
        {"exercises_running_system": False},
    ],
    ids=[
        "unbound_criterion",
        "no_runtime_proof",
        "revision_lacks_the_change",
        "unmerged_change",
        "no_behaviour_proof",
        "running_system_not_exercised",
    ],
)
def test_each_missing_conjunct_holds_the_ticket(
    product: tuple[Path, str, str, str], missing: dict[str, Any]
) -> None:
    result, writer = _tick_once(product, **missing)
    assert result.outcomes[0].action is EnumCloserAction.HELD
    assert writer.written == []


def test_a_loosened_rule_flips_the_unproven_ticket(
    product: tuple[Path, str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The control: the holds above come from the flip rule, not from the fixture."""
    monkeypatch.setattr(
        closer_module,
        "flip_decision",
        lambda request: ModelDodCloseoutDecisionResult(
            kind=request.kind,
            action=EnumCloseoutAction.FLIPPED_DONE,
            predicate_met=True,
            unmet=[],
            primary_blocker=None,
            unbound_criteria=[],
        ),
    )
    _, writer = _tick_once(product, with_proof=False)
    assert writer.written == ["OMN-1"]


class _Readers:
    """Contracts, merges, tickets and open pull requests of five tickets."""

    merged = ("OMN-2", "OMN-3", "OMN-4", "OMN-5")
    states = {
        "OMN-2": ("In Progress", "- [ ] AC1: a thing"),
        "OMN-3": ("In Progress", "- [ ] AC1: a thing"),
        "OMN-4": ("Done", "- [ ] AC1: a thing"),
        "OMN-5": ("In Progress", "no criteria here"),
    }

    def contract_ids(self) -> list[str]:
        return ["OMN-1", *self.merged]

    def merge(self, ticket_id: str) -> tuple[str, str] | None:
        return ("/clone", "a" * 40) if ticket_id in self.merged else None

    def merge_many(self, ticket_ids: Any) -> dict[str, tuple[str, str]]:
        found = {t: self.merge(t) for t in ticket_ids}
        return {t: sha for t, sha in found.items() if sha is not None}

    def open_for(self, ticket_ids: frozenset[str]) -> frozenset[str]:
        return frozenset({"OMN-3"}) & ticket_ids

    def read(self, ticket_id: str) -> tuple[str, str]:
        return self.states[ticket_id]


def test_only_a_merged_ticket_with_a_definition_of_done_is_examined() -> None:
    """Held out: unmerged, open pull request, ineligible state, no criteria."""
    readers = _Readers()
    source = ContractCandidateSource(
        contracts=readers,
        merges=readers,
        tickets=readers,
        open_prs=readers,
        eligible_states=frozenset({"In Progress"}),
        scan_limit=10,
    )
    found = source.candidates(NOW, 10)
    assert found is not None
    assert [candidate.ticket_id for candidate in found] == ["OMN-2"]
