# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The migration check refuses a view replacement numbered at or below one dev holds (OMN-27064).

The repository, its base ref, the open-change heads and the ``gh`` listing are all planted here.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_migration_view_order_check_effect.handlers.handler_migration_view_order_check import (
    HandlerMigrationViewOrderCheck,
)
from omnimarket.nodes.node_migration_view_order_check_effect.models.model_migration_view_order import (
    ModelMigrationViewOrderRequest,
)
from scripts.ci.check_migration_base_before_view import main

_DIR = "src/omnimarket/nodes/node_projection_savings/migrations"
_ONE_TENANT = "105_savings_views_read_one_tenant.sql"
_EXPERIMENT = "105_savings_views_exclude_experiment.sql"
_BYOK = "107_delegation_savings_byok_price.sql"
_TABLE = "CREATE TABLE savings_estimates (id int);"


def _view(marker: str) -> str:
    return (
        "-- CREATE OR REPLACE VIEW commented_out AS SELECT 1;\n"
        "CREATE OR REPLACE VIEW public.projection_delegation_savings AS\n"
        f"SELECT id, '{marker}' AS rule FROM savings_estimates;\n"
    )


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
        env=scrub_git_location_env(os.environ),
    )


def _commit(root: Path, files: dict[str, str]) -> None:
    for name, body in files.items():
        path = root / _DIR / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "planted")


def _open_change(root: Path, branch: str, name: str) -> None:
    _git(root, "checkout", "-q", "-b", branch, "origin/dev")
    _commit(root, {name: _view(branch)})
    _git(root, "update-ref", f"refs/remotes/origin/{branch}", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "work")
    _commit(root, {"074_table.sql": _TABLE})
    _git(root, "update-ref", "refs/remotes/origin/dev", "HEAD")
    _open_change(root, "one-tenant", _ONE_TENANT)
    _open_change(root, "experiment", _EXPERIMENT)
    _open_change(root, "byok", _BYOK)
    listing = [
        {"number": 1, "headRefName": "one-tenant"},
        {"number": 2, "headRefName": "experiment"},
        {"number": 3, "headRefName": "byok"},
        {"number": 4, "headRefName": "not-fetched"},
    ]
    fake = tmp_path / "bin" / "gh"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\ncat <<'JSON'\n{json.dumps(listing)}\nJSON\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent), prepend=":")
    return root


def _land(root: Path, name: str, marker: str) -> None:
    """Put one migration on the base ref."""
    _git(root, "checkout", "-q", "-B", "landed", "origin/dev")
    _commit(root, {name: _view(marker)})
    _git(root, "update-ref", "refs/remotes/origin/dev", "HEAD")


@pytest.mark.unit
def test_first_of_the_three_passes_and_names_the_other_open_changes(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(repo, "checkout", "-q", "one-tenant")

    exit_code = main(["--repo-root", str(repo)])

    assert exit_code == 0

    out = capsys.readouterr().out
    assert "open change #2" in out
    assert "open change #3" in out
    assert "open change #1" not in out
    assert "1 open change(s) not readable" in out
    assert "commented_out" not in out


@pytest.mark.unit
@pytest.mark.parametrize(
    ("landed", "branch", "new_file"),
    [
        (_BYOK, "one-tenant", _ONE_TENANT),
        (_ONE_TENANT, "experiment", _EXPERIMENT),
    ],
    ids=["higher-number-on-dev", "same-number-on-dev"],
)
def test_replacement_not_above_dev_is_refused(
    repo: Path,
    capsys: pytest.CaptureFixture[str],
    landed: str,
    branch: str,
    new_file: str,
) -> None:
    _land(repo, landed, "landed")
    _git(repo, "checkout", "-q", branch)

    exit_code = main(["--repo-root", str(repo)])

    assert exit_code == 1

    captured = capsys.readouterr()
    assert new_file in captured.err
    assert landed in captured.err
    assert "projection_delegation_savings" in captured.err
    assert "open change #" in captured.out


@pytest.mark.unit
def test_replacement_above_dev_passes(repo: Path) -> None:
    _land(repo, _ONE_TENANT, "landed")
    _git(repo, "checkout", "-q", "byok")

    exit_code = main(["--repo-root", str(repo)])

    assert exit_code == 0


@pytest.mark.unit
def test_unreadable_listing_is_said_and_the_refusal_stands(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "bin" / "gh").write_text("#!/bin/sh\necho no-token >&2\nexit 4\n")
    _land(repo, _BYOK, "landed")
    _git(repo, "checkout", "-q", "one-tenant")

    exit_code = main(["--repo-root", str(repo)])

    assert exit_code == 1
    assert "open changes not read: gh pr: no-token" in capsys.readouterr().out


@pytest.mark.unit
def test_unreadable_base_ref_is_an_error(repo: Path) -> None:
    _git(repo, "update-ref", "-d", "refs/remotes/origin/dev")

    with pytest.raises(RuntimeError, match="merge-base"):
        main(["--repo-root", str(repo)])


@pytest.mark.unit
def test_node_result_carries_the_refusal_and_the_open_changes(repo: Path) -> None:
    _land(repo, _BYOK, "landed")
    _git(repo, "checkout", "-q", "one-tenant")

    result = HandlerMigrationViewOrderCheck().handle(
        ModelMigrationViewOrderRequest(repo_root=str(repo))
    )

    assert len(result.violations) == 1
    assert any(note.startswith("open change #2 ") for note in result.notices)
