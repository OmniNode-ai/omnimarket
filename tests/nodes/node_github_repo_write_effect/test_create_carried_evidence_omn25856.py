# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The open step judges carried evidence by the change's diff, not the repository name."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_github_repo_write_effect.handlers import (
    handler_github_repo_write,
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


def _contract(
    ticket: str, *extra: str, check_file: str | None = None
) -> dict[str, object]:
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
                        "check_value": f"uv run --frozen pytest tests/{check_file or item}.py -q",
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
        tip: dict[str, dict[str, object]] | None = None,
        merge_base: str | None = MERGE_BASE,
        writer: bool = True,
        compare_status: int = 200,
        open_prs: list[object] | None = None,
    ) -> None:
        self.repo, self.files, self.compare_status = repo, files, compare_status
        self.blobs = blobs or {}
        self.indirect: dict[tuple[str, str], str] = {}
        self.head = head or {TICKET: _contract(TICKET)}
        self.base = base if base is not None else {TICKET: _contract(TICKET)}
        self.tip = self.base if tip is None else tip
        self.merge_base = merge_base
        self.writer = writer
        self.contract_refs: list[str] = []
        self.content_reads: list[tuple[str, str]] = []
        self.modes: dict[tuple[str, str], str] = {}
        self.base_tip = MERGE_BASE
        self.parents: list[dict[str, str]] = []
        self.latest = SHA
        self.tree = "d" * 40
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
            return _ok({"object": {"sha": self.latest if self.compared else SHA}})
        if "/compare/" in path:
            assert path == f"{root}/compare/dev...{SHA}"
            self.compared += 1
            if self.compare_status != 200:
                return _ok({"message": "Server Error"}, self.compare_status)
            body: dict[str, object] = {
                "base_commit": {"sha": self.base_tip},
                "merge_base_commit": {
                    "sha": self.merge_base,
                    "commit": {"tree": {"sha": "d" * 40}},
                },
            }
            if self.files is not None:
                body["files"] = [
                    {"filename": f, "status": "modified"} if isinstance(f, str) else f
                    for f in self.files
                ]
            return _ok(body)
        if path == f"{root}/git/commits/{SHA}":
            return _ok({"tree": {"sha": self.tree}, "parents": self.parents})
        if path.startswith(f"{root}/git/trees/"):
            tree_ref = path.rsplit("/", 1)[-1]
            return _ok(
                {
                    "tree": [
                        {
                            "path": name,
                            "mode": self.modes.get((name, revision), "100644"),
                        }
                        for name, revision in self.blobs
                        if revision == tree_ref
                    ]
                }
            )
        if path.startswith(f"{root}/git/blobs/"):
            key = next(
                k
                for k, oid in self.indirect.items()
                if path == f"{root}/git/blobs/{oid}"
            )
            return _file(self.blobs[key])
        name = path.removeprefix(f"{root}/contents/")
        if name.startswith(".github/workflows/call-repo-evidence-gate"):
            return _file("jobs: {}\n")
        if name.startswith("contracts/OMN-"):
            ticket = name.removeprefix("contracts/").removesuffix(".yaml")
            self.contract_refs.append(ref)
            contracts = {SHA: self.head, MERGE_BASE: self.base, "dev": self.tip}
            found = contracts[ref].get(ticket)
            if isinstance(found, int):
                return _ok({"message": "Server Error"}, found)
            if found is None:
                return _ok({"message": "Not Found"}, 404)
            return _file(yaml.safe_dump(found))
        self.content_reads.append((name, ref))
        if (name, ref) in self.indirect:
            return _ok(
                {
                    "type": "file",
                    "sha": self.indirect[name, ref],
                    "encoding": "none",
                    "content": "",
                }
            )
        if (name, ref) in self.blobs:
            return _file(self.blobs[(name, ref)])
        return _ok({"message": "Not Found"}, 404)


async def _create(
    github: _Github, title: str = f"fix({TICKET}): x"
) -> ModelRepoWriteCompleted | ModelRepoWriteFailed:
    handler = HandlerGithubRepoWriteEffect(
        transport=github,
        config=ModelRepoWriteConfig.from_contract(CONTRACT).model_copy(
            update={"github_mode": EnumRepoWriteMode.ENFORCE}
        ),
    )
    if github.writer:
        handler.identity = "onexbot-occ-writer"
    result = await handler.handle(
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
        ["nodes/x/pyproject.toml", "pyproject.toml"],
        [{"filename": "nodes/x/pyproject.toml", "status": "added"}],
        [],
        ["pyproject.toml", "docker/runners/extra.json"],
        ["pyproject.toml", "docker/docker-compose.runners-other.yml"],
        ["CHANGELOG.md", "pyproject.toml", "docker/runners/runner-image.lock.json"],
    ],
    ids=[
        "source",
        "pin-and-source",
        "changelog-only",
        "dockerfile",
        "rename",
        "two-manifests",
        "added-manifest",
        "not-a-release",
        "unrelated-runner-file",
        "unrelated-compose",
        "release-with-unrelated-artifact",
    ],
)
async def test_create_refuses_carried_evidence_for_source_change(
    files: list[object],
) -> None:
    github = _Github(files, blobs=_pins(BUMP, BASE_TOML))

    detail = _refused(await _create(github), github)

    assert detail == (
        f"contracts/{TICKET}.yaml: every evidence item and acceptance criterion "
        f"in contracts/{TICKET}.yaml is {SENTENCE}"
    )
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
    assert github.compared == 1
    assert github.contract_refs == [SHA, MERGE_BASE, SHA, MERGE_BASE]


async def test_create_refuses_carried_evidence_for_source_change_after_dev_edit() -> (
    None
):
    tip = _contract(TICKET, check_file="other")
    github = _Github(["src/a.py"], tip={TICKET: tip})

    result = await _create(github)

    _refused(result, github)
    assert github.contract_refs == [SHA, MERGE_BASE]
    assert github.compared == 1
    assert github.content_reads == []


async def test_matching_dev_tip_does_not_erase_evidence_added_on_branch() -> None:
    head = {TICKET: _contract(TICKET, "dod-added")}
    github = _Github(["src/a.py"], head=head, tip=head)

    _opened(await _create(github), github)
    assert github.contract_refs == [SHA, MERGE_BASE]
    assert github.content_reads == []


CHANGELOG = "## v1.0.0 (2026-01-01)\n"
RELEASE = "## v1.0.1 (2026-01-02)\n\nNotes\n" + CHANGELOG


@pytest.mark.parametrize(
    "files",
    [
        ["pyproject.toml", "uv.lock"],
        ["uv.lock"],
        ["CHANGELOG.md", "pyproject.toml", "uv.lock"],
        ["CHANGELOG.md"],
        ["pkg/pyproject.toml", "pkg/uv.lock"],
    ],
    ids=["pin", "lock", "release", "changelog-release", "nested-pin"],
)
async def test_pin_only_and_release_changes_still_open(files: list[object]) -> None:
    blobs = {
        **_pins(BUMP, BASE_TOML),
        ("CHANGELOG.md", SHA): RELEASE,
        ("CHANGELOG.md", MERGE_BASE): CHANGELOG,
        ("pkg/pyproject.toml", SHA): BUMP,
        ("pkg/pyproject.toml", MERGE_BASE): BASE_TOML,
    }
    github = _Github(files, blobs=blobs)

    notes = _opened(await _create(github), github)

    assert not any(UNREAD in n for n in notes)


@pytest.mark.parametrize(
    "changelog",
    [
        CHANGELOG.replace("1.0.0", "1.0.1"),
        "notes\n" + CHANGELOG,
        "## v1.0.2 (2026-02-02)\n" + CHANGELOG,
        RELEASE + "## v1.0.2 (2026-02-02)\n",
        "notes\n" + RELEASE,
    ],
    ids=["rewrite", "missing-heading", "wrong-version", "two-headings", "preamble"],
)
async def test_release_requires_the_verifiers_changelog(
    changelog: str,
) -> None:
    blobs = {
        **_pins(BUMP, BASE_TOML),
        ("CHANGELOG.md", SHA): changelog,
        ("CHANGELOG.md", MERGE_BASE): CHANGELOG,
    }
    github = _Github(["CHANGELOG.md", "pyproject.toml"], blobs=blobs)
    _refused(await _create(github), github)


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

    detail = _refused(await _create(github), github)
    assert UNREAD in detail


async def test_an_unread_base_contract_keeps_the_exempt_repository_open() -> None:
    github = _Github(["src/a.py"], base={TICKET: 500})

    notes = _opened(await _create(github), github)

    assert any("base contract was not read" in note for note in notes)


@pytest.mark.parametrize(
    "base",
    [{}, {TICKET: _contract(TICKET)}],
    ids=["no-base-contract", "new-item"],
)
async def test_own_evidence_needs_the_merge_base_but_no_changed_blobs(
    base: dict[str, dict[str, object] | int],
) -> None:
    head = {TICKET: _contract(TICKET, "dod-new")}
    github = _Github(["src/a.py"], head=head, base=base)

    _opened(await _create(github), github)
    assert github.compared == 1
    assert github.contract_refs == [SHA, MERGE_BASE]
    assert github.content_reads == []


async def test_head_move_after_comparison_prevents_creation() -> None:
    github = _Github(["uv.lock"])
    github.latest = "a" * 40

    result = await _create(github)

    assert isinstance(result, ModelRepoWriteFailed)
    assert result.reason is EnumRepoWriteRefusal.HEAD_MOVED
    assert github.compared == 1
    assert github.created == 0


async def test_a_second_create_replays_the_open_pull_request() -> None:
    github = _Github(["src/a.py"], open_prs=[{"number": 7}])

    event = await _create(github)

    assert isinstance(event, ModelRepoWriteCompleted)
    assert event.replayed
    assert github.compared == 0
    assert github.created == 0


WORKFLOW = ".github/workflows/ci.yml"
PIN_FILE = ".github/sibling-pins.yaml"
HOOKS = ".pre-commit-config.yaml"
RUNNER = "docker/runners/runner-image.lock.json"
OLD_TAG = "dev-20260101000000-aaaaaaaaaaaa"
NEW_TAG = "dev-20260102000000-bbbbbbbbbbbb"


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (WORKFLOW, "run: tool 1.0.0\n", "run: tool 1.0.1\n"),
        (WORKFLOW, f"run: echo {SHA}\n", f"run: echo {MERGE_BASE}\n"),
        (WORKFLOW, f"ref: {SHA}\n", f"ref: {MERGE_BASE}\r\n"),
        (WORKFLOW, f"ref: {SHA}\n", f"ref:  {MERGE_BASE}\n"),
        (WORKFLOW, f"uses: a/b@{SHA}\n", f"uses: c/d@{MERGE_BASE}\n"),
        (WORKFLOW, f"uses: a/b@{SHA} # v1.0.0\n", f"uses: a/b@{MERGE_BASE} # v1.0.1\n"),
        (WORKFLOW, "uses: a/b@v1.0.0\n", "uses: a/b@v2.0.0\n"),
        (PIN_FILE, f"x: {SHA}\n", "x: 1.0.0\n"),
        (PIN_FILE, "x: 1.0.0\n", "x: 1.0.1\ny: 2.0.0\n"),
        (PIN_FILE, "x: 1.0.0\n", "x: 1.0.0\n"),
        (PIN_FILE, f"x: {OLD_TAG}\n", f"x: {NEW_TAG}\n"),
        (".github/other.yml", "x: 1.0.0\n", "x: 1.0.1\n"),
        (".github/workflows/ci.txt", f"ref: {SHA}\n", f"ref: {MERGE_BASE}\n"),
    ],
)
async def test_create_refuses_carried_evidence_for_source_change_outside_pin_values(
    path: str,
    old: str,
    new: str,
) -> None:
    github = _Github([path], blobs={(path, MERGE_BASE): old, (path, SHA): new})
    _refused(await _create(github), github)


async def test_pin_train_uses_all_files_and_the_changed_lock_digest() -> None:
    old, new = "version = 1\n", "version = 2\n"
    digest = "contracts/work.yaml"
    blobs = {
        **_pins(BUMP, BASE_TOML),
        ("uv.lock", MERGE_BASE): old,
        ("uv.lock", SHA): new,
        (digest, MERGE_BASE): f"lock: {hashlib.sha256(old.encode()).hexdigest()}\n",
        (digest, SHA): f"lock: {hashlib.sha256(new.encode()).hexdigest()}\n",
        (WORKFLOW, MERGE_BASE): f"  - ref: {SHA}\n",
        (WORKFLOW, SHA): f"  - ref: {MERGE_BASE}\n",
        (PIN_FILE, MERGE_BASE): "core: v1.2 # keep\n",
        (PIN_FILE, SHA): "core: v1.3 # keep\n",
    }
    files: list[object] = ["pyproject.toml", "uv.lock", digest, WORKFLOW, PIN_FILE]
    github = _Github(files, blobs=blobs)
    _opened(await _create(github), github)
    for path, change in (
        ("pyproject.toml", ENTRY_POINT),
        (digest, f"lock: {'f' * 64}\n"),
        (WORKFLOW, f"  - run: {MERGE_BASE}\n"),
        (PIN_FILE, "core: v1.3 # changed\n"),
    ):
        wrong = _Github(files, blobs={**blobs, (path, SHA): change})
        _refused(await _create(wrong), wrong)


@pytest.mark.parametrize(
    ("owner", "with_manifest", "allowed"),
    [
        ("OmniNode-ai", True, True),
        ("another", True, False),
        ("OmniNode-ai", False, False),
    ],
)
async def test_hook_rev_must_move_with_a_manifest_and_belong_to_its_repository(
    owner: str,
    with_manifest: bool,
    allowed: bool,
) -> None:
    prefix = f"- repo: https://github.com/{owner}/core\n  rev: "
    blobs = {
        **_pins(BUMP, BASE_TOML),
        (HOOKS, MERGE_BASE): prefix + OLD_TAG + "\n",
        (HOOKS, SHA): prefix + NEW_TAG + "\n",
    }
    files: list[object] = [HOOKS]
    if with_manifest:
        files.append("pyproject.toml")
    github = _Github(files, blobs=blobs)
    result = await _create(github)
    if allowed:
        _opened(result, github)
    else:
        _refused(result, github)


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        (PIN_FILE, "core: v1.0.0\n", "core: v1.0.1\n"),
        (WORKFLOW, f"ref: {SHA}\n", f"ref: {MERGE_BASE}\n"),
        ("pyproject.toml", BASE_TOML, BUMP + 'dependencies = ["example"]\n'),
        ("CHANGELOG.md", CHANGELOG, RELEASE),
        (".claude-plugin/plugin.json", '{"version":"1.0.0"}', '{"version":"1.0.1"}'),
    ],
)
async def test_writer_app_exemptions_require_the_writer_identity(
    path: str,
    old: str,
    new: str,
) -> None:
    blobs = {**_pins(BUMP, BASE_TOML), (path, MERGE_BASE): old, (path, SHA): new}
    github = _Github([path], blobs=blobs, writer=False)
    _refused(await _create(github), github)


@pytest.mark.parametrize("other_package", [True, False])
async def test_version_only_checks_the_locks_own_package(other_package: bool) -> None:
    old = '[[package]]\nname = "x"\nversion = "1.0.0"\n[[package]]\nname = "y"\nversion = "1.0.0"\n'
    blobs = {
        **_pins(BUMP, BASE_TOML),
        ("uv.lock", MERGE_BASE): old,
        ("uv.lock", SHA): old.replace("1.0.0", "1.0.1", 2 if other_package else 1),
    }
    github = _Github(["pyproject.toml", "uv.lock"], blobs=blobs, writer=False)
    result = await _create(github)
    if other_package:
        _refused(result, github)
    else:
        _opened(result, github)


async def test_runner_lock_changes_only_digests_alongside_version() -> None:
    old = '{"identity_digest": "aa", "shared_env_digest": "bb", "image_version": 1}'
    new = old.replace('"aa"', '"ca"').replace('"bb"', '"cb"')
    files: list[object] = ["pyproject.toml", RUNNER]
    blobs = {**_pins(BUMP, BASE_TOML), (RUNNER, MERGE_BASE): old, (RUNNER, SHA): new}
    github = _Github(files, blobs=blobs)
    _opened(await _create(github), github)
    changed_mode = _Github(files, blobs=blobs)
    changed_mode.modes[RUNNER, SHA] = "100755"
    _refused(await _create(changed_mode), changed_mode)

    for key, change in (
        ((RUNNER, SHA), new.replace(": 1", ": 2")),
        ((RUNNER, SHA), new.replace('"ca"', '"def"')),
        (("pyproject.toml", SHA), BASE_TOML),
        (("pyproject.toml", SHA), ENTRY_POINT),
    ):
        wrong = _Github(files, blobs={**blobs, key: change})
        _refused(await _create(wrong), wrong)


@pytest.mark.parametrize("merge_base", [None, "dev", "a" * 39])
async def test_unresolved_merge_base_is_reported(merge_base: str | None) -> None:
    github = _Github(["src/a.py"], merge_base=merge_base)
    notes = _opened(await _create(github), github)
    assert any(UNREAD in note for note in notes)


@pytest.mark.parametrize(
    "change",
    [
        "valid",
        "version",
        "changelog",
        "mode",
        "tree",
        "diverged",
        "direct-child",
        "different-repo",
        "personal",
    ],
)
async def test_empty_release_requires_the_full_release_proof(change: str) -> None:
    release_ticket = "OMN-18595"
    title = f"chore: release omnimarket 1.0.1 ({release_ticket})"
    contracts = {release_ticket: _contract(release_ticket)}
    github = _Github(
        [],
        head=contracts,
        base=dict(contracts),
        blobs=_pins(BUMP, BASE_TOML),
        writer=change != "personal",
    )
    if change == "version":
        github.blobs["pyproject.toml", SHA] = BASE_TOML
    elif change == "changelog":
        github.blobs["CHANGELOG.md", SHA] = CHANGELOG
    elif change == "mode":
        github.modes["pyproject.toml", SHA] = "120000"
    elif change == "tree":
        github.tree = "f" * 40
    elif change in {"diverged", "direct-child"}:
        github.base_tip = "e" * 40
        if change == "direct-child":
            github.parents = [{"sha": MERGE_BASE}]
    elif change == "different-repo":
        title = title.replace("omnimarket", "another")
    result = await _create(github, title)
    if change in {"valid", "direct-child"}:
        _opened(result, github)
    else:
        _refused(result, github)


async def test_version_rule_requires_modifications_and_one_own_package() -> None:
    old = '[[package]]\nname = "x"\nversion = "1.0.0"\n'
    blobs = {
        **_pins(BUMP, BASE_TOML),
        ("uv.lock", MERGE_BASE): old,
        ("uv.lock", SHA): old.replace("1.0.0", "1.0.1"),
    }
    added = _Github(
        [{"filename": "uv.lock", "status": "added"}], blobs=blobs, writer=False
    )
    _refused(await _create(added), added)
    duplicate = _Github(
        ["uv.lock"], blobs={**blobs, ("uv.lock", SHA): old * 2}, writer=False
    )
    _refused(await _create(duplicate), duplicate)


async def test_personal_version_bump_allows_only_version_fields() -> None:
    github = _Github(["pyproject.toml"], blobs=_pins(BUMP, BASE_TOML), writer=False)
    _opened(await _create(github), github)
    wrong = _Github(["pyproject.toml"], blobs=_pins("invalid", BASE_TOML), writer=False)
    _refused(await _create(wrong), wrong)


async def test_unrelated_yaml_needs_no_blob_read() -> None:
    github = _Github(["settings.yaml", "pyproject.toml"], blobs=_pins(BUMP, BASE_TOML))

    _refused(await _create(github), github)
    assert github.content_reads == []


async def test_runner_compose_updates_one_image_to_the_new_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compose = "docker/docker-compose.runners-example-ephemeral.yml"
    monkeypatch.setattr(
        handler_github_repo_write,
        "_COMPOSE_PATH_SHA256",
        hashlib.sha256(compose.encode()).hexdigest(),
    )
    image = "  image: omninode-runner-example:v1-"
    old = '{"identity_digest": "aa", "shared_env_digest": "bb", "image_version": 1}'
    blobs = {
        **_pins(BUMP, BASE_TOML),
        (RUNNER, MERGE_BASE): old,
        (RUNNER, SHA): old.replace('"aa"', '"ca"'),
        (compose, MERGE_BASE): f"{image}aa\n{image}bb\n",
        (compose, SHA): f"{image}ca\n{image}bb\n",
    }
    files: list[object] = ["pyproject.toml", RUNNER, compose]
    github = _Github(files, blobs=blobs, writer=False)
    _opened(await _create(github), github)

    for invalid in (
        f"{image}bb\n{image}bb\n",
        f"{image}ca\n{image}ca\n",
        f"{image}ca\n{image}bb\nextra\n",
    ):
        wrong = _Github(files, blobs={**blobs, (compose, SHA): invalid}, writer=False)
        _refused(await _create(wrong), wrong)


async def test_large_lock_uses_the_blob_named_by_each_revision() -> None:
    old = '[[package]]\nname = "other"\nversion = "1.0.0"\n'
    blobs = {
        **_pins(BUMP, BASE_TOML),
        ("uv.lock", MERGE_BASE): old,
        ("uv.lock", SHA): old.replace("1.0.0", "1.0.1"),
    }
    github = _Github(["pyproject.toml", "uv.lock"], blobs=blobs, writer=False)
    github.indirect = {("uv.lock", SHA): "1" * 40, ("uv.lock", MERGE_BASE): "2" * 40}

    _refused(await _create(github), github)
