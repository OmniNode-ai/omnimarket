# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change that only withdraws claims the live ticket no longer carries is accepted.

It proves no criterion, so the authoring checks refused it as binding nothing. It is now
accepted when every new retirement passes the existing rules and names a label the ticket
text the caller read does not carry. A ticket that was not read refuses, as before.
"""

from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute import (
    runtime_dod_evidence_binds_check as cli,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers import (
    handler_dod_evidence_binds_check as binds,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers import (
    handler_github_repo_write as repo_write,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteMode,
    EnumRepoWriteOperation,
    ModelRepoWriteCompleted,
    ModelRepoWriteConfig,
    ModelRepoWriteRequest,
)

pytestmark = pytest.mark.unit

TICKET = "OMN-26400"
LIVE = "## Acceptance criteria\n\n- [ ] AC1: it holds\n"
STILL_CARRIES_AC2 = LIVE + "- [ ] AC2: it is fast\n"


def _item(item_id: str, **extra: object) -> dict[str, Any]:
    return {
        "id": item_id,
        "source": "manual",
        "checks": [
            {
                "check_type": "test_passes",
                "check_value": "uv run pytest tests/x.py -q",
                "cwd": ".",
            }
        ],
        **extra,
    }


def _retirement(label: str = "AC2", item: str = "dod-ac2") -> dict[str, str]:
    return {
        "item": item,
        "label": label,
        "reason_kind": "no_longer_applicable",
        "reason": "the ticket withdrew this criterion",
        "retired_by": "reviewer",
        "retired_at": "2026-12-29T00:00:00Z",
    }


def _contract(*items: dict[str, Any], labels: tuple[str, ...] = ("AC1",)) -> str:
    return yaml.safe_dump(
        {
            "ticket_id": TICKET,
            "delivers": list(labels),
            "requirements": [
                {"acceptance": [{"id": a, "statement": a} for a in labels]}
            ],
            "dod_evidence": list(items),
        }
    )


AC1 = _item("dod-ac1", binds_ac=["AC1"])
AC2 = _item("dod-ac2", binds_ac=["AC2"])
BASE = _contract(AC1, AC2, labels=("AC1", "AC2"))
CARRIER = _item("dod-withdraw", supersedes_ac_binding=[_retirement()])
WITHDRAWAL = _contract(AC1, AC2, CARRIER)

# A binding accepted by someone else: only the live ticket can show it is gone.
ACCEPTED = _item(
    "dod-ac2",
    ac_bindings=[
        {
            "label": "AC2",
            "status": "accepted",
            "proposed_by": "author",
            "accepted_by": "reviewer",
            "accepted_at": "2026-12-01T00:00:00Z",
        }
    ],
)


class _Tickets:
    def __init__(self, description: str | None) -> None:
        self.description, self.reads = description, 0

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        self.reads += 1
        if self.description is None:
            return ModelTicketCriteriaRead(
                ticket_id=ticket_id, unavailable_reason="no answer"
            )
        return ModelTicketCriteriaRead(
            ticket_id=ticket_id, description=self.description
        )


@pytest.mark.parametrize("target", [AC2, ACCEPTED], ids=["proposed", "accepted"])
def test_withdrawal_is_accepted(target: dict[str, Any]) -> None:
    base = _contract(AC1, target, labels=("AC1", "AC2"))
    head = _contract(AC1, target, CARRIER)

    refusal = contract_prerequisite(
        TICKET, head, base_text=base, tickets=_Tickets(LIVE)
    )
    judged = binds.HandlerDodEvidenceBindsCheck().handle(
        ModelBindsCheckRequest(head_text=head, base_text=base, ticket_text=LIVE)
    )

    assert refusal is None
    assert judged.violations == ()


REFUSED = {
    "ticket-carries-the-label": (WITHDRAWAL, STILL_CARRIES_AC2),
    "ticket-unread": (WITHDRAWAL, None),
    "adds-a-binding": (
        _contract(AC1, AC2, {**CARRIER, "binds_ac": ["AC9"]}),
        LIVE,
    ),
    "alters-a-binding": (
        _contract({**AC1, "binds_ac": ["AC1", "AC3"]}, AC2, CARRIER),
        LIVE,
    ),
    "adds-another-unbound-item": (
        _contract(AC1, AC2, CARRIER, _item("dod-extra")),
        LIVE,
    ),
    "fails-the-retirement-rules": (
        _contract(
            AC1,
            AC2,
            _item("dod-withdraw", supersedes_ac_binding=[_retirement(item="nope")]),
        ),
        LIVE,
    ),
}


@pytest.mark.parametrize(("head", "ticket"), REFUSED.values(), ids=REFUSED)
def test_other_changes_are_refused_as_before(head: str, ticket: str | None) -> None:
    judged = binds.HandlerDodEvidenceBindsCheck().handle(
        ModelBindsCheckRequest(head_text=head, base_text=BASE, ticket_text=ticket)
    )

    assert not binds.withdrawal_only_contract(head, BASE, ticket)
    assert judged.violations


@pytest.mark.parametrize(
    "case",
    [
        "ticket-carries-the-label",
        "ticket-unread",
        "adds-another-unbound-item",
        "fails-the-retirement-rules",
    ],
)
def test_open_step_refuses_a_change_that_binds_nothing(case: str) -> None:
    head, ticket = REFUSED[case]

    refusal = contract_prerequisite(
        TICKET, head, base_text=BASE, tickets=_Tickets(ticket)
    )

    assert refusal is not None
    assert "zero bound checks" in refusal


def test_ticket_is_read_only_for_a_withdrawal() -> None:
    tickets = _Tickets(LIVE)

    refusal = contract_prerequisite(
        TICKET,
        _contract(AC1, _item("dod-extra")),
        base_text=_contract(AC1),
        tickets=tickets,
    )

    assert refusal is not None
    assert "criterion it does prove" in refusal
    assert f"onex ticket append-criteria {TICKET}" in refusal
    assert tickets.reads == 0


def test_command_reads_the_ticket_on_the_given_lane(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            capture_output=True,
            env=scrub_git_location_env(os.environ),
        )

    path = tmp_path / "contracts" / f"{TICKET}.yaml"
    path.parent.mkdir()
    path.write_text(BASE, "utf-8")
    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    path.write_text(WITHDRAWAL, "utf-8")
    monkeypatch.setattr(binds, "BusTicketReader", lambda **_: _Tickets(LIVE))
    args = ["--root", str(tmp_path), "--base-ref", "HEAD", f"contracts/{TICKET}.yaml"]

    assert cli.main(args) == 1
    read = ["--ticket-bus-lane", "dev", "--ticket-read-timeout-s", "1"]
    assert cli.main(read + args) == 0


async def test_pr_create_opens_a_withdrawal(monkeypatch: pytest.MonkeyPatch) -> None:
    repo = "OmniNode-ai/omnimarket"

    class Github:
        created = 0

        async def send(
            self, request: ModelGithubHttpRequest
        ) -> ModelGithubHttpResponse:
            if "/contents/contracts/" in request.path:
                text = BASE if request.path.endswith("ref=dev") else WITHDRAWAL
                return _ok(
                    {
                        "type": "file",
                        "encoding": "base64",
                        "content": base64.b64encode(text.encode()).decode(),
                    }
                )
            if "/git/ref" in request.path:
                return _ok({"object": {"sha": "b" * 40}})
            if request.method == "POST":
                self.created += 1
                return _ok({"number": 42}, 201)
            return _ok({"value": []})

    monkeypatch.setattr(repo_write, "contract_ticket_reader", lambda _: _Tickets(LIVE))
    github = Github()
    handler = repo_write.HandlerGithubRepoWriteEffect(
        github, config=ModelRepoWriteConfig(github_mode=EnumRepoWriteMode.ENFORCE)
    )

    result = await handler.handle(
        ModelRepoWriteRequest(
            correlation_id=uuid4(),
            operation=EnumRepoWriteOperation.PR_CREATE,
            repo=repo,
            idempotency_key="omn28192-withdrawal",
            requested_by_lane="withdrawal",
            title=f"fix({TICKET}): x",
            head="lane",
            base="dev",
        )
    )

    assert isinstance(result, ModelRepoWriteCompleted), result
    assert github.created == 1


def _ok(body: dict[str, object], status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers={}, body=body)
