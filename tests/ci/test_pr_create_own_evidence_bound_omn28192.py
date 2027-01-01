# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pull request whose own evidence binds no criterion is refused before it opens.

On 2026-12-22 the hosted evidence check refused 27 recorded pull requests with ``zero bound
checks (evidence ids: none); nothing is bound, so nothing can fail``, and every one of them had
passed the open step. The two recorded shapes are kept here: a new contract with ``delivers: []``
and one unbound test item, and an existing contract that gains one unbound item beside bound ones.
"""

from __future__ import annotations

import base64
from uuid import uuid4

import pytest
import yaml

from omnimarket.github_landing.github_landing_requests import (
    compare_request,
    create_pull_request_request,
    git_ref_request,
    open_pulls_for_head_request,
)
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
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
MERGE_BASE = "c" * 40


def _item(item_id: str, **extra: object) -> dict[str, object]:
    return {
        "id": item_id,
        "source": "manual",
        "checks": [
            {
                "check_type": "test_passes",
                "check_value": f"uv run --frozen pytest tests/{item_id}.py -q --no-cov",
                "cwd": ".",
            }
        ],
        **extra,
    }


# The recorded shape of a new contract that delivers no criterion of its ticket.
DELIVERS_NOTHING = {
    "schema_version": "1.0.0",
    "ticket_id": TICKET,
    "delivers": [],
    "evidence_requirements": [{"kind": "tests", "description": "the roots match"}],
    "dod_evidence": [_item("dod-member-overlay-roots")],
}
# The recorded shape of an existing contract: its criterion is bound at the base.
BOUND_ITEM = _item("dod-ac1", binds_ac=["AC1"])
AT_BASE = {
    "schema_version": "1.0.0",
    "ticket_id": TICKET,
    "delivers": ["AC1"],
    "requirements": [{"acceptance": [{"id": "AC1", "statement": "AC1: it holds"}]}],
    "dod_evidence": [BOUND_ITEM],
}


def _with(*items: dict[str, object]) -> dict[str, object]:
    return {**AT_BASE, "dod_evidence": [BOUND_ITEM, *items]}


GAINS_UNBOUND = _with(_item("dod-guard-listed"))


@pytest.mark.parametrize(
    ("head", "base", "item"),
    [
        (DELIVERS_NOTHING, None, "dod-member-overlay-roots"),
        (GAINS_UNBOUND, AT_BASE, "dod-guard-listed"),
    ],
    ids=["new-contract-delivers-nothing", "existing-contract-gains-unbound-item"],
)
def test_recorded_shape_is_refused_with_its_remedy(
    head: dict[str, object], base: dict[str, object] | None, item: str
) -> None:
    refusal = contract_prerequisite(
        TICKET,
        yaml.safe_dump(head),
        base_text=None if base is None else yaml.safe_dump(base),
    )

    assert refusal is not None
    assert "zero bound checks" in refusal
    assert item in refusal
    assert f"onex ticket append-criteria {TICKET}" in refusal


@pytest.mark.parametrize(
    ("head", "base"),
    [
        (AT_BASE, None),
        (_with(_item("dod-new", binds_ac=["AC1"]), _item("dod-proof")), AT_BASE),
        (GAINS_UNBOUND, None),
    ],
    ids=["new-contract-binds", "own-bound-beside-unbound", "base-not-read"],
)
def test_bound_evidence_still_passes(
    head: dict[str, object], base: dict[str, object] | None
) -> None:
    base_text = None if base is None else yaml.safe_dump(base)

    assert (
        contract_prerequisite(TICKET, yaml.safe_dump(head), base_text=base_text) is None
    )


class _Github:
    """Answers the open step's reads; the pull request POST is recorded."""

    def __init__(
        self,
        repo: str,
        head: dict[str, object],
        *,
        changed: str = "src/a.py",
        writer: bool = False,
    ) -> None:
        self.repo, self.head, self.created = repo, head, 0
        self.changed, self.writer = changed, writer

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        path = f"/repos/{self.repo}/contents/contracts/{TICKET}.yaml"
        contracts = {
            f"{path}?ref={SHA}": self.head,
            f"{path}?ref={MERGE_BASE}": AT_BASE,
        }
        if request == open_pulls_for_head_request(self.repo, "lane"):
            return _ok({"value": []})
        if request == git_ref_request(self.repo, "lane"):
            return _ok({"object": {"sha": SHA}})
        if request == compare_request(self.repo, "dev", SHA):
            return _ok(
                {
                    "merge_base_commit": {"sha": MERGE_BASE},
                    "files": [{"filename": self.changed, "status": "modified"}],
                }
            )
        if request.path in contracts:
            text = yaml.safe_dump(contracts[request.path]).encode()
            return _ok(
                {
                    "type": "file",
                    "encoding": "base64",
                    "content": base64.b64encode(text).decode(),
                }
            )
        assert request == create_pull_request_request(
            self.repo,
            title=f"fix({TICKET}): x",
            head="lane",
            base="dev",
            body="",
            draft=True,
        )
        self.created += 1
        return _ok({"number": 42}, 201)


def _ok(body: dict[str, object], status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers={}, body=body)


async def _open(
    github: _Github,
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    handler = HandlerGithubRepoWriteEffect(
        github, config=ModelRepoWriteConfig(github_mode=EnumRepoWriteMode.ENFORCE)
    )
    if github.writer:
        handler.identity = "onexbot-occ-writer"
    return await handler.handle(
        ModelRepoWriteRequest(
            correlation_id=uuid4(),
            operation=EnumRepoWriteOperation.PR_CREATE,
            repo=github.repo,
            idempotency_key="omn28192",
            requested_by_lane="own-evidence",
            title=f"fix({TICKET}): x",
            head="lane",
            base="dev",
        )
    )


async def test_known_gated_repository_refuses_an_unbound_item_and_opens_nothing() -> (
    None
):
    github = _Github("OmniNode-ai/omnibase_core", GAINS_UNBOUND)

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CONTRACT_REQUIRED
    assert "zero bound checks" in (result.detail or "")
    assert github.created == 0


async def test_known_gated_repository_opens_a_pin_only_pull_request() -> None:
    """The hosted check exempts a pin-only diff, whose contract is carried unchanged."""
    github = _Github(
        "OmniNode-ai/omnibase_core", AT_BASE, changed="uv.lock", writer=True
    )

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert github.created == 1
