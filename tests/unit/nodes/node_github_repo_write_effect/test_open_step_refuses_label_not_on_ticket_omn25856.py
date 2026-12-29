# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pull request open step refuses a requirements label the live ticket does not carry.

A contract could add a criterion of its own under a ticket, and nothing compared it with the
ticket until the Done write, where the ticket then stayed open.
"""

from __future__ import annotations

import base64
from uuid import uuid4

import pytest
import yaml

from omnimarket.github_landing.github_landing_requests import (
    git_ref_request,
    open_pulls_for_head_request,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
    BusTicketReader,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_github_repo_write import (
    HandlerGithubRepoWriteEffect,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteMode,
    EnumRepoWriteOperation,
    EnumRepoWriteRefusal,
    ModelRepoWriteCompleted,
    ModelRepoWriteConfig,
    ModelRepoWriteFailed,
    ModelRepoWriteRequest,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-26400"
SHA = "b" * 40
REPO = "OmniNode-ai/omnibase_core"


def _contract(*labels: str) -> dict[str, object]:
    return {
        "schema_version": "1.0.0",
        "ticket_id": TICKET,
        "delivers": list(labels),
        "requirements": [
            {"acceptance": [{"id": n, "statement": f"{n}: it holds"} for n in labels]}
        ],
        "dod_evidence": [
            {
                "id": f"dod-{label.lower()}",
                "source": "manual",
                "binds_ac": [label],
                "checks": [
                    {
                        "check_type": "test_passes",
                        "check_value": f"uv run --frozen pytest tests/{label}.py -q",
                        "cwd": ".",
                    }
                ],
            }
            for label in labels
        ],
    }


def _ticket(*labels: str) -> str:
    lines = "\n".join(f"- [ ] {label}: it holds" for label in labels)
    return f"## Acceptance criteria\n\n{lines}\n"


class _Github:
    """Answers the open step's reads and records the pull request POST."""

    def __init__(
        self, head: dict[str, object], base: dict[str, object] | None = None
    ) -> None:
        path = f"/repos/{REPO}/contents/contracts/{TICKET}.yaml"
        self.contracts = {f"{path}?ref={SHA}": head}
        if base is not None:
            self.contracts[f"{path}?ref=dev"] = base
        self.created = 0

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        if request == open_pulls_for_head_request(REPO, "lane"):
            return _ok({"value": []})
        if request == git_ref_request(REPO, "lane"):
            return _ok({"object": {"sha": SHA}})
        if request.method == "GET" and "/contents/contracts/" in request.path:
            contract = self.contracts.get(request.path)
            if contract is None:
                return _ok({}, 404)
            text = yaml.safe_dump(contract).encode()
            return _ok(
                {
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(text).decode(),
                }
            )
        assert request.method == "POST", request
        self.created += 1
        return _ok({"number": 42}, 201)


def _ok(body: dict[str, object], status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers={}, body=body)


def _live_ticket(
    monkeypatch: pytest.MonkeyPatch, answer: ModelTicketCriteriaRead
) -> list[str]:
    asked: list[str] = []

    def read(self: BusTicketReader, ticket_id: str) -> ModelTicketCriteriaRead:
        asked.append(ticket_id)
        return answer

    monkeypatch.setattr(BusTicketReader, "read", read)
    return asked


def _carries(*labels: str) -> ModelTicketCriteriaRead:
    return ModelTicketCriteriaRead(ticket_id=TICKET, description=_ticket(*labels))


async def _open(github: _Github) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    handler = HandlerGithubRepoWriteEffect(
        github, config=ModelRepoWriteConfig(github_mode=EnumRepoWriteMode.ENFORCE)
    )
    return await handler.handle(
        ModelRepoWriteRequest(
            correlation_id=uuid4(),
            operation=EnumRepoWriteOperation.PR_CREATE,
            repo=REPO,
            idempotency_key="omn25856",
            requested_by_lane="claim-labels",
            title=f"fix({TICKET}): x",
            head="lane",
            base="dev",
        )
    )


@pytest.mark.parametrize("base", [None, _contract("AC1")], ids=["new", "existing"])
async def test_open_step_refuses_label_not_on_ticket(
    monkeypatch: pytest.MonkeyPatch, base: dict[str, object] | None
) -> None:
    _live_ticket(monkeypatch, _carries("AC1"))
    github = _Github(_contract("AC1", "AC9"), base)

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CONTRACT_REQUIRED
    assert "AC9" in (result.detail or "")
    assert "AC1," not in (result.detail or "")
    assert f"onex ticket append-criteria {TICKET} --label AC9" in (result.detail or "")
    assert github.created == 0


async def test_open_step_refuses_label_not_on_ticket_only_when_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _live_ticket(monkeypatch, _carries("AC1", "AC9"))
    github = _Github(_contract("AC1", "AC9"))

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert asked == [TICKET]
    assert github.created == 1


async def test_open_step_refuses_label_not_on_ticket_but_not_one_in_the_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The ticket lacks AC1, which the base contract already claims.
    _live_ticket(monkeypatch, _carries("AC2"))
    github = _Github(_contract("AC1", "AC2"), _contract("AC1"))

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert github.created == 1


async def test_open_step_refuses_label_not_on_ticket_and_reports_an_unread_ticket(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _live_ticket(
        monkeypatch,
        ModelTicketCriteriaRead(ticket_id=TICKET, unavailable_reason="no answer"),
    )
    github = _Github(_contract("AC9"))

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert any(
        TICKET in note and "unread" in note and "no answer" in note and "AC9" in note
        for note in result.notes
    )
    assert github.created == 1
