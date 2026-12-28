# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26934 AC4 -- the live Done gate reads whether a delivered_by change is merged.

``HandlerDurableEvidenceGateEffect.handle`` is the production wiring of the Done
gate. Each test runs it with the real GitHub effect handler over a recording
stand-in gateway; the ticket, contract and check-run facts are stubbed.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from omnimarket.handlers.scm.handler_gateway_read_client import (
    GatewayReadError,
    HandlerGatewayReadClient,
)
from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelGithubGatewayRequest,
    ModelMergedPrResult,
)
from omnimarket.nodes.node_dod_verify.handlers import (
    handler_dod_evidence_github_effect as gate_module,
)
from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    EnumDurableEvidenceStatus,
    ModelDurableEvidenceGateRun,
    ModelDurableEvidenceGateRunCommand,
)
from omnimarket.nodes.node_github_repo_gateway_effect.dispatcher import dispatch
from tests.nodes.node_github_repo_gateway_effect.recorded_transport import (
    JsonExchange,
    RecordedGatewayTransport,
    get,
    json_response,
    pull_request,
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
_SHA = "3" * 40

Answer = Callable[[ModelGithubGatewayRequest], GithubGatewayResult]


def _answer(
    state: str = "MERGED",
    merged: bool = True,
    sha: str | None = _SHA,
    *,
    number: int | None = None,
    repo: str | None = None,
) -> Answer:
    def build(request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        assert request.pr_number is not None
        return ModelMergedPrResult(
            repo=repo or request.repo,
            pr_number=number or request.pr_number,
            state=state,
            merged=merged,
            head_sha="4" * 40,
            head_ref="a-branch",
            base_ref="dev",
            merge_commit_sha=sha,
        )

    return build


def _raises(error: Exception) -> Answer:
    def build(_request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        raise error

    return build


class _Gateway:
    """A recording stand-in for the GitHub gateway: one answer per repo#number."""

    def __init__(self, default: Answer, **by_change: Answer) -> None:
        self.default = default
        self.by_repo = by_change
        self.asked: list[tuple[str, str, int | None]] = []

    def route(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        self.asked.append((request.operation.value, request.repo, request.pr_number))
        name = request.repo.split("/")[-1]
        return self.by_repo.get(name, self.default)(request)


def _gate(
    monkeypatch: pytest.MonkeyPatch,
    gateway: _Gateway,
    entries: list[tuple[str, str]],
) -> tuple[gate_module.HandlerDurableEvidenceGateEffect, dict[str, Any]]:
    # AC2 is bound by the delivered_by entry alone, so the entry decides the gate.
    contract: dict[str, Any] = _repo_contract(["AC1"] if entries else ["AC1", "AC2"])
    if entries:
        contract["dod_evidence"][0]["delivered_by"] = [
            {"label": label, "change": change} for label, change in entries
        ]
    readers = _green_readers(contract)
    monkeypatch.setattr(
        gate_module.HandlerDurableEvidenceGateEffect,
        "read_ticket",
        staticmethod(lambda _ticket: (_DESCRIPTION, frozenset({"source-done"}), "")),
    )
    monkeypatch.setattr(
        gate_module,
        "pypi_release_files",
        lambda _d, _v: frozenset({"bdist_wheel", "sdist"}),
    )
    gate = gate_module.HandlerDurableEvidenceGateEffect(
        github=gate_module.HandlerDodEvidenceGithubEffect(
            gateway=HandlerGatewayReadClient(route=gateway.route)
        )
    )
    monkeypatch.setattr(gate, "release_tags_containing", lambda _r, _s: ("v0.4.309",))
    monkeypatch.setattr(gate, "read_repo_contract", readers["read_repo_contract"])
    monkeypatch.setattr(gate, "read_repo_check_runs", readers["read_repo_check_runs"])
    return gate, contract


def _handle(
    gate: gate_module.HandlerDurableEvidenceGateEffect, contract: dict[str, Any]
) -> ModelDurableEvidenceGateRun:
    return gate.handle(
        ModelDurableEvidenceGateRunCommand(
            ticket_id=_TICKET, contract=contract, merged_prs=(_pr(),)
        )
    )


def _run(
    monkeypatch: pytest.MonkeyPatch,
    gateway: _Gateway,
    entries: list[tuple[str, str]] | None = None,
) -> ModelDurableEvidenceGateRun:
    gate, contract = _gate(
        monkeypatch, gateway, [("AC2", _CHANGE)] if entries is None else entries
    )
    return _handle(gate, contract)


def _words(run: ModelDurableEvidenceGateRun) -> str:
    return " ".join(check.message for check in run.result.checks)


def _refusal(change: str, why: str) -> str:
    return f"delivered_by {change} and {why}"


_UNREADABLE = "its merge state is unreadable"
_NOT_MERGED = "it is not merged"


def test_live_gate_reads_delivered_by_change_merged_reaches_the_positive_verdict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer())
    run = _run(monkeypatch, gateway)
    assert gateway.asked == [("merged_pr", _FULL_REPO, 4001)]
    assert run.result.status is EnumDurableEvidenceStatus.PASS, _words(run)
    assert f"AC2<-dod-1 delivered_by {_CHANGE}" in _words(run)
    assert f"delivered_by {_CHANGE} and" not in _words(run)


@pytest.mark.parametrize(
    ("answer", "why"),
    [
        pytest.param(_answer("OPEN", False, None), _NOT_MERGED, id="open"),
        pytest.param(_answer("CLOSED", False, None), _NOT_MERGED, id="closed"),
        pytest.param(_answer("MERGED", False), _UNREADABLE, id="merged-flag-false"),
        pytest.param(_answer("OPEN", True), _UNREADABLE, id="open-flag-true"),
        pytest.param(_answer("CLOSED", True), _UNREADABLE, id="closed-flag-true"),
        pytest.param(_answer("DRAFT", False, None), _UNREADABLE, id="unknown-word"),
        pytest.param(_answer(sha=None), _UNREADABLE, id="no-commit"),
        pytest.param(_answer(sha="3" * 39), _UNREADABLE, id="short-commit"),
        pytest.param(_answer(sha="g" * 40), _UNREADABLE, id="non-hex-commit"),
        pytest.param(_answer(number=4002), _UNREADABLE, id="wrong-number"),
        pytest.param(
            _answer(repo="OmniNode-ai/omnimarket"), _UNREADABLE, id="wrong-repo"
        ),
        pytest.param(_raises(GatewayReadError("HTTP 502")), _UNREADABLE, id="text"),
        pytest.param(_raises(RuntimeError("boom")), _UNREADABLE, id="exception"),
    ],
)
def test_live_gate_reads_delivered_by_change_refuses_naming_the_change(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, why: str
) -> None:
    run = _run(monkeypatch, _Gateway(answer))
    assert run.result.status is EnumDurableEvidenceStatus.FAIL
    assert _refusal(_CHANGE, why) in _words(run)


def test_live_gate_reads_delivered_by_change_refuses_the_open_one_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer(), omnimarket=_answer("OPEN", False, None))
    run = _run(
        monkeypatch,
        gateway,
        [("AC1", "omnibase_infra#7"), ("AC2", "omnimarket#7")],
    )
    assert _refusal("omnimarket#7", _NOT_MERGED) in _words(run)
    assert "delivered_by omnibase_infra#7 and" not in _words(run)


def test_live_gate_reads_delivered_by_change_once_for_one_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer())
    _run(monkeypatch, gateway, [("AC1", _CHANGE), ("AC2", _CHANGE)])
    assert len(gateway.asked) == 1


def test_live_gate_reads_delivered_by_change_only_when_an_entry_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer())
    run = _run(monkeypatch, gateway, [])
    assert gateway.asked == []
    assert run.result.status is EnumDurableEvidenceStatus.PASS, _words(run)


def test_live_gate_reads_delivered_by_change_again_on_the_next_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer("OPEN", False, None))
    gate, contract = _gate(monkeypatch, gateway, [("AC2", _CHANGE)])
    assert _refusal(_CHANGE, _NOT_MERGED) in _words(_handle(gate, contract))
    gateway.default = _answer()
    assert _handle(gate, contract).result.status is EnumDurableEvidenceStatus.PASS
    assert len(gateway.asked) == 2


def test_live_gate_reads_delivered_by_change_of_a_qualified_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer())
    run = _run(monkeypatch, gateway, [("AC2", "omninode-ai/omnibase_infra#4001")])
    assert gateway.asked == [("merged_pr", "omninode-ai/omnibase_infra", 4001)]
    assert run.result.status is EnumDurableEvidenceStatus.PASS, _words(run)


def test_live_gate_reads_delivered_by_change_of_no_other_owner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gateway = _Gateway(_answer())
    run = _run(monkeypatch, gateway, [("AC2", "someone-else/omnibase_infra#4001")])
    assert gateway.asked == []
    assert _refusal("someone-else/omnibase_infra#4001", _UNREADABLE) in _words(run)


@pytest.mark.parametrize(
    "wrong",
    [
        pytest.param({"number": 4002}, id="wrong-number"),
        pytest.param({"merged": "false"}, id="merged-as-text"),
        pytest.param({"state": "open"}, id="open-with-merged-true"),
        pytest.param({"base": {"ref": "dev"}}, id="no-base-repo"),
        pytest.param({"merge_commit_sha": None}, id="graphql-raises"),
        pytest.param(
            {"merge_commit_sha": None, "detail": {"mergeCommitOid": "not-a-commit"}},
            id="graphql-malformed-commit",
        ),
    ],
)
def test_live_gate_reads_delivered_by_change_refuses_a_wrong_rest_answer(
    monkeypatch: pytest.MonkeyPatch, wrong: dict[str, object]
) -> None:
    body: dict[str, object] = {
        **pull_request(4001, body=""),
        "state": "closed",
        "merged": True,
        "merge_commit_sha": _SHA,
        "base": {"ref": "dev", "repo": {"full_name": _FULL_REPO}},
        **wrong,
    }
    detail = body.pop("detail", None)

    def through_the_reader(request: ModelGithubGatewayRequest) -> GithubGatewayResult:
        transport = RecordedGatewayTransport(
            [JsonExchange(get(f"/repos/{_FULL_REPO}/pulls/4001"), json_response(body))]
        )
        if isinstance(detail, dict):
            transport.pr_details[(_FULL_REPO, 4001)] = detail
        try:
            return dispatch(request, transport)
        except Exception as exc:
            raise GatewayReadError(str(exc)) from exc

    run = _run(monkeypatch, _Gateway(through_the_reader))
    assert _refusal(_CHANGE, _UNREADABLE) in _words(run)
