# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26934 AC4 -- the live Done gate reads whether a delivered_by change is merged.

``HandlerDurableEvidenceGateEffect`` is the production wiring of the Done gate.
These tests run it with the real GitHub effect handler over a fake local source,
so only the PR, contract and check-run facts are stubbed.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_dod_verify.handlers.dod_evidence_local_source import (
    DodEvidenceLocalSource,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_evidence_github_effect import (
    HandlerDodEvidenceGithubEffect,
    HandlerDurableEvidenceGateEffect,
)
from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    ModelDurableEvidenceGateRun,
    ModelDurableEvidenceGateRunCommand,
)
from tests.unit.nodes.node_dod_verify.test_durable_gate_repo_first_omn_20071 import (
    _DESCRIPTION,
    _TICKET,
    _green_readers,
    _pr,
)
from tests.unit.nodes.node_dod_verify.test_durable_gate_repo_first_omn_20071 import (
    _contract as _repo_contract,
)

pytestmark = pytest.mark.unit

_CHANGE = "omnibase_infra#4001"
_FULL_REPO = "OmniNode-ai/omnibase_infra"


class _FakeLocalSource(DodEvidenceLocalSource):
    """Answers ``pr_view`` with one record and remembers what was asked."""

    def __init__(self, record: dict[str, Any] | None) -> None:
        super().__init__()
        self.record = record
        self.asked: list[tuple[str, int]] = []

    def pr_view(self, repo: str, number: int) -> dict[str, Any] | None:
        self.asked.append((repo, number))
        return self.record


def _run_gate(
    monkeypatch: pytest.MonkeyPatch,
    source: _FakeLocalSource,
    change: str = _CHANGE,
) -> ModelDurableEvidenceGateRun:
    contract: dict[str, Any] = _repo_contract(["AC1"])
    contract["dod_evidence"][0]["delivered_by"] = [{"label": "AC2", "change": change}]
    readers = _green_readers(contract)
    monkeypatch.setattr(
        HandlerDurableEvidenceGateEffect,
        "read_ticket",
        staticmethod(lambda _ticket: (_DESCRIPTION, frozenset(), "")),
    )
    gate = HandlerDurableEvidenceGateEffect(
        github=HandlerDodEvidenceGithubEffect(local_source=source)
    )
    monkeypatch.setattr(gate, "read_repo_contract", readers["read_repo_contract"])
    monkeypatch.setattr(gate, "read_repo_check_runs", readers["read_repo_check_runs"])
    return gate.handle(
        ModelDurableEvidenceGateRunCommand(
            ticket_id=_TICKET, contract=contract, merged_prs=(_pr(),)
        )
    )


def _messages(run: ModelDurableEvidenceGateRun) -> str:
    return " ".join(check.message for check in run.result.checks)


def test_live_gate_reads_delivered_by_change_merged_is_not_refused_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _FakeLocalSource({"state": "MERGED", "mergedAt": "2026-12-01T00:00:00Z"})
    run = _run_gate(monkeypatch, source)
    assert (_FULL_REPO, 4001) in source.asked
    assert f"delivered_by {_CHANGE} and" not in _messages(run)
    assert f"AC2<-dod-1 delivered_by {_CHANGE}" in _messages(run)


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_live_gate_reads_delivered_by_change_unmerged_refuses_naming_it(
    monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    source = _FakeLocalSource({"state": state, "mergedAt": None})
    run = _run_gate(monkeypatch, source)
    assert (_FULL_REPO, 4001) in source.asked
    assert f"delivered_by {_CHANGE} and it is not merged" in _messages(run)


def test_live_gate_reads_delivered_by_change_unreadable_refuses_naming_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("gh is unavailable")

    monkeypatch.setattr("subprocess.run", _fail)
    source = _FakeLocalSource(None)
    run = _run_gate(monkeypatch, source)
    assert f"delivered_by {_CHANGE} and its merge state is unreadable" in _messages(run)


def test_live_gate_reads_delivered_by_change_keeps_a_named_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _FakeLocalSource({"state": "MERGED", "mergedAt": None})
    _run_gate(monkeypatch, source, change="other-owner/some_repo#7")
    assert ("other-owner/some_repo", 7) in source.asked
