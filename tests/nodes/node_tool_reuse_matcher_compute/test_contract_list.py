# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reuse check reads every node contract of a named commit, and the search leaves a receipt (OMN-28527)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.models.function_generation.model_contract import ModelPartSpec
from omnimarket.models.function_generation.model_look_first import EnumSearchState
from omnimarket.models.model_contract_list import (
    EnumListStatus,
    ModelContractList,
    ModelContractListRequest,
)
from omnimarket.models.model_reuse_search import ModelReuseSearchRequest
from omnimarket.nodes.node_code_graph_effect.adapters.repo_sources import GitRepoSource
from omnimarket.nodes.node_code_graph_effect.handlers import code_graph_contract_list
from omnimarket.nodes.node_code_graph_effect.handlers.code_graph_contract_list import (
    HandlerContractList,
)
from omnimarket.nodes.node_tool_reuse_matcher_compute.handlers.handler_reuse_search import (
    HandlerReuseSearch,
)

pytestmark = pytest.mark.unit

_ROOT = "src/pkg/nodes"
_GOOD = {
    f"{_ROOT}/node_slug_compute/contract.yaml": (
        "name: node_slug_compute\ndescription: Make the slug of an email address.\n"
    ),
    f"{_ROOT}/node_tax_compute/contract.yaml": (
        "name: node_tax_compute\ndescription: Add value added tax to a price.\n"
    ),
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(),
    ).stdout.strip()


def _commit(tmp_path: Path, files: dict[str, str]) -> str:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    _git(repo, "add", "-A")
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "commit",
        "-qm",
        "x",
    )
    return _git(repo, "rev-parse", "HEAD")


def _read(
    tmp_path: Path, commit: str, max_file_bytes: int = 10_000
) -> ModelContractList:
    request = ModelContractListRequest(repository="repo", commit=commit)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            code_graph_contract_list,
            "build_contract_source",
            lambda _: GitRepoSource(tmp_path, max_file_bytes=max_file_bytes),
        )
        return HandlerContractList().handle(request)


def test_list_holds_every_node(tmp_path: Path) -> None:
    other = {"src/pkg/other/contract.yaml": "name: x\n", "README.md": "r\n"}
    commit = _commit(tmp_path, {**_GOOD, **other})
    # A contract written after the commit, and one removed from the working tree, change nothing.
    (tmp_path / "repo" / next(iter(_GOOD))).unlink()
    listed = _read(tmp_path, commit)
    assert listed.status is EnumListStatus.COMPLETE
    assert set(listed.paths) == set(_GOOD)
    assert {e.path for e in listed.entries} == set(_GOOD)
    assert not listed.unreadable


@pytest.mark.parametrize(
    "bad", ["name: [", "- a\n", "description: no name\n"], ids=["yaml", "list", "name"]
)
def test_list_holds_every_node_or_says_partial(tmp_path: Path, bad: str) -> None:
    path = f"{_ROOT}/node_bad_compute/contract.yaml"
    listed = _read(tmp_path, _commit(tmp_path, {**_GOOD, path: bad}))
    assert listed.status is EnumListStatus.PARTIAL
    assert listed.unreadable == (path,)
    assert set(listed.paths) == {*_GOOD, path}


def test_list_holds_every_node_even_one_too_large_to_read(tmp_path: Path) -> None:
    listed = _read(tmp_path, _commit(tmp_path, _GOOD), max_file_bytes=1)
    assert listed.status is EnumListStatus.PARTIAL
    assert set(listed.unreadable) == set(_GOOD)


@pytest.mark.parametrize("commit", ["0" * 40, None], ids=["no-commit", "no-contract"])
def test_list_holds_every_node_or_is_unread(tmp_path: Path, commit: str | None) -> None:
    real = _commit(tmp_path, {"README.md": "r\n"})
    listed = _read(tmp_path, commit or real)
    assert listed.status is EnumListStatus.UNREAD
    assert listed.error
    assert not listed.paths


def _part() -> ModelPartSpec:
    check = {
        "id": "c",
        "function": "slug_of",
        "requirements": [1],
        "arguments": [],
        "expected": {"type": "str", "value": "a"},
        "source": "rule",
    }
    level = {
        "requirements": [{"number": 1, "text": "The slug of an email address."}],
        "done": [check],
    }
    function = {
        "name": "slug_of",
        "parameters": [],
        "result": "str",
        "wrong_body": "return ''",
        **level,
    }
    return ModelPartSpec.model_validate(
        {"name": "slugs", "functions": [function], "level": level}
    )


def _search(listed: ModelContractList, k: int | None = 1) -> object:
    return HandlerReuseSearch().handle(
        ModelReuseSearchRequest(part=_part(), contracts=listed, k=k)
    )


def test_list_holds_every_node_and_the_search_keeps_the_best_k(tmp_path: Path) -> None:
    listed = _read(tmp_path, _commit(tmp_path, _GOOD))
    receipt = HandlerReuseSearch().handle(
        ModelReuseSearchRequest(part=_part(), contracts=listed, k=1)
    )
    assert [(c.node, c.rank) for c in receipt.candidates] == [("node_slug_compute", 1)]
    assert receipt.state is EnumSearchState.COMPLETE
    assert receipt.list_digest == listed.digest()
    assert receipt.commit == listed.commit
    assert receipt.part_digest == _part().request_digest()


def test_list_holds_every_node_and_an_unread_k_refuses(tmp_path: Path) -> None:
    listed = _read(tmp_path, _commit(tmp_path, _GOOD))
    with pytest.raises(ValueError, match="unread"):
        _search(listed, k=None)


@pytest.mark.parametrize(
    ("status", "candidates", "state"),
    [
        ("complete", 0, "complete_zero"),
        ("complete", 2, "complete"),
        ("partial", 0, "partial"),
        ("partial", 2, "partial"),
        ("unread", 0, "unread"),
        ("empty", 0, "unread"),
    ],
)
def test_list_holds_every_node_state_of_a_search(
    status: str, candidates: int, state: str
) -> None:
    from omnimarket.models.model_contract_list import ModelContractEntry
    from omnimarket.nodes.node_tool_reuse_matcher_compute.handlers.handler_reuse_search import (
        search_state,
    )

    listed = ModelContractList(
        repository="repo",
        commit="a" * 40,
        status=EnumListStatus("complete" if status == "empty" else status),
        entries=()
        if status == "empty"
        else (ModelContractEntry(path="p", node="node_a"),),
    )
    assert search_state(listed, candidates).value == state
