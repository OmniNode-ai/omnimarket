# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for PR-create caller gate for non-M4 repositories (OMN-21642)."""

from __future__ import annotations

import base64
from pathlib import Path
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
    missing_contract_message,
)
from omnimarket.nodes.node_dod_verify.services.standard_ticket_contract import (
    load_parent_tickets,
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
from omnimarket.nodes.node_github_repo_write_effect.models.model_repo_write_lab_parity import (
    ModelRepoWriteLabParity,
)

pytestmark = pytest.mark.unit

SHA = "a" * 40
MERGE_BASE = "b" * 40
TICKET = "OMN-20864"
TITLE = f"fix({TICKET}): x"
REPO = "omnibase_spi"
SLUG = f"OmniNode-ai/{REPO}"
CALLER_FILE = ".github/workflows/call-repo-evidence-gate.yml"
CONTRACT_PATH = f"contracts/{TICKET}.yaml"


def _contract() -> str:
    return yaml.safe_dump(
        {
            "ticket_id": TICKET,
            "requirements": [
                {"acceptance": [{"id": "AC1", "statement": "Refuse missing contracts"}]}
            ],
            "dod_evidence": [
                {
                    "id": "dod-ac1",
                    "binds_ac": ["AC1"],
                    "checks": [
                        {
                            "check_type": "test_passes",
                            "check_value": "uv run pytest tests/ci/test_ticket_contract_prerequisite_omn20864.py -q",
                        }
                    ],
                }
            ],
        }
    )


def _changed_contract() -> str:
    raw = yaml.safe_load(_contract())
    raw["dod_evidence"][0]["checks"][0]["check_value"] = (
        "uv run pytest tests/ci/test_omn21642.py -q"
    )
    return yaml.safe_dump(raw)


def _response(body: dict[str, object], status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers={}, body=body)


def _file_response(text: str) -> ModelGithubHttpResponse:
    return _response(
        {
            "type": "file",
            "encoding": "base64",
            "content": base64.b64encode(text.encode()).decode(),
        }
    )


def _not_found() -> ModelGithubHttpResponse:
    return _response({"message": "Not Found"}, 404)


class Recorded:
    def __init__(
        self, exchanges: list[tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]]
    ) -> None:
        self.exchanges = exchanges
        self.sent: list[ModelGithubHttpRequest] = []

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        expected, response = self.exchanges.pop(0)
        assert request == expected
        return response


def _make_request() -> ModelRepoWriteRequest:
    return ModelRepoWriteRequest(
        correlation_id=uuid4(),
        operation=EnumRepoWriteOperation.PR_CREATE,
        repo=SLUG,
        idempotency_key="omn21642-gate",
        requested_by_lane="caller-gate-1d5b",
        title=TITLE,
        head="lane",
        base="dev",
    )


def _handler(transport: Recorded) -> HandlerGithubRepoWriteEffect:
    return HandlerGithubRepoWriteEffect(
        transport,
        config=ModelRepoWriteConfig(github_mode=EnumRepoWriteMode.ENFORCE),
    )


def _base_exchanges() -> list[tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]]:
    """Steps 1-2: open_pulls_for_head + caller file 200 (gated)."""
    return [
        (open_pulls_for_head_request(SLUG, "lane"), _response({"value": []})),
        (
            ModelGithubHttpRequest(
                method="GET",
                path=f"/repos/{SLUG}/contents/{CALLER_FILE}?ref=dev",
            ),
            _file_response("name: caller gate\n"),
        ),
    ]


def _head_sha_exchange() -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    return (git_ref_request(SLUG, "lane"), _response({"object": {"sha": SHA}}))


def _head_contract_exchange(
    text: str | None,
) -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    req = ModelGithubHttpRequest(
        method="GET",
        path=f"/repos/{SLUG}/contents/{CONTRACT_PATH}?ref={SHA}",
    )
    return (req, _file_response(text) if text is not None else _not_found())


def _comparison() -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    return (
        compare_request(SLUG, "dev", SHA),
        _response(
            {
                "merge_base_commit": {"sha": MERGE_BASE},
                "files": [{"filename": "src/a.py"}],
            }
        ),
    )


def _base_contract_exchange(
    text: str | None,
) -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    req = ModelGithubHttpRequest(
        method="GET",
        path=f"/repos/{SLUG}/contents/{CONTRACT_PATH}?ref={MERGE_BASE}",
    )
    return (req, _file_response(text) if text is not None else _not_found())


def _create_exchange() -> tuple[ModelGithubHttpRequest, ModelGithubHttpResponse]:
    return (
        create_pull_request_request(
            SLUG,
            title=TITLE,
            head="lane",
            base="dev",
            body="",
            draft=True,
        ),
        _response({"number": 42}, 201),
    )


# ---------------------------------------------------------------------------
# Test (a): gated, head contract 404 => CONTRACT_REQUIRED
# ---------------------------------------------------------------------------
async def test_gated_head_contract_404_refuses_with_contract_required() -> None:
    """Gated repo, head contract missing => CONTRACT_REQUIRED, all GETs."""
    exchanges = [
        *_base_exchanges(),
        _head_sha_exchange(),
        _head_contract_exchange(None),
    ]
    transport = Recorded(exchanges)
    handler = _handler(transport)
    request = _make_request()

    result = await handler.handle(request)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CONTRACT_REQUIRED
    assert result.detail == missing_contract_message(TICKET)
    assert all(r.method == "GET" for r in transport.sent)
    assert not transport.exchanges


# ---------------------------------------------------------------------------
# Test (b): caller file 404 => not gated, opens PR
# ---------------------------------------------------------------------------
async def test_caller_file_404_opens_pr_without_contract_read() -> None:
    """Caller file 404 => repo not gated, PR created immediately."""
    exchanges = [
        (open_pulls_for_head_request(SLUG, "lane"), _response({"value": []})),
        (
            ModelGithubHttpRequest(
                method="GET",
                path=f"/repos/{SLUG}/contents/{CALLER_FILE}?ref=dev",
            ),
            _not_found(),
        ),
        _create_exchange(),
    ]
    transport = Recorded(exchanges)
    handler = _handler(transport)
    request = _make_request()

    result = await handler.handle(request)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.pr_number == 42
    assert not transport.exchanges
    contract_reads = [r for r in transport.sent if "contracts/" in r.path]
    assert contract_reads == []


# ---------------------------------------------------------------------------
# Test (c): caller file returns 500 => refused, no POST
# ---------------------------------------------------------------------------
async def test_caller_file_500_refuses_without_post() -> None:
    """Caller file read returns 500 => refused, no POST."""
    exchanges = [
        (open_pulls_for_head_request(SLUG, "lane"), _response({"value": []})),
        (
            ModelGithubHttpRequest(
                method="GET",
                path=f"/repos/{SLUG}/contents/{CALLER_FILE}?ref=dev",
            ),
            _response({"message": "Internal Server Error"}, 500),
        ),
    ]
    transport = Recorded(exchanges)
    handler = _handler(transport)
    request = _make_request()

    result = await handler.handle(request)

    assert isinstance(result, ModelRepoWriteFailed)
    assert all(r.method == "GET" for r in transport.sent)
    assert not transport.exchanges


# ---------------------------------------------------------------------------
# Test (d): head contract equals base contract => CONTRACT_REQUIRED
# ---------------------------------------------------------------------------
async def test_head_contract_equals_base_contract_refuses() -> None:
    """Head and base contracts identical => CONTRACT_REQUIRED with carried-unchanged wording."""
    contract_text = _contract()
    exchanges = [
        *_base_exchanges(),
        _head_sha_exchange(),
        _head_contract_exchange(contract_text),
        _comparison(),
        _base_contract_exchange(contract_text),
    ]
    transport = Recorded(exchanges)
    handler = _handler(transport)
    request = _make_request()

    result = await handler.handle(request)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.CONTRACT_REQUIRED
    assert (
        "carried unchanged from the merge base's contract; "
        "this pull request binds no evidence of its own"
    ) in result.detail
    assert all(r.method == "GET" for r in transport.sent)
    assert not transport.exchanges


# ---------------------------------------------------------------------------
# Test (e): head contract has changed dod_evidence => completed
# ---------------------------------------------------------------------------
async def test_head_contract_changed_vs_base_completes() -> None:
    """Head contract differs from base in dod_evidence => PR created."""
    head_text = _changed_contract()
    base_text = _contract()
    exchanges = [
        *_base_exchanges(),
        _head_sha_exchange(),
        _head_contract_exchange(head_text),
        _comparison(),
        _base_contract_exchange(base_text),
        _head_sha_exchange(),
        _create_exchange(),
    ]
    transport = Recorded(exchanges)
    handler = _handler(transport)
    request = _make_request()

    result = await handler.handle(request)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert result.pr_number == 42
    assert not transport.exchanges


# ---------------------------------------------------------------------------
# Test (f): contract_prerequisite base_text equal to text => refusal
# ---------------------------------------------------------------------------
def test_contract_prerequisite_base_text_equal_returns_refusal() -> None:
    """base_text identical to text => refusal containing carried-unchanged wording."""
    text = _contract()
    result = contract_prerequisite(TICKET, text, base_text=text)
    assert result is not None
    assert (
        "carried unchanged from the merge base's contract; "
        "this pull request binds no evidence of its own"
    ) in result


def test_contract_prerequisite_base_text_different_returns_none() -> None:
    """base_text with a different dod_evidence item => None."""
    result = contract_prerequisite(TICKET, _changed_contract(), base_text=_contract())
    assert result is None


# ---------------------------------------------------------------------------
# Test (g): contract_prerequisite parent_tickets / cited logic
# ---------------------------------------------------------------------------
def test_contract_prerequisite_parent_ticket_cited_returns_refusal() -> None:
    """parent_tickets contains ticket and cited contains it => parent ticket refusal."""
    result = contract_prerequisite(
        TICKET,
        _contract(),
        parent_tickets=(TICKET,),
        cited=(TICKET,),
    )
    assert result is not None
    assert "is a parent ticket" in result


def test_contract_prerequisite_cited_not_in_parent_returns_none() -> None:
    """cited includes ticket but parent_tickets does not match => None."""
    result = contract_prerequisite(
        TICKET,
        _contract(),
        parent_tickets=("OMN-1",),
        cited=(TICKET, "OMN-1"),
    )
    assert result is None


def test_contract_prerequisite_parent_tickets_none_returns_none() -> None:
    """parent_tickets=None => None (no parent check)."""
    result = contract_prerequisite(
        TICKET,
        _contract(),
        parent_tickets=None,
        cited=(TICKET,),
    )
    assert result is None


def test_load_parent_tickets_reads_overlay_and_reports_unreadable(
    tmp_path: Path,
) -> None:
    node_dir = tmp_path / "node_dod_verify"
    node_dir.mkdir()
    (node_dir / "overlay.yaml").write_text('parent_tickets: "OMN-1, OMN-2"\n')
    env = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}
    assert load_parent_tickets(env) == (("OMN-1", "OMN-2"), None)
    (node_dir / "overlay.yaml").write_text("parent_tickets: [OMN-1]\n")
    tickets, note = load_parent_tickets(env)
    assert tickets is None
    assert note is not None
    assert "no parent check made" in note


def test_parity_prepush_effect_and_pr_create_share_one_prerequisite_function() -> None:
    """The pre-push effect names the very function pr-create calls (parity)."""
    from omnimarket.nodes.node_github_repo_write_effect.handlers import (
        handler_github_repo_write as pr_create,
    )
    from omnimarket.nodes.node_ticket_contract_prerequisite_effect.handlers import (
        handler_ticket_contract_prerequisite as push,
    )

    assert push.contract_prerequisite is contract_prerequisite
    assert pr_create.contract_prerequisite is contract_prerequisite


async def test_pr_create_verdict_parity_with_the_shared_function() -> None:
    """A planted unchanged contract gets the verdict the shared function gives."""
    text = _contract()
    expected = contract_prerequisite(TICKET, text, base_text=text)
    assert expected is not None
    transport = Recorded(
        [
            *_base_exchanges(),
            _head_sha_exchange(),
            _head_contract_exchange(text),
            _comparison(),
            _base_contract_exchange(text),
        ]
    )
    handler = HandlerGithubRepoWriteEffect(
        transport,
        config=ModelRepoWriteConfig(
            github_mode=EnumRepoWriteMode.ENFORCE,
            lab_parity=ModelRepoWriteLabParity(
                compare_files=300, pull_files=300, pull_file_pages=3
            ),
        ),
    )
    result = await handler.handle(_make_request())
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.detail == expected
