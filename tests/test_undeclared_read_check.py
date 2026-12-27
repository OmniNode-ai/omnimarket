# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change that adds a read of a setting no overlay declares is refused (OMN-26424, AC7).

The check judges the ADDED lines of a unified diff against the overlay documents: an environment variable read in Python or
shell, a repository variable of a workflow, an image build argument. Each failing control adds an undeclared read and expects
the refusal; each positive control proves the check sees a read at all, so a pass is not an empty scan.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_undeclared_read_check_compute.handlers import (
    HandlerUndeclaredReadCheck,
)
from omnimarket.nodes.node_undeclared_read_check_compute.models import (
    EnumReadKind,
    ModelUndeclaredReadCheckRequest,
)
from omnimarket.nodes.node_undeclared_read_check_compute.runtime_undeclared_read_check import (
    EXIT_OK,
    EXIT_REFUSED,
    EXIT_UNREAD,
    main,
)

pytestmark = pytest.mark.unit

REGISTER = {
    "schema_version": 1,
    "declared_env": ["host:* ONEX_DECLARED_ONE=value"],
    "declared_repo_variables": ["OmniNode-ai/omnimarket DECLARED_FLAG=true"],
    "declared_build_args": [
        "OmniNode-ai/omnibase_infra:docker/Dockerfile.runtime DECLARED_ARG=x"
    ],
    "declared_broker_settings": ["lane:lane-a enable_sasl=true"],
    "platform_env_names": ["HOME", "CI"],
    "platform_env_prefixes": ["GITHUB_"],
}
DOCUMENTS = {
    "declared_settings": REGISTER,
    "node_other_effect": {"journal_env": "ONEX_NAMED_IN_ANOTHER_OVERLAY"},
}


def diff(path: str, *added: str, removed: tuple[str, ...] = ()) -> str:
    body = "".join(f"-{line}\n" for line in removed) + "".join(
        f"+{line}\n" for line in added
    )
    return (
        f"diff --git a/{path} b/{path}\nindex 1111111..2222222 100644\n--- a/{path}\n+++ b/{path}\n"
        f"@@ -10,{len(removed)} +10,{len(added)} @@ def f():\n{body}"
    )


def judge(text: str, documents: dict[str, object] | None = None):
    request = ModelUndeclaredReadCheckRequest(
        diff_text=text, overlay_documents=DOCUMENTS if documents is None else documents
    )
    return HandlerUndeclaredReadCheck().handle(request)


def test_an_added_undeclared_python_env_read_is_refused() -> None:
    result = judge(
        diff("src/omnimarket/x.py", '    value = os.environ["ONEX_UNDECLARED_NEW"]')
    )
    assert result.refused
    assert [(r.name, r.kind, r.line) for r in result.undeclared] == [
        ("ONEX_UNDECLARED_NEW", EnumReadKind.ENV, 10)
    ]


@pytest.mark.parametrize(
    "line",
    [
        '    a = os.environ.get("ONEX_UNDECLARED_NEW", "")',
        '    a = os.getenv("ONEX_UNDECLARED_NEW")',
        '    a = environ.get("ONEX_UNDECLARED_NEW")',
    ],
)
def test_each_python_read_form_is_refused(line: str) -> None:
    assert judge(diff("src/omnimarket/x.py", line)).refused


def test_an_added_undeclared_shell_read_is_refused() -> None:
    assert judge(
        diff("scripts/run.sh", 'echo "${ONEX_UNDECLARED_NEW:-fallback}"')
    ).refused


def test_an_added_undeclared_repository_variable_is_refused() -> None:
    result = judge(
        diff(
            ".github/workflows/ci.yml",
            "        if: ${{ vars.UNDECLARED_FLAG == 'true' }}",
        )
    )
    assert [(r.name, r.kind) for r in result.undeclared] == [
        ("UNDECLARED_FLAG", EnumReadKind.REPO_VARIABLE)
    ]


def test_a_bare_if_expression_read_of_an_undeclared_variable_is_refused() -> None:
    """ci.yml reads its flags as `if: vars.NAME == 'true'` with no `${{ }}`; that form is a read too."""
    result = judge(
        diff(".github/workflows/ci.yml", "        if: vars.UNDECLARED_FLAG == 'true'")
    )
    assert [(r.name, r.kind) for r in result.undeclared] == [
        ("UNDECLARED_FLAG", EnumReadKind.REPO_VARIABLE)
    ]


def test_an_added_undeclared_build_argument_is_refused() -> None:
    result = judge(diff("docker/Dockerfile.runtime", "ARG UNDECLARED_ARG="))
    assert [(r.name, r.kind) for r in result.undeclared] == [
        ("UNDECLARED_ARG", EnumReadKind.BUILD_ARG)
    ]


def test_a_read_the_register_declares_is_seen_and_admitted() -> None:
    """Positive control: the read is found (so an empty scan cannot pass here) and is declared."""
    result = judge(diff("src/omnimarket/x.py", 'a = os.environ["ONEX_DECLARED_ONE"]'))
    assert len(result.reads) == 1
    assert not result.refused


def test_each_declared_kind_is_admitted() -> None:
    for path, line in (
        (".github/workflows/ci.yml", "if: ${{ vars.DECLARED_FLAG }}"),
        ("docker/Dockerfile.runtime", "ARG DECLARED_ARG"),
        ("src/omnimarket/y.py", 'os.getenv("enable_sasl")'),
    ):
        result = judge(diff(path, line))
        assert len(result.reads) == 1, (path, line)
        assert not result.refused, (path, line)


def test_a_name_another_overlay_holds_as_a_value_is_declared() -> None:
    assert not judge(
        diff("src/omnimarket/x.py", 'os.environ["ONEX_NAMED_IN_ANOTHER_OVERLAY"]')
    ).refused


def test_a_platform_name_and_prefix_are_declared_by_the_register() -> None:
    assert not judge(
        diff("src/omnimarket/x.py", 'os.environ["HOME"]', 'os.environ["GITHUB_SHA"]')
    ).refused


def test_a_removed_or_context_line_is_never_a_new_read() -> None:
    text = diff(
        "src/omnimarket/x.py",
        "x = 1",
        removed=('a = os.environ["ONEX_UNDECLARED_NEW"]',),
    )
    assert judge(text).reads == ()


def test_a_test_or_fixture_path_is_out_of_scope() -> None:
    assert (
        judge(diff("tests/unit/test_x.py", 'os.environ["ONEX_UNDECLARED_NEW"]')).reads
        == ()
    )
    assert (
        judge(
            diff("src/omnimarket/fixtures/x.py", 'os.environ["ONEX_UNDECLARED_NEW"]')
        ).reads
        == ()
    )


def test_a_comment_line_is_not_a_read() -> None:
    assert (
        judge(diff("src/omnimarket/x.py", '# os.environ["ONEX_UNDECLARED_NEW"]')).reads
        == ()
    )


def test_the_line_number_follows_the_hunk() -> None:
    text = diff("src/omnimarket/x.py", "x = 1", 'y = os.environ["ONEX_UNDECLARED_NEW"]')
    assert [r.line for r in judge(text).undeclared] == [11]


def test_with_no_register_every_read_is_undeclared() -> None:
    result = judge(
        diff("src/omnimarket/x.py", 'a = os.environ["ONEX_DECLARED_ONE"]'), documents={}
    )
    assert result.refused
    assert not result.register_present


def _roots(tmp_path: Path) -> str:
    for name, document in DOCUMENTS.items():
        directory = tmp_path / name
        directory.mkdir()
        (directory / "overlay.yaml").write_text(yaml.safe_dump(document))
    return str(tmp_path)


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, *flags: str
) -> int:
    path = tmp_path / "change.diff"
    path.write_text(text)
    return main(["--diff-file", str(path), *flags])


def test_the_cli_refuses_an_undeclared_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    roots = tmp_path / "roots"
    roots.mkdir()
    code = _run(
        tmp_path,
        monkeypatch,
        diff("src/omnimarket/x.py", 'os.environ["ONEX_UNDECLARED_NEW"]'),
        "--overlays-root",
        _roots(roots),
    )
    assert code == EXIT_REFUSED
    assert (
        "REFUSED src/omnimarket/x.py:10 reads env ONEX_UNDECLARED_NEW"
        in capsys.readouterr().err
    )


def test_the_cli_admits_a_declared_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    roots = tmp_path / "roots"
    roots.mkdir()
    assert (
        _run(
            tmp_path,
            monkeypatch,
            diff("src/omnimarket/x.py", 'os.environ["ONEX_DECLARED_ONE"]'),
            "--overlays-root",
            _roots(roots),
        )
        == EXIT_OK
    )


def test_the_cli_answers_unread_when_a_read_is_added_and_no_register_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    code = _run(
        tmp_path,
        monkeypatch,
        diff("src/omnimarket/x.py", 'os.environ["ONEX_DECLARED_ONE"]'),
        "--overlays-root",
        str(empty),
    )
    assert code == EXIT_UNREAD


def test_the_cli_needs_no_register_when_the_diff_adds_no_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (
        _run(tmp_path, monkeypatch, diff("src/omnimarket/x.py", "value = 1")) == EXIT_OK
    )


def test_this_nodes_own_source_adds_no_read_it_does_not_declare() -> None:
    """The check runs on its own change: the handler's patterns are not reads."""
    source = (
        Path(__file__).resolve().parent.parent
        / "src/omnimarket/nodes/node_undeclared_read_check_compute"
    )
    for path in source.rglob("*.py"):
        relative = path.relative_to(source.parent.parent.parent.parent).as_posix()
        added = "".join(f"+{line}\n" for line in path.read_text().splitlines())
        text = f"diff --git a/{relative} b/{relative}\n--- a/{relative}\n+++ b/{relative}\n@@ -0,0 +1,1 @@\n{added}"
        assert not judge(text).refused, relative


APR_NODE = "src/omnimarket/nodes/node_agent_performance_review_form_effect"
APR_PATH = f"{APR_NODE}/runtime_agent_performance_review_local.py"
APR_READ = 'raw = os.environ.get("OMNIMARKET_APR_SETTINGS", "")'
APR_CONTRACT = {
    "config": {
        "apr_settings": {
            "env_var": "OMNIMARKET_APR_SETTINGS",
            "default": "",
            "description": "settings path",
        }
    }
}


def judge_with_contracts(text: str, contracts: dict[str, object]):
    return HandlerUndeclaredReadCheck().handle(
        ModelUndeclaredReadCheckRequest(
            diff_text=text, overlay_documents=DOCUMENTS, contract_documents=contracts
        )
    )


def test_the_real_case_is_refused_without_the_contract_declaration() -> None:
    result = judge_with_contracts(diff(APR_PATH, APR_READ), {})
    assert [r.name for r in result.undeclared] == ["OMNIMARKET_APR_SETTINGS"]


def test_the_real_case_is_admitted_when_its_node_contract_declares_name_and_default() -> (
    None
):
    result = judge_with_contracts(diff(APR_PATH, APR_READ), {APR_NODE: APR_CONTRACT})
    assert len(result.reads) == 1
    assert not result.refused


def test_an_env_dependencies_entry_with_a_default_declares_the_read() -> None:
    for entries in (
        [{"name": "OMNIMARKET_APR_SETTINGS", "default": ""}],
        {"OMNIMARKET_APR_SETTINGS": {"default": ""}},
    ):
        contract = {"env_dependencies": entries}
        assert not judge_with_contracts(
            diff(APR_PATH, APR_READ), {APR_NODE: contract}
        ).refused


@pytest.mark.parametrize(
    "contract",
    [
        {"config": {"s": {"env_var": "OMNIMARKET_APR_SETTINGS"}}},
        {"env_dependencies": [{"name": "OMNIMARKET_APR_SETTINGS", "required": True}]},
        {"description": "OMNIMARKET_APR_SETTINGS", "default": ""},
        {"config": {"s": {"env_var": "OMNIMARKET_OTHER", "default": ""}}},
        {"config": "OMNIMARKET_APR_SETTINGS"},
    ],
)
def test_a_declaration_without_a_default_or_elsewhere_is_not_admitted(
    contract: dict[str, object],
) -> None:
    assert judge_with_contracts(diff(APR_PATH, APR_READ), {APR_NODE: contract}).refused


def test_another_nodes_contract_does_not_declare_the_read() -> None:
    other = "src/omnimarket/nodes/node_other_effect"
    assert judge_with_contracts(diff(APR_PATH, APR_READ), {other: APR_CONTRACT}).refused


def test_a_contract_declares_env_reads_only_not_other_kinds() -> None:
    contract = {"config": {"s": {"env_var": "UNDECLARED_FLAG", "default": ""}}}
    result = judge_with_contracts(
        diff(
            ".github/workflows/ci.yml",
            "if: ${{ vars.UNDECLARED_FLAG == 'true' }}",
        ),
        {APR_NODE: contract},
    )
    assert result.refused


def test_a_read_outside_any_node_is_not_admitted_by_a_contract() -> None:
    assert judge_with_contracts(
        diff("src/omnimarket/x.py", APR_READ), {APR_NODE: APR_CONTRACT}
    ).refused


def test_the_overlay_register_still_admits_the_real_case() -> None:
    documents = {
        "declared_settings": {
            **REGISTER,
            "declared_env": ["host:* OMNIMARKET_APR_SETTINGS=x"],
        }
    }
    assert not judge(diff(APR_PATH, APR_READ), documents).refused


def _node_tree(tmp_path: Path, contract: dict[str, object] | None) -> Path:
    repo = tmp_path / "repo"
    node = repo / APR_NODE
    node.mkdir(parents=True)
    if contract is not None:
        (node / "contract.yaml").write_text(yaml.safe_dump(contract))
    return repo


@pytest.mark.parametrize(
    ("declared", "expected"), [(True, EXIT_OK), (False, EXIT_REFUSED)]
)
def test_the_cli_reads_the_reading_nodes_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    declared: bool,
    expected: int,
) -> None:
    roots = tmp_path / "roots"
    roots.mkdir()
    repo = _node_tree(tmp_path, APR_CONTRACT if declared else None)
    code = _run(
        tmp_path,
        monkeypatch,
        diff(APR_PATH, APR_READ),
        "--overlays-root",
        _roots(roots),
        "--repo-root",
        str(repo),
    )
    assert code == expected


def test_the_cli_admits_a_contract_declared_read_with_no_register(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _node_tree(tmp_path, APR_CONTRACT)
    assert (
        _run(tmp_path, monkeypatch, diff(APR_PATH, APR_READ), "--repo-root", str(repo))
        == EXIT_OK
    )


SETTER_ROW = {"overlay_id": "node_a", "key": "declared", "path": "declared"}
SETTER_MODEL = """from pydantic import BaseModel
from omnimarket.shared import Base


class Model(Base):
    model_config = {}
    schema_version: int
    declared: str
    connection_limit: int
"""
SETTER_SOURCES = {
    "shared.py": "from pydantic import BaseModel\nclass Base(BaseModel):\n    inherited: str\n",
    "nodes/node_a/overlay.py": SETTER_MODEL
    + 'NAME = "node_a"\nload_store_setting(NAME, Model)\n',
}


def setter_judge(
    rows: list[dict[str, object]], sources: dict[str, str] | None = None
) -> list[tuple[str, str]]:
    request = ModelUndeclaredReadCheckRequest(
        diff_text="",
        overlay_documents={},
        source_documents=SETTER_SOURCES if sources is None else sources,
        settable_settings=rows,
    )
    found = HandlerUndeclaredReadCheck().handle(request).setter_undeclared
    return [(item.overlay_id, item.key) for item in found]


def test_setter_declares_each_key_a_node_reads_or_it_is_reported() -> None:
    assert setter_judge([SETTER_ROW]) == [
        ("node_a", "connection_limit"),
        ("node_a", "inherited"),
    ]


@pytest.mark.parametrize(
    "rows",
    [
        [{**SETTER_ROW, "whole_document": True}],
        [{**SETTER_ROW, "path": "{name}/cap"}],
        [
            {**SETTER_ROW, "path": path}
            for path in ("declared", "connection_limit/max", "inherited")
        ],
    ],
    ids=["whole-document", "placeholder", "one-row-per-key"],
)
def test_setter_declares_is_satisfied_by_a_covering_row(
    rows: list[dict[str, object]],
) -> None:
    assert setter_judge(rows) == []


def test_setter_declares_a_row_of_another_overlay_covers_nothing() -> None:
    assert len(setter_judge([{**SETTER_ROW, "overlay_id": "other"}])) == 3


def test_setter_declares_reports_a_read_the_source_does_not_spell_out() -> None:
    sources = {
        "x.py": "def f(name, model):\n    load_structured_overlay(name, model)\n"
    }
    assert setter_judge([SETTER_ROW], sources) == [("<x.py:name>", "*")]


def _setter_run(tmp_path: Path, ceiling: int, base: int | None = None) -> int:
    repo = tmp_path / "repo"
    for path, text in SETTER_SOURCES.items():
        target = repo / "src/omnimarket" / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    (repo / "setter.yaml").write_text(
        yaml.safe_dump({"settable_settings": [SETTER_ROW]})
    )
    flags = []
    for flag, value in (("--setter-ceiling", ceiling), ("--setter-base-ceiling", base)):
        if value is not None:
            path = tmp_path / f"{flag[2:]}.yaml"
            path.write_text(
                yaml.safe_dump({"ceiling": {"setter_undeclared_keys": value}})
            )
            flags += [flag, str(path)]
    return main(
        [
            *flags,
            "--setter-contract",
            "setter.yaml",
            "--package-dir",
            "src/omnimarket",
            "--repo-root",
            str(repo),
        ]
    )


@pytest.mark.parametrize(
    ("ceiling", "base", "expected"),
    [
        (2, None, EXIT_OK),
        (2, 3, EXIT_OK),
        (1, None, EXIT_REFUSED),
        (3, None, EXIT_REFUSED),
        (2, 1, EXIT_REFUSED),
    ],
    ids=["at", "lowered", "above", "stale", "raised"],
)
def test_setter_declares_count_is_held_by_a_ceiling_that_only_falls(
    tmp_path: Path, ceiling: int, base: int | None, expected: int
) -> None:
    assert _setter_run(tmp_path, ceiling, base) == expected


def test_setter_declares_is_satisfied_by_a_family_row() -> None:
    row = {"overlay_id": "node_", "key": "document", "path": "{name}"}
    assert setter_judge([{**row, "family": True}]) == []
    assert len(setter_judge([row])) == 3


@pytest.mark.parametrize(
    ("base_text", "compared"),
    [
        ("ceiling:\n  setter_undeclared_keys: 2\n", True),
        ("ceiling:\n  undeclared_reads: 2\n", False),
    ],
    ids=["base-holds-a-count", "base-holds-none"],
)
def test_setter_declares_ci_step_compares_with_the_base_ceiling(
    tmp_path: Path, base_text: str, compared: bool
) -> None:
    workflow = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text()
    )
    (script,) = [
        step["run"]
        for job in workflow["jobs"].values()
        for step in job.get("steps", ())
        if str(step.get("name", "")).startswith("The settings setter declares")
    ]
    repo = tmp_path / "repo"
    ratchet = repo / ".onex_ratchets/undeclared_read_ceiling.yaml"
    ratchet.parent.mkdir(parents=True)
    ratchet.write_text(base_text)
    stub = tmp_path / "bin/uv"
    stub.parent.mkdir()
    stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$UV_ARGS"\n')
    stub.chmod(0o755)
    env = {
        "PATH": f"{stub.parent}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "RUNNER_TEMP": str(tmp_path),
        "UV_ARGS": str(tmp_path / "uv.args"),
        "BASE_SHA": "HEAD",
    }
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    for command in (
        ["init", "-q"],
        ["add", "-A"],
        ["commit", "-q", "--no-gpg-sign", "-m", "base"],
    ):
        subprocess.run([*git, *command], cwd=repo, env=env, check=True)
    subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=env, check=True)
    args = (tmp_path / "uv.args").read_text().splitlines()
    assert "--setter-ceiling" in args
    assert ("--setter-base-ceiling" in args) is compared
