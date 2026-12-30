# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open step judges carried evidence by the change's diff, not the repository name."""

from __future__ import annotations

import base64
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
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

CONTRACT = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_github_repo_write_effect/contract.yaml"
)
TICKET = "OMN-26400"
OTHER = "OMN-26401"
SHA = "b" * 40
MERGE_BASE = "c" * 40
EXEMPT_REPO = "OmniNode-ai/omnimarket"
SENTENCE = (
    "carried unchanged from the merge base's contract; this pull request "
    "binds no evidence of its own"
)
UNREAD = "diff was not read"


def _contract(ticket: str, *extra: str) -> dict[str, object]:
    return {
        "schema_version": "1.0.0",
        "ticket_id": ticket,
        "delivers": ["AC1"],
        "requirements": [{"acceptance": [{"id": "AC1", "statement": "AC1: holds"}]}],
        "dod_evidence": [
            {
                "id": item,
                "source": "manual",
                "binds_ac": ["AC1"],
                "checks": [
                    {
                        "check_type": "test_passes",
                        "check_value": f"uv run --frozen pytest tests/{item}.py -q",
                        "cwd": ".",
                    }
                ],
            }
            for item in ("dod-ac1", *extra)
        ],
    }


def _ok(body: dict[str, object], status: int = 200) -> ModelGithubHttpResponse:
    return ModelGithubHttpResponse(status=status, headers={}, body=body)


def _file(text: str) -> ModelGithubHttpResponse:
    content = base64.b64encode(text.encode()).decode()
    return _ok({"type": "file", "encoding": "base64", "content": content})


class _Github:
    """Answers by path; records the compare reads and the pull request POST."""

    def __init__(
        self,
        files: list[object] | None,
        *,
        repo: str = EXEMPT_REPO,
        blobs: dict[tuple[str, str], str] | None = None,
        head: dict[str, dict[str, object]] | None = None,
        base: dict[str, dict[str, object] | int] | None = None,
        compare_status: int = 200,
        open_prs: list[object] | None = None,
    ) -> None:
        self.repo, self.files, self.compare_status = repo, files, compare_status
        self.blobs = blobs or {}
        self.head = head or {TICKET: _contract(TICKET)}
        self.base = base if base is not None else {TICKET: _contract(TICKET)}
        self.open_prs = open_prs or []
        self.created, self.compared = 0, 0

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        path, _, query = request.path.partition("?")
        ref = query.removeprefix("ref=")
        root = f"/repos/{self.repo}"
        if request.method == "POST":
            self.created += 1
            return _ok({"number": 42}, 201)
        if path == f"{root}/pulls":
            return _ok({"value": self.open_prs})
        if "/git/ref" in path:
            return _ok({"object": {"sha": SHA}})
        if "/compare/" in path:
            self.compared += 1
            if self.compare_status != 200:
                return _ok({"message": "Server Error"}, self.compare_status)
            body: dict[str, object] = {"merge_base_commit": {"sha": MERGE_BASE}}
            if self.files is not None:
                body["files"] = [
                    {"filename": f} if isinstance(f, str) else f for f in self.files
                ]
            return _ok(body)
        name = path.removeprefix(f"{root}/contents/")
        if name.startswith(".github/workflows/call-repo-evidence-gate"):
            return _file("jobs: {}\n")
        if name.startswith("contracts/"):
            ticket = name.removeprefix("contracts/").removesuffix(".yaml")
            found = (self.head if ref == SHA else self.base).get(ticket)
            if isinstance(found, int):
                return _ok({"message": "Server Error"}, found)
            if found is None:
                return _ok({"message": "Not Found"}, 404)
            return _file(yaml.safe_dump(found))
        if (name, ref) in self.blobs:
            return _file(self.blobs[(name, ref)])
        return _ok({"message": "Not Found"}, 404)


async def _create(
    github: _Github, title: str = f"fix({TICKET}): x"
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    result = await HandlerGithubRepoWriteEffect(
        transport=github,
        config=ModelRepoWriteConfig.from_contract(CONTRACT).model_copy(
            update={"github_mode": EnumRepoWriteMode.ENFORCE}
        ),
    ).handle(
        ModelRepoWriteRequest(
            correlation_id=uuid4(),
            operation=EnumRepoWriteOperation.PR_CREATE,
            repo=github.repo,
            title=title,
            head="lane",
            base="dev",
            body="",
            idempotency_key="open-request",
            requested_by_lane="lane",
        )
    )
    return result


def _refused(event: object, github: _Github) -> str:
    assert isinstance(event, ModelRepoWriteFailed), event
    assert event.reason is EnumRepoWriteRefusal.CONTRACT_REQUIRED
    assert SENTENCE in event.detail
    assert github.created == 0
    return event.detail


def _opened(event: object, github: _Github) -> tuple[str, ...]:
    assert isinstance(event, ModelRepoWriteCompleted), event
    assert github.created == 1
    return event.notes


def _pins(head: str, base: str) -> dict[tuple[str, str], str]:
    return {("pyproject.toml", SHA): head, ("pyproject.toml", MERGE_BASE): base}


BASE_TOML = '[project]\nname = "x"\nversion = "1.0.0"\n'
BUMP = BASE_TOML.replace("1.0.0", "1.0.1")
ENTRY_POINT = BUMP + '[project.entry-points."onex.nodes"]\nn = "x.n"\n'


@pytest.mark.parametrize(
    "files",
    [
        ["src/omnimarket/a.py"],
        ["pyproject.toml", "src/omnimarket/a.py"],
        ["CHANGELOG.md"],
        ["docker/Dockerfile"],
        [{"filename": "uv.lock", "previous_filename": "src/omnimarket/a.py"}],
        ["nodes/x/pyproject.toml"],
    ],
    ids=[
        "source",
        "pin-and-source",
        "changelog-only",
        "dockerfile",
        "rename",
        "nested",
    ],
)
async def test_create_refuses_carried_evidence_for_source_change(
    files: list[object],
) -> None:
    github = _Github(files, blobs=_pins(BUMP, BASE_TOML))

    detail = _refused(await _create(github), github)

    assert detail.startswith(f"contracts/{TICKET}.yaml: every evidence item")
    assert UNREAD not in detail


async def test_create_refuses_carried_evidence_for_source_change_in_pyproject() -> None:
    github = _Github(["pyproject.toml"], blobs=_pins(ENTRY_POINT, BASE_TOML))

    _refused(await _create(github), github)


async def test_create_refuses_carried_evidence_for_source_change_in_workflow() -> None:
    path = ".github/workflows/ci.yml"
    blobs = {
        (path, SHA): f"uses: a/b@{'1' * 40}\nrun: true\n",
        (path, MERGE_BASE): f"uses: a/b@{'2' * 40}\nrun: false\n",
    }
    github = _Github([path], blobs=blobs)

    _refused(await _create(github), github)


async def test_create_refuses_carried_evidence_for_source_change_on_second_ticket() -> (
    None
):
    head = {TICKET: _contract(TICKET, "dod-new"), OTHER: _contract(OTHER)}
    base = {TICKET: _contract(TICKET), OTHER: _contract(OTHER)}
    github = _Github(["src/a.py"], head=head, base=dict(base))

    detail = _refused(
        await _create(github, f"fix({TICKET}, {OTHER}): x"),
        github,
    )

    assert f"contracts/{OTHER}.yaml" in detail


@pytest.mark.parametrize(
    "files",
    [
        ["pyproject.toml", "uv.lock"],
        ["uv.lock"],
        ["CHANGELOG.md", "pyproject.toml", "uv.lock"],
        ["pyproject.toml", "uv.lock", "docker/runners/runner-image.lock.json"],
        [],
    ],
    ids=["pin", "lock", "release", "release-with-runner-lock", "empty"],
)
async def test_pin_only_and_release_changes_still_open(files: list[object]) -> None:
    github = _Github(files, blobs=_pins(BUMP, BASE_TOML))

    assert not any(UNREAD in n for n in _opened(await _create(github), github))


@pytest.mark.parametrize(
    ("path", "head", "base"),
    [
        (
            ".github/workflows/ci.yml",
            f"uses: a/b@{'1' * 40}\n",
            f"uses: a/b@{'2' * 40}\n",
        ),
        (".github/sibling-pins.yaml", "core: v0.4.2\n", "core: v0.4.1\n"),
        (
            ".claude-plugin/plugin.json",
            '{"version": "1.0.1"}',
            '{"version": "1.0.0"}',
        ),
    ],
    ids=["workflow-sha", "sibling-pin", "plugin-version"],
)
async def test_pin_value_swaps_still_open(path: str, head: str, base: str) -> None:
    github = _Github([path], blobs={(path, SHA): head, (path, MERGE_BASE): base})

    _opened(await _create(github), github)


@pytest.mark.parametrize(
    ("files", "status"),
    [
        (["src/a.py"], 500),
        (None, 200),
        ([f"src/{n}.py" for n in range(300)], 200),
        (["pyproject.toml"], 200),
    ],
    ids=["compare-error", "no-file-list", "cut-list", "manifest-absent"],
)
async def test_an_unread_diff_keeps_the_exempt_repository_open_with_a_note(
    files: list[object] | None, status: int
) -> None:
    github = _Github(files, compare_status=status)
    notes = _opened(await _create(github), github)

    assert any(UNREAD in note for note in notes)


async def test_an_unread_diff_keeps_the_gated_repository_refused() -> None:
    github = _Github(["uv.lock"], repo="OmniNode-ai/omnibase_spi", compare_status=500)
    github.base = {TICKET: _contract(TICKET)}

    assert UNREAD in _refused(await _create(github), github)


async def test_an_unread_base_contract_keeps_the_exempt_repository_open() -> None:
    github = _Github(["src/a.py"], base={TICKET: 500})

    notes = _opened(await _create(github), github)

    assert any("base contract was not read" in note for note in notes)


@pytest.mark.parametrize(
    "base",
    [{}, {TICKET: _contract(TICKET)}],
    ids=["no-base-contract", "new-item"],
)
async def test_own_evidence_opens_without_reading_the_diff(
    base: dict[str, dict[str, object] | int],
) -> None:
    head = {TICKET: _contract(TICKET, "dod-new")}
    github = _Github(["src/a.py"], head=head, base=base)

    _opened(await _create(github), github)
    assert github.compared == 0


async def test_a_second_create_replays_the_open_pull_request() -> None:
    github = _Github(["src/a.py"], open_prs=[{"number": 7}])

    event = await _create(github)

    assert isinstance(event, ModelRepoWriteCompleted)
    assert event.replayed
    assert github.created == 0
