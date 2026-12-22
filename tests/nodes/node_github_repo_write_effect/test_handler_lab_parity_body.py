# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18257 AC8: pr_create and pr_edit publish the lab parity statements.

A recorded change is replayed through the handler; the body it publishes must
carry, as a visible line of its own, every statement the manifest requires for
the changed paths. ``_visible`` below is the test's own reading of "visible",
written apart from the node, so the node cannot grade itself. The manifest is a
synthetic one: the node reads the real one from the repository it writes to.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import pytest

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers.handler_github_repo_write import (
    HandlerGithubRepoWriteEffect,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    EnumRepoWriteOperation,
    ModelRepoWriteCompleted,
    ModelRepoWriteConfig,
    ModelRepoWriteFailed,
    ModelRepoWriteRequest,
)
from omnimarket.nodes.node_github_repo_write_effect.overlay import (
    ModelRepoWriteOverlay,
)

pytestmark = pytest.mark.unit

# The node's own contract: the owner above is written for real and the list limits
# are the shipped ones.
_CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_github_repo_write_effect/contract.yaml"
)
_REPO = "OmniNode-ai/example-infra"
_HEAD = "a" * 40
_NOW = 1_791_000_000.0
_MANIFEST_PATH = "example/parity-manifest.yaml"
_RUNTIME = "Lab parity: a lab pass does not prove tenant isolation."
_STORAGE = "Lab parity: a lab pass does not prove durable storage."
_WEB = "Lab parity: a lab pass does not prove browser sign-on."
_MANIFEST = f"""\
surfaces_schema_version: 1
surfaces:
  - id: web-application
    lab_covered: false
    paths: ["example/web/**"]
    statement: "{_WEB}"
  - id: runtime-security
    lab_covered: false
    paths: ["example/runtime/**", "docker/**"]
    statement: >-
      {_RUNTIME}
  - id: persistent-storage
    lab_covered: false
    paths: ["example/runtime/stores/*.yaml"]
    statement: "{_STORAGE}"
  - id: covered
    lab_covered: true
    paths: ["**"]
substitutions: []
"""
_CHANGE = ["example/runtime/stores/postgres.yaml", "README.md"]


def _visible(body: str) -> list[str]:
    out, fenced = [], False
    for line in body.splitlines():
        if line.startswith("```"):
            fenced = not fenced
        elif not fenced and not line.startswith((">", "<!--", "    ")):
            out.append(line.strip())
    return out


def _response(
    body: object, *, status: int = 200, link: str | None = None
) -> ModelGithubHttpResponse:
    headers = {
        "x-ratelimit-limit": "5000",
        "x-ratelimit-remaining": "4900",
        "x-ratelimit-used": "100",
        "x-ratelimit-reset": str(int(_NOW) + 3600),
        "x-ratelimit-resource": "core",
    }
    if link is not None:
        headers["link"] = link
    wrapped = {"value": body} if isinstance(body, list) else body
    return ModelGithubHttpResponse(status=status, headers=headers, body=wrapped)


@dataclass
class _Github:
    """The repository one recorded change was made in."""

    changed: list[str]
    existing_body: str = ""
    manifests: dict[str, str] = field(default_factory=lambda: {"dev": _MANIFEST})
    second_page: list[str] = field(default_factory=list)
    sent: list[ModelGithubHttpRequest] = field(default_factory=list)

    def _pr(self) -> dict[str, object]:
        return {
            "number": 2643,
            "node_id": "PR_x",
            "state": "open",
            "title": "t",
            "body": self.existing_body,
            "draft": False,
            "html_url": f"https://github.com/{_REPO}/pull/2643",
            "head": {"ref": "omn-1-x", "sha": _HEAD},
            "base": {"ref": "dev"},
        }

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        self.sent.append(request)
        path, _, query = request.path.partition("?")
        root = f"/repos/{_REPO}"
        if request.method == "POST" and path == f"{root}/pulls":
            return _response(self._pr(), status=201)
        if request.method == "PATCH":
            return _response(self._pr())
        assert request.method == "GET", request
        if path == f"{root}/pulls":
            return _response([])
        if path == f"{root}/pulls/2643":
            return _response(self._pr())
        if path == f"{root}/pulls/2643/files":
            if "page=2" in query:
                return _response([{"filename": n} for n in self.second_page])
            link = None
            if self.second_page:
                link = f'<https://api.github.com{path}?per_page=100&page=2>; rel="next"'
            return _response([{"filename": n} for n in self.changed], link=link)
        if path.startswith(f"{root}/compare/"):
            return _response({"files": [{"filename": n} for n in self.changed]})
        if path == f"{root}/contents/{_MANIFEST_PATH}":
            text = self.manifests.get(query.removeprefix("ref="))
            if text is not None:
                encoded = base64.b64encode(text.encode()).decode()
                return _response(
                    {"type": "file", "encoding": "base64", "content": encoded}
                )
        return _response({"message": "Not Found"}, status=404)

    def published(self) -> str:
        """The body GitHub ends up holding."""
        for request in reversed(self.sent):
            if request.method in {"POST", "PATCH"} and request.body is not None:
                body = request.body.get("body")
                if isinstance(body, str):
                    return body
        return self.existing_body

    def writes(self) -> list[ModelGithubHttpRequest]:
        return [r for r in self.sent if r.method != "GET"]


async def _write(
    github: _Github, op: EnumRepoWriteOperation, **kw: object
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    handler = HandlerGithubRepoWriteEffect(
        github,
        runtime_claims_dir="",
        config=ModelRepoWriteConfig.from_contract(_CONTRACT),
        clock=lambda: _NOW,
        overlay=ModelRepoWriteOverlay.model_validate(
            {
                "pr_label": {"allowed_labels": ["example:label"]},
                "lab_parity": {"manifest_path": _MANIFEST_PATH},
            }
        ),
    )
    fields: dict[str, object] = {
        "correlation_id": UUID("00000000-0000-4000-8000-000000018257"),
        "operation": op,
        "repo": _REPO,
        "idempotency_key": f"omn18257-{op.value}",
        "requested_by_lane": "lane-x",
    }
    if op is EnumRepoWriteOperation.PR_CREATE:
        fields |= {"title": "t", "head": "omn-1-x", "base": "dev"}
    else:
        fields |= {"pr_number": 2643, "expected_head_sha": _HEAD}
    return await handler.handle(ModelRepoWriteRequest.model_validate(fields | kw))


def _assert_carries(body: str, *statements: str) -> None:
    for statement in statements:
        assert _visible(body).count(statement) == 1, (statement, body)


async def test_lab_parity_pr_create_publishes_every_required_statement() -> None:
    github = _Github(changed=_CHANGE)
    result = await _write(github, EnumRepoWriteOperation.PR_CREATE, body="Summary.")
    assert isinstance(result, ModelRepoWriteCompleted), result
    body = github.published()
    assert body.startswith("Summary.")
    _assert_carries(body, _RUNTIME, _STORAGE)
    assert _WEB not in body


async def test_lab_parity_pr_create_leaves_an_unaffected_body_unchanged() -> None:
    github = _Github(changed=["README.md"])
    await _write(github, EnumRepoWriteOperation.PR_CREATE, body="Summary.")
    assert github.published() == "Summary."


async def test_lab_parity_hidden_statement_is_supplied_and_visible_one_is_not_repeated() -> (
    None
):
    github = _Github(changed=_CHANGE)
    given = f"{_RUNTIME}\n\n> {_STORAGE}\n"
    await _write(github, EnumRepoWriteOperation.PR_CREATE, body=given)
    _assert_carries(github.published(), _RUNTIME, _STORAGE)


@pytest.mark.parametrize("new_body", [None, "Rewritten."])
async def test_lab_parity_pr_edit_publishes_every_required_statement(
    new_body: str | None,
) -> None:
    github = _Github(changed=_CHANGE, existing_body="Old.")
    kw: dict[str, object] = {"title": "new title"} if new_body is None else {}
    if new_body is not None:
        kw["body"] = new_body
    result = await _write(github, EnumRepoWriteOperation.PR_EDIT, **kw)
    assert isinstance(result, ModelRepoWriteCompleted), result
    body = github.published()
    assert body.startswith(new_body or "Old.")
    _assert_carries(body, _RUNTIME, _STORAGE)


async def test_lab_parity_pr_edit_with_nothing_missing_sends_no_write() -> None:
    github = _Github(changed=_CHANGE, existing_body=f"{_RUNTIME}\r\n{_STORAGE}\r\n")
    result = await _write(github, EnumRepoWriteOperation.PR_EDIT, title="t")
    assert isinstance(result, ModelRepoWriteCompleted), result
    assert result.replayed is True
    assert github.writes() == []


async def test_lab_parity_pr_edit_reads_every_page_of_changed_files() -> None:
    github = _Github(changed=["README.md"], second_page=["docker/Dockerfile"])
    await _write(github, EnumRepoWriteOperation.PR_EDIT, title="new title")
    _assert_carries(github.published(), _RUNTIME)


async def test_lab_parity_manifest_changed_by_the_head_is_read_at_the_head() -> None:
    changed_manifest = _MANIFEST.replace(_RUNTIME, "Lab parity: the new limit.")
    github = _Github(
        changed=[_MANIFEST_PATH, "docker/Dockerfile"],
        existing_body="Old.",
        manifests={"dev": _MANIFEST, _HEAD: changed_manifest},
    )
    await _write(github, EnumRepoWriteOperation.PR_EDIT, title="new title")
    _assert_carries(github.published(), "Lab parity: the new limit.")


async def test_lab_parity_truncated_file_list_discloses_every_uncovered_surface() -> (
    None
):
    github = _Github(changed=[f"docs/{i}.md" for i in range(300)])
    await _write(github, EnumRepoWriteOperation.PR_CREATE, body="Summary.")
    _assert_carries(github.published(), _WEB, _RUNTIME, _STORAGE)


@pytest.mark.parametrize(
    "manifest",
    [
        "surfaces_schema_version: 1\nsurfaces: []\n",
        "surfaces_schema_version: 2\nsurfaces: []\n",
        "surfaces: [",
    ],
)
async def test_lab_parity_unreadable_manifest_publishes_nothing(manifest: str) -> None:
    github = _Github(changed=_CHANGE, manifests={"dev": manifest})
    result = await _write(github, EnumRepoWriteOperation.PR_CREATE, body="Summary.")
    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason.value == "lab_parity_unreadable"
    assert github.writes() == []


@pytest.mark.parametrize("manifest", [None, "substitutions: []\n"])
async def test_lab_parity_branch_without_surfaces_requires_nothing(
    manifest: str | None,
) -> None:
    github = _Github(
        changed=_CHANGE, manifests={} if manifest is None else {"dev": manifest}
    )
    result = await _write(github, EnumRepoWriteOperation.PR_CREATE, body="Summary.")
    assert isinstance(result, ModelRepoWriteCompleted), result
    assert github.published() == "Summary."


async def test_lab_parity_repository_without_a_manifest_costs_one_read() -> None:
    github = _Github(changed=_CHANGE, existing_body="Old.", manifests={})
    await _write(github, EnumRepoWriteOperation.PR_EDIT, title="new title")
    paths = [r.path.partition("?")[0] for r in github.sent]
    assert not any(p.endswith("/files") for p in paths)
    assert sum(p.endswith(_MANIFEST_PATH) for p in paths) == 1
    assert github.published() == "Old."


async def test_lab_parity_pr_edit_replayed_without_the_statements_keeps_them() -> None:
    supplied = _Github(changed=_CHANGE)
    await _write(supplied, EnumRepoWriteOperation.PR_CREATE, body="Summary.")
    github = _Github(changed=_CHANGE, existing_body=supplied.published())
    result = await _write(github, EnumRepoWriteOperation.PR_EDIT, body="Summary.")
    assert isinstance(result, ModelRepoWriteCompleted), result
    _assert_carries(github.published(), _RUNTIME, _STORAGE)
    assert result.replayed is True
    assert github.writes() == []


@pytest.mark.parametrize("opened", ["```text\nlog", "<!-- template note"])
async def test_lab_parity_statement_stays_visible_after_an_unclosed_block(
    opened: str,
) -> None:
    github = _Github(changed=_CHANGE)
    given = f"Summary.\n\n{opened}"
    await _write(github, EnumRepoWriteOperation.PR_CREATE, body=given)
    body = github.published()
    assert body.endswith(given)
    assert body.index(_RUNTIME) < body.index(opened)
    assert body.index(_STORAGE) < body.index(opened)
