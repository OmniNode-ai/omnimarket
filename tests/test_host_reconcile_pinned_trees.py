# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pinned-tree reconciliation facts for HandlerHostReconcileEffect."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from tests.test_host_reconcile_effect import (
    RecordingEvaluator,
    RecordingPublisher,
    command,
    handler,
    run_git,
    setup_workspace,
)

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _write_installed_record(
    root: Path,
    directory: str,
    unit: str,
    *,
    project: str,
    project_is_canonical: bool = False,
    revision: str = "abc123",
    held: bool = False,
    branch_install: dict | None = None,
) -> Path:
    """Write a ``.installed.json`` record under ``<root>/.onex_state/<dir>/``."""
    state_dir = root / ".onex_state" / directory
    state_dir.mkdir(parents=True, exist_ok=True)
    record: dict = {
        "unit": unit,
        "project": project,
        "project_is_canonical": project_is_canonical,
        "revision": revision,
    }
    if held:
        record["held"] = True
    if branch_install is not None:
        record["branch_install"] = branch_install
    path = state_dir / f"{unit}.installed.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    return path


def _create_side_branch_clone(
    tmp_path: Path,
    root: Path,
    *,
    behind: int = 1,
) -> tuple[Path, str]:
    """Clone the workspace remote onto a side branch one commit behind origin/dev.

    Returns ``(clone_path, head_revision)``.
    """
    _advance_origin(tmp_path, count=behind)
    clone = tmp_path / "side_clone"
    remote = tmp_path / "remote.git"
    run_git(tmp_path, "clone", str(remote), str(clone))
    run_git(clone, "checkout", "-b", "side-feature", f"origin/dev~{behind}")
    return clone, run_git(clone, "rev-parse", "HEAD")


def _advance_origin(tmp_path: Path, count: int = 1) -> None:
    """Push *count* new commits to origin/dev from the seed clone."""
    seed = tmp_path / "seed"
    for i in range(count):
        (seed / f"advance_{i}").write_text(f"advance {i}\n")
        run_git(seed, "add", "-A")
        run_git(
            seed,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture",
            "commit",
            "-m",
            f"advance {i}",
        )
        run_git(seed, "push", "origin", "dev")


def _make_dirty(clone: Path) -> None:
    """Leave an untracked file in *clone* so ``git status --porcelain`` is non-empty."""
    (clone / "untracked.txt").write_text("dirty\n")


def _rerender_recorder(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Monkeypatch ``_ReconcilePass.rerender`` and return the call log."""
    from omnimarket.nodes.node_host_reconcile_effect.handlers import (
        handler_host_reconcile_effect as mod,
    )

    calls: list[str] = []

    def _fake_rerender(self, unit: str) -> bool:
        calls.append(unit)
        return True

    monkeypatch.setattr(mod._ReconcilePass, "rerender", _fake_rerender)
    return calls


def _pinned_rows(result) -> tuple:
    """Extract ``pinned_trees`` from the run result, tolerating absence."""
    return getattr(result, "pinned_trees", ())


def _row_for(rows: tuple, unit: str):
    return next((r for r in rows if r.unit == unit), None)


# --------------------------------------------------------------------------- #
# Case 1: eligible tree behind origin/dev → rerender called, action "rerendered"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_eligible_tree_behind_dev_is_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "rerendered"
    assert row.behind_dev == 1
    assert rerender_calls == ["omnibase-core"]


# --------------------------------------------------------------------------- #
# Case 2: held tree → not rerendered, action "held"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_held_tree_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
        held=True,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "held"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 3: dirty tree → action "dirty", not rerendered
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_dirty_tree_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)
    _make_dirty(clone)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "dirty"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 4: unexpired branch_install → action "unexpired"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_unexpired_branch_install_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    future = (datetime.now(UTC) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
        branch_install={"expires_at": future},
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "unexpired"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 5: record naming a project path that is not a git checkout → "unreadable"
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_skips_unreadable_project_path_is_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    _advance_origin(tmp_path, count=1)

    not_a_clone = tmp_path / "not_a_git_repo"
    not_a_clone.mkdir()

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(not_a_clone),
        project_is_canonical=False,
        revision="deadbeef",
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "unreadable"
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 6: project_is_canonical true → no row emitted
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_canonical_project_produces_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=True,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is None
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Case 7: mode "check" with an eligible tree → action "stale", rerender not called
# --------------------------------------------------------------------------- #


def test_pinned_tree_reconcile_check_mode_eligible_tree_is_stale_not_rerendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)

    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        project_is_canonical=False,
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "check")
    )

    rows = _pinned_rows(result)
    row = _row_for(rows, "omnibase-core")
    assert row is not None
    assert row.action == "stale"
    assert row.behind_dev == 1
    assert rerender_calls == []


# --------------------------------------------------------------------------- #
# Recorded state of 2026-12-16: the staged lab queue worker tree
# --------------------------------------------------------------------------- #

RECORDED_STATE = (
    Path(__file__).parent / "fixtures" / "pinned_tree_recorded_state_2026-12-16.json"
)


def test_pinned_tree_recorded_state_worker_tree_follows_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The recorded worker tree (HEAD b0390f0916, no ancestor of #8008, no held key) is re-rendered."""
    recorded = json.loads(RECORDED_STATE.read_text(encoding="utf-8"))
    assert recorded["head"] == "b0390f0916"
    assert recorded["missing_ancestor"] == "df57a51d2f"
    assert "held" not in recorded["install_record"]
    assert "branch_install" not in recorded["install_record"]

    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _create_side_branch_clone(tmp_path, root)
    unit = recorded["install_record"]["unit"]
    _write_installed_record(
        root,
        "lab-queue-worker",
        unit,
        project=str(clone),
        project_is_canonical=recorded["install_record"]["project_is_canonical"],
        revision=head,
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, "repair")
    )

    row = _row_for(_pinned_rows(result), unit)
    assert row is not None
    assert row.action == "rerendered"
    assert (row.behind_dev or 0) > 0
    assert rerender_calls == [unit]


# --------------------------------------------------------------------------- #
# A branch that has merged no longer holds its unit, expiry or not (OMN-27984)
# --------------------------------------------------------------------------- #


def _commit(clone: Path, name: str, text: str) -> None:
    (clone / name).write_text(text)
    run_git(clone, "add", "-A")
    run_git(
        clone,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture",
        "commit",
        "-m",
        f"change {name}",
    )


def _branch_tree(tmp_path: Path, root: Path, *, merged: bool) -> tuple[Path, str]:
    """A branch install tree one commit ahead of dev; ``merged`` squashes it onto dev and then edits the same file."""
    clone = tmp_path / "branch_clone"
    run_git(tmp_path, "clone", str(tmp_path / "remote.git"), str(clone))
    run_git(clone, "checkout", "-b", "feature", "origin/dev")
    _commit(clone, "feature.py", "feature\n")
    head = run_git(clone, "rev-parse", "HEAD")
    run_git(clone, "push", "origin", "feature")
    run_git(root / "omnimarket", "fetch", "origin", "feature")
    _advance_origin(tmp_path)
    if merged:
        seed = tmp_path / "seed"
        _commit(seed, "feature.py", "feature\n")
        # A later change to the same file: a tip-to-tip comparison would now read "not merged".
        _commit(seed, "feature.py", "feature, then changed\n")
        run_git(seed, "push", "origin", "dev")
    return clone, head


@pytest.mark.parametrize(
    ("merged", "held", "mode", "action"),
    [
        (True, False, "repair", "rerendered"),
        (True, False, "check", "stale"),
        (True, True, "repair", "held"),
        (False, False, "repair", "unexpired"),
    ],
)
def test_pinned_tree_reconcile_merged_branch_install_returns_before_expiry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    merged: bool,
    held: bool,
    mode: str,
    action: str,
) -> None:
    root = setup_workspace(tmp_path, monkeypatch)
    clone, head = _branch_tree(tmp_path, root, merged=merged)
    future = (datetime.now(UTC) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_installed_record(
        root,
        "omnibase_infra",
        "omnibase-core",
        project=str(clone),
        revision=head,
        held=held,
        branch_install={"expires_at": future},
    )

    rerender_calls = _rerender_recorder(monkeypatch)
    result = handler(RecordingEvaluator(), RecordingPublisher()).handle(
        command(root, mode)  # type: ignore[arg-type]
    )

    row = _row_for(_pinned_rows(result), "omnibase-core")
    assert row is not None
    assert row.action == action
    assert rerender_calls == (["omnibase-core"] if action == "rerendered" else [])
